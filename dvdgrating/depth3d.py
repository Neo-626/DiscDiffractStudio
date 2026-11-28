"""One photograph made into a stereo pair.

The depth is estimated by Depth Anything V2 Small (onnx-community/depth-anything-v2-small, onnx/model.onnx,
Apache-2.0), run by onnxruntime on CUDA when CUDA 13 with cuDNN 9 is installed, else on the CPU (CUDA is not packed
with the software; HOLO_MODEL_DEVICE=cpu keeps it on the CPU; the two do not agree bit for bit).
It gives a relative depth (larger = nearer) without a scale; it is spread over
`depth_mm` millimetres in front of and behind the disc, the middle of the picture (where a subject usually is)
on the surface. The two views are made by moving every pixel sideways by its disparity at 50 cm (scenes'
depth-image based rendering, the nearest surface winning, holes filled from the farther neighbour), in colour.

The views are written as two pictures next to the project; the object is an ordinary stereo object made of them,
and its source remembers the photograph and "depth3d" so that the views can be made again with another depth or
picture direction.

  estimate(rgb8)                     -> (h, w) relative depth 0..1, 1 nearest
  make_views(rgb, depth01, depth_mm, size_mm, eye_sep, distance) -> (left, right) sRGB 0..1
  import_object(source, base, depth_mm, size_mm, turn, name, slot, assets, distance_mm) -> project object
"""
import hashlib
import os
import sys
import threading

import numpy as np

from .presets import ProjectError

MODEL_NAME = "depth_anything_v2_small.onnx"
MODEL_SHA256 = "afb6a5c28f3b6bf1618c6e43f02073ef9dfdc70e937502d51603e57b0a1df10c"
DEFAULT_DEPTH_MM = 8.0
DEPTH_RANGE_MM = (1.0, 30.0)
MEAN = np.array([0.485, 0.456, 0.406])
STD = np.array([0.229, 0.224, 0.225])
SIDE = 518                                  # the model's own size (preprocessor_config.json), in steps of 14
# the views are made from the photograph itself, at most this wide: 4096 px are 102 mm on the disc's 0.025 mm cells,
# more than any picture there. The depth model looks at its own 518 px whatever this is.
MOST_PX = 4096

_session = None
_device = None                              # "cuda" or "cpu": where the model really runs, known once it is opened
_lock = threading.Lock()


def model_path():
    """Where the model is: HOLO_DEPTH_MODEL; the models folder the window installs it in (DDSTUDIO_MODELS,
    <program>/models/depth_anything_v2_small); the packaged engine's own models folder; tools/downloads. The first
    that has it; none: the window's folder (where it is to be installed)."""
    wish = os.environ.get("HOLO_DEPTH_MODEL")
    if wish:
        return wish
    here = getattr(sys, "_MEIPASS", None)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sub = os.path.join("depth_anything_v2_small", "model.onnx")
    installed = os.path.join(os.environ["DDSTUDIO_MODELS"], sub) if os.environ.get("DDSTUDIO_MODELS") else None
    places = [p for p in (installed, here and os.path.join(here, "models", sub), os.path.join(root, "tools", "downloads", sub)) if p]
    return next((p for p in places if os.path.exists(p)), places[0])


def available():
    """(True, None) when the depth can be estimated here, else (False, why in plain words)."""
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        return False, "缺少深度估计的运行库 onnxruntime，一张照片做不了立体。"
    if not os.path.exists(model_path()):
        return False, "深度估计模型还没装：选“立体”放一张照片时点“下载并安装”。"
    return True, None


def _open(on):
    import onnxruntime as ort
    ort.set_default_logger_severity(4)       # a computer without CUDA is an ordinary case, not something to print
    opts = ort.SessionOptions()
    opts.log_severity_level = 4 if on == "cuda" else 3
    providers = ["CUDAExecutionProvider", "CPUExecutionProvider"] if on == "cuda" else ["CPUExecutionProvider"]
    return ort.InferenceSession(model_path(), opts, providers=providers)


