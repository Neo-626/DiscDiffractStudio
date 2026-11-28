"""After the image is written: the sync frames that cross a picture marked "c_write" (无横纹写法) are searched again
(cprime, field) and written over.

Per picture:
  where its views are seen from (geometry): the pose the window's previews use (project.preview), and for view v the
      eye at the design distance moved sideways until its u at the aim point is the view's u (design "u_views"): the
      place where the ordinary writing's carrier of view v is seen. Turned into the canvas with the picture.
  the frames (Pieces): every sync frame whose track crosses the picture's box (plus 0.16 mm), counted in turns whose
      number changes on the far side of the disc;
  per pass of FRAMES_PER_PASS frames: the stripes of all views (field.ViewsField, amplitudes sqrt of the picture's
      levels), the lit decision (the views' power averaged over 25 um of track against the turn thresholds and the
      cell dither), then the bytes (cprime.search). A byte of such a frame that lies outside the picture
      keeps what the image has there: filler stays filler (searched, so that it is a byte the recorder writes as
      planned after the picture's bytes), anything else (another picture's bytes) is kept as it is. After a sector
      header three filler bytes bring the modulator to one known state.
  only frames with at least one byte inside the picture are written back.

The frames written are kept as intervals in <name>_holo.npz, so that the check (check.py) knows which bytes are not
the layout's rule but this search's; the check then pushes sampled blocks through the recorder's whole chain and
compares those frames' pits with the bytes' own code words (the recorder must have had no choice)."""
import math
import os
import time

import numpy as np

from .. import dvd_chain as dc
from ..presets import ProjectError
from ..viewing import facing_pose, tangential_u
from .channel import CATEGORY_OF, FRAME_BITS, FRAMES_PER_SECTOR, PAYLOAD_OF
from .pieces import Pieces

MAX_VIEWS = 64                 # more views: every bit sums them all (64 takes about twice as long as 32)
FRAMES_PER_PASS = 40_000       # sync frames per pass on the graphics card (about 1.5 GB of its memory)
SMOOTH_BITS = 188              # the lit decision averages the views' power over this much track (25 um)
SIDECAR = "_holo.npz"
HEAD_BYTES = (12, 13, 14)      # after a sector header: filler, which leaves the modulator in one known state


class NoCard(RuntimeError):
    """The graphics card the stripe-free writing needs is not there."""


# ---------------------------------------------------------------- where the views are seen from
def eye_x_for_u(u, lamp, aim, z, axis=0):
    """x (mm) of an eye at height 0 and distance z that sees u (the u of the view's carrier) at the point aim, the
    lamp where the pose has it (bisection from -2 m to 2 m).
    axis 1 (a picture looked at by tilting, lamp above): y of an eye at x 0 instead."""
    aim = (float(aim[0]), float(aim[1]))
    s = np.sign(float(tangential_u(aim[0], aim[1], np.array([0.0, 0.0, z]), lamp))) or 1.0

    def at(x):
        return np.array([x, 0.0, z]) if axis == 0 else np.array([0.0, x, z])

    def h(x):
        return s * float(tangential_u(aim[0], aim[1], at(x), lamp)) - u

    lo, hi = -2000.0, 2000.0
    hlo, hhi = h(lo), h(hi)
    if hlo * hhi > 0:
        raise ValueError(f"no eye position sees u = {u:.4f} at {aim}")
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        hm = h(mid)
        if (hm < 0) == (hlo < 0):
            lo, hlo = mid, hm
        else:
            hi = mid
    return 0.5 * (lo + hi)


def turned(points, deg):
    """Points (n, 3) turned deg counter-clockwise about the hub, as viewing.plane_turned turns a pose (quarter turns
    exactly as quarter_turned)."""
    p = np.array(points, dtype=np.float64).reshape(-1, 3)
    q = deg / 90.0
    if abs(q - round(q)) < 1e-9:
        for _ in range(int(round(q)) % 4):
            x, y = p[:, 0].copy(), p[:, 1].copy()
            p[:, 0], p[:, 1] = -y, x
        return p
    a = math.radians(deg)
    x, y = p[:, 0].copy(), p[:, 1].copy()
    p[:, 0], p[:, 1] = math.cos(a) * x - math.sin(a) * y, math.sin(a) * x + math.cos(a) * y
    return p


def geometry(pic, design):
    """(eyes (n_views, 3), lamp (3,)) on the canvas, mm, for the picture as built and the design of its note."""
    eyes, lamp, deg = design_geometry(pic, design)
    return turned(eyes, deg), turned(lamp[None], deg)[0]


def design_geometry(pic, design):
    """(eyes (n_views, 3), lamp (3,), turn_deg): the eyes and the lamp in the picture's design frame (the disc held so
    that the picture is looked at square-on; the eyes at (x, 0, D), or for a picture looked at by tilting, lamp above,
    at (0, y, D)) and how far the picture is turned on the disc (design ->
    canvas, counter-clockwise)."""
    side = design.get("lamp_side", "right")
    if side not in ("right", "top"):
        raise ValueError(f"C' writing: lamp side {side!r}")
    (x, y), z = design_aim(pic, design), float(design["eye_distance_mm"])
    pose = facing_pose((x, y), design["u_cyclopean"], z, lamp_side=side,
                       lamp_distance=float(design.get("lamp_distance_mm", 1000.0)))
    axis = 0 if side == "right" else 1
    xs = np.array([eye_x_for_u(float(u), pose.lamp, (x, y), z, axis) for u in design["u_views"]])
    zero = np.zeros_like(xs)
    eyes = np.stack([xs, zero, np.full_like(xs, z)] if axis == 0 else [zero, xs, np.full_like(xs, z)], 1)
    k = int(design.get("quarter_turns", 0))
    deg = float(design["turn_deg"]) if "turn_deg" in design else 90.0 * k
    return eyes, np.asarray(pose.lamp, dtype=np.float64), deg


