"""A figure cut out of one picture, guided by strokes painted with the mouse.

Three ONNX models run by onnxruntime (where the files are: model_dir(); models/cutout in the packaged engine):

  sam2.1_large_encoder.onnx   SAM 2.1 large (Meta, Apache-2.0): looks at the picture once
  sam2.1_large_decoder.onnx   answers "which thing?" for a box, clicks and an earlier answer; a few ms
  inspyrenet_base.onnx        InSPyReNet (transparent-background, MIT): the fine outline, once per picture

They run on the graphics card when onnxruntime has the CUDA provider and CUDA 13 with cuDNN 9 is installed, else on
the CPU (CUDA is not packed with the software). Once per picture: about 0.25 s on the card, 10 to 12 s on the CPU.
Every stroke after that: one or two decoder runs (0.006 s / 0.02 s each) and the rules below (0.03 to 0.1 s).

What a stroke means:

  no stroke      the models' own choice: as if a "yes" stroke lay over the largest thing the matting model takes
                 for foreground. Every stroke painted adds to that or takes away from it.
  "yes" stroke   this is the figure. The strokes give the range: a box round them and round every piece of the
                 matting model's answer they touch, so one line over the figure reaches as far as the figure. Inside
                 the box a thing is figure when either model takes it for figure.
  "no" stroke    this is not. Right clicks are spread along it and handed to the segmentation together with its
                 answer for the box alone; the piece it then gives up goes, when the stroke touches it. So does a
                 whole piece of the matting answer the stroke lies on, when the segmentation then leaves it out.
  a "yes" stroke after a "no" stroke, or one that lies mostly outside what the box alone gives: left clicks are
                 spread along it too, and the piece the segmentation gains under it comes in.

The rules themselves (tidy, merge, layers), written to be quick: Cutter.

A stroke is also obeyed whatever the models think: "yes" fills the holes of the figure it touches, brings in the
pieces of the matting answer it touches, and its pixels are figure; "no" takes away the loose pieces of the figure it
touches, and its pixels are background. Where the segmentation or a stroke decided the edge, it is drawn along the
picture's own edges (merge_guided: a guided filter with the picture as the guide) instead of a blur of SAM's 256 x 256
answer.

  available()                       -> (True, None) or (False, why)
  device()                          -> "cuda" or "cpu"
  Analysis(rgb8)                    looks at a picture in the background; .ready, .wait()
  Selection(analysis).cut(strokes)  -> the figure's alpha (h, w) float32 0..1, or None while the models still look

"Layer float" (人物浮动): the picture becomes FRAMES pictures in which the figure stays where it is and the
background slides sideways behind it, as it would lie depth_mm behind the figure for two eyes 65 mm apart. They are
given to the ordinary 黑白动画, so the previews, the checks and the export treat the object as any other; its source
remembers the strokes.

  picture(source, turn, flip)       -> the picture as the strokes are painted on it, (h, w, 3) uint8
  float_frames(rgb, alpha, ...)     -> the frames
  import_object(source, base, strokes, depth_mm, size_mm, ...) -> project object
"""
import collections
import hashlib
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from scipy import ndimage as ndi

from .presets import ANIMATION_STEPS, FIGURE_FROM, MAX_FRAMES, ProjectError, frames_apart

FILES = {"encoder": "sam2.1_large_encoder.onnx", "decoder": "sam2.1_large_decoder.onnx", "matte": "inspyrenet_base.onnx"}
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
SIDE = 1024                                 # both models take the picture squeezed to 1024 x 1024
CLICK_EVERY_PX = 200.0                      # one click per this much stroke (sparse clicks are the steady ones)
BOX_GROW = 0.02                             # the box round the strokes and the pieces they touch, grown by this
MATTE_MARGIN = 0.03                         # the matting model's answer counts this far outside the box
OUTSIDE_SHARE = 0.3                         # a "yes" stroke this much outside the box's own cut-out asks for more
OWN = "largest"                             # the models' own choice before any stroke: see Selection.own
OWN_SHARE = 0.02                            # with "all": the pieces at least this share of the largest
DROP_SHARE = 0.05                           # a piece of the matte the segmentation keeps less than this of can be painted away
KEEP_SECONDS = 180.0                        # the two large models are let go this long after their last use

_sessions = {}
_lock = threading.Lock()
_device = None
_last_used = 0.0
_POOL = ThreadPoolExecutor(1)               # tidy() numbers the holes on it while the caller numbers the islands


# ---------------------------------------------------------------------------------------------- the models

def model_dir():
    """Where the three files are: HOLO_CUTOUT_MODELS; the models folder the window installs them in (DDSTUDIO_MODELS,
    <program>/models/cutout); the packaged engine's own models folder; tools/downloads. The first that holds all
    three; none: the window's folder (where they are to be installed)."""
    wish = os.environ.get("HOLO_CUTOUT_MODELS")
    if wish:
        return wish
    here = getattr(sys, "_MEIPASS", None)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    installed = os.path.join(os.environ["DDSTUDIO_MODELS"], "cutout") if os.environ.get("DDSTUDIO_MODELS") else None
    places = [p for p in (installed, here and os.path.join(here, "models", "cutout"),
                          os.path.join(root, "tools", "downloads", "cutout_onnx")) if p]
    for p in places:
        if all(os.path.exists(os.path.join(p, f)) for f in FILES.values()):
            return p
    return places[0]


def available():
    """(True, None) when a figure can be cut out here, else (False, why in plain words)."""
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        return False, "缺少抠图的运行库 onnxruntime，做不了人物浮动。"
    missing = [f for f in FILES.values() if not os.path.exists(os.path.join(model_dir(), f))]
    if missing:
        return False, "抠图模型还没装：打开“涂抹选人物…”时点“下载并安装”。"
    return True, None


def _ort():
    import onnxruntime as ort
    ort.set_default_logger_severity(4)       # a missing CUDA is an ordinary case here, not something to print
    return ort


def _open(which, on):
    ort = _ort()
    opts = ort.SessionOptions()
    opts.log_severity_level = 4
    providers = ["CUDAExecutionProvider", "CPUExecutionProvider"] if on == "cuda" else ["CPUExecutionProvider"]
    return ort.InferenceSession(os.path.join(model_dir(), FILES[which]), opts, providers=providers)


def device():
    """"cuda" when the models really run on the graphics card here, else "cpu". Found out once, by opening the
    small decoder: onnxruntime falls back to the CPU by itself when CUDA 13 or cuDNN 9 is not installed.
    HOLO_CUTOUT_DEVICE=cpu (or HOLO_MODEL_DEVICE=cpu, which the depth model of depth3d.py obeys too) keeps
    everything on the CPU."""
    global _device
    with _lock:
        if _device is None:
            ok, why = available()
            if not ok:
                raise ProjectError(why)
            _device = "cpu"
            if ("cpu" not in (os.environ.get("HOLO_CUTOUT_DEVICE", "").lower(), os.environ.get("HOLO_MODEL_DEVICE", "").lower())
                    and "CUDAExecutionProvider" in _ort().get_available_providers()):
                try:
                    s = _open("decoder", "cuda")
                    if s.get_providers()[0] == "CUDAExecutionProvider":
                        _device, _sessions["decoder"] = "cuda", s
                except Exception:
                    pass
        return _device


def _session(which):
    global _last_used
    on = device()
    with _lock:
        if which not in _sessions:
            _sessions[which] = _open(which, on)
        _last_used = time.monotonic()
        return _sessions[which]


def _to_cpu():
    """The graphics card could not do it (not enough memory, a driver fault): everything goes on on the CPU."""
    global _device
    with _lock:
        _device = "cpu"
        _sessions.clear()


def _run(which, feed):
    try:
        return _session(which).run(None, feed)
    except Exception:
        if device() != "cuda":
            raise
        _to_cpu()
        return _session(which).run(None, feed)


def release(force=False):
    """Lets the two large models go (they hold several GB of the card's or the computer's memory) when they have
    not been used for KEEP_SECONDS, or at once."""
    with _lock:
        if force or time.monotonic() - _last_used > KEEP_SECONDS:
            _sessions.pop("encoder", None)
            _sessions.pop("matte", None)


def warm():
    """Opens the three files now, on a thread of its own, so that the first picture does not wait for it."""
    def work():
        try:
            for which in ("decoder", "encoder", "matte"):
                _session(which)
        except Exception:
            pass
    threading.Thread(target=work, name="cutout-warm", daemon=True).start()


def _pixels(rgb8):
    from PIL import Image
    small = np.asarray(Image.fromarray(rgb8).resize((SIDE, SIDE), Image.BILINEAR), dtype=np.float32)
    small /= 255.0
    small -= MEAN
    small /= STD
    return np.ascontiguousarray(small.transpose(2, 0, 1)[None])


def look(rgb8, x=None):
    """What the decoder needs of this picture (three feature maps) and the picture's (height, width)."""
    out = _run("encoder", {"pixel_values": _pixels(rgb8) if x is None else x})
    return {"feat_256": out[0], "feat_128": out[1], "embed_64": out[2], "shape": rgb8.shape[:2]}


_NO_MASK = np.zeros((1, 1, 256, 256), dtype=np.float32)


def ask(seen, box, yes=(), no=(), start=None):
    """The decoder's answer: (256, 256) logits, > 0 is the thing. box (x0, y0, x1, y1) and the clicks in pixels of
    the picture; start: an earlier answer to go on from."""
    h, w = seen["shape"]
    k = np.array([SIDE / w, SIDE / h], dtype=np.float32)
    pts = np.array(list(yes) + list(no), dtype=np.float32).reshape(-1, 2) * k
    feed = {"feat_256": seen["feat_256"], "feat_128": seen["feat_128"], "embed_64": seen["embed_64"],
            "points": pts.reshape(1, 1, -1, 2),
            "labels": np.array([1] * len(yes) + [0] * len(no), dtype=np.int64).reshape(1, 1, -1),
            "box": (np.array(box, dtype=np.float32).reshape(2, 2) * k).reshape(1, 1, 4),
            "mask": _NO_MASK if start is None else np.asarray(start, dtype=np.float32).reshape(1, 1, 256, 256),
            "has_mask": np.array([0.0 if start is None else 1.0], dtype=np.float32)}
    return _run("decoder", feed)[0].reshape(256, 256)


def grow(low, shape):
    """(256, 256) logits at the picture's size (bilinear, as the model's own code does it)."""
    from PIL import Image
    return np.asarray(Image.fromarray(np.ascontiguousarray(low, dtype=np.float32)).resize((shape[1], shape[0]), Image.BILINEAR), dtype=np.float32)


def _stretch(a, h, w):
    """Bilinear with the corners on the corners (the matting package's own way back to the picture's size)."""
    H, W = a.shape
    ys = np.arange(h, dtype=np.float32) * np.float32((H - 1) / (h - 1) if h > 1 else 0.0)
    xs = np.arange(w, dtype=np.float32) * np.float32((W - 1) / (w - 1) if w > 1 else 0.0)
    y0 = np.minimum(np.floor(ys).astype(np.int64), H - 1)
    x0 = np.minimum(np.floor(xs).astype(np.int64), W - 1)
    y1, x1 = np.minimum(y0 + 1, H - 1), np.minimum(x0 + 1, W - 1)
    fy, fx = (ys - y0).astype(np.float32)[:, None], (xs - x0).astype(np.float32)[None, :]
    top = a[y0][:, x0] * (1 - fx) + a[y0][:, x1] * fx
    bottom = a[y1][:, x0] * (1 - fx) + a[y1][:, x1] * fx
    return top * (1 - fy) + bottom * fy


def matte(rgb8, x=None):
    """The matting model's answer at the picture's size, 0..1 in 1/255 steps (as its own package gives it)."""
    h, w = rgb8.shape[:2]
    raw = _run("matte", {"image": _pixels(rgb8) if x is None else x})[0].reshape(SIDE, SIDE)
    return (_stretch(raw, h, w) * 255).astype(np.uint8).astype(np.float32) / 255.0