def _get_session():
    """The model, opened once: with CUDA when it really runs there (onnxruntime falls back to the CPU by itself when
    CUDA 13 or cuDNN 9 is not installed, and says which it took), else on the CPU."""
    global _session, _device
    with _lock:
        if _session is None:
            ok, why = available()
            if not ok:
                raise ProjectError(why)
            import onnxruntime as ort
            if os.environ.get("HOLO_MODEL_DEVICE", "").lower() != "cpu" and "CUDAExecutionProvider" in ort.get_available_providers():
                try:
                    s = _open("cuda")
                    if s.get_providers()[0] == "CUDAExecutionProvider":
                        _session, _device = s, "cuda"
                except Exception:
                    pass
            if _session is None:
                _session, _device = _open("cpu"), "cpu"
        return _session


def release():
    """Let the model go (its memory on the graphics card too); it is opened again when next needed (an export
    that uses the card first lets the models go)."""
    global _session
    with _lock:
        _session = None


def device():
    """"cuda" or "cpu": where the depth model runs here (it is opened to find out)."""
    _get_session()
    return _device


def estimate(rgb8):
    """Relative depth of an (h, w, 3) uint8 picture: (h, w) floats 0..1, 1 = nearest (2 % and 98 % points of the
    model's answer spread to 0 and 1)."""
    from PIL import Image
    h, w = rgb8.shape[:2]
    k = SIDE / min(h, w)
    th, tw = max(14, int(round(h * k / 14)) * 14), max(14, int(round(w * k / 14)) * 14)
    if max(th, tw) > 2 * SIDE:                                       # a very long picture: keep the long side at 1036
        s = 2 * SIDE / max(th, tw)
        th, tw = max(14, int(round(th * s / 14)) * 14), max(14, int(round(tw * s / 14)) * 14)
    small = np.asarray(Image.fromarray(rgb8).resize((tw, th), Image.BICUBIC), dtype=np.float32) / 255.0
    x = ((small - MEAN) / STD).astype(np.float32).transpose(2, 0, 1)[None]
    global _session, _device
    session = _get_session()
    with _lock:                                                      # one inference at a time (it uses every core)
        try:
            out = session.run(None, {session.get_inputs()[0].name: x})[0]
        except Exception:
            if _device != "cuda":
                raise
            _session, _device = _open("cpu"), "cpu"                  # the graphics card could not do it: on the CPU from now on
            out = _session.run(None, {_session.get_inputs()[0].name: x})[0]
    d = np.asarray(out, dtype=np.float32).reshape(out.shape[-2], out.shape[-1])
    d = np.asarray(Image.fromarray(d).resize((w, h), Image.BILINEAR), dtype=np.float64)
    lo, hi = np.percentile(d, 2), np.percentile(d, 98)
    return np.clip((d - lo) / max(hi - lo, 1e-9), 0.0, 1.0)


def _warp(image, depth, travel):
    """Every pixel of image (h, w, c) moved sideways by travel (h, w) pixels, the nearest (largest depth) winning;
    holes filled from the farther of their two neighbours (scenes._warp_rows, in colour and without oversampling
    the rows twice)."""
    h, w, c = image.shape
    s = 2
    ws = w * s
    img = np.repeat(image, s, axis=1)
    dep = np.repeat(depth, s, axis=1)
    trv = np.repeat(travel, s, axis=1) * s
    out = np.empty((h, ws, c))
    cols = np.arange(ws)
    for y in range(h):
        order = np.argsort(dep[y], kind="stable")                    # far first: later writes are nearer
        tgt = np.rint(cols[order] + trv[y][order]).astype(np.int64)
        ok = (tgt >= 0) & (tgt < ws)
        val = np.full((ws, c), np.nan)
        zb = np.full(ws, -np.inf)
        val[tgt[ok]] = img[y][order][ok]
        zb[tgt[ok]] = dep[y][order][ok]
        hole = np.isnan(val[:, 0])
        if hole.any():
            left = np.maximum.accumulate(np.where(hole, -1, cols))
            right = np.minimum.accumulate(np.where(hole, ws, cols)[::-1])[::-1]
            zl = np.where(left >= 0, zb[np.clip(left, 0, ws - 1)], np.inf)
            zr = np.where(right < ws, zb[np.clip(right, 0, ws - 1)], np.inf)
            src = np.clip(np.where(zl <= zr, left, right), 0, ws - 1)
            val = np.where(hole[:, None], val[src], val)
            val = np.nan_to_num(val, nan=0.0)
        out[y] = val
    return out.reshape(h, w, s, c).mean(axis=2)