def design_aim(pic, design):
    """(x, y): the point the design is made for, in the design frame."""
    k = int(design.get("quarter_turns", 0))
    if "aim_mm" in design:
        x, y = (float(v) for v in design["aim_mm"])
    else:
        x, y = (float(v) for v in pic.center_mm)
        for _ in range(k):
            x, y = y, -x
    return x, y


def plan(pictures, notes):
    """The pictures to write stripe-free: [{"index", "picture", "eyes", "lamp"}] (notes: {name: note}, as the layout
    file lists them; a note with "c_write" true marks one)."""
    out = []
    for n, p in enumerate(pictures):
        note = notes.get(p.name) or {}
        if note.get("c_write"):
            eyes, lamp = geometry(p, note["design"])
            item = {"index": n, "picture": p, "eyes": eyes, "lamp": lamp, "design": note["design"]}
            if note.get("model"):                          # a 3D model: the hologram computed from the model itself
                item.update(model=note["model"])
            elif note.get("white_comp"):                   # a picture effect compensated for white light
                item["white_comp"] = True
            if not note.get("model") and getattr(p, "turn90", None) is not None:
                # the cells written for the disc turned in its own plane (presets.turn90_cells, degrees per cell): the
                # views of the cells of each turn go to the eyes and the lamp turned that far counter-clockwise about the
                # hub, as the disc spun clockwise puts them (one set of eyes per turn; index: 0 the design pose)
                degs = sorted({float(d) for d in np.unique(p.turn90) if d != 0})   # (clockwise positive)
                index = np.zeros(np.shape(p.turn90), dtype=np.uint8)
                for i, d in enumerate(degs, start=1):
                    index[np.asarray(p.turn90) == d] = i
                item["turn90"] = ([(turned(eyes, d), turned(lamp[None], d)[0]) for d in degs], index)
            out.append(item)
    return out


# ---------------------------------------------------------------- the frames
def quarter_of(pic):
    """Quarter turns (clockwise, from 12 o'clock) to the clock position nearest the picture's centre."""
    return int(round(math.degrees(pic.azimuth()) / 90.0)) % 4


def box_turned_back(box, q):
    """The canvas box (x0, x1, y0, y1) seen from the frame in which clock position q (quarter turns clockwise from
    12) is at 12 o'clock: there a canvas point (X, Y) at azimuth b lies at azimuth b - 90 q."""
    x0, x1, y0, y1 = box
    pts = np.array([(x0, y0), (x0, y1), (x1, y0), (x1, y1)], dtype=np.float64)
    for _ in range(q % 4):
        pts = np.stack([-pts[:, 1], pts[:, 0]], 1)
    return float(pts[:, 0].min()), float(pts[:, 0].max()), float(pts[:, 1].min()), float(pts[:, 1].max())


HUB_EPS_MM = 1e-3


def hub_problem(bounds, centre, inner_mm, name=""):
    """None when the picture's frames can be counted on one side of the hub (stripe-free writing and 3D models need
    that), else why not (Chinese). A box that reaches past the line through the hub, square to its clock direction,
    is fine as long as what lies beyond that line is inside the innermost track (no track crosses it: the hole in the
    middle)."""
    q = int(round(math.degrees(math.atan2(centre[0], centre[1])) / 90.0)) % 4
    x0, x1, y0, y1 = box_turned_back(bounds, q)
    if y0 > 0:
        return None
    beyond = math.hypot(max(abs(x0), abs(x1)), y0)
    if y1 > HUB_EPS_MM and beyond < inner_mm:
        return None
    who = f"“{name}”" if name else "这幅图"
    return (f"{who}伸过了盘心那条线：无横纹写法和 3D 模型要整幅图在盘心的一侧。把它往外挪一点，或者缩小一点。")


def pieces_of(pic, preset, spiral, theta_ref):
    """Pieces of the picture's frames, counted in turns whose number changes on the far side of the disc. A box
    reaching past the hub's line only inside the innermost track is cut at that line (nothing there is written)."""
    q = quarter_of(pic)
    box = box_turned_back(pic.bounds(), q)
    if box[2] <= 0:
        why = hub_problem(pic.bounds(), pic.center_mm, preset.inner_mm, pic.name)
        if why:
            raise ValueError(why)
        box = (box[0], box[1], HUB_EPS_MM, box[3])
    return Pieces(preset, box, theta_ref=theta_ref + q * math.pi / 2, spiral=spiral)


def _iso_slots(f, psn):
    """Offsets into the image of every byte of frames f (F, 91), which of them are payload, and their scrambler masks."""
    lba = f // FRAMES_PER_SECTOR
    pay = PAYLOAD_OF[f % FRAMES_PER_SECTOR]
    ok = pay >= 0
    col = np.maximum(pay, 0)
    off = lba[:, None] * dc.PAYLOAD_BYTES + col
    mask = dc.SCRAMBLER_MASKS[(((lba + psn) >> 4) & 0xF)[:, None], col]
    return off, ok, mask


INSIDE_MARGIN_MM = 2e-3          # far more than a frame's sag from its chord (0.2 mm of track at r > 20 mm: 2.5e-4 mm)


def _inside(pic, r, th, theta_ref, t_mm):
    """(F, 91): the centre of each byte of frames starting at (r, th) lies inside the picture (its mask too).
    A frame is 0.2 mm of nearly straight track: when its first and last byte lie inside the rectangle by more than
    INSIDE_MARGIN_MM, every byte does; both beyond the same edge, none does. Only the frames across an edge (and every
    frame of a picture with a mask) are tested byte by byte: the same answer, without 91 sines per frame."""
    s = 32 + 16 * np.arange(91) + 8
    if pic.mask is not None or r.size == 0:
        ang = th[:, None] + (s[None, :] * t_mm) / r[:, None] - theta_ref
        return pic.contains(r[:, None] * np.sin(ang), r[:, None] * np.cos(ang))
    ends = th[:, None] + (s[[0, -1]][None, :] * t_mm) / r[:, None] - theta_ref
    X, Y = r[:, None] * np.sin(ends), r[:, None] * np.cos(ends)
    x0, x1, y0, y1 = pic.bounds()
    m = INSIDE_MARGIN_MM
    all_in = ((X >= x0 + m) & (X < x1 - m) & (Y > y0 + m) & (Y <= y1 - m)).all(axis=1)
    all_out = (X < x0 - m).all(axis=1) | (X >= x1 + m).all(axis=1) | (Y <= y0 - m).all(axis=1) | (Y > y1 + m).all(axis=1)
    out = np.zeros((r.size, 91), dtype=bool)
    out[all_in] = True
    edge = np.flatnonzero(~(all_in | all_out))
    if edge.size:
        ang = th[edge, None] + (s[None, :] * t_mm) / r[edge, None] - theta_ref
        out[edge] = pic.contains(r[edge, None] * np.sin(ang), r[edge, None] * np.cos(ang))
    return out