# ----------------------------------------------------------------------------------------- the rules, made quick

THIN = 4
SHARE = 0.0003                              # tidy: holes and islands under this share of the picture go
SPECK = 0.001                               # layers: bodies under this share of the largest body go


def disc(r):
    """Half-widths of the rows of a disc of radius r, rows -r .. r."""
    return tuple(int(np.floor(np.sqrt(r * r - dy * dy))) for dy in range(-r, r + 1))


def diamond(r):
    """A cross applied r times (scipy's binary_dilation(iterations=r))."""
    return tuple(r - abs(dy) for dy in range(-r, r + 1))


D2, D3, D4, D5, D6, D8 = disc(2), disc(3), disc(4), disc(5), disc(6), disc(8)
C3 = diamond(3)
MERGE_REACH = 21                            # how far a change of the mask can change _merge()'s answer


def dilate(a, widths):
    """scipy.ndimage.binary_dilation(a, shape) for a shape given by its rows' half-widths; outside counts as empty.
    A row of the shape is a horizontal run; a run is two shorter runs laid over each other."""
    h, w = a.shape
    r, wmax = len(widths) // 2, max(widths)
    if wmax:
        wide = np.zeros((h, w + 2 * wmax), dtype=bool)
        wide[:, wmax: wmax + w] = a
    else:
        wide = a
    runs = {1: wide}                         # runs[n][:, x]: any pixel among the n from column x on

    def run(n):
        if n not in runs:
            p = 1
            while p * 2 <= n:
                p *= 2
            k = p // 2 if p == n else n - p
            shorter = run(p // 2 if p == n else p)
            runs[n] = shorter[:, :-k] | shorter[:, k:]
        return runs[n]

    out = np.zeros((h, w), dtype=bool)
    for dy in range(-r, r + 1):
        if abs(dy) >= h:
            continue
        wd = widths[dy + r]
        row = run(2 * wd + 1)[:, wmax - wd: wmax - wd + w]
        if dy >= 0:
            out[:h - dy] |= row[dy:]
        else:
            out[-dy:] |= row[:h + dy]
    return out


def erode(a, widths):
    """scipy.ndimage.binary_erosion(a, shape): outside the picture counts as empty too (border_value 0)."""
    h, w = a.shape
    r, wmax = len(widths) // 2, max(widths)
    pad = np.ones((h + 2 * r, w + 2 * wmax), dtype=bool)
    np.logical_not(a, out=pad[r: r + h, wmax: wmax + w])
    return ~dilate(pad, widths)[r: r + h, wmax: wmax + w]


def opening(a, widths):
    return dilate(erode(a, widths), widths)


def bbox(a):
    """(y0, y1, x0, x1) of the True pixels of a, or None."""
    rows = np.flatnonzero(a.any(axis=1))
    if not rows.size:
        return None
    cols = np.flatnonzero(a[rows[0]: rows[-1] + 1].any(axis=0))
    return int(rows[0]), int(rows[-1]) + 1, int(cols[0]), int(cols[-1]) + 1


def grown(box, by, shape):
    y0, y1, x0, x1 = box
    return max(0, y0 - by), min(shape[0], y1 + by), max(0, x0 - by), min(shape[1], x1 + by)


def union(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return min(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), max(a[3], b[3])


def part(box):
    return slice(box[0], box[1]), slice(box[2], box[3])


def inside(inner, outer):
    """The slices that cut `inner` out of an array that holds `outer`."""
    return slice(inner[0] - outer[0], inner[1] - outer[0]), slice(inner[2] - outer[2], inner[3] - outer[2])


def _pieces(a):
    """The connected pieces of a (numbered from 1) and their sizes (sizes[0]: the pixels outside a)."""
    lab, n = ndi.label(a, output=np.intp)
    return lab, np.bincount(lab.ravel(), minlength=n + 1)


def tidy(seg, share=SHARE):
    """The mask without its pinholes and specks (holes under `share` of the picture are filled, then islands under
    it are dropped). The holes and the islands of the mask as it comes are numbered at the same time on two
    threads; what filling the holes does to the islands is worked out from which hole touches which island (an
    island joined to others through a filled hole counts with them and with the hole)."""
    limit = share * seg.size
    holes = _POOL.submit(_pieces, ~seg)
    lab_s, size_s = _pieces(seg)
    lab_h, size_h = holes.result()
    small_h, small_s = size_h < limit, size_s < limit
    small_h[0] = small_s[0] = False
    if not small_h.any():
        return seg & ~np.take(small_s, lab_s) if small_s.any() else seg
    fill = np.take(small_h, lab_h)
    if not small_s.any():                     # filling holes makes islands larger, never smaller: none can be small
        return seg | fill
    pairs, wide = [], len(size_s)
    for hole, mask, lh, ls in ((fill[:, :-1], seg[:, 1:], lab_h[:, :-1], lab_s[:, 1:]),
                               (fill[:, 1:], seg[:, :-1], lab_h[:, 1:], lab_s[:, :-1]),
                               (fill[:-1], seg[1:], lab_h[:-1], lab_s[1:]),
                               (fill[1:], seg[:-1], lab_h[1:], lab_s[:-1])):
        touch = hole & mask
        if touch.any():
            pairs.append(np.unique(lh[touch] * wide + ls[touch]))
    of_hole, of_island = {}, {}
    for code in (np.unique(np.concatenate(pairs)).tolist() if pairs else ()):
        h, s = divmod(code, wide)
        of_hole.setdefault(h, set()).add(s)
        of_island.setdefault(s, set()).add(h)
    drop_s = small_s.copy()                   # an island that touches no filled hole stays as it is: small goes
    drop_h = np.zeros_like(small_h)
    seen = set()
    for first in of_island:
        if first in seen:
            continue
        islands, filled, todo = {first}, set(), [("s", first)]
        while todo:                           # everything joined to this island through filled holes
            kind, k = todo.pop()
            for other in (of_island if kind == "s" else of_hole).get(k, ()):
                group = filled if kind == "s" else islands
                if other not in group:
                    group.add(other)
                    todo.append(("h" if kind == "s" else "s", other))
        seen |= islands
        total = sum(int(size_s[s]) for s in islands) + sum(int(size_h[h]) for h in filled)
        gone = total < limit
        for s in islands:
            drop_s[s] = gone
        if gone:
            for h in filled:
                drop_h[h] = True
    if drop_h.any():                          # a filled hole goes again with the small islands round it
        fill = np.take(small_h & ~drop_h, lab_h)
    if drop_s.any():
        keep = ~drop_s
        keep[0] = False
        return np.take(keep, lab_s) | fill
    return seg | fill


def _those(lab, ids, n):
    """The pixels whose number is one of ids (a few: compared one by one; many: looked up)."""
    if len(ids) <= 2:
        out = lab == ids[0]
        for k in ids[1:]:
            out |= lab == k
        return out
    pick = np.zeros(n + 1, dtype=bool)
    pick[ids] = True
    return np.take(pick, lab)


def touched(mask, stroke, reach=8):
    """The connected pieces of mask that the stroke (grown by reach pixels) touches: the pieces (full size) and
    their bounding box (None when there are none)."""
    out = np.zeros(mask.shape, dtype=bool)
    if stroke is None:
        return out, None
    sbox, mbox = bbox(stroke), bbox(mask)
    if sbox is None or mbox is None:
        return out, None
    near = stroke
    if reach:
        g = grown(sbox, reach, mask.shape)
        near = np.zeros(mask.shape, dtype=bool)
        near[part(g)] = dilate(stroke[part(g)], disc(reach))
    lab, n = ndi.label(mask[part(mbox)], output=np.intp)
    hit = np.unique(lab[near[part(mbox)]])
    hit = hit[hit > 0]
    if not hit.size:
        return out, None
    piece = _those(lab, hit.tolist(), n)
    out[part(mbox)] = piece
    inner = bbox(piece)
    return out, (inner[0] + mbox[0], inner[1] + mbox[0], inner[2] + mbox[2], inner[3] + mbox[2])


def opening_in(a, widths):
    """opening(a, shape), worked out only where a has pixels."""
    box = bbox(a)
    out = np.zeros(a.shape, dtype=bool)
    if box is not None:
        out[part(box)] = opening(a[part(box)], widths)
    return out


def _merge(seg, alpha, high, grey, grey_open):
    """The mask says which things belong to the figure, the matting model draws the outline: where the two disagree
    over an area fatter than THIN pixels, or the matte is half-transparent over such an area, the mask wins; thinner
    disagreements (edges, strands of hair) stay as the matte has them. On a part of the picture the answer is right
    further than MERGE_REACH from the part's inner edges.
    high = alpha > 0.5, grey = 0.1 < alpha < 0.9, grey_open = opening(grey, disc 5)."""
    soft = ndi.gaussian_filter(seg.astype(np.float32), 1.2)                # reaches 5
    differ = high != seg
    core = opening(differ, D4) | grey_open                                 # reaches 8
    fat = dilate(core, D6) & (differ | grey)                               # 14
    w = ndi.gaussian_filter(fat.astype(np.float32), 1.0)                   # 18
    out = (1 - w) * alpha + w * soft
    near = dilate(seg | (out > 0.25), D3)                                  # 21
    return np.clip(np.where(near, out, 0.0), 0, 1).astype(np.float32)


# Two clean layers: a half-transparent area would be shared by both layers and show twice once they slide
# against each other, so every such area wider than an edge goes whole to the figure (1) or to the background (0)
# (_assign); round those areas the join is smoothed (_smooth); bodies much smaller than the largest go (_despeckle).

def _wide(alpha, lo=0.1, hi=0.9):
    return opening((alpha > lo) & (alpha < hi), C3)


def _assign(alpha, wide):
    pre = alpha.copy()
    if wide.any():
        lab, _ = ndi.label(wide, output=np.intp)
        flat = lab.ravel()
        means = np.bincount(flat, weights=alpha.ravel())[1:] / np.bincount(flat)[1:]
        value = np.concatenate(([0.0], means >= 0.5)).astype(np.float32)
        pre[wide] = value[lab[wide]]
    return pre


def _smooth(pre, wide, box):
    """The smoothed values (float64) inside box, from pre (the picture, or a part that holds box grown by 4)."""
    shape = pre.shape
    out = pre[part(box)].astype(np.float64)
    u = grown(box, 3, shape)
    use = dilate(wide[part(u)], C3)[inside(box, u)]
    b = bbox(use)                              # the smoothing is only used here
    if b is not None:
        b = (b[0] + box[0], b[1] + box[0], b[2] + box[2], b[3] + box[2])
        g = grown(b, 5, shape)
        smooth = ndi.gaussian_filter(pre[part(g)].astype(np.float64), 1.0)[inside(b, g)]
        there = inside(b, box)
        out[there] = np.where(use[there], smooth, out[there])
    return out


def _despeckle(cut, solid, speck=SPECK):
    """cut (float32) with its small bodies set to 0, in place. solid: the cut-out at 0.5 or more, before rounding."""
    body, bodies = ndi.label(solid, output=np.intp)
    if bodies > 1:
        areas = np.bincount(body.ravel())[1:]
        small = areas < speck * areas.max()
        if small.any():
            pick = _those(body, (np.flatnonzero(small) + 1).tolist(), bodies)
            box = grown(bbox(pick), 3, pick.shape)
            cut[part(box)][dilate(pick[part(box)], C3)] = 0.0
    return cut


def layers(alpha):
    """A matting answer (floats 0..1) made into two clean layers, whole picture."""
    alpha = np.ascontiguousarray(alpha, dtype=np.float32)
    wide = _wide(alpha)
    pre = _assign(alpha, wide)
    post = pre.astype(np.float64)
    box = bbox(wide)
    if box is not None:
        box = grown(box, 3, wide.shape)
        post[part(box)] = _smooth(pre, wide, box)
    return _despeckle(np.clip(post, 0.0, 1.0).astype(np.float32), post >= 0.5)


class Cutter:
    """The cut-out for one picture and one box, kept up to date with the strokes.

        cut = Cutter(alpha)                 the matting model's answer inside the box, 0..1, (h, w)
        cut.box(logit_box)                  the segmentation's logits for the box alone -> the cut-out
        cut.refine(logit, erase, add)       the logits for the box with the clicks; the erasing and the adding
                                            strokes as masks -> the cut-out

    After the box, a stroke only changes the cut-out near the piece it removes or adds: the state for the box alone
    is kept and only the neighbourhood of what changed is worked out again."""

    def __init__(self, alpha):
        self.matte = np.ascontiguousarray(alpha, dtype=np.float32)
        self.shape = self.matte.shape
        self.high = self.matte > 0.5
        self.grey = (self.matte > 0.1) & (self.matte < 0.9)
        self.grey_open = opening(self.grey, D5)
        self.s0 = None

    def box(self, logit_box):
        self.s0 = tidy(logit_box > 0)
        self.target0 = self.high | self.s0
        self.seg0 = tidy(self.target0)
        self.merged0 = _merge(self.seg0, self.matte, self.high, self.grey, self.grey_open)
        self.wide0 = _wide(self.merged0)
        self.pre0 = _assign(self.merged0, self.wide0)
        post = self.pre0.astype(np.float64)
        box = bbox(self.wide0)
        if box is not None:
            box = grown(box, 3, self.shape)
            post[part(box)] = _smooth(self.pre0, self.wide0, box)
        self.post0 = np.clip(post, 0.0, 1.0).astype(np.float32)
        self.solid0 = post >= 0.5
        self.cut0 = _despeckle(self.post0.copy(), self.solid0)
        return self.cut0

    def refine(self, logit, erase=None, add=None):
        s0, shape = self.s0, self.shape
        s1 = tidy(logit > 0)
        gone0, gbox = touched(opening_in(s0 & ~s1, D2), erase)
        new, nbox = touched(s1 & ~s0, add)
        target = self.target0
        if gbox is not None:
            g = grown(gbox, THIN + 4, shape)
            gone = dilate(gone0[part(g)], D8) & ~new[part(g)]
            target = target.copy()
            target[part(g)] &= ~gone
        if nbox is not None:
            target = target | new
        if target is self.target0:
            return self.cut0
        seg = tidy(target)
        changed = bbox(seg != self.seg0)
        if changed is None:
            return self.cut0
        # _merge: only near what changed
        q = grown(changed, MERGE_REACH, shape)                             # where the answer can differ
        c = grown(changed, 2 * MERGE_REACH, shape)                         # what has to be looked at for that
        piece = _merge(seg[part(c)], self.matte[part(c)], self.high[part(c)], self.grey[part(c)], self.grey_open[part(c)])
        merged_q = piece[inside(q, c)]
        # the wide half-transparent areas near what changed (they reach 6 further)
        q2 = grown(q, 6, shape)
        c2 = grown(q, 12, shape)
        a = self.merged0[part(c2)].copy()
        a[inside(q, c2)] = merged_q
        wide = self.wide0.copy()
        wide[part(q2)] = _wide(a)[inside(q2, c2)]
        # _assign: the areas that touch what changed are judged again, each one whole; e holds them all
        e = q2
        near = grown(q2, 1, shape)
        ids = ()
        if wide[part(near)].any():
            win = grown(near, 64, shape)                                   # these areas are small: look near first
            while True:
                lab, count = ndi.label(wide[part(win)], output=np.intp)
                ids = np.unique(lab[inside(near, win)])
                ids = ids[ids > 0]
                sides = [lab[0] if win[0] > 0 else None, lab[-1] if win[1] < shape[0] else None,
                         lab[:, 0] if win[2] > 0 else None, lab[:, -1] if win[3] < shape[1] else None]
                if win == (0, shape[0], 0, shape[1]) or not any(s is not None and np.isin(s, ids).any() for s in sides):
                    break
                win = (0, shape[0], 0, shape[1])                           # one of them goes on past the window
            spots = ndi.find_objects(lab)
            t = None                                                       # the box of the areas judged again
            for k in ids:
                sy, sx = spots[k - 1]
                t = union(t, (sy.start + win[0], sy.stop + win[0], sx.start + win[2], sx.stop + win[2]))
            e = union(e, t)
        f = grown(e, 4, shape)                                             # where the cut-out can differ
        g = grown(e, 9, shape)                                             # what the smoothing looks at for that
        pre = self.pre0[part(g)].copy()
        alpha = self.merged0[part(g)].copy()
        alpha[inside(q, g)] = merged_q
        pre[inside(e, g)] = np.where(wide[part(e)], pre[inside(e, g)], alpha[inside(e, g)])
        if len(ids):
            lab_t = lab[inside(t, win)]
            alpha_t, pre_t = alpha[inside(t, g)], pre[inside(t, g)]
            flat = lab_t.ravel()
            sums = np.bincount(flat, weights=alpha_t.ravel(), minlength=count + 1)
            counts = np.bincount(flat, minlength=count + 1)
            value = np.zeros(count + 1, dtype=np.float32)
            value[ids] = sums[ids] / counts[ids] >= 0.5
            mark = np.zeros(count + 1, dtype=bool)
            mark[ids] = True
            m = np.take(mark, lab_t)
            pre_t[m] = value[lab_t[m]]
        f_in_g = (f[0] - g[0], f[1] - g[0], f[2] - g[2], f[3] - g[2])
        post_f = _smooth(pre, wide[part(g)], f_in_g)
        cut = self.post0.copy()
        cut[part(f)] = np.clip(post_f, 0.0, 1.0).astype(np.float32)
        solid = self.solid0.copy()
        solid[part(f)] = post_f >= 0.5
        return _despeckle(cut, solid)


# --------------------------------------------------------------------------------- edges that follow the picture
# Where the figure is decided by the segmentation or by a stroke rather than by the matting model's own outline, a
# blur of the mask would draw the steps of SAM's 256 x 256 answer through flat areas. Within GUIDE_R px of the mask's
# edge, the mask is filtered with the picture as the guide (guided filter, colour guide), so that the edge lies on
# the picture's own edges, and made GUIDE_STEEP times steeper about 0.5 (where the picture has no edge the filter
# ramps over ~2 r px, which _wide / _assign would take for a half-transparent area and give whole to the figure).

GUIDE_R, GUIDE_EPS, GUIDE_STEEP = 5, 1e-4, 3.0
GUIDE_REACH = MERGE_REACH + 4 * GUIDE_R + 6      # how far a change of the mask can change merge_guided()'s answer


def guided_band(I, p, band, r=GUIDE_R, eps=GUIDE_EPS, split=True):
    """The guided filter (colour guide I (h, w, 3) float32 0..1, input p (h, w)) at the band's pixels, steepened;
    p elsewhere. The per-pixel 3 x 3 solve is done only where the band's pixels need it. Parts of the band so far
    apart that their windows never meet (more than 2 (2r + 1) px) are worked out each in a window of its own: the
    same answer, without the box filters over all the picture between them."""
    out = p.astype(np.float64).copy()
    if not band.any():
        return out
    nb = grown(bbox(band), 2 * r + 1, band.shape)
    if split:
        reach = 2 * r + 1
        lab, n = ndi.label(dilate(band[part(nb)], tuple([reach] * (2 * reach + 1))), output=np.intp)
        if n > 1:
            for k, sl in enumerate(ndi.find_objects(lab), start=1):
                gb = (sl[0].start + nb[0], sl[0].stop + nb[0], sl[1].start + nb[2], sl[1].stop + nb[2])
                sub = np.zeros(band.shape, bool)
                sub[part(gb)] = band[part(gb)] & (lab[sl] == k)
                w = grown(bbox(sub), 2 * r + 1, band.shape)
                sw = sub[part(w)]
                res = guided_band(I[part(w)], p[part(w)], sw, r, eps, split=False)
                out[part(w)][sw] = res[sw]
            return out
    if nb != (0, band.shape[0], 0, band.shape[1]):
        out[part(nb)] = guided_band(I[part(nb)], p[part(nb)], band[part(nb)], r, eps)
        return out
    box = lambda x: ndi.uniform_filter(x, size=2 * r + 1, mode="reflect")
    need = dilate(band, tuple([r] * (2 * r + 1)))           # the square of side 2r + 1 round each band pixel
    idx = np.nonzero(need)
    I = I.astype(np.float32)
    P = p.astype(np.float32)
    mI = [box(I[..., c]) for c in range(3)]
    mp = box(P)
    n = idx[0].size
    S = np.empty((n, 3, 3), np.float64)
    cov = np.empty((n, 3), np.float64)
    for i in range(3):
        cov[:, i] = box(I[..., i] * P)[idx] - mI[i][idx] * mp[idx]
        for j in range(i, 3):
            S[:, i, j] = S[:, j, i] = box(I[..., i] * I[..., j])[idx] - mI[i][idx] * mI[j][idx]
    S += eps * np.eye(3)
    a = np.linalg.solve(S, cov[..., None])[..., 0]
    b = mp[idx] - (a * np.stack([m[idx] for m in mI], -1)).sum(-1)
    A = np.zeros(p.shape + (3,), np.float32)
    B = np.zeros(p.shape, np.float32)
    A[idx] = a
    B[idx] = b
    q = sum(box(A[..., c]) * I[..., c] for c in range(3)) + box(B)
    out[band] = np.clip((q[band] - 0.5) * GUIDE_STEEP + 0.5, 0.0, 1.0)
    return out


def merge_guided(seg, alpha, high, grey, grey_open, I, r=GUIDE_R):
    """_merge with the mask's edge, within r px of it, made by the guided filter instead of a 1.2 px Gaussian."""
    differ = high != seg
    core = opening(differ, D4) | grey_open
    fat = dilate(core, D6) & (differ | grey)
    w = ndi.gaussian_filter(fat.astype(np.float32), 1.0)
    soft = seg.astype(np.float64)
    zone = dilate(fat, D6) if fat.any() else fat
    b = bbox(zone)
    if b is not None:
        g = grown(b, 3 * r + 2, seg.shape)
        sg = seg[part(g)]
        band = dilate(sg, disc(r)) & dilate(~sg, disc(r)) & zone[part(g)]
        soft[part(b)] = guided_band(I[part(g)], sg, band, r)[inside(b, g)]
    out = (1 - w) * alpha + w * soft
    near = dilate(seg | (out > 0.25), D3)
    return np.clip(np.where(near, out, 0.0), 0, 1).astype(np.float32)


def despeckle_keeping(cut, solid, keep_mask):
    """_despeckle, except that a body keep_mask touches (one a "yes" stroke put in) stays."""
    body, nb = ndi.label(solid, output=np.intp)
    if nb > 1:
        areas = np.bincount(body.ravel())[1:]
        keep = np.zeros(nb + 1, bool)
        if keep_mask is not None and keep_mask.any():
            keep[np.unique(body[keep_mask & solid])] = True
        small = (areas < SPECK * areas.max()) & ~keep[1:]
        if small.any():
            pick = _those(body, (np.flatnonzero(small) + 1).tolist(), nb)
            bx = grown(bbox(pick), 3, pick.shape)
            cut[part(bx)][dilate(pick[part(bx)], C3)] = 0.0
    return cut


def holes_mask(fig):
    """The holes of fig (background the figure closes round): looked for only within the figure's box grown by one
    pixel (all round that box is background joined to the picture's border)."""
    out = np.zeros(fig.shape, bool)
    b = bbox(fig)
    if b is None:
        return out
    g = (b[0] - 1, b[1] + 1, b[2] - 1, b[3] + 1)
    pad = np.zeros((g[1] - g[0], g[3] - g[2]), bool)
    y0, x0 = max(g[0], 0), max(g[2], 0)
    y1, x1 = min(g[1], fig.shape[0]), min(g[3], fig.shape[1])
    pad[y0 - g[0]:y1 - g[0], x0 - g[2]:x1 - g[2]] = fig[y0:y1, x0:x1]
    lab, n = ndi.label(~pad, output=np.intp)
    rim = np.unique(np.concatenate([lab[0], lab[-1], lab[:, 0], lab[:, -1]]))
    keep = np.ones(n + 1, bool)
    keep[0] = False
    keep[rim] = False
    out[y0:y1, x0:x1] = np.take(keep, lab)[y0 - g[0]:y1 - g[0], x0 - g[2]:x1 - g[2]]
    return out


INCREMENTAL = True                        # strokes worked out from the last answer, not from scratch (False: the tests' reference)
TOOLS_KEPT = 12                           # masks the brushes left after the last calls' stroke lists (undo finds its own)


def _stroke_key(s):
    """What a stroke is, as a key: its kind, radius and points."""
    return (s.get("kind"), float(s.get("r", 12)), tuple(tuple(float(v) for v in p) for p in s["pts"]))


class GuidedCutter:
    """A Cutter's state (its matte, its segmentation for the box alone) with the edges of merge_guided; refine(seg)
    is the answer for a whole new mask, worked out again only round what changed (Cutter.refine's way), strokes far
    apart each in a window of its own."""

    def __init__(self, cutter, I):
        for k in ("matte", "shape", "high", "grey", "grey_open", "s0", "target0", "seg0"):
            setattr(self, k, getattr(cutter, k))
        self.I = I
        self.merged0 = merge_guided(self.seg0, self.matte, self.high, self.grey, self.grey_open, I)
        self.wide0 = _wide(self.merged0)
        self.pre0 = _assign(self.merged0, self.wide0)
        post = self.pre0.astype(np.float64)
        bx = bbox(self.wide0)
        if bx is not None:
            bx = grown(bx, 3, self.shape)
            post[part(bx)] = _smooth(self.pre0, self.wide0, bx)
        self.post0 = np.clip(post, 0.0, 1.0).astype(np.float32)
        self.solid0 = post >= 0.5
        self._last = None                        # (mask, state) of the last refine(): the next starts from there

    def whole(self, seg, keep):
        """The same over the whole picture (for the checks)."""
        merged = merge_guided(seg, self.matte, self.high, self.grey, self.grey_open, self.I)
        wide = _wide(merged)
        pre = _assign(merged, wide)
        post = pre.astype(np.float64)
        bx = bbox(wide)
        if bx is not None:
            bx = grown(bx, 3, self.shape)
            post[part(bx)] = _smooth(pre, wide, bx)
        return despeckle_keeping(np.clip(post, 0.0, 1.0).astype(np.float32), post >= 0.5, keep)

    def refine(self, seg, keep):
        """Worked out again round what differs from the mask of the last call (the models' own at first): a new
        stroke costs what its own neighbourhood costs, however many strokes came before it. The same answer as from
        the models' mask."""
        if INCREMENTAL and self._last is not None:
            base_seg, base = self._last
        else:
            base_seg = self.seg0
            base = {"merged": self.merged0, "wide": self.wide0, "pre": self.pre0, "post": self.post0, "solid": self.solid0}
        boxes = self._clusters(seg != base_seg)
        if not boxes:
            return despeckle_keeping(base["post"].copy(), base["solid"], keep)
        st = {k: v.copy() for k, v in base.items()}
        for changed in boxes:
            self._refine_box(seg, changed, st)
        if INCREMENTAL:
            self._last = (seg.copy(), st)
        return despeckle_keeping(st["post"].copy(), st["solid"], keep)

    def _clusters(self, diff):
        """Boxes round the changes, those closer than two reaches merged."""
        b = bbox(diff)
        if b is None:
            return []
        lab, n = ndi.label(diff[part(b)], output=np.intp)
        boxes = [(s[0].start + b[0], s[0].stop + b[0], s[1].start + b[2], s[1].stop + b[2]) for s in ndi.find_objects(lab)]
        merged = True
        while merged and len(boxes) > 1:
            merged = False
            out = []
            for x in boxes:
                for i, y in enumerate(out):
                    gx = grown(x, 2 * GUIDE_REACH + 16, self.shape)
                    if gx[0] < y[1] and y[0] < gx[1] and gx[2] < y[3] and y[2] < gx[3]:
                        out[i] = union(x, y)
                        merged = True
                        break
                else:
                    out.append(x)
            boxes = out
        return boxes

    def _refine_box(self, seg, changed, st):
        """Cutter.refine from its "changed" on, for one box, with merge_guided and its reach, on the state st."""
        shape = self.shape
        q = grown(changed, GUIDE_REACH, shape)
        c = grown(changed, 2 * GUIDE_REACH, shape)
        piece = merge_guided(seg[part(c)], self.matte[part(c)], self.high[part(c)], self.grey[part(c)],
                             self.grey_open[part(c)], self.I[part(c)])
        merged_q = piece[inside(q, c)]
        q2 = grown(q, 6, shape)
        c2 = grown(q, 12, shape)
        a = st["merged"][part(c2)].copy()
        a[inside(q, c2)] = merged_q
        wide = st["wide"]
        wide[part(q2)] = _wide(a)[inside(q2, c2)]
        e = q2
        near = grown(q2, 1, shape)
        ids = ()
        lab = win = count = t = None
        if wide[part(near)].any():
            win = grown(near, 64, shape)
            while True:
                lab, count = ndi.label(wide[part(win)], output=np.intp)
                ids = np.unique(lab[inside(near, win)])
                ids = ids[ids > 0]
                sides = [lab[0] if win[0] > 0 else None, lab[-1] if win[1] < shape[0] else None,
                         lab[:, 0] if win[2] > 0 else None, lab[:, -1] if win[3] < shape[1] else None]
                if win == (0, shape[0], 0, shape[1]) or not any(s is not None and np.isin(s, ids).any() for s in sides):
                    break
                win = (0, shape[0], 0, shape[1])
            spots = ndi.find_objects(lab)
            for k in ids:
                sy, sx = spots[k - 1]
                t = union(t, (sy.start + win[0], sy.stop + win[0], sx.start + win[2], sx.stop + win[2]))
            e = union(e, t)
        f = grown(e, 4, shape)
        g = grown(e, 9, shape)
        pre = st["pre"][part(g)].copy()
        alpha = st["merged"][part(g)].copy()
        alpha[inside(q, g)] = merged_q
        pre[inside(e, g)] = np.where(wide[part(e)], pre[inside(e, g)], alpha[inside(e, g)])
        if len(ids):
            lab_t = lab[inside(t, win)]
            alpha_t, pre_t = alpha[inside(t, g)], pre[inside(t, g)]
            flat = lab_t.ravel()
            sums = np.bincount(flat, weights=alpha_t.ravel(), minlength=count + 1)
            counts = np.bincount(flat, minlength=count + 1)
            value = np.zeros(count + 1, dtype=np.float32)
            value[ids] = sums[ids] / counts[ids] >= 0.5
            mark = np.zeros(count + 1, dtype=bool)
            mark[ids] = True
            m = np.take(mark, lab_t)
            pre_t[m] = value[lab_t[m]]
        f_in_g = (f[0] - g[0], f[1] - g[0], f[2] - g[2], f[3] - g[2])
        post_f = _smooth(pre, wide[part(g)], f_in_g)
        st["merged"][part(q)] = merged_q
        st["pre"][part(g)] = pre
        st["post"][part(f)] = np.clip(post_f, 0.0, 1.0).astype(np.float32)
        st["solid"][part(f)] = post_f >= 0.5


# ------------------------------------------------------------------------ brushes that look at the picture itself
# The models judge "is this part of the figure", not colours, and can take a patch of background between parts of
# the figure for figure. Two brushes that look only at the picture's colours and edges, worked out round the stroke
# alone (no model):
#   "add" / "remove"   from the stroke's middle line, the region of colours like the line's, joined to it and not
#                      across a strong edge of the picture, within reach of the stroke: put in / taken out whole. A
#                      brush that strays over an edge does not take what lies beyond it.
#   "edge"             painted along a boundary: within the brush, every pixel goes to the side whose colours it is
#                      nearer to (the colours just inside and just outside the figure along the brush), and the edge
#                      there is the picture's own (guided filter), whatever the models made of it.

#   Three brushes that say what is what, whatever the rest makes of it, applied last in the order painted:
#   "guide"            指导边缘: its line is the boundary. Within its brush, the pixels on one side of the line are
#                      figure, on the other background (the side that holds more of the figure as the strokes before
#                      it left it is the figure's); a 快速选择 stroke painted after it does not grow across the line.
#   "write" / "erase"  写入 / 删除: what the brush covers is figure / background, 100 %.
TOOL_KINDS = ("add", "remove", "edge", "guide", "write", "erase")
HARD_KINDS = ("guide", "write", "erase")
WALL_PX = 0.75                           # a guide line is a wall this many px either side of it (8-connected: no 4-connected
                                         # path crosses it)
SEED_SHARE = 0.35                        # the middle line of an add / remove stroke: this share of its brush's width
GROW_REACH_MIN = 100                     # how far a region may grow from its stroke: this many px, or 6 brush radii
GROW_TOL = (0.07, 0.25)                  # the colour tolerance (0..1 RGB distance) from the line's colours: within these
STRONG_Q = 0.85                          # a strong edge: the picture's colour gradient above this quantile
EDGE_RING = 6                            # the edge brush takes its two sides' colours from this many px round it


def colour_gradient(I):
    """The picture's colour gradient (largest of the three channels' Sobel, after a slight blur), float32."""
    J = ndi.gaussian_filter(I, (0.8, 0.8, 0))
    g = np.zeros(I.shape[:2], np.float32)
    for c in range(3):
        g = np.maximum(g, np.hypot(ndi.sobel(J[..., c], 1), ndi.sobel(J[..., c], 0)) / 8.0)
    return g


def _centres(S, k=3, rounds=6):
    """Up to k colour centres of the samples S (n, 3): a few rounds of k-means from spread-out starts."""
    if len(S) <= k:
        return S.astype(np.float32)
    lum = S.mean(1)
    c = np.stack([S[np.argsort(lum)[int(q * (len(S) - 1))]] for q in np.linspace(0.1, 0.9, k)]).astype(np.float32)
    for _ in range(rounds):
        d = ((S[:, None, :] - c[None]) ** 2).sum(-1)
        lab = d.argmin(1)
        for j in range(k):
            if (lab == j).any():
                c[j] = S[lab == j].mean(0)
    return c


def grow_region(I, g, strong, seeds, window, walls=None):
    """The pixels joined to `seeds` (bool, full size) through colours near theirs and not across a strong edge,
    within `window` (y0, y1, x0, x1): full-size bool. walls: pixels it never passes (指导边缘 lines), or None."""
    sl = part(window)
    Iw, sw = I[sl], seeds[sl]
    if walls is not None:
        sw = sw & ~walls[sl]
    S = Iw[sw]
    out = np.zeros(seeds.shape, bool)
    if not len(S):
        return out
    c = _centres(S.reshape(-1, 3))
    D = np.sqrt(((Iw[..., None, :] - c[None, None]) ** 2).sum(-1)).min(-1)
    spread = float(np.median(D[sw]))
    tol = float(np.clip(GROW_TOL[0] + 2.5 * spread, *GROW_TOL))
    passable = ((D < tol) & (g[sl] < strong)) | sw
    if walls is not None:
        passable &= ~walls[sl]
    lab, n = ndi.label(passable, output=np.intp)
    ids = np.unique(lab[sw])
    region = _those(lab, ids[ids > 0].tolist(), n) if n else sw.copy()
    # the small holes inside it (specks of another colour) go with it
    hole = ndi.binary_fill_holes(region) & ~region
    if hole.any():
        hl, hn = ndi.label(hole, output=np.intp)
        sizes = np.bincount(hl.ravel())[1:]
        small = np.flatnonzero(sizes < max(200, 0.02 * region.sum())) + 1
        if small.size:
            region |= _those(hl, small.tolist(), hn)
    out[sl] = region
    return out


def _line_geometry(shape, s, reach):
    """Distance of every pixel centre near a stroke's line (its points, picture px; pixel (x, y) spans x..x+1) to
    the line, and on which side of it the pixel lies: (window, distance, left) over `window` (y0, y1, x0, x1), or None
    for a stroke of one point (no line)."""
    pts = np.asarray(s["pts"], dtype=np.float64).reshape(-1, 2)
    if len(pts) > 1:
        keep = np.concatenate([[True], np.hypot(*np.diff(pts, axis=0).T) > 1e-6])
        pts = pts[keep]
    if len(pts) < 2:
        return None
    pad = int(np.ceil(reach)) + 2
    x0, y0 = np.floor(pts.min(0)).astype(int) - pad
    x1, y1 = np.ceil(pts.max(0)).astype(int) + pad
    window = (max(0, int(y0)), min(shape[0], int(y1)), max(0, int(x0)), min(shape[1], int(x1)))
    if window[0] >= window[1] or window[2] >= window[3]:
        return None
    Y, X = np.mgrid[window[0]:window[1], window[2]:window[3]].astype(np.float64) + 0.5
    best = np.full(X.shape, np.inf)
    left = np.zeros(X.shape, bool)
    for a, b in zip(pts[:-1], pts[1:]):
        d = b - a
        t = np.clip(((X - a[0]) * d[0] + (Y - a[1]) * d[1]) / float(d @ d), 0.0, 1.0)
        dist = np.hypot(X - (a[0] + t * d[0]), Y - (a[1] + t * d[1]))
        cross = d[0] * (Y - a[1]) - d[1] * (X - a[0])
        closer = dist < best
        best = np.where(closer, dist, best)
        left = np.where(closer, cross >= 0, left)
    return window, best, left


def guide_split(shape, s, seg):
    """A 指导边缘 stroke on the figure `seg` as the strokes before it left it: (band, figure) full-size bool — the
    pixels within its brush of its line, and those of them on the figure's side (the side that holds more figure) —
    or None when it is a dot, or neither side holds more of the figure than the other."""
    r = max(1.0, float(s.get("r", 12)))
    far = max(4.0 * r, 12.0)                            # when the brush alone cannot tell: this far either side
    geo = _line_geometry(shape, s, far)
    if geo is None:
        return None
    window, dist, left = geo
    sl = part(window)
    band = dist <= r
    lb, rb = band & left, band & ~left
    if not lb.any() or not rb.any():
        return None
    fl, fr = float(seg[sl][lb].mean()), float(seg[sl][rb].mean())
    if abs(fl - fr) < 0.02:                             # both sides figure (or neither) within the brush: further out
        wide = dist <= far
        fl, fr = float(seg[sl][wide & left].mean()), float(seg[sl][wide & ~left].mean())
        if abs(fl - fr) < 0.02:
            return None
    B = np.zeros(shape, bool)
    F = np.zeros(shape, bool)
    B[sl] = band
    F[sl] = lb if fl > fr else rb
    return B, F


def guide_wall(shape, s):
    """The pixels of a 指导边缘 stroke's line a 快速选择 stroke cannot cross (full-size bool), or None for a dot."""
    geo = _line_geometry(shape, s, WALL_PX)
    if geo is None:
        return None
    window, dist, _ = geo
    W = np.zeros(shape, bool)
    W[part(window)] = dist <= WALL_PX
    return W


def edge_side(I, F, band, r):
    """Within `band` (bool, full size), which pixels lie on the figure's side: nearer in colour to the figure's pixels
    just round the band than to the background's (local means, Gaussian of about the brush's radius). None when the
    band does not lie across the figure's edge (one of the two sides has no pixels round it)."""
    window = grown(bbox(band), int(3 * r) + 12, band.shape)
    sl = part(window)
    bw, Fw, Iw = band[sl], F[sl], I[sl]
    ring = dilate(bw, disc(EDGE_RING)) & ~bw
    inn, out = ring & Fw, ring & ~Fw
    if inn.sum() < 8 or out.sum() < 8:
        return None
    sigma = max(float(r), 4.0)

    def local_mean(m):
        den = ndi.gaussian_filter(m.astype(np.float32), sigma)
        num = np.stack([ndi.gaussian_filter(Iw[..., k] * m, sigma) for k in range(3)], -1)
        mean = num / np.maximum(den, 1e-6)[..., None]
        far = den < 1e-3
        if far.any():
            mean[far] = Iw[m].mean(0)
        return mean
    d_in = np.sqrt(((Iw - local_mean(inn)) ** 2).sum(-1))
    d_out = np.sqrt(((Iw - local_mean(out)) ** 2).sum(-1))
    side = ndi.median_filter((d_in < d_out).astype(np.uint8), size=3) > 0
    res = np.zeros(band.shape, bool)
    res[sl] = side & bw
    return res


# ------------------------------------------------------------------------------------------ pictures and strokes

class Analysis:
    """One picture, looked at by both models on a thread of its own (once: 0.25 s on the card, 10 to 12 s on the
    CPU). .ready is set when both have answered; .error holds what went wrong, in plain words."""

    def __init__(self, rgb8, start=True):
        self.rgb = np.ascontiguousarray(rgb8[..., :3], dtype=np.uint8)
        self.shape = self.rgb.shape[:2]
        self.seen = self.matte = self.error = None
        self.ready = threading.Event()
        self.seconds = None
        if start:
            threading.Thread(target=self._work, name="cutout-look", daemon=True).start()

    def _work(self):
        t0 = time.perf_counter()
        try:
            x = _pixels(self.rgb)
            self.seen = look(self.rgb, x)
            self.matte = matte(self.rgb, x)
            self.high = self.matte > 0.5
            self.high_lab, self.high_n = ndi.label(self.high, output=np.intp)
            self.high_spots = ndi.find_objects(self.high_lab)
        except ProjectError as e:
            self.error = str(e)
        except Exception as e:                                   # a model that cannot be run: said, not hidden
            self.error = f"抠图模型没跑起来：{e}"
        self.seconds = time.perf_counter() - t0
        self.ready.set()

    def wait(self, seconds=None):
        self.ready.wait(seconds)
        if self.ready.is_set() and self.error:
            raise ProjectError(self.error)
        return self.ready.is_set()


def stroke_mask(shape, strokes):
    """The pixels the strokes cover. strokes: [{"r": brush radius in pixels, "pts": [[x, y], ...]}, ...]."""
    from PIL import Image, ImageDraw
    im = Image.new("L", (shape[1], shape[0]), 0)
    d = ImageDraw.Draw(im)
    for s in strokes:
        r = max(1.0, float(s.get("r", 12)))
        pts = [(float(x), float(y)) for x, y in s["pts"]]
        if len(pts) > 1:
            d.line(pts, fill=255, width=int(round(2 * r)), joint="curve")
        for x, y in pts[:1] + pts[-1:] if len(pts) > 2 else pts:
            d.ellipse([x - r, y - r, x + r, y + r], fill=255)
    return np.asarray(im) > 0


def clicks_along(stroke, every=CLICK_EVERY_PX):
    """Clicks spread evenly along one stroke: one per `every` pixels of its length, at least one."""
    pts = np.array(stroke["pts"], dtype=np.float64).reshape(-1, 2)
    if len(pts) == 1:
        return [tuple(pts[0].tolist())]
    lens = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    total = float(lens.sum())
    if total <= 0:
        return [tuple(pts[0].tolist())]
    k = max(1, int(round(total / every)))
    ends = np.cumsum(lens)
    out = []
    for m in (np.arange(k) + 0.5) / k * total:
        n = min(int(np.searchsorted(ends, m)), len(lens) - 1)
        t = (m - (ends[n] - lens[n])) / lens[n] if lens[n] > 0 else 0.0
        out.append(tuple((pts[n] + t * (pts[n + 1] - pts[n])).tolist()))
    return out


class Selection:
    """The figure chosen in one picture by strokes. cut(strokes) is a plain function of the list of strokes (so
    that undoing is just a shorter list); what the box alone gives is kept between calls."""

    def __init__(self, analysis, own=OWN):
        self.a = analysis
        self.own_kind = own
        self._box = None                      # (x0, y0, x1, y1) the kept state belongs to
        self._drop = None                     # the kept state with some pieces of the matte taken out: (box, ids)
        self._own = False
        self._lock = threading.Lock()
        self.last = {}                        # what the last cut() did, for the tests
        self._masks = {}                      # the strokes' masks, kept between cuts
        self._gc = None                       # (box, dropped) -> GuidedCutter, for the last box
        self._I = None                        # the picture 0..1, float32 (the guide of the edges)
        self._piece_sizes = None              # pixels of every piece of the matting answer
        self._grad = None                     # (the picture's colour gradient, the strong-edge threshold) for the brushes
        self._tools_kept = None               # (the mask the brushes started from and the guide lines, {n: what n strokes left})

    def own(self):
        """The models' own choice of the figure, before any stroke: the pixels of a "yes" stroke nobody painted,
        over the largest thing the matting model takes for foreground ("largest"), or over all it takes ("all").
        None when it takes nothing."""
        if self._own is False:
            a = self.a
            self._own = None
            if a.high_n:
                areas = np.bincount(a.high_lab.ravel())[1:]
                if self.own_kind == "all":
                    big = np.flatnonzero(areas >= OWN_SHARE * areas.max()) + 1
                    self._own = _those(a.high_lab, big.tolist(), a.high_n)
                else:
                    self._own = a.high_lab == int(areas.argmax()) + 1
        return self._own

    def _range(self, yes_mask):
        """The box (x0, y0, x1, y1) round the "yes" strokes and every piece of the matting answer they touch."""
        a = self.a
        box = bbox(yes_mask)
        for k in np.unique(a.high_lab[yes_mask]):
            if k > 0:
                sy, sx = a.high_spots[k - 1]
                box = union(box, (sy.start, sy.stop, sx.start, sx.stop))
        y0, y1, x0, x1 = box
        gy, gx = BOX_GROW * (y1 - y0), BOX_GROW * (x1 - x0)
        h, w = a.shape
        return max(0, int(x0 - gx)), max(0, int(y0 - gy)), min(w, int(x1 + gx)), min(h, int(y1 + gy))

    def _matte_in(self, box, drop=()):
        a = self.a
        h, w = a.shape
        mx, my = MATTE_MARGIN * (box[2] - box[0]), MATTE_MARGIN * (box[3] - box[1])
        x0, y0, x1, y1 = max(0, int(box[0] - mx)), max(0, int(box[1] - my)), min(w, int(box[2] + mx)), min(h, int(box[3] + my))
        inside_box = np.zeros_like(a.matte)
        inside_box[y0:y1, x0:x1] = a.matte[y0:y1, x0:x1]
        for k in drop:                        # a thing only the matting model takes, painted "no": gone, its soft rim too
            sy, sx = a.high_spots[k - 1]
            g = grown((sy.start, sy.stop, sx.start, sx.stop), 12, a.shape)
            inside_box[part(g)][dilate(a.high_lab[part(g)] == k, D8)] = 0.0
        return inside_box

    def _base(self, box):
        if box != self._box:
            a = self.a
            self._low0 = ask(a.seen, box)
            self._cutter = Cutter(self._matte_in(box))
            self._cut0 = self._cutter.box(grow(self._low0, a.shape))
            self._box = box
            self._drop = None
        return self._cut0

    def _without(self, box, drop):
        """The Cutter for this box with these pieces of the matte taken out (kept for the next stroke)."""
        if self._drop is None or self._drop[0] != (box, drop):
            cutter = Cutter(self._matte_in(box, drop))
            cutter.box(grow(self._low0, self.a.shape))
            self._drop = ((box, drop), cutter)
        return self._drop[1]

    # ---- the strokes obeyed, the edges on the picture's own edges
    def mask(self, s, shrink=0.0):
        """stroke_mask of one stroke (its brush `shrink` px thinner), kept between cuts."""
        r = max(1.0, float(s.get("r", 12)) - shrink)
        key = (s.get("kind") == "no", r, tuple(tuple(float(v) for v in p) for p in s["pts"]))
        m = self._masks.get(key)
        if m is None:
            if len(self._masks) > 400:
                self._masks.clear()
            m = self._masks[key] = stroke_mask(self.a.shape, [dict(s, r=r)])
        return m

    def _software(self, strokes):
        """The figure's mask as the segmentation rules make it (the piece the segmentation gains / gives up
        because of the strokes' clicks, a piece of the matting answer a "no" stroke lies on): (mask, the Cutter whose
        matte is used, box, the matte pieces dropped, how many "yes" strokes asked for more)."""
        a = self.a
        yes = [s for s in strokes if s.get("kind") != "no"]
        no = [s for s in strokes if s.get("kind") == "no"]
        own = self.own()
        either = lambda ss: np.logical_or.reduce([self.mask(s) for s in ss]) if ss else None
        yes_mask = either(yes) if yes else np.zeros(a.shape, dtype=bool)
        if own is not None:
            yes_mask = yes_mask | own
        box = self._range(yes_mask)
        cut0 = self._base(box)
        cutter = self._cutter
        # which "yes" strokes ask for more than the box gives: those after the first "no", those mostly outside
        first_no = next((n for n, s in enumerate(strokes) if s.get("kind") == "no"), len(strokes))
        figure0 = cut0 > 0.5
        more = []
        for n, s in enumerate(strokes):
            if s.get("kind") == "no":
                continue
            m = self.mask(s)
            if n > first_no or (m & ~figure0).sum() > OUTSIDE_SHARE * m.sum():
                more.append(s)
        if not no and not more:
            return cutter.target0.copy(), cutter, box, (), 0, np.zeros(a.shape, bool)
        left = [p for s in more for p in clicks_along(s)]
        right = [p for s in no for p in clicks_along(s)]
        logit = grow(ask(a.seen, box, left, right, self._low0), a.shape)
        no_mask, add_mask = either(no), either(more)
        drop = ()
        if no:
            # a whole piece of the matting answer that a "no" stroke lies on and that the segmentation, after the
            # clicks, (all but) leaves out: the box would keep it ("either model counts"), the stroke says no
            kept = logit > 0
            ids = []
            for k in np.unique(a.high_lab[no_mask]):
                if k > 0:
                    sy, sx = a.high_spots[k - 1]
                    piece = a.high_lab[sy, sx] == k
                    if (piece & kept[sy, sx]).sum() < DROP_SHARE * piece.sum():
                        ids.append(int(k))
            if ids:
                drop = tuple(ids)
                cutter = self._without(box, drop)
        # Cutter.refine's mask
        s1 = tidy(logit > 0)
        gone0, gbox = touched(opening_in(cutter.s0 & ~s1, D2), no_mask)
        new, nbox = touched(s1 & ~cutter.s0, add_mask)
        target = cutter.target0.copy()
        if gbox is not None:
            g = grown(gbox, THIN + 4, a.shape)
            target[part(g)] &= ~(dilate(gone0[part(g)], D8) & ~new[part(g)])
        if nbox is not None:
            target |= new
        # what these rules took away because of the "no" strokes (the pieces given up, the matte pieces dropped)
        removed = self._cutter.target0 & ~target if no else np.zeros(a.shape, bool)
        return target, cutter, box, drop, len(more), removed

    def _guided(self, cutter, box, drop):
        key = (box, drop)
        if self._gc is None or self._gc[0] != key:
            if self._I is None:
                self._I = (self.a.rgb.astype(np.float64) / 255.0).astype(np.float32)
            self._gc = (key, GuidedCutter(cutter, self._I))
        return self._gc[1]

    def cut(self, strokes, window=True):
        """The figure's alpha (h, w) float32 for these strokes ([{"kind": "yes" | "no", "r": .., "pts": [[x, y], ..]}]
        in the order they were painted); None while the models still look at the picture. With no stroke at all it
        is the models' own choice (own()); every stroke adds to that or takes away from it. All zeros when the
        matting model finds nothing and nothing says "yes" yet.

        After the rules (_software) the strokes are obeyed in the order painted: a "yes" stroke fills the holes it
        touches, brings in the pieces of the matting answer it touches and makes its pixels figure; a "no" stroke
        takes away the loose pieces it touches and makes its pixels background. The edges then follow the picture
        (merge_guided); last, the core of every stroke (2 px in from its brush's rim) is what it says.
        window=False works the edges out over the whole picture (the check that both give the same)."""
        a = self.a
        if not a.ready.is_set():
            return None
        if a.error:
            raise ProjectError(a.error)
        with self._lock:
            t0 = time.perf_counter()
            strokes = [s for s in strokes if s.get("pts")]
            tools = [s for s in strokes if s.get("kind") in TOOL_KINDS]          # the picture brushes, after the rest
            strokes = [s for s in strokes if s.get("kind") not in TOOL_KINDS]
            yes = [s for s in strokes if s.get("kind") != "no"]
            no = [s for s in strokes if s.get("kind") == "no"]
            if not strokes and not tools:
                self._picture()                          # the brushes' colour edges, now (the window opening waits for this
                                                         # first answer anyway), not on the first stroke
            if not yes and self.own() is None:
                if tools:
                    return self._tools_alone(tools)
                self.last = {"box": None}
                return np.zeros(a.shape, dtype=np.float32)
            T, cutter, box, drop, more, removed = self._software(strokes)
            gc = self._guided(cutter, box, drop)
            info = {"box": box, "more": more, "no": len(no), "drop": len(drop), "holes_filled": 0, "matte_pieces": 0,
                    "pieces_dropped": 0}
            forced_yes = np.zeros(a.shape, bool)
            forced_no = np.zeros(a.shape, bool)
            T0 = T.copy()
            hole_lab = in_T = None
            last_no = max((n for n, s in enumerate(strokes) if s.get("kind") == "no"), default=-1)
            for i, s in enumerate(strokes):
                m = self.mask(s)
                sb = grown(bbox(m), 3, a.shape)
                near = np.zeros(a.shape, bool)
                near[part(sb)] = dilate(m[part(sb)], D3)
                if s.get("kind") != "no":
                    add = m.copy()
                    off = m & ~T0
                    if off.any():                    # a hole can only be touched where the stroke is off the figure
                        if hole_lab is None:
                            hole_lab = ndi.label(holes_mask(T0), output=np.intp)
                        lab, n = hole_lab
                        hit = np.unique(lab[off])
                        hit = hit[hit > 0]
                        if hit.size:
                            add |= _those(lab, hit.tolist(), n)
                            info["holes_filled"] += int(hit.size)
                    # the pieces of the matting answer it touches that are mostly not figure yet (a scrap of cloth the
                    # rules left out); not the piece the figure is mostly made of (that one also holds whatever "no"
                    # strokes took off it)
                    if in_T is None:
                        in_T = np.bincount(a.high_lab[T0], minlength=a.high_n + 1)
                        if self._piece_sizes is None:
                            self._piece_sizes = np.bincount(a.high_lab.ravel(), minlength=a.high_n + 1)
                    pieces = [int(k) for k in np.unique(a.high_lab[near])
                              if k > 0 and k not in drop and in_T[k] < 0.5 * self._piece_sizes[k]]
                    if pieces:
                        got = _those(a.high_lab, pieces, a.high_n)
                        if (got & ~T).any():
                            add |= got
                            info["matte_pieces"] += len(pieces)
                    if i < last_no:                  # what a later "no" stroke had taken away stays away (the matte
                        add &= ~removed              # piece under this stroke can hold it as well)
                    T |= add
                    forced_yes |= add
                    forced_no &= ~add
                else:
                    take = m.copy()
                    if (T & near & ~m).any():
                        lab, n = ndi.label(T & ~m, output=np.intp)
                        if n > 1:
                            sizes = np.bincount(lab.ravel())[1:]
                            main = int(sizes.argmax()) + 1
                            hit = np.unique(lab[near])
                            hit = hit[(hit > 0) & (hit != main)]
                            if hit.size:
                                take |= _those(lab, hit.tolist(), n)
                                info["pieces_dropped"] += int(hit.size)
                    T &= ~take
                    forced_no |= take
                    forced_yes &= ~take
            seg = tidy(T)
            if forced_yes.any() or forced_no.any():
                seg = (seg | forced_yes) & ~forced_no
            seg, kept, bands, hard = self._apply_tools(seg, tools, info)
            out = gc.refine(seg, forced_yes | kept) if window else gc.whole(seg, forced_yes | kept)
            for i, s in enumerate(strokes):              # the core of every stroke, last
                core = self.mask(s, 2.0)
                if s.get("kind") == "no":
                    out[core] = 0.0
                else:
                    out[core & ~removed if i < last_no else core] = 1.0
            if bands is not None:                        # along an edge brush: the picture's own edge, nothing else
                soft = guided_band(self._I, seg.astype(np.float64), bands)
                out[bands] = soft[bands].astype(np.float32)
            out = self._last_word(out, hard)
            info["seconds"] = round(time.perf_counter() - t0, 3)
            self.last = info
            return out

    # ---- the brushes that look at the picture
    def _picture(self):
        if self._I is None:
            self._I = (self.a.rgb.astype(np.float64) / 255.0).astype(np.float32)
        if self._grad is None:
            g = colour_gradient(self._I)
            self._grad = (g, float(np.quantile(g, STRONG_Q)))
        return self._I, self._grad[0], self._grad[1]

    def _apply_tools(self, seg, tools, info):
        """seg with the brushes applied in the order painted: (seg, what they put in, the 柔化边缘 brushes' pixels or
        None, the hard brushes' last word [(pixels, figure)] in the order painted: put over everything at the end)."""
        kept = np.zeros(seg.shape, bool)
        hard = []
        if not tools:
            return seg, kept, None, hard
        t = time.perf_counter()
        I, g, strong = self._picture()
        seg = seg.copy()
        bands = np.zeros(seg.shape, bool)
        info["tools"] = {"add": 0, "remove": 0, "edge": 0, "edge_unused": 0, "guide": 0, "guide_unused": 0, "write": 0, "erase": 0}
        # a guide line is a wall for the 快速选择 strokes painted after it
        walls = None
        # what the strokes before the newest one made of this mask: the brushes go on from the longest such prefix the
        # last calls left
        start = hashlib.sha1(np.packbits(seg).tobytes()).hexdigest()
        keys = [_stroke_key(s) for s in tools]
        done = 0
        if INCREMENTAL and self._tools_kept is not None and self._tools_kept[0] == start:
            for n, snap in sorted(self._tools_kept[1].items(), reverse=True):
                if n <= len(keys) and snap[0] == tuple(keys[:n]):
                    _, seg, kept, bands, hard, counts, walls = snap
                    seg, kept, bands, hard = seg.copy(), kept.copy(), bands.copy(), list(hard)
                    info["tools"].update(counts)
                    done = n
                    break
        snaps = self._tools_kept[1] if INCREMENTAL and self._tools_kept is not None and self._tools_kept[0] == start else {}
        for n_done, s in enumerate(tools[done:], start=done + 1):
            kind, r = s["kind"], float(s.get("r", 12))
            if kind == "guide":
                w = guide_wall(seg.shape, s)
                if w is not None:
                    walls = w if walls is None else walls | w
            if kind in ("add", "remove"):
                seeds = self.mask(s, r - max(1.0, r * SEED_SHARE))       # the stroke's middle line
                reach = int(max(GROW_REACH_MIN, 6 * r))
                region = grow_region(I, g, strong, seeds, grown(bbox(seeds), reach, seg.shape), walls)
                if kind == "add":
                    seg |= region
                    kept |= region
                else:
                    seg &= ~region
                    kept &= ~region
                info["tools"][kind] += 1
            elif kind == "guide":
                split = guide_split(seg.shape, s, seg)
                if split is None:
                    info["tools"]["guide_unused"] += 1
                    continue
                band, fig = split
                seg = (seg & ~band) | fig
                kept = (kept & ~band) | fig
                hard.append((band, fig))
                info["tools"]["guide"] += 1
            elif kind in ("write", "erase"):
                m = self.mask(s)
                if kind == "write":
                    seg |= m
                    kept |= m
                else:
                    seg &= ~m
                    kept &= ~m
                hard.append((m, m if kind == "write" else None))
                info["tools"][kind] += 1
            else:
                band = self.mask(s)
                side = edge_side(I, seg, band, r)
                if side is None:
                    info["tools"]["edge_unused"] += 1
                    continue
                seg = (seg & ~band) | side
                kept = (kept & ~band) | side
                bands |= band
                info["tools"]["edge"] += 1
        if INCREMENTAL:
            counts = {k: v for k, v in info["tools"].items() if k != "seconds"}
            snaps.pop(len(tools), None)
            snaps[len(tools)] = (tuple(keys), seg.copy(), kept.copy(), bands.copy(), list(hard), counts,
                                 None if walls is None else walls.copy())
            while len(snaps) > TOOLS_KEPT:                # the oldest go first (dicts keep the order things were put in)
                snaps.pop(next(iter(snaps)))
            self._tools_kept = (start, snaps)
        info["tools"]["reused"] = done
        info["tools"]["seconds"] = round(time.perf_counter() - t, 3)
        return seg, kept, (bands if bands.any() else None), hard

    @staticmethod
    def _last_word(out, hard):
        """The hard brushes (指导边缘, 写入, 删除) over the alpha, in the order painted: what they cover is what they say."""
        for pixels, figure in hard:
            out[pixels] = 0.0
            if figure is not None:
                out[figure] = 1.0
        return out

    def _tools_alone(self, tools):
        """Only brushes, and the models found nothing: the brushes on an empty figure, edges along the picture."""
        info = {"box": None}
        seg, kept, bands, hard = self._apply_tools(np.zeros(self.a.shape, bool), tools, info)
        edge = seg ^ erode(seg, D2)
        near = dilate(edge, disc(GUIDE_R)) if edge.any() else edge
        out = guided_band(self._I, seg.astype(np.float64), near | (bands if bands is not None else near)).astype(np.float32)
        self.last = info
        return self._last_word(out, hard)


# ------------------------------------------------------------------------------------------------ layer float

FRAMES = 8                                  # default; 8 give an even blur where 5 give ghosts
DEFAULT_DEPTH_MM = 8.0                      # 4 mm: sharper background, less float
DEPTH_RANGE_MM = (1.0, 20.0)
MOST_PX = 1400                              # the longer side of the picture the strokes are painted on (and the models look at)
# what the object is made of (its frames, its figure layer): the picture itself, up to this. 4096 px are 102 mm on the
# disc's 0.025 mm cells, more than any picture there
FULL_MOST_PX = 4096
EYE_SEP_MM = 65.0

_analyses = collections.OrderedDict()
_analyses_lock = threading.Lock()


def picture(source, turn=0, flip_vertical=False, most=MOST_PX):
    """The picture the strokes are painted on: (h, w, 3) uint8, flipped, then turned (degrees clockwise), its
    longer side at most `most` (MOST_PX; FULL_MOST_PX for what the object is made of)."""
    from PIL import Image
    from . import importer
    info = importer.probe(source)
    im = importer.frame_images(source, [0], info, flip_vertical=bool(flip_vertical), depth=8, turn=turn)[0].convert("RGB")
    if max(im.size) > most:
        k = most / max(im.size)
        im = im.resize((max(2, int(round(im.width * k))), max(2, int(round(im.height * k)))), Image.LANCZOS)
    return np.asarray(im)


def full_alpha(rgb8, alpha):
    """The figure's cut-out (h, w) of the painted picture, brought to the full picture rgb8 (H, W, 3): scaled up
    (bicubic), its edge put on the full picture's own edge (the guided filter, a band two pixels round where it is
    neither figure nor background). float32 0..1."""
    from PIL import Image
    h, w = rgb8.shape[:2]
    up = np.clip(np.asarray(Image.fromarray(np.ascontiguousarray(alpha, dtype=np.float32)).resize((w, h), Image.BICUBIC),
                            dtype=np.float64), 0.0, 1.0)
    edge = (up > 0.02) & (up < 0.98)
    if not edge.any():
        return up.astype(np.float32)
    out = guided_band(rgb8.astype(np.float32) / 255.0, up, dilate(edge, D2))
    return np.clip(out, 0.0, 1.0).astype(np.float32)


def picture_key(rgb8):
    return hashlib.sha1(repr(rgb8.shape).encode() + rgb8.tobytes()[::97]).hexdigest()[:12]


def analysis(rgb8):
    """The Analysis of this picture: the one already made (or being made) for the same pixels, or a new one."""
    key = picture_key(rgb8)
    with _analyses_lock:
        a = _analyses.get(key)
        if a is None or a.error:
            a = _analyses[key] = Analysis(rgb8)
            a.key = key
            a.selection = Selection(a)
        _analyses.move_to_end(key)
        while len(_analyses) > 3:
            _analyses.popitem(last=False)
    _janitor()
    return a


def analysis_by_key(key):
    with _analyses_lock:
        return _analyses.get(key)


_janitor_on = False


def _janitor():
    """Lets the large models go when nobody has used them for a while."""
    global _janitor_on
    with _lock:
        if _janitor_on:
            return
        _janitor_on = True

    def work():
        while True:
            time.sleep(30.0)
            release()
    threading.Thread(target=work, name="cutout-janitor", daemon=True).start()


def check_strokes(strokes):
    """The strokes as plain lists and floats: [{"kind": "yes" | "no", "r": radius, "pts": [[x, y], ...]}, ...]."""
    if not isinstance(strokes, list) or len(strokes) > 2000:
        raise ProjectError("涂抹的笔迹要是一个列表。")
    out = []
    for s in strokes:
        try:
            pts = [[float(x), float(y)] for x, y in s["pts"]]
            r = float(s.get("r", 12))
        except (TypeError, ValueError, KeyError):
            raise ProjectError("有一笔涂抹的数据读不了。") from None
        if not pts or len(pts) > 20000 or not 0.5 <= r <= 2000 or not all(np.isfinite(v) for p in pts for v in p):
            raise ProjectError("有一笔涂抹的数据不对。")
        kind = s.get("kind")
        out.append({"kind": kind if kind in ("no",) + TOOL_KINDS else "yes", "r": r, "pts": pts})
    return out


def background_alone(rgb, figure, grow=4, soften=3.0):
    """The background with the figure taken out: its place (the mask grown by a few pixels, so that nothing of the
    figure's outline stays behind) filled from the nearest background, the filling smoothed."""
    hole = ndi.binary_dilation(figure, iterations=grow)
    if hole.all():
        return rgb.astype(np.float64)
    _, (jj, ii) = ndi.distance_transform_edt(hole, return_indices=True)
    filled = rgb[jj, ii].astype(np.float64)
    smooth = np.stack([ndi.gaussian_filter(filled[..., c], soften) for c in range(3)], axis=-1)
    return np.where(hole[..., None], smooth, rgb.astype(np.float64))


_backs = collections.OrderedDict()                          # what background_alone gave for the last pictures
_backs_lock = threading.Lock()


def _background_kept(rgb, figure):
    """background_alone(rgb as float64, figure), kept for the next call on the same picture and mask (a picture
    turned needs it for every set of frames it makes). Read-only."""
    h = hashlib.blake2b(digest_size=16)
    for part in (np.ascontiguousarray(rgb), np.packbits(np.ascontiguousarray(figure))):
        h.update(f"{part.dtype}{part.shape}".encode())
        h.update(part.tobytes())
    h.update(f"{figure.shape}".encode())
    key = h.digest()
    with _backs_lock:
        back = _backs.get(key)
        if back is not None:
            _backs.move_to_end(key)
            return back
    back = background_alone(rgb.astype(np.float64), figure)
    back.flags.writeable = False
    with _backs_lock:
        _backs[key] = back
        while len(_backs) > 2:
            _backs.popitem(last=False)
    return back


def slide_px(n, depth_mm, px_per_mm, distance=500.0):
    """How far the background moves from one frame to the next, in pixels: the two eyes are frames_apart(n)
    frames apart (ANIMATION_STEPS[n] up to 8 frames) and see a background depth_mm behind the figure displaced by
    65 * depth / (distance + depth) mm."""
    apart = ANIMATION_STEPS[n] if n in ANIMATION_STEPS else frames_apart(n, None if abs(distance - 500.0) < 1e-9 else distance)
    return EYE_SEP_MM * depth_mm / (distance + depth_mm) / apart * px_per_mm


def float_frames(rgb, alpha, n=FRAMES, depth_mm=DEFAULT_DEPTH_MM, px_per_mm=40.0, distance=500.0, figure=True):
    """n pictures (h, w, 3) floats 0..255: the figure (alpha, 0..1) in place, the background slid sideways. Frame 0
    is for the eye furthest left, its background furthest left (it is behind). What slides in at the picture's
    left and right edge (under a millimetre) is the background mirrored. figure=False: the background alone, slid
    (the figure is written by a layer of its own: FIGURE_KINDS)."""
    step = slide_px(n, depth_mm, px_per_mm, distance)
    return list(iter_float_frames(rgb, alpha, n, step, figure)), step


def iter_float_frames(rgb, alpha, n, step, figure=True, up_down=False):
    """float_frames() one frame at a time (255 frames of a large picture would not fit into memory together).
    up_down: the background slides along the picture's up-down instead, frame 0's furthest down (the part of a picture
    looked at with the disc turned 90 degrees clockwise, where the picture's bottom is the viewer's left: turned.py)."""
    rgb = rgb.astype(np.float64)
    back = background_alone(rgb, alpha > 0.05)
    a = alpha.astype(np.float64)
    a = np.where(a > 0.97, 1.0, np.where(a < 0.03, 0.0, a))[..., None]   # what is surely figure is the same pixel in every frame
    for k in range(n):
        d = (k - (n - 1) / 2) * step
        moved = np.stack([ndi.shift(back[..., c], (-d, 0.0) if up_down else (0.0, d), order=1, mode="mirror")
                          for c in range(3)], axis=-1)
        yield a * rgb + (1.0 - a) * moved if figure else moved


def iter_float_bytes(rgb, alpha, n, step, figure=True, up_down=False, slide_deg=None):
    """iter_float_frames() as the frame files take them: 8 bits, rounded and clipped to 0..255. On the graphics card
    when there is one and the picture fits into its memory: the same
    bytes (every one of 36 frames of a 2048 px picture, either way it slides, with and without the figure), some ten
    times as fast; else, and from a frame on which the card runs out of memory, on the CPU. slide_deg: the background
    slides along the picture's direction (cos, sin of it; x right, y up) instead, frame 0 furthest back along it: the
    part looked at with the disc turned that far clockwise (turned.py; 90 is up_down, 0 the own frames)."""
    from . import gpu
    if slide_deg is not None:
        deg = float(slide_deg)
        up_down = abs(deg - 90.0) < 1e-9
        if not up_down and abs(deg) > 1e-9:
            a = np.radians(deg)
            sa, ca = float(np.sin(a)), float(np.cos(a))
            return _float_bytes(rgb, alpha, n, step, figure, lambda d: (-d * sa, d * ca))
    return _float_bytes(rgb, alpha, n, step, figure, (lambda d: (-d, 0.0)) if up_down else (lambda d: (0.0, d)))


def _float_bytes(rgb, alpha, n, step, figure, shift_of):
    """iter_float_bytes() with the background of frame k moved by shift_of(d) (rows, columns) pixels, d its offset."""
    from . import gpu
    back = _background_kept(rgb, alpha > 0.05)
    rgb = rgb.astype(np.float64)
    a = alpha.astype(np.float64)
    a = np.where(a > 0.97, 1.0, np.where(a < 0.03, 0.0, a))[..., None]
    cp = gpu.card()
    on = None
    try:
        if cp is not None:
            try:
                if gpu.card_room(cp) >= 32 * 8 * rgb.shape[0] * rgb.shape[1]:   # some 30 planes of float64 at a time
                    import cupyx.scipy.ndimage as cndi
                    a_d = cp.asarray(a)
                    on = (cp.asarray(back), a_d * cp.asarray(rgb), 1.0 - a_d)
                    del a_d
            except Exception as e:
                if not gpu.out_of_memory(e):
                    raise
                on = None
        for k in range(n):
            d = (k - (n - 1) / 2) * step
            by = shift_of(d)
            out = None
            if on is not None:
                try:
                    back_d, fig_d, rest_d = on
                    moved = cp.stack([cndi.shift(back_d[..., c], by, order=1, mode="mirror") for c in range(3)], axis=-1)
                    v = fig_d + rest_d * moved if figure else moved
                    out = cp.asnumpy(cp.clip(cp.round(v), 0, 255).astype(cp.uint8))
                    del moved, v
                except Exception as e:
                    if not gpu.out_of_memory(e):
                        raise
                    on, out = None, None
                    cp.get_default_memory_pool().free_all_blocks()
            if out is None:
                moved = np.stack([ndi.shift(back[..., c], by, order=1, mode="mirror") for c in range(3)], axis=-1)
                out = np.clip(np.round(a * rgb + (1.0 - a) * moved if figure else moved), 0, 255).astype(np.uint8)
            yield out
    finally:
        on = None
        if cp is not None:
            cp.get_default_memory_pool().free_all_blocks()


def _turned(a, painted_turn, painted_flip, turn, flip):
    """An array painted on at (painted_flip, painted_turn) as it is at (flip, turn): flipped first, then turned
    clockwise, as importer.frame_images does it."""
    a = np.rot90(a, painted_turn // 90)                       # back to how the file has it (after its flip)
    if bool(painted_flip) != bool(flip):
        a = a[::-1]
    return np.ascontiguousarray(np.rot90(a, -(turn // 90)))


def figure_kind(value, what="人物"):
    """How the figure (or the background) is written: "bw" (None, "", "bw") or "colour" ("colour", "color")."""
    if value in (None, "", "bw"):
        return "bw"
    if value in ("colour", "color"):
        return "colour"
    raise ProjectError(f"{what}只能是黑白或彩色。")


def colour_apart_px(depth_mm, px_per_mm):
    """A background in colour: a 彩色动画 has two true-colour pictures, one for each eye (under a white lamp colour
    and frames want the same directions), at the distance its carriers are made for. How far apart the background
    lies in them, in pixels: as far as depth_mm behind the figure looks between two eyes at that distance (1.17 mm
    for 8 mm)."""
    from . import presets
    _, trio = presets.color_plan({}, 2)
    colour_mm = EYE_SEP_MM / (trio[1] - trio[0])
    return EYE_SEP_MM * depth_mm / (colour_mm + depth_mm) * px_per_mm


def check_frames(n):
    """A number of frames for 人物浮动: 2 to presets.MAX_FRAMES."""
    try:
        k = int(n)
    except (TypeError, ValueError):
        k = -1
    if isinstance(n, bool) or k != n or not 2 <= k <= MAX_FRAMES:
        raise ProjectError(f"帧数要是 2 到 {MAX_FRAMES} 的整数。")
    return k


def import_object(source, base, strokes, depth_mm=DEFAULT_DEPTH_MM, size_mm=(24.0, 24.0), turn=0, flip_vertical=False,
                  name=None, slot=12, assets=None, distance_mm=500.0, painted=None, figure="bw", frames=FRAMES,
                  background="bw"):
    """A 黑白动画 object of `frames` frames (FRAMES unless asked) made from one picture and the strokes that choose
    its figure (see the top of this file). painted: {"turn", "flip_vertical"} the picture had when the strokes were
    painted (default: turn and flip_vertical as given); with another turn or flip now, picture and cut-out are turned
    together, the strokes stay as they are. The cut-out and the frames are written into <base>/assets/<the picture's
    name>/ under names that say how they were made (an earlier state of the project, undone to, still finds its own);
    a cut-out already there is used again without running the models.

    figure "colour": the frames hold the background alone and the object gets a "figure_layer"
    (presets.figure_layer): the picture as it is and the cut-out, for a colour layer that writes the figure's cells.

    background "colour": a 彩色动画 of two frames, the background in them as far apart as colour_apart_px() says
    (true colour has two pictures, one for each eye), the figure in place. With the figure in colour too it is in
    both frames; with the figure grey the frames hold the background alone and the "figure_layer" says "kind": "bw":
    a 黑白动画 of the picture, the same in every frame, writes the figure's cells. `frames` does not count then."""
    from PIL import Image
    from . import importer
    figure = figure_kind(figure)
    background = figure_kind(background, "背景")
    try:
        depth_mm = float(depth_mm)
    except (TypeError, ValueError):
        raise ProjectError("前后差要是一个毫米数。") from None
    if not DEPTH_RANGE_MM[0] <= depth_mm <= DEPTH_RANGE_MM[1]:
        raise ProjectError(f"前后差要在 {DEPTH_RANGE_MM[0]:g} 到 {DEPTH_RANGE_MM[1]:g} mm 之间。")
    try:
        distance_mm = float(distance_mm)
    except (TypeError, ValueError):
        raise ProjectError("观看距离要是一个毫米数。") from None
    if not 100.0 <= distance_mm <= 3000.0:
        raise ProjectError("观看距离要在 10 到 300 厘米之间。")
    strokes = check_strokes(strokes)                         # none at all: the models' own choice of the figure
    n = check_frames(frames)
    turn = importer._turn_of(turn)
    painted = painted if isinstance(painted, dict) else {}
    p_turn = importer._turn_of(painted.get("turn", turn))
    p_flip = bool(painted.get("flip_vertical", flip_vertical))
    one = source[0] if isinstance(source, (list, tuple)) else source
    stem = os.path.splitext(os.path.basename(str(one).rstrip("\\/")))[0]
    folder = assets or os.path.join(base, "assets", stem)
    os.makedirs(folder, exist_ok=True)
    rgb0 = picture(source, p_turn, p_flip)
    key = picture_key(rgb0)[:8]
    skey = hashlib.sha1(json.dumps(strokes, sort_keys=True).encode()).hexdigest()[:8]
    how = f"r{p_turn}{'f' if p_flip else ''}_{key}_{skey}"
    alpha_file = os.path.join(folder, f"float_{how}_figure.png")
    alpha = None
    if os.path.exists(alpha_file):
        alpha = np.asarray(Image.open(alpha_file), dtype=np.float32) / 65535.0
        if alpha.shape != rgb0.shape[:2]:
            alpha = None
    if alpha is None:
        a = analysis(rgb0)
        a.wait()
        alpha = a.selection.cut(strokes)
        share = float((alpha > 0.5).mean())
        if share < 0.002:
            raise ProjectError("没有认出人物：在人物身上涂一笔。")
        if share > 0.98:
            raise ProjectError("整幅图都被算成了人物，没有背景可以滑动：把不是人物的地方涂掉。")
        Image.fromarray(np.round(alpha * 65535).astype(np.uint16)).save(alpha_file)
    # what the object is made of: the picture itself (FULL_MOST_PX), the cut-out brought to it. A picture no larger
    # than the painted one uses the painted picture's files and frames
    full0 = picture(source, p_turn, p_flip, most=FULL_MOST_PX)
    size_tag = ""
    if full0.shape[:2] != rgb0.shape[:2]:
        size_tag = f"_{full0.shape[1]}px"
        full_file = os.path.join(folder, f"float_{how}{size_tag}_figure.png")
        alpha_big = None
        if os.path.exists(full_file):
            alpha_big = np.asarray(Image.open(full_file), dtype=np.float32) / 65535.0
            if alpha_big.shape != full0.shape[:2]:
                alpha_big = None
        if alpha_big is None:
            alpha_big = full_alpha(full0, alpha)
            Image.fromarray(np.round(alpha_big * 65535).astype(np.uint16)).save(full_file)
        rgb0, alpha = full0, alpha_big
    flip_vertical = bool(flip_vertical)
    rgb, alpha = _turned(rgb0, p_turn, p_flip, turn, flip_vertical), _turned(alpha, p_turn, p_flip, turn, flip_vertical)
    placed = f"{how}{size_tag}_r{turn}{'f' if flip_vertical else ''}"
    from .frames import save_pngs
    if background == "colour":
        # two frames, one for each eye; the background as far apart as the colour carriers' distance wants
        tag = f"{placed}_{depth_mm:g}mm_{float(size_mm[0]):g}w_colour"
        letter = "w" if figure == "colour" else "c"         # the whole picture / the background alone, in colour
        files = [os.path.join(folder, f"float_{tag}_{letter}{k}.png") for k in range(2)]
        if not all(os.path.exists(f) for f in files):
            step = colour_apart_px(depth_mm, rgb.shape[1] / float(size_mm[0]))
            save_pngs(files, iter_float_bytes(rgb, alpha, 2, step, figure == "colour"))
        obj = {"slot": slot, "preset": "color", "frames": [importer.relative(f, base) for f in files]}
    else:
        tag = (f"{placed}_{depth_mm:g}mm_{float(size_mm[0]):g}w"
               + ("" if abs(distance_mm - 500.0) < 1e-9 else f"_{distance_mm:g}d") + ("" if n == FRAMES else f"_{n}n"))
        letter = "f" if figure == "bw" else "b"             # frames with the figure in them / of the background alone
        files = [os.path.join(folder, f"float_{tag}_{letter}{k}.png") for k in range(n)]
        if not all(os.path.exists(f) for f in files):
            step = slide_px(n, depth_mm, rgb.shape[1] / float(size_mm[0]), distance_mm)
            save_pngs(files, iter_float_bytes(rgb, alpha, n, step, figure == "bw"))
        obj = {"slot": slot, "preset": "animation", "frames": [importer.relative(f, base) for f in files]}
        # the picture and its cut-out as the frames were made from them: what the frames for the disc turned 90 degrees
        # are made from (turned.py; an object with a figure layer has them as that layer's anyway)
        for path, arr in ((f"float_{placed}_picture.png", lambda: rgb),
                          (f"float_{placed}_alpha.png", lambda: np.round(np.clip(alpha, 0.0, 1.0) * 255).astype(np.uint8))):
            if not os.path.exists(os.path.join(folder, path)):
                Image.fromarray(arr()).save(os.path.join(folder, path))
    if figure != background:
        # the figure's own layer: the picture as it is (a cell on a soft edge shows what the artwork has there) and
        # which cells are the figure's
        layer = {"image": os.path.join(folder, f"float_{placed}_picture.png"), "alpha": os.path.join(folder, f"float_{placed}_alpha.png")}
        if not os.path.exists(layer["image"]):
            Image.fromarray(rgb).save(layer["image"])
        if not os.path.exists(layer["alpha"]):
            Image.fromarray(np.round(np.clip(alpha, 0.0, 1.0) * 255).astype(np.uint8)).save(layer["alpha"])
        # what the window draws the object with on its disc (the frames alone would show a background without a
        # figure): the figure in colour on the grey background, or the grey figure on the background in colour
        grey = np.round(rgb.astype(np.float64) @ np.array([0.299, 0.587, 0.114]))[..., None]
        on_figure = (alpha >= FIGURE_FROM)[..., None]
        if figure == "colour":
            layer["shown"] = os.path.join(folder, f"float_{placed}_shown.png")
            shown = np.where(on_figure, rgb, grey)
        else:
            layer["shown"] = os.path.join(folder, f"float_{placed}_shown_bw.png")
            shown = np.where(on_figure, grey, rgb)
        if not os.path.exists(layer["shown"]):
            Image.fromarray(np.broadcast_to(shown, rgb.shape).astype(np.uint8)).save(layer["shown"])
        obj["figure_layer"] = {k: importer.relative(v, base) for k, v in layer.items()}
        if figure == "bw":
            obj["figure_layer"]["kind"] = "bw"
            obj["figure_layer"]["frames"] = FRAMES             # the same picture in every frame, as the grey figure of 黑白/黑白
    if name:
        obj["name"] = name
    if tuple(size_mm) != (24.0, 24.0):
        obj["size_mm"] = [float(v) for v in size_mm]
    return obj