def make_views(rgb, depth01, depth_mm, size_mm, eye_sep=65.0, distance=500.0):
    """(left, right) sRGB 0..1 views of rgb (h, w, 3, 0..1) whose relative depth is depth01: the picture's middle
    (the median depth of its central half) on the disc surface, the whole depth spread over depth_mm."""
    h, w = depth01.shape
    mid = depth01[h // 4: h - h // 4, w // 4: w - w // 4]
    ref = float(np.median(mid))
    z = (depth01 - ref) * float(depth_mm)                             # mm, positive toward the viewer
    px_per_mm = w / float(size_mm[0])
    travel = z * (eye_sep / 2) / (distance - z) * px_per_mm
    return np.clip(_warp(rgb, depth01, travel), 0, 1), np.clip(_warp(rgb, depth01, -travel), 0, 1)


def _warp_order(depth):
    """What _warp sorts by in every row (far first): the same for every view of one picture."""
    dep = np.repeat(depth, 2, axis=1)
    return dep, np.argsort(dep, axis=1, kind="stable")


def _warp_ordered(img2, dep, order, travel):
    """_warp() with its rows' order worked out once (_warp_order) and the image already widened two times."""
    h, ws, c = img2.shape
    trv = np.repeat(travel, 2, axis=1) * 2
    out = np.empty((h, ws, c))
    cols = np.arange(ws)
    for y in range(h):
        o = order[y]
        tgt = np.rint(cols[o] + trv[y][o]).astype(np.int64)
        ok = (tgt >= 0) & (tgt < ws)
        val = np.full((ws, c), np.nan)
        zb = np.full(ws, -np.inf)
        val[tgt[ok]] = img2[y][o][ok]
        zb[tgt[ok]] = dep[y][o][ok]
        hole = np.isnan(val[:, 0])
        if hole.any():
            left = np.maximum.accumulate(np.where(hole, -1, cols))
            right = np.minimum.accumulate(np.where(hole, ws, cols)[::-1])[::-1]
            zl = np.where(left >= 0, zb[np.clip(left, 0, ws - 1)], np.inf)
            zr = np.where(right < ws, zb[np.clip(right, 0, ws - 1)], np.inf)
            src = np.clip(np.where(zl <= zr, left, right), 0, ws - 1)
            val = np.where(hole[:, None], val[src], val)
            val = np.nan_to_num(val, nan=0.0)
        out[y] = val
    return out.reshape(h, ws // 2, 2, c).mean(axis=2)


def iter_views(rgb, depth01, depth_mm, size_mm, n, eye_sep=65.0, distance=500.0, up_down=False, direction_deg=None):
    """n views (sRGB 0..1) for eyes in a row, the leftmost first, as an animation of n frames looked at left-right
    spreads them: neighbouring frames frames_apart(n) apart at the eyes' 65 mm, so that the two eyes always get views
    65 mm apart. Two views are make_views()' pair. One at a time (255 views of a large photo do not fit in memory).
    up_down: the eyes in a row along the picture's up-down, the first furthest down (the part of a picture looked at
    with the disc turned 90 degrees clockwise, where the picture's bottom is the viewer's left: turned.py); every pixel
    moves down the picture by what it moves across it to the left. direction_deg: the eyes in a row along the
    picture's direction (cos, sin of it; x right, y up), the first furthest back along it (the disc turned that far
    clockwise): 90 is up_down, 0 as without; other directions turn the picture so that it runs along the
    rows, make the views there and turn them back (bilinear, edges continued)."""
    if direction_deg is not None:
        deg = float(direction_deg)
        if abs(deg - 90.0) < 1e-9:
            up_down = True
        elif abs(deg) > 1e-9:
            yield from _iter_views_along(rgb, depth01, depth_mm, size_mm, n, eye_sep, distance, deg)
            return
    from .presets import frames_apart
    h, w = depth01.shape
    mid = depth01[h // 4: h - h // 4, w // 4: w - w // 4]
    z = (depth01 - float(np.median(mid))) * float(depth_mm)          # mm, positive toward the viewer
    px_per_mm = w / float(size_mm[0])
    apart = frames_apart(n, None if abs(distance - 500.0) < 1e-9 else distance)
    sign = 1.0
    if up_down:                                                       # the rows as columns, moved the other way
        rgb, depth01, z, sign = np.ascontiguousarray(np.swapaxes(rgb, 0, 1)), np.ascontiguousarray(depth01.T), z.T, -1.0
    img2 = np.repeat(rgb, 2, axis=1)
    dep, order = _warp_order(depth01)
    for k in range(n):
        eye = (k - (n - 1) / 2) * eye_sep / apart                      # mm, negative: left of the middle
        view = np.clip(_warp_ordered(img2, dep, order, -sign * z * eye / (distance - z) * px_per_mm), 0, 1)
        yield np.ascontiguousarray(np.swapaxes(view, 0, 1)) if up_down else view


def _iter_views_along(rgb, depth01, depth_mm, size_mm, n, eye_sep, distance, deg):
    """iter_views() with the eyes along the picture's direction `deg`: the picture turned clockwise by deg (that
    direction then runs to the right along the rows, at the same pixels per mm), its left-right views, each turned back
    and cut to the picture's own size."""
    from scipy import ndimage as ndi
    h, w = depth01.shape

    def turn(a, angle):
        return ndi.rotate(a, angle, axes=(1, 0), reshape=True, order=1, mode="nearest")
    r_rgb, r_dep = turn(np.asarray(rgb, dtype=np.float64), -deg), turn(np.asarray(depth01, dtype=np.float64), -deg)
    size2 = (float(size_mm[0]) * r_dep.shape[1] / w, 0.0)    # the same pixels per mm on the turned picture
    for view in iter_views(r_rgb, r_dep, depth_mm, size2, n, eye_sep, distance):
        back = turn(view, deg)
        y0, x0 = (back.shape[0] - h) // 2, (back.shape[1] - w) // 2
        yield np.clip(np.ascontiguousarray(back[y0:y0 + h, x0:x0 + w]), 0, 1)


def _picture(source, turn, crop):
    """The photograph as (h, w, 3) uint8, turned upright, at most MOST_PX wide (crop: kept for later, not applied:
    the object crops its views itself)."""
    from PIL import Image
    from . import importer
    info = importer.probe(source)
    im = importer.frame_images(source, [0], info, depth=8, turn=turn)[0].convert("RGB")
    if im.width > MOST_PX:
        im = im.resize((MOST_PX, max(2, int(round(im.height * MOST_PX / im.width)))), Image.LANCZOS)
    return np.asarray(im)


def import_object(source, base, depth_mm=DEFAULT_DEPTH_MM, size_mm=(24.0, 24.0), turn=0, name=None, slot=12,
                  assets=None, distance_mm=500.0, frames=2):
    """A stereo object made from one photograph and its estimated depth (see the top of this file). The views and
    the depth map are written into <base>/assets/<the photo's name>/ (names that say how they were made, so that an
    earlier state of the project, undone to, still finds its own). distance_mm: the viewing distance the disparity is
    made for (the object is then built for it too: "eye_distance_mm", set by the caller); 500 by default.
    frames: 2 (the left / right pair, a 立体 object) or 3 to presets.MAX_FRAMES views for eyes in a row, a 黑白动画
    object: swung left-right, the picture is seen from a moving point of view."""
    from PIL import Image
    from . import importer
    from .presets import MAX_FRAMES
    try:
        n = int(frames)
    except (TypeError, ValueError):
        n = -1
    if isinstance(frames, bool) or n != frames or not 2 <= n <= MAX_FRAMES:
        raise ProjectError(f"帧数要是 2 到 {MAX_FRAMES} 的整数。")
    try:
        depth_mm = float(depth_mm)
    except (TypeError, ValueError):
        raise ProjectError("立体感要是一个毫米数。") from None
    if not DEPTH_RANGE_MM[0] <= depth_mm <= DEPTH_RANGE_MM[1]:
        raise ProjectError(f"立体感要在 {DEPTH_RANGE_MM[0]:g} 到 {DEPTH_RANGE_MM[1]:g} mm 之间。")
    try:
        distance_mm = float(distance_mm)
    except (TypeError, ValueError):
        raise ProjectError("观看距离要是一个毫米数。") from None
    if not 100.0 <= distance_mm <= 3000.0:
        raise ProjectError("观看距离要在 10 到 300 厘米之间。")
    one = source[0] if isinstance(source, (list, tuple)) else source
    stem = os.path.splitext(os.path.basename(str(one).rstrip("\\/")))[0]
    folder = assets or os.path.join(base, "assets", stem)
    os.makedirs(folder, exist_ok=True)
    rgb8 = _picture(source, turn, None)
    key = hashlib.sha1(rgb8.tobytes()[::97]).hexdigest()[:8]
    depth_file = os.path.join(folder, f"depth3d_r{turn}_{key}_depth.png")
    if os.path.exists(depth_file):
        depth01 = np.asarray(Image.open(depth_file), dtype=np.float64) / 65535.0
        if depth01.shape != rgb8.shape[:2]:
            depth01 = estimate(rgb8)
    else:
        depth01 = estimate(rgb8)
        Image.fromarray(np.round(depth01 * 65535).astype(np.uint16)).save(depth_file)
    # the photograph as the views are made from it: what the views for the disc turned 90 degrees are made from (turned.py)
    picture_file = os.path.join(folder, f"depth3d_r{turn}_{key}_picture.png")
    if n != 2 and not os.path.exists(picture_file):
        Image.fromarray(rgb8).save(picture_file)
    tag = f"r{turn}_{key}_{depth_mm:g}mm_{float(size_mm[0]):g}w" + ("" if abs(distance_mm - 500.0) < 1e-9 else f"_{distance_mm:g}d")
    if n == 2:
        files = [os.path.join(folder, f"depth3d_{tag}_{eye}.png") for eye in ("L", "R")]
        if not all(os.path.exists(f) for f in files):
            left, right = make_views(rgb8 / 255.0, depth01, depth_mm, size_mm, distance=distance_mm)
            for f, v in zip(files, (left, right)):
                Image.fromarray(np.round(v * 255).astype(np.uint8)).save(f)
        obj = {"slot": slot, "preset": "stereo", "left": importer.relative(files[0], base), "right": importer.relative(files[1], base)}
    else:
        from .frames import save_pngs
        files = [os.path.join(folder, f"depth3d_{tag}_{n}n_{k}.png") for k in range(n)]
        if not all(os.path.exists(f) for f in files):
            save_pngs(files, (np.round(v * 255).astype(np.uint8)
                              for v in iter_views(rgb8 / 255.0, depth01, depth_mm, size_mm, n, distance=distance_mm)))
        obj = {"slot": slot, "preset": "animation", "frames": [importer.relative(f, base) for f in files]}
    if name:
        obj["name"] = name
    if tuple(size_mm) != (24.0, 24.0):
        obj["size_mm"] = [float(v) for v in size_mm]
    return obj