_BOX_SRC = r'''
extern "C" __global__ void box_mean(const float* x, long long n, int w, int lo, int per, float* out) {
    long long i0 = ((long long)blockIdx.x * blockDim.x + threadIdx.x) * per;
    if (i0 >= n) return;
    double s = 0.0;
    for (int k = 0; k < w; k++) {
        long long j = i0 - lo + k;
        j = j < 0 ? 0 : (j >= n ? n - 1 : j);
        s += (double)x[j];
    }
    double inv = 1.0 / w;
    for (int t = 0; t < per && i0 + t < n; t++) {
        out[i0 + t] = (float)(s * inv);
        long long a = i0 + t - lo, b = a + w;
        a = a < 0 ? 0 : (a >= n ? n - 1 : a);
        b = b < 0 ? 0 : (b >= n ? n - 1 : b);
        s += (double)x[b] - (double)x[a];
    }
}
'''
_BOX = None
BOX_PER_THREAD = 32


def _box_mean(cp, x, n=SMOOTH_BITS):
    """scipy.ndimage.uniform_filter1d(x, n, mode="nearest") of a 1-D cupy float32 array: out[i] = the mean of
    x[i - n//2 .. i - n//2 + n - 1], the ends repeated. Each thread slides a float64 sum over BOX_PER_THREAD outputs
    (much faster than a float64 cumulative sum)."""
    global _BOX
    if _BOX is None:
        _BOX = cp.RawKernel(_BOX_SRC, "box_mean")
    x = cp.ascontiguousarray(x, dtype=cp.float32)
    out = cp.empty_like(x)
    m = x.size
    threads = (m + BOX_PER_THREAD - 1) // BOX_PER_THREAD
    _BOX(((threads + 255) // 256,), (256,), (x, np.int64(m), np.int32(n), np.int32(n // 2), np.int32(BOX_PER_THREAD), out))
    return out


class SectorIO:
    """The image's user data read and written a sector run at a time (scattered reads and writes through a memory
    map, a few bytes in every page, are as slow as computing the field itself)."""

    def __init__(self, path):
        self.f = open(path, "r+b")
        self.size = os.path.getsize(path)

    def load(self, lba):
        """Read the sectors `lba` (any order, repeats) into a buffer; returns (buffer (n, PAYLOAD_BYTES), row of each lba)."""
        u = np.unique(np.asarray(lba, dtype=np.int64))
        buf = np.zeros((u.size, dc.PAYLOAD_BYTES), dtype=np.uint8)
        cut = np.flatnonzero(np.diff(u) != 1) + 1
        for a, b in zip(np.concatenate([[0], cut]), np.concatenate([cut, [u.size]])):
            self.f.seek(int(u[a]) * dc.PAYLOAD_BYTES)
            self.f.readinto(memoryview(buf[a:b]).cast("B"))
        self._u, self._cut = u, cut
        return buf, np.searchsorted(u, lba)

    def store(self, buf):
        """Write the buffer of the last load() back, run by run."""
        u, cut = self._u, self._cut
        for a, b in zip(np.concatenate([[0], cut]), np.concatenate([cut, [u.size]])):
            self.f.seek(int(u[a]) * dc.PAYLOAD_BYTES)
            self.f.write(memoryview(np.ascontiguousarray(buf[a:b])).cast("B"))

    def close(self):
        self.f.flush()
        self.f.close()


def intervals(frames):
    """Sorted unique frame numbers -> (k, 2) int64 [start, stop) runs."""
    f = np.asarray(frames, dtype=np.int64)
    if f.size == 0:
        return np.zeros((0, 2), dtype=np.int64)
    cut = np.flatnonzero(np.diff(f) != 1) + 1
    starts = f[np.concatenate([[0], cut])]
    stops = f[np.concatenate([cut - 1, [f.size - 1]])] + 1
    return np.stack([starts, stops], 1)


# ---------------------------------------------------------------- the card's memory
# What does not fit into the card's memory, Windows moves out to the computer's memory, and the work crawls.
# Before a picture is computed: what the card has free (gpu.Budget), what the picture's field takes on the card
# (band_bytes, build_bytes) and what a pass takes per frame. The frames of a chunk are computed in passes of as many
# frames as fit; when even the field does not fit with the smallest pass, the picture is done in bands: runs of
# chunks whose frames read only some of the field's rows, with only those rows on the card. Either way every frame
# comes out as it does in one go: a pass carries the two frames before it and the one after it along (the lit
# decision averages 25 um of track across a frame's ends; with an even number of frames before, the average is summed
# in the same order), and a band holds every row its frames read.
# (measured: 0.95 GB over the field for a pass of 40 000 frames; with some room)
PASS_BYTES_PER_FRAME = 24_000     # the card's memory per frame of a pass (H, P, the box mean, the search's inputs)
PASS_FIXED_BYTES = 400 * 2**20    # and per pass whatever its size (the search's back pointers for 20 000 frames ...)
MIN_FRAMES_PER_PASS = 1000


class NoRoom(ProjectError):
    """The graphics card has too little free memory for a picture even in its smallest pieces (the words say so: they
    reach the window as a ProjectError's do)."""


def _gb(x):
    return f"{x / 2**30:.1f}"


def _chunk_frames(P, ch, pic, theta_ref, t_mm, total_sectors):
    """The frames of a chunk that have a byte inside the picture: (f, piece, r, th, inside), or None."""
    f, piece = P.frames(ch)
    keep = f < total_sectors * FRAMES_PER_SECTOR       # frames past the end of the image are not written
    r, th = P.frame_starts(f)
    inside = _inside(pic, r, th, theta_ref, t_mm) & keep[:, None]
    some = inside.any(axis=1)
    if not some.any():
        return None
    return f[some], piece[some], r[some], th[some], inside[some]


def bands_of(holo, P, chunks, pic, theta_ref, t_mm, total_sectors, cap):
    """[(lo, hi, chunks)]: runs of consecutive chunks and the rows lo..hi of the field their frames read, a run's rows
    taking at most cap bytes of the card (a chunk that alone takes more is a band of its own)."""
    out = []
    for ch in chunks:
        got = _chunk_frames(P, ch, pic, theta_ref, t_mm, total_sectors)
        if got is None:
            continue
        lo, hi = holo.rows_of(got[2], got[3], theta_ref, t_mm)
        lo, hi = int(lo.min()), int(hi.max())
        if out:
            a, b, chs = out[-1]
            if holo.band_bytes(min(a, lo), max(b, hi)) <= cap:
                out[-1] = (min(a, lo), max(b, hi), chs + [ch])
                continue
        out.append((lo, hi, [ch]))
    return out


# ---------------------------------------------------------------- the pass
def rewrite(iso_path, layout, spiral, items, total_sectors, say=print, po=False, dark=False, views_cache=None, progress=None):
    """Search and write the frames of every picture in items (plan()) into the image at iso_path (written already).
    po: the PO frames (24, 25) are searched too (their bytes are what the PO steering then asks for, finish());
    dark: frames with nothing lit that touch no other picture get the dark filler.
    views_cache: a folder where a 3D model's drawn views are kept for the next export (model3d.onto_disc.drawn_field).
    Returns (info for the layout file, {"written_<n>": intervals} for the sidecar, (PO frames, their bytes))."""
    from .. import gpu
    cp = gpu.card()
    if cp is None:
        raise NoCard(gpu.why or "no CUDA graphics card")
    from . import cprime
    from .field import ViewsField
    preset = spiral.preset
    psn = preset.psn_offset
    t_mm = preset.channel_bit_nm * 1e-6
    pool = cp.get_default_memory_pool()
    # what the image's writer left in the card's memory pool goes first (with the card's memory full, Windows moves
    # part of it out to the computer's memory, which is several times slower)
    pool.free_all_blocks()
    cp.get_default_pinned_memory_pool().free_all_blocks()
    tab = cprime.Tables()
    io = SectorIO(iso_path)
    info, arrays = [], {}
    po_frames, po_bytes = [], []
    try:
        with gpu.Budget(cp) as budget:
            holo = None
            for k_item, item in enumerate(items):
                holo = None                                 # the last picture's field leaves the card first
                pool.free_all_blocks()
                t0 = time.time()
                n, pic = item["index"], item["picture"]
                box = pic.bounds()
                P = pieces_of(pic, preset, spiral, layout.theta_ref)
                minfo = None
                # what the progress lines call it: the object's name in quotes, then the way it is written
                # 光栅拼接 or 二值全息, each with a drawing or without (model3d.views.mosaic)
                from ..model3d.views import mosaic
                drawn = bool(item.get("model")) and mosaic(item["model"])
                what = (f"对象“{pic.name}”的 3D 模型光栅拼接" if drawn
                        else f"对象“{pic.name}”的 3D 模型（二值全息）" if item.get("model")
                        else f"对象“{pic.name}”的无横纹写法")
                try:
                    if drawn:                                   # each view drawn on its own (model3d.toon)
                        from ..model3d.onto_disc import drawn_field
                        holo, minfo = drawn_field(item, preset, spiral, layout.theta_ref, t_mm, say, cache_dir=views_cache)
                    elif item.get("model"):
                        from ..model3d.onto_disc import points_field
                        holo, minfo = points_field(item, preset, spiral, layout.theta_ref, t_mm, say, cache_dir=views_cache)
                    else:
                        amp = np.sqrt(np.clip(np.asarray(pic.levels, dtype=np.float32), 0.0, None))
                        if item.get("white_comp"):              # compensated for white light
                            from .white_comp import compensate_views
                            eyes_d, lamp_d, _ = design_geometry(pic, item["design"])
                            amp = compensate_views(amp, pic.gains, None, None, lamp_d, design_aim(pic, item["design"]),
                                                   eyes3=eyes_d)
                        # (white light is compensated with one mixing for every cell: a turned cell's period is made so
                        # that it is seen as the design pose sees the aim, and the mixing turns with the eyes and lamp)
                        holo = ViewsField(amp, (*box, pic.cell_mm), item["eyes"], item["lamp"], pic.gains, box,
                                          turned=item.get("turn90"))
                        del amp
                except Exception as e:
                    if gpu.out_of_memory(e):
                        raise NoRoom(f"显卡显存不够：{what}在准备阶段就放不下（显卡上能用的只有 {_gb(budget.room)} GB）。"
                                     "把这幅图缩小一点，或者关掉其他占显存的程序再生成 ISO。") from e
                    raise
                if hasattr(holo, "drop"):
                    holo.drop()                                 # (white_s_full used the card; it goes on in bands below)
                pool.free_all_blocks()                          # what making the field left in the pool
                written, lit_bytes, last = [], 0, time.time()
                chunks = P.chunks(FRAMES_PER_PASS)
                spent = dict.fromkeys(("frames", "field", "inputs", "io", "search"), 0.0)   # where the time goes (the layout file)
                # how the card's memory is shared out (see PASS_BYTES_PER_FRAME)
                per_frame = PASS_BYTES_PER_FRAME + holo.pass_bytes_per_frame()
                least = PASS_FIXED_BYTES + per_frame * MIN_FRAMES_PER_PASS
                room = budget.left()
                whole = holo.band_bytes() + holo.build_bytes()
                if whole + least <= room:
                    bands = [(0, holo.rows - 1, chunks)]
                else:
                    tick = time.perf_counter()
                    bands = bands_of(holo, P, chunks, pic, layout.theta_ref, t_mm, total_sectors,
                                     max(0, room - least - holo.build_bytes()))
                    spent["frames"] += time.perf_counter() - tick
                    say(f"{what}：显卡显存放不下整幅图（要 {_gb(whole + least)} GB，能用 {_gb(room)} GB），分成 {len(bands)} 段来算")
                memory = {"card_room_gb": round(room / 2**30, 2), "field_gb": round(whole / 2**30, 2), "bands": len(bands),
                          "frames_per_pass": []}
                total = int(sum((P.pieces[ch, 2] - P.pieces[ch, 1]).sum() for ch in chunks)) or 1
                done, t_loop = 0, time.time()                   # (the time left: from the frames' pace, not the drawing's)
                for lo, hi, chs in bands:
                    try:
                        holo.use(lo, hi)
                    except Exception as e:
                        if gpu.out_of_memory(e):
                            holo.drop()
                            raise NoRoom(f"显卡显存不够：{what}要 {_gb(holo.band_bytes(lo, hi) + holo.build_bytes() + least)} GB，"
                                         f"显卡上能用的只有 {_gb(room)} GB。把这幅图缩小一点，或者关掉其他占显存的程序再生成 ISO。") from e
                        raise
                    pool.free_all_blocks()
                    per_pass = int(min(FRAMES_PER_PASS, max(MIN_FRAMES_PER_PASS, (budget.left() - PASS_FIXED_BYTES) // per_frame)))
                    per_pass -= per_pass % 2
                    memory["frames_per_pass"].append(per_pass)
                    for ch in chs:
                        tick = time.perf_counter()
                        got = _chunk_frames(P, ch, pic, layout.theta_ref, t_mm, total_sectors)
                        spent["frames"] += time.perf_counter() - tick
                        if got is not None:
                            f, piece, r, th, inside = got
                            turn = P.pieces[piece, 0]
                            start = 0
                            while start < f.size:
                                stop = min(f.size, start + per_pass)
                                try:
                                    lit_bytes += _pass(cp, tab, holo, io, f, r, th, turn, inside, start, stop, layout.theta_ref,
                                                       t_mm, psn, po, dark, spent, written, po_frames, po_bytes)
                                except Exception as e:
                                    if not gpu.out_of_memory(e):
                                        raise
                                    pool.free_all_blocks()
                                    if per_pass <= MIN_FRAMES_PER_PASS:
                                        raise NoRoom(f"显卡显存不够：{what}连最小的一轮（{MIN_FRAMES_PER_PASS} 帧）都放不下，"
                                                     f"显卡上能用的只有 {_gb(budget.room)} GB。关掉其他占显存的程序再生成 ISO。") from e
                                    per_pass = max(MIN_FRAMES_PER_PASS, per_pass // 2)
                                    per_pass -= per_pass % 2
                                    memory["frames_per_pass"].append(per_pass)
                                    continue
                                start = stop
                            # what the passes left in the pool goes back to the card (passes of slightly different
                            # sizes otherwise pile up blocks, many GB of them)
                            pool.free_all_blocks()
                        done += int((P.pieces[ch, 2] - P.pieces[ch, 1]).sum())
                        if progress is not None:               # the window's bar (export_layout.step): picture k_item
                            progress(k_item, done / total)
                        if time.time() - last > 20:
                            last = time.time()
                            gone, pace = time.time() - t0, time.time() - t_loop
                            if done / total >= 0.03 and pace > 30:
                                say(f"  {what}：{done / total:.0%}，已用 {gone:.0f} 秒，大约还要 {max(1, round(pace * (total - done) / done / 60))} 分钟")
                            else:
                                say(f"  {what}：{done / total:.0%}，{gone:.0f} 秒")
                holo.drop()
                holo = None
                pool.free_all_blocks()
                cp.get_default_pinned_memory_pool().free_all_blocks()
                f = np.unique(np.concatenate(written)) if written else np.zeros(0, dtype=np.int64)
                arrays[f"written_{n}"] = intervals(f)
                info.append({"picture": pic.name, "index": n, "views": int(pic.n_views), "frames_written": int(f.size),
                             "lit_bytes": lit_bytes, "eyes_mm": [[round(float(v), 3) for v in e] for e in item["eyes"]],
                             "lamp_mm": [round(float(v), 3) for v in item["lamp"]], "seconds": round(time.time() - t0, 1),
                             "seconds_parts": {k: round(v, 1) for k, v in spent.items()}, "card_memory": memory})
                if minfo is not None:
                    info[-1]["model"] = {k: v for k, v in minfo.items() if k != "seconds"}
                say(f"{what}：写完，用了 {time.time() - t0:.0f} 秒")
    finally:
        io.close()
    if po_frames:
        f = np.concatenate(po_frames)
        o = np.argsort(f, kind="stable")
        c_po = (f[o], np.concatenate(po_bytes)[o])
    else:
        c_po = (np.zeros(0, dtype=np.int64), np.zeros((0, 91), dtype=np.uint8))
    return info, arrays, c_po


def _pass(cp, tab, holo, io, f, r, th, turn, inside, start, stop, theta_ref, t_mm, psn, po, dark, spent, written,
          po_frames, po_bytes):
    """The frames start..stop of a chunk's frames f: their stripes, the lit decision, the bytes, written into the
    image. The stripes of up to two frames before and one after are computed along (see PASS_BYTES_PER_FRAME).
    Returns the number of lit bytes. Nothing is written or kept before the card has done all of it (a pass that runs
    out of the card's memory is simply done again in smaller passes)."""
    from . import cprime
    tick = time.perf_counter()
    a, b = max(0, start - 2), min(f.size, stop + 1)
    H, Pw = holo.fields(r[a:b], th[a:b], turn[a:b], theta_ref, t_mm)
    Pm = _box_mean(cp, Pw)
    del Pw
    if (a, b) != (start, stop):
        H, Pm = H[(start - a) * 1488:(stop - a) * 1488], Pm[(start - a) * 1488:(stop - a) * 1488]
    cp.cuda.Device().synchronize()
    spent["field"] += time.perf_counter() - tick
    f, r, th, turn, inside = f[start:stop], r[start:stop], th[start:stop], turn[start:stop], inside[start:stop]
    tick = time.perf_counter()
    tgt, mode, forced, _ = cprime.frame_inputs(holo, H, Pm, f, r, th, turn, theta_ref, po=po, t_mm=t_mm)
    del H, Pm
    cp.cuda.Device().synchronize()
    spent["inputs"] += time.perf_counter() - tick
    tick = time.perf_counter()
    kind = f % FRAMES_PER_SECTOR
    off, ok, mask = _iso_slots(f, psn)
    lba = f // FRAMES_PER_SECTOR
    buf, row = io.load(lba)
    spent["io"] += time.perf_counter() - tick
    tick = time.perf_counter()
    rows = np.broadcast_to(row[:, None], off.shape)
    col = off - lba[:, None] * dc.PAYLOAD_BYTES
    have = np.where(ok, buf[rows, col] ^ mask, 0).astype(np.uint8)
    out = ok & ~inside
    fill = out & (have == cprime.FILLER)
    other = out & ~fill
    mode = cp.where(cp.asarray(fill), cp.uint8(0), mode)
    mode = cp.where(cp.asarray(other), cp.uint8(2), mode)
    forced = cp.where(cp.asarray(other), cp.asarray(have), forced)
    head = cp.zeros((f.size, 91), dtype=cp.bool_)
    head[:, list(HEAD_BYTES)] = cp.asarray((kind == 0) | ((kind == 24) & po))[:, None]
    mode = cp.where(head, cp.uint8(2), mode).astype(cp.uint8)
    forced = cp.where(head, cp.uint8(cprime.FILLER), forced).astype(cp.uint8)
    lit = int((mode == 1).sum())
    # the dark filler only in frames that touch no other picture's bytes (its cycle is planned from the
    # state after the SYNC code; next to another picture's bytes that state is not known)
    dk = None
    if dark:
        plan_ = np.where((~other.any(axis=1))[:, None], cprime.DARK_PLAN[kind], np.uint8(cprime.FILLER))
        dk = cp.asarray(plan_.astype(np.uint8))
    data, _ = cprime.search(tab, tgt, mode, forced, dark=dk)
    del tgt, mode, forced, dk
    data = cp.asnumpy(data)
    spent["search"] += time.perf_counter() - tick
    tick = time.perf_counter()
    buf[rows[ok], col[ok]] = (data ^ mask)[ok]
    io.store(buf)
    del buf
    spent["io"] += time.perf_counter() - tick
    if po:
        pof = (kind == 24) | (kind == 25)
        po_frames.append(f[pof])
        po_bytes.append(data[pof])
    written.append(f)
    return lit


CHUNK_BLOCKS = 2048               # ECC blocks per pass of finish() (64 MB of image)
NPO_ROWS = 16                     # PO rows of an ECC block


def po_targets(blocks, near, c_po, dark):
    """(B, 16, 172) the PO rows wanted for ECC blocks `blocks`: in a picture written stripe-free its searched bytes,
    near any other picture the filler 0xA5, in the background the filler or (dark) the dark filler. Columns 12..14
    are always 0xA5 (after the PO row's first 12 columns, which are not steered, they bring the modulator back to one
    known state, as after a sector header)."""
    from .cprime import DARK_PLAN, FILLER
    B = blocks.size
    T = np.full((B, NPO_ROWS, 172), FILLER, dtype=np.uint8)
    c_f, c_b = c_po
    for h in (0, 1):
        fr = blocks.astype(np.int64)[:, None] * 416 + np.arange(NPO_ROWS)[None, :] * FRAMES_PER_SECTOR + 24 + h   # (B, 16)
        cols = slice(15, 91) if h == 0 else slice(91, 168)
        if dark:
            bg = ~near[fr]
            T[:, :, cols] = np.where(bg[:, :, None], DARK_PLAN[24, 15:91] if h == 0 else DARK_PLAN[25, 0:77], T[:, :, cols])
        if c_f.size:
            i = np.searchsorted(c_f, fr.ravel(), side="right") - 1        # the last search of a frame wins
            hit = (i >= 0) & (c_f[np.maximum(i, 0)] == fr.ravel())
            got = c_b[np.maximum(i, 0)].reshape(B, NPO_ROWS, 91)
            hit = hit.reshape(B, NPO_ROWS)
            if h == 0:
                T[:, :, 0:91] = np.where(hit[:, :, None], got, T[:, :, 0:91])
            else:
                T[:, :, 91:168] = np.where(hit[:, :, None], got[:, :, 0:77], T[:, :, 91:168])
    T[:, :, 12:15] = FILLER
    return T


def finish(iso_path, layout, spiral, total_sectors, c_po, steer, dark, say=print, progress=None):
    """After the pictures, over the whole image: the dark filler on every frame away from the pictures (dark), and
    the PO steering (steer, on the graphics card: po.solve), block by block. Returns (info, sidecar arrays)."""
    import time as _t
    from . import rows
    from .cprime import DARK_PLAN
    t0 = _t.time()
    preset = spiral.preset
    boxes = [p.bounds() for p in layout.pictures]
    pl = rows.plan(boxes, preset, spiral, total_sectors, layout.theta_ref)
    near = pl["near"]
    n_blocks = total_sectors // 16
    psn = preset.psn_offset
    frame_of, place_of = frame_of_byte()
    base = DARK_PLAN[frame_of, place_of]                         # (2048,) the dark filler at every payload position
    cp = po = None
    if steer:
        from .. import gpu
        cp = gpu.card()
        if cp is None:
            raise NoCard(gpu.why or "no CUDA graphics card")
        from . import po
    mm = np.memmap(iso_path, dtype=np.uint8, mode="r+")
    last = _t.time()
    try:
        for a in range(0, n_blocks, CHUNK_BLOCKS):
            blocks = np.arange(a, min(n_blocks, a + CHUNK_BLOCKS))
            B = blocks.size
            masks = dc.SCRAMBLER_MASKS[((blocks * 16 + psn) >> 4) & 0xF][:, None, :]          # (B, 1, 2048)
            span = slice(a * 16 * dc.PAYLOAD_BYTES, (a + B) * 16 * dc.PAYLOAD_BYTES)
            q = np.array(mm[span]).reshape(B, 16, dc.PAYLOAD_BYTES) ^ masks
            if dark:
                nf = near[a * 416:(a + B) * 416].reshape(B, 16, FRAMES_PER_SECTOR)[:, :, frame_of]   # (B, 16, 2048)
                q = np.where(nf, q, base[None, None, :])
            if steer:
                T = po_targets(blocks, near, c_po, dark)
                fr = np.zeros((B, 16, 2064), dtype=np.uint8)
                fr[:, :, 12:2060] = q
                d = cp.asarray(fr.reshape(B, 192, 172))
                po.solve(d, cp.asarray(T), pl["free"][a:a + B], pl["want"][a:a + B], pl["m"][a:a + B])
                q = cp.asnumpy(d).reshape(B, 16, 2064)[:, :, 12:2060]
                del d
            mm[span] = (q ^ masks).reshape(-1)
            if progress is not None:                       # the window's bar (export_layout.step)
                progress((a + B) / n_blocks)
            if _t.time() - last > 20:
                last = _t.time()
                say(f"  {'管住纠错字节' if steer else '暗背景'}：{(a + B) / n_blocks:.0%}，{_t.time() - t0:.0f} 秒")
    finally:
        mm.flush()
        mm._mmap.close()
        del mm
    if cp is not None:
        cp.get_default_memory_pool().free_all_blocks()
    info = {"steer_po": bool(steer), "dark_background": bool(dark), **(pl["stats"] if steer else {}),
            "seconds": round(_t.time() - t0, 1)}
    arrays = {"near_bits": np.packbits(near), "n_frames": np.int64(near.size)}
    if steer:
        arrays.update({"po_free": pl["free"], "po_want": pl["want"], "po_m": pl["m"].astype(np.int8)})
    say(("管住纠错字节" if steer else "") + ("、" if steer and dark else "") + ("暗背景" if dark else "")
        + f"：{_t.time() - t0:.0f} 秒")
    return info, arrays


def frame_of_byte():
    """(2048,) the frame (0..25) of a sector each payload byte lies in, and (2048,) its place in that frame."""
    k, i = np.nonzero(PAYLOAD_OF >= 0)
    frame = np.empty(dc.PAYLOAD_BYTES, dtype=np.int64)
    place = np.empty(dc.PAYLOAD_BYTES, dtype=np.int64)
    frame[PAYLOAD_OF[k, i]] = k
    place[PAYLOAD_OF[k, i]] = i
    return frame, place


class Written:
    """Which payload bytes the stripe-free search, the dark filler and the PO steering wrote, from a sidecar (for the check).
    writing: the layout file's holo["writing"] ({"steer_po", "dark_background"}), if any."""

    def __init__(self, arrays, writing=None):
        w = writing or {}
        self.steer, self.dark = bool(w.get("steer_po")), bool(w.get("dark_background"))
        self.near = None
        if "near_bits" in arrays:
            self.near = np.unpackbits(np.asarray(arrays["near_bits"]), count=int(arrays["n_frames"])).astype(bool)
        if self.steer:
            self.po_free, self.po_want = np.asarray(arrays["po_free"]), np.asarray(arrays["po_want"])
            self.po_m = np.asarray(arrays["po_m"]).astype(np.int64)
        self._init_runs(arrays)

    def _init_runs(self, arrays):
        """The stripe-free runs: their union (sorted, apart) and per picture."""
        runs = [np.asarray(arrays[k]) for k in arrays if k.startswith("written_")]
        runs = np.concatenate(runs) if runs else np.zeros((0, 2), dtype=np.int64)
        runs = runs[np.argsort(runs[:, 0], kind="stable")]
        merged = []                                        # the union: sorted, apart (two pictures' runs may overlap)
        for a, b in runs:
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], int(b))
            else:
                merged.append([int(a), int(b)])
        self.runs = np.array(merged, dtype=np.int64).reshape(-1, 2)
        self.by_picture = {int(k.split("_")[1]): np.asarray(arrays[k]) for k in arrays if k.startswith("written_")}
        self._frame, _ = frame_of_byte()

    def frames_in(self, f0, f1, runs=None):
        """Frame numbers in [f0, f1) that were written (of one picture's runs, or of all)."""
        runs = self.runs if runs is None else runs
        if runs.size == 0:
            return np.zeros(0, dtype=np.int64)
        i0 = max(int(np.searchsorted(runs[:, 1], f0, side="right")), 0)
        out = []
        for a, b in runs[i0:]:
            if a >= f1:
                break
            lo, hi = max(int(a), f0), min(int(b), f1)
            if hi > lo:
                out.append(np.arange(lo, hi, dtype=np.int64))
        return np.concatenate(out) if out else np.zeros(0, dtype=np.int64)

    def block_mask(self, lba0):
        """(16 * 2048,) bool: the payload bytes of the ECC block at lba0 that are not the layout's rule: written by
        the stripe-free search, the dark filler, or solved for the PO steering."""
        f0 = int(lba0) * FRAMES_PER_SECTOR
        fr = self.frames_in(f0, f0 + 16 * FRAMES_PER_SECTOR)
        m = np.zeros((16, FRAMES_PER_SECTOR), dtype=bool)
        if fr.size:
            m.reshape(-1)[fr - f0] = True
        if self.dark and self.near is not None:
            m |= ~self.near[f0:f0 + 16 * FRAMES_PER_SECTOR].reshape(16, FRAMES_PER_SECTOR)
        out = m[:, self._frame]
        if self.steer:
            b = int(lba0) // 16
            for h in (0, 1):
                for row in self.po_free[b, h, :self.po_m[b, h]]:
                    s, r = divmod(int(row), 12)
                    k = 2 * r + h
                    places = np.arange(12, 91) if h == 0 else np.arange(0, 77)
                    out[s, PAYLOAD_OF[k, places]] = True
        return out.reshape(-1)

    def unsteered_po(self, b):
        """(n,) the PO frames of ECC block b (0..415 within it) in PO rows the steering could not reach: the recorder's
        own PO bytes come out there, whatever a stripe-free picture searched for them (pictures that fill a ring can
        leave a third of the PO rows unsteered)."""
        out = []
        for h in (0, 1):
            done = {int(j) for j in self.po_want[b, h, :self.po_m[b, h]]}
            out += [j * FRAMES_PER_SECTOR + 24 + h for j in range(NPO_ROWS) if j not in done]
        return np.array(out, dtype=np.int64)

    def is_c_frame(self, f):
        """Whether global frame f was written by the stripe-free search."""
        i = int(np.searchsorted(self.runs[:, 0], f, side="right")) - 1
        return i >= 0 and self.runs[i, 0] <= f < self.runs[i, 1]

    def expected_po(self, b, j, h):
        """The bytes (frame bytes 12..90 for half 0, 0..76 for half 1) PO row j of block b should come out as, when no
        stripe-free picture wrote it: 0xA5 near a picture, the dark filler (or 0xA5) in the background."""
        from .cprime import DARK_PLAN, FILLER
        f = b * 416 + j * FRAMES_PER_SECTOR + 24 + h
        bg = self.dark and self.near is not None and not self.near[f]
        if h == 0:
            out = DARK_PLAN[24, 12:91].copy() if bg else np.full(79, FILLER, dtype=np.uint8)
            out[:3] = FILLER
        else:
            out = DARK_PLAN[25, 0:77].copy() if bg else np.full(77, FILLER, dtype=np.uint8)
        return out


def chain_block(user_block, psn0):
    """The recorder's whole chain on one ECC block (user bytes as in the image, (16, 2048)): (the 416 frames' bytes as
    recorded (416, 91), their levels (416, 1488) as +-1, run-length violations)."""
    from ..efmplus import check_run_lengths, encode_recording_frames
    rec = dc.build_recording_frames(user_block, psn0)
    levels, _ = encode_recording_frames(rec)
    return (np.asarray(rec, dtype=np.uint8).reshape(16 * FRAMES_PER_SECTOR, 91),
            levels.reshape(-1, FRAME_BITS).astype(np.int8) * 2 - 1, len(check_run_lengths(levels)))


def compared_span(k, steered=False):
    """(first, stop) bytes of a frame of kind k whose pits must be the bytes' own code words: from the first byte after a
    known state (after a sector header's three filler bytes) to its last byte that is ours; None when none is."""
    if steered and k == 24:
        return HEAD_BYTES[-1] + 1, 91
    if steered and k == 25:
        return 0, 77
    ours = np.flatnonzero(PAYLOAD_OF[k] >= 0)
    if ours.size == 0:
        return None
    return (HEAD_BYTES[-1] + 1 if k == 0 else 0), int(ours[-1]) + 1


def frames_as_written(frames, levels, frames_rel, steered=False):
    """For every frame of frames_rel (0..415) of a block through chain_block: are its pits (compared_span) the bytes'
    own code words from state 1 (channel.FastEfm), up to the frame's flip? Returns (same, differ)."""
    from .channel import FastEfm
    fast = FastEfm(np)
    same = differ = 0
    for i in frames_rel:
        k = int(i % FRAMES_PER_SECTOR)
        span = compared_span(k, steered)
        if span is None:
            continue
        a, b = span
        got = levels[i, 32 + 16 * a:32 + 16 * b]
        mine = fast.encode(frames[i][None], np.array([CATEGORY_OF[k]]), np.ones(1, dtype=bool))[0, 32 + 16 * a:32 + 16 * b]
        if np.array_equal(got, mine) or np.array_equal(got, -mine):
            same += 1
        else:
            differ += 1
    return same, differ


def chain_frames(user_block, psn0, frames_rel, steered=False):
    """chain_block and frames_as_written in one: (same, differ, run-length violations)."""
    frames, levels, rll = chain_block(user_block, psn0)
    same, differ = frames_as_written(frames, levels, frames_rel, steered)
    return same, differ, rll


def writing_check(user_block, lba0, psn, written):
    """管住纠错字节 and 暗背景 on one ECC block through the recorder's whole chain: the PO rows that were steered and
    that no stripe-free picture wrote are the bytes wanted (Written.expected_po), and the dark frames and the steered PO frames
    are written as their bytes say. Returns counts."""
    frames, levels, rll = chain_block(user_block, int(lba0) + psn)
    b, f0 = int(lba0) // 16, int(lba0) * FRAMES_PER_SECTOR
    out = {"po_bytes": 0, "po_bytes_wrong": 0, "frames": 0, "frames_differ": 0, "rll_violations": rll}
    check = []
    if written.steer:
        for h in (0, 1):
            for j in written.po_want[b, h, :written.po_m[b, h]]:
                i = int(j) * FRAMES_PER_SECTOR + 24 + h
                check.append(i)
                if written.is_c_frame(f0 + i):
                    continue
                want = written.expected_po(b, int(j), h)
                got = frames[i, 12:91] if h == 0 else frames[i, 0:77]
                out["po_bytes"] += want.size
                out["po_bytes_wrong"] += int((got != want).sum())
    if written.dark and written.near is not None:
        solved = set()                                     # frames holding solved rows: random bytes, the recorder's own
        if written.steer:
            for h in (0, 1):
                for row in written.po_free[b, h, :written.po_m[b, h]]:
                    s, r = divmod(int(row), 12)
                    solved.add(s * FRAMES_PER_SECTOR + 2 * r + h)
        check += [i for i in range(16 * FRAMES_PER_SECTOR)
                  if not written.near[f0 + i] and i % FRAMES_PER_SECTOR < 24 and i not in solved]
    same, differ = frames_as_written(frames, levels, check, written.steer)
    out["frames"], out["frames_differ"] = same + differ, differ
    return out
