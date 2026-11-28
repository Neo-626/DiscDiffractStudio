"""Frames: from image files to the views of a picture.

A view is a 2-D array, row 0 at the top. Two ways lead there, named by where the frames are sampled:

  "cells"   (the default) the image is brought to the picture's cell grid first (Pillow, Lanczos, on the
            8-bit sRGB image), then turned into linear light; a colour channel or the luminance is taken;
            convergence shifts are done on the cell grid, repeating the edge column. The view is linear light.
  "source"  the image stays at its own resolution as display-referred grey; convergence shifts are done
            there, filling with black; the picture resamples it and converts to linear light when it is
            built. It is kept so that project files made this way give the same bytes.

Convergence slides the frames sideways against each other so that a chosen part of the scene stays on the
disc surface. Shifts are in mm on the disc, positive to the right. Masking the edges leaves the strips
unlit that the shifts drag in, which differ from frame to frame and would show as colour fringes.
"""
import collections
import contextlib
import itertools
import json
import os
import threading

import numpy as np

from . import scenes
from .multiview import resample, srgb_to_linear

LUMA = np.array([0.2126, 0.7152, 0.0722])          # linear-light luminance of sRGB primaries
CHANNELS = {"R": 0, "G": 1, "B": 2}
FILTERS = ("lanczos", "bicubic", "bilinear", "nearest")

# The desktop program keeps what linear_rgb_cells works out (enable_cell_cache), so that moving or turning an
# object, or changing its colours, does not read, cut and shrink its frames again; and it works the frames of an
# object out on several threads at once (Pillow and numpy let go of the interpreter lock). Both are off unless
# enable_cell_cache is called. With them on the numbers are the same: a kept result is a copy of the very same
# computation (measured bit for bit).
# The exporter never uses what was kept (fresh_frames): a file changed behind the program's back while keeping its
# name, size and time could otherwise put old pixels on a disc.
THREADS = 0
_srgb_kept = None                                   # (file, size, crop) -> 8-bit sRGB on the cell grid
_cells_kept = None                                  # (file, size, crop, adjustments) -> linear RGB
_pool = None
_pool_lock = threading.Lock()
_local = threading.local()


PNG_LEVEL = 3                     # zlib level of the frames the program writes (against Pillow's 6: a third quicker,
                                  # files some 2 % larger, the same pixels)


def save_pngs(files, arrays, workers=None, later=False):
    """Each uint8 array (from an iterable, made one at a time) into its PNG file, a few at a time on threads (Pillow
    lets go of the interpreter while it compresses), never more than a couple of arrays per thread waiting. The
    files are the same as saving them one by one (at PNG_LEVEL). The arrays are kept in memory too (made()), so that
    what reads the frames next takes them from there instead of decoding the files again.

    later: return as soon as the arrays are made; the files are written on a thread of their own, each under another
    name first (a half-written file is never taken for a frame), and read from memory meanwhile (exists(), open_image;
    flush() waits for them). For frames that can be made again from the object's own files: a program closed before
    they are written leaves them to be made the next time they are needed."""
    from concurrent.futures import ThreadPoolExecutor
    from PIL import Image
    keep = not fresh()                                     # (the exporter reads its frames from the files)
    if later and keep:
        for f, a in zip(files, arrays):
            _keep_made(f, a, written=False)
            _write_later(f, a)
        return
    workers = workers or max(1, min(8, (os.cpu_count() or 2) - 1))
    pending = []

    def one(f, a):
        Image.fromarray(a).save(f, compress_level=PNG_LEVEL)
        if keep:
            _keep_made(f, a, written=True)
    with ThreadPoolExecutor(workers) as pool:
        for f, a in zip(files, arrays):
            pending.append(pool.submit(one, f, a))
            if len(pending) >= 2 * workers:
                pending.pop(0).result()
        for p in pending:
            p.result()


# The frames this run of the program has made, in memory (a picture turned makes a couple of hundred frames: its new
# preview takes them from here instead of decoding the files again, and does not wait for PNG compression). A frame is
# taken from here only while its file is the one written from it (time and size), or is still being written; never by
# the exporter (fresh_frames).
MADE_MB = 3072                    # all kept: the oldest of those whose files are written are let go beyond this; those
                                  # still to be written are kept, and their maker waits while they alone come to more
WRITERS = 4                       # threads writing the files of save_pngs(later=True) (the rest of the processor is
                                  # left to what is being done with the frames meanwhile)
_made = collections.OrderedDict()            # normcase(abspath) -> [uint8 array, (mtime_ns, size) once written, or None,
_made_bytes = [0, 0]                         #  its number]; [all kept, still to be written]
_made_cond = threading.Condition()
_made_numbers = itertools.count(1)
_writer = None
_writes = set()


def _norm(path):
    return os.path.normcase(os.path.abspath(path))


def _keep_made(path, arr, written):
    n = _norm(path)
    st = None
    if written:
        s = os.stat(path)
        st = (s.st_mtime_ns, s.st_size)
    with _made_cond:
        old = _made.pop(n, None)
        if old is not None:
            _made_bytes[0] -= old[0].nbytes
            if old[1] is None:
                _made_bytes[1] -= old[0].nbytes
        _made[n] = [arr, st, next(_made_numbers)]
        _made_bytes[0] += arr.nbytes
        if st is None:
            _made_bytes[1] += arr.nbytes
        _let_go()
        _made_cond.notify_all()


def _let_go():
    """(under _made_cond) the oldest frames already written, until all kept fit into MADE_MB."""
    for key in list(_made):
        if _made_bytes[0] <= MADE_MB * 2 ** 20:
            return
        arr, st, _ = _made[key]
        if st is not None:
            del _made[key]
            _made_bytes[0] -= arr.nbytes


def _write_later(path, arr):
    global _writer
    from concurrent.futures import ThreadPoolExecutor
    with _made_cond:
        while _made_bytes[1] > MADE_MB * 2 ** 20 and _writes:         # (the maker waits for the writer)
            _made_cond.wait(1.0)
        if _writer is None:
            _writer = ThreadPoolExecutor(max(1, min(WRITERS, (os.cpu_count() or 2) - 1)), thread_name_prefix="frame_files")
        job = _writer.submit(_write_one, path, arr)
        _writes.add(job)
    job.add_done_callback(_written)


def _write_one(path, arr):
    from PIL import Image
    n = _norm(path)
    try:
        part = f"{os.path.splitext(path)[0]}.part.png"
        Image.fromarray(arr).save(part, compress_level=PNG_LEVEL)
        os.replace(part, path)
        s = os.stat(path)
        st = (s.st_mtime_ns, s.st_size)
    except BaseException:
        st = None                                          # never written (the disc full, the folder gone): forgotten,
        raise                                              # and made again when it is needed
    finally:
        with _made_cond:
            e = _made.get(n)
            if e is not None and e[0] is arr and e[1] is None:
                _made_bytes[1] -= arr.nbytes
                if st is None:
                    del _made[n]
                    _made_bytes[0] -= arr.nbytes
                else:
                    e[1] = st
                    _let_go()
            _made_cond.notify_all()


def _written(job):
    with _made_cond:
        _writes.discard(job)
        _made_cond.notify_all()


def flush(timeout=None):
    """Wait until the frames save_pngs(later=True) took are in their files (True), or the timeout has passed."""
    import concurrent.futures
    with _made_cond:
        jobs = list(_writes)
    if not jobs:
        return True
    done, left = concurrent.futures.wait(jobs, timeout=timeout)
    return not left


def made(path):
    """The uint8 array of a frame file this run made (save_pngs) while the file is still what it wrote from it, or is
    still being written; else None."""
    e = _made_entry(path)
    return None if e is None else e[0]


def _made_entry(path):
    """(array, its number) of made(path), or None. The number tells one making of the file from another."""
    n = _norm(path)
    with _made_cond:
        e = _made.get(n)
        if e is None:
            return None
        arr, st, number = e
    if st is not None:
        try:
            s = os.stat(path)
        except OSError:
            return None
        if (s.st_mtime_ns, s.st_size) != st:
            return None
    with _made_cond:
        if n in _made:
            _made.move_to_end(n)
    return arr, number


def exists(path):
    """The frame file is there, or is being written from a frame in memory."""
    return os.path.exists(path) or made(path) is not None


def fresh():
    """Is this thread in a fresh_frames() block (the exporter's)?"""
    return bool(getattr(_local, "fresh", False))


@contextlib.contextmanager
def fresh_frames():
    """Within this block (in this thread, and the frames it hands to other threads) frames are read from their
    files, never taken from what was kept: the exporter's builds. The frames still being written are waited for."""
    flush()
    before = getattr(_local, "fresh", False)
    _local.fresh = True
    try:
        yield
    finally:
        _local.fresh = before


class _Kept:
    """Arrays by key, the newest kept, up to `budget` bytes. Thread-safe."""

    def __init__(self, budget):
        self.budget, self.used = int(budget), 0
        self.items = collections.OrderedDict()
        self.lock = threading.Lock()

    def get(self, key):
        with self.lock:
            value = self.items.get(key)
            if value is not None:
                self.items.move_to_end(key)
            return value

    def put(self, key, value):
        if value.nbytes > self.budget:
            return
        with self.lock:
            old = self.items.pop(key, None)
            if old is not None:
                self.used -= old.nbytes
            self.items[key] = value
            self.used += value.nbytes
            while self.used > self.budget and self.items:
                _, gone = self.items.popitem(last=False)
                self.used -= gone.nbytes


def enable_cell_cache(srgb_mb=256, linear_mb=640, threads=0):
    """Keep frames worked out for the cell grid (the desktop program); threads > 1 works several at once."""
    global _srgb_kept, _cells_kept, THREADS
    _srgb_kept, _cells_kept, THREADS = _Kept(srgb_mb * 2 ** 20), _Kept(linear_mb * 2 ** 20), int(threads)


def _file_key(spec):
    """What tells a file's contents apart without reading it: path, frame, file id (a file renamed over it is
    another file), time and size."""
    path, index = split_spec(spec)
    if index is None:
        e = _made_entry(path)                              # a frame this run made: that making (its file may still be
        if e is not None:                                  # being written)
            return _norm(path), None, "made", e[1]
    st = os.stat(path)
    return os.path.normcase(os.path.abspath(path)), index, st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size


def _pool_map(fn, items):
    global _pool
    with _pool_lock:
        if _pool is None:
            from concurrent.futures import ThreadPoolExecutor
            _pool = ThreadPoolExecutor(max_workers=THREADS, thread_name_prefix="frames")
    return list(_pool.map(fn, items))


def split_spec(spec):
    """An image spec is a path, optionally followed by [index] for a frame of a .npy stack, a GIF or a video.
    Returns (path, index or None)."""
    if isinstance(spec, dict):
        return spec["file"], spec.get("frame")
    if spec.endswith("]") and "[" in spec:
        path, tail = spec.rsplit("[", 1)
        return path, int(tail[:-1])
    return spec, None


def spec_path(spec):
    return split_spec(spec)[0]


def _pil_filter(name):
    from PIL import Image
    return {"lanczos": Image.LANCZOS, "bicubic": Image.BICUBIC, "bilinear": Image.BILINEAR, "nearest": Image.NEAREST}[name]


def open_image(spec, fresh=None):
    """The image of a spec as Pillow has it. A frame index picks a frame of an animated file. fresh: read from the
    file whatever this run made (default: as fresh_frames says for this thread)."""
    from PIL import Image
    path, index = split_spec(spec)
    fresh = getattr(_local, "fresh", False) if fresh is None else fresh
    if index is None and not fresh:
        arr = made(path)                                   # a frame this run made: what its file holds, not decoded again
        if arr is not None:
            return Image.fromarray(arr)
    im = Image.open(path)
    if index is not None:
        im.seek(index)
    return im


def open_rgb(spec, fresh=None):
    """8-bit sRGB image; transparent parts become black; 16-bit grey keeps only its top 8 bits."""
    from PIL import Image
    im = open_image(spec, fresh)
    if im.mode in ("RGBA", "LA", "P", "PA"):
        im = im.convert("RGBA")
        im = Image.alpha_composite(Image.new("RGBA", im.size, (0, 0, 0, 255)), im)
    if im.mode in ("I;16", "I;16B", "I;16L", "I", "F"):
        grey = np.asarray(im, dtype=np.float64) / (1.0 if im.mode == "F" else 65535.0)
        im = Image.fromarray((np.clip(grey, 0, 1) * 255 + 0.5).astype(np.uint8))
    return im.convert("RGB")


def crop_box(size, crop, aspect):
    """Pixel box (left, top, right, bottom) of an image of `size` (w, h): the crop given as fractions
    (left, top, right, bottom), or the whole image, cut down around its middle to the aspect ratio w/h."""
    w, h = size
    l, t, r, b = (0.0, 0.0, 1.0, 1.0) if crop is None else crop
    x0, y0, x1, y1 = l * w, t * h, r * w, b * h
    cw, ch = x1 - x0, y1 - y0
    if cw / ch > aspect:                                   # too wide: trim left and right
        keep = ch * aspect
        x0, x1 = x0 + (cw - keep) / 2, x0 + (cw - keep) / 2 + keep
    elif cw / ch < aspect:                                 # too tall: trim top and bottom
        keep = cw / aspect
        y0, y1 = y0 + (ch - keep) / 2, y0 + (ch - keep) / 2 + keep
    box = (int(round(x0)), int(round(y0)), int(round(x1)), int(round(y1)))
    return box


def _srgb8(spec, nx, ny, crop, base=None, fresh=None):
    """(ny, nx, 3) uint8 sRGB of an image brought to the cell grid (decoded, cropped, resized), kept under `base`."""
    srgb8 = _srgb_kept.get(base) if base is not None else None
    if srgb8 is None:
        im = open_rgb(spec, fresh)
        box = crop_box(im.size, crop, nx / ny)
        if box != (0, 0) + im.size:
            im = im.crop(box)
        im = im.resize((nx, ny), _pil_filter("lanczos"))
        srgb8 = np.asarray(im)
        if base is not None:
            _srgb_kept.put(base, srgb8)
    return srgb8


def linear_rgb_cells(spec, nx, ny, crop=None, layers=None, _fresh=None):
    """(ny, nx, 3) linear-light RGB of an image brought to the cell grid. layers: picture adjustments
    (adjust.chain), applied on the cell grid; none leaves the path exactly as without them."""
    base = key = None
    fresh = getattr(_local, "fresh", False) if _fresh is None else _fresh
    if _cells_kept is not None and not fresh:
        try:
            base = (_file_key(spec), int(nx), int(ny), None if crop is None else tuple(float(v) for v in crop))
        except OSError:
            base = None
        if base is not None:
            key = (base, json.dumps(layers, sort_keys=True, default=repr) if layers else None)
            hit = _cells_kept.get(key)
            if hit is not None:
                return hit.copy()
    srgb8 = _srgb8(spec, nx, ny, crop, base, fresh)
    srgb = srgb8.astype(np.float64) / 255.0
    if layers:
        from .adjust import apply
        srgb = apply(srgb, layers)
    out = srgb_to_linear(srgb)
    if key is not None:
        _cells_kept.put(key, out)
        return out.copy()
    return out


def cells_of(specs, nx, ny, crop=None, layers=None):
    """linear_rgb_cells of several images, in their order; on THREADS threads at once when that is set."""
    specs = list(specs)
    fresh = getattr(_local, "fresh", False)                 # the pool's threads do not see this thread's flag
    if THREADS > 1 and len(specs) > 1:
        return _pool_map(lambda s: linear_rgb_cells(s, nx, ny, crop, layers, fresh), specs)
    return [linear_rgb_cells(s, nx, ny, crop, layers, fresh) for s in specs]


CARD_BAND_CELLS = 2_000_000       # cells of a frame the graphics card works on at once (some 0.5 GB of its memory)
CARD_READ_AHEAD = 4               # frames decoded ahead on threads while the card works on one


def luminance_on_card(specs, nx, ny, crop=None, layers=None, turned=None):
    """Frame by frame, what channel_of(linear_rgb_cells(spec, ...), "luminance") gives ((ny, nx) float64), the
    frames decoded and brought to the cells here (on threads, a few ahead) and the adjustments, linear light, the
    turned frames' cells and the luminance worked out on the graphics card, a band of rows at a time. turned: [(the
    turned frames in the order of specs, the cells (ny, nx bool) that take them)], one pair per slide direction, as
    presets._grey_views has it."""
    from concurrent.futures import ThreadPoolExecutor
    from . import gpu
    from .multiview import srgb_to_linear
    cp = gpu.card()
    luma = cp.asarray(LUMA)
    rows = max(1, CARD_BAND_CELLS // max(1, int(nx)))
    fresh = getattr(_local, "fresh", False)

    def read(spec):
        base = None
        if _srgb_kept is not None and not fresh:
            try:
                base = (_file_key(spec), int(nx), int(ny), None if crop is None else tuple(float(v) for v in crop))
            except OSError:
                base = None
        return _srgb8(spec, nx, ny, crop, base, fresh)

    def linear(srgb8_rows):
        s = cp.asarray(srgb8_rows).astype(cp.float64) / 255.0
        if layers:
            from .adjust import apply
            s = apply(s, layers)
        return srgb_to_linear(s)

    sets = list(turned or ())                               # [(frames, cells)] per slide direction (presets._grey_views)
    jobs = [(s, [t[0][k] for t in sets]) for k, s in enumerate(specs)]
    with ThreadPoolExecutor(CARD_READ_AHEAD) as pool:
        ahead = []
        for job in jobs[:CARD_READ_AHEAD]:
            ahead.append(pool.submit(lambda j=job: (read(j[0]), [read(o) for o in j[1]])))
        for k in range(len(jobs)):
            own8, others8 = ahead.pop(0).result()
            if k + CARD_READ_AHEAD < len(jobs):
                j = jobs[k + CARD_READ_AHEAD]
                ahead.append(pool.submit(lambda j=j: (read(j[0]), [read(o) for o in j[1]])))
            out = np.empty((int(ny), int(nx)), dtype=np.float64)
            for r0 in range(0, int(ny), rows):
                r1 = min(int(ny), r0 + rows)
                lin = linear(own8[r0:r1])
                for other8, (_, where) in zip(others8, sets):
                    lin = cp.where(cp.asarray(where[r0:r1])[..., None], linear(other8[r0:r1]), lin)
                out[r0:r1] = cp.asnumpy(lin @ luma)
                del lin
            yield out
    cp.get_default_memory_pool().free_all_blocks()


def merged_cells(own, other, where):
    """Colour cells (ny, nx, 3) of `own`, those where `where` (ny, nx bool) is true from `other`: the frames of the part
    of a picture written for the disc turned in its own plane (presets._grey_views; turned.py)."""
    return np.where(where[..., None], other, own)


def taken_by_place(views, steps):
    """What presets.frames_by_place() does to the views (changed in place): the steps [(v, rows, columns, k, share)]
    one after the other, each writing view v's cells (rows[i], columns[i]) as view k[i] is there (k[i] < 0: dark) times
    share[i], from the views as the steps before it left them. A function of its own so that the window's preview
    kit can follow it (engine._follow does the same to the pictures the views were made from)."""
    for v, cy, cx, k, share in steps:
        val = np.zeros(cy.size)
        for kk in np.unique(k[k >= 0]):
            s2 = k == kk
            val[s2] = views[kk][cy[s2], cx[s2]]
        views[v][cy, cx] = val * share


def display_grey(spec, layers=None):
    """Display-referred grey 0..1 of an image (scenes.load_grey), with picture adjustments if any."""
    if not layers:
        return scenes.load_grey(spec)
    from .adjust import apply
    from .multiview import linear_to_srgb
    srgb = apply(np.asarray(open_rgb(spec), dtype=np.float64) / 255.0, layers)
    return linear_to_srgb(srgb_to_linear(srgb) @ LUMA)


def channel_of(rgb, channel):
    """One view from linear RGB: "R", "G", "B", or "luminance"."""
    if channel in CHANNELS:
        return rgb[..., CHANNELS[channel]]
    if channel in (None, "luminance", "grey", "gray"):
        return rgb @ LUMA
    raise ValueError(f"channel {channel!r}: one of R, G, B, luminance")


def mask_cells(spec, nx, ny, filter="bilinear", crop=None):
    """A mask image (white = inside) on the cell grid, 0..1. It is cropped like the frames it belongs to."""
    im = open_image(spec)
    if im.mode != "L":
        im = open_rgb(spec).convert("L")
    return _grey_on_cells(im, nx, ny, filter, crop)


def alpha_cells(spec, nx, ny, crop=None):
    """How opaque an image is on the cell grid (0..1, cropped like the frames), or None when it has no transparent
    part at all (no alpha, or every pixel opaque). Pictures that overlap: a transparent part of the one
    above lets the one below show there."""
    im = open_image(spec)
    if not (im.mode in ("RGBA", "LA", "PA") or im.mode == "P" and "transparency" in im.info):
        return None
    a = im.convert("RGBA").getchannel("A")
    if a.getextrema()[0] == 255:
        return None
    return _grey_on_cells(a, nx, ny, "bilinear", crop)


def _grey_on_cells(im, nx, ny, filter, crop):
    box = crop_box(im.size, crop, nx / ny)
    if box != (0, 0) + im.size:
        im = im.crop(box)
    return np.clip(np.asarray(im.resize((nx, ny), _pil_filter(filter)), dtype=np.float64) / 255, 0.0, 1.0)


# ---------------------------------------------------------------- a grey picture with a little colour in it
# The coloured part of an otherwise grey picture is tinted in its own colours ("素材自带颜色"), no mask needed.
# Chroma is max - min of the 8-bit sRGB channels.
COLOUR_ON, COLOUR_FULL = 12, 36          # chroma where the tint starts and where it is whole (a soft edge)
COLOURED = (COLOUR_ON + COLOUR_FULL) // 2  # 24: a pixel is counted as coloured from here
LOCAL_LEAST, LOCAL_MOST = 0.0005, 0.5    # share of the picture that is coloured
GREY_NOISE = 10                          # the rest: 99 % of it below this chroma (colour pictures have ~23)
HALO_PX = 4                              # the rest leaves out this much around the colour (a JPEG's colour bleeds)


def _chroma(spec):
    a = np.asarray(open_rgb(spec), dtype=np.int16)
    return a.max(axis=-1) - a.min(axis=-1)


def local_colour(spec):
    """The share of a picture that is coloured when the rest of it is grey (grey with coloured eyes, say), else
    None: a grey picture, or a colour one, has no local colour."""
    from PIL import Image, ImageFilter
    c = _chroma(spec)
    coloured = c >= COLOURED
    share = float(coloured.mean())
    if not LOCAL_LEAST <= share <= LOCAL_MOST:
        return None
    near = np.asarray(Image.fromarray(coloured.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(2 * HALO_PX + 1))) > 0
    rest = c[~near]
    if rest.size == 0 or float(np.percentile(rest, 99)) > GREY_NOISE:
        return None
    return share


def colour_mask_cells(spec, nx, ny, filter="bilinear", crop=None):
    """The coloured part of a picture as a mask on the cell grid, 0..1 (soft from chroma COLOUR_ON to COLOUR_FULL),
    cropped like the picture."""
    from PIL import Image
    w = np.clip((_chroma(spec) - COLOUR_ON) / float(COLOUR_FULL - COLOUR_ON), 0.0, 1.0)
    return _grey_on_cells(Image.fromarray((w * 255 + 0.5).astype(np.uint8), "L"), nx, ny, filter, crop)


def spread_shifts(converge, n):
    """Per-frame shifts in mm from a project's "converge" entry: None, a number or {"mm_per_frame": d}
    (neighbouring frames differ by d, the middle of the sequence stays put), or {"shift_mm": [...]}."""
    if converge is None or converge is False:
        return None
    if isinstance(converge, dict) and "shift_mm" in converge:
        shifts = [float(s) for s in converge["shift_mm"]]
        if len(shifts) != n:
            raise ValueError(f"converge.shift_mm has {len(shifts)} entries for {n} frames")
        return shifts
    step = converge["mm_per_frame"] if isinstance(converge, dict) else converge
    if isinstance(step, (int, float)) and not isinstance(step, bool):
        return [(k - (n - 1) / 2) * step for k in range(n)] if step else None
    raise ValueError(f"converge {converge!r}: a number of mm per frame, {{\"mm_per_frame\": d}} or {{\"shift_mm\": [...]}}")


def views_at_source(specs, size_mm, shifts_mm=None, mask_edges=False, crop=None):
    """"source" sampling: display-referred grey views at the images' own resolution, shifted there.
    Returns (views, masked strip in mm)."""
    from scipy.ndimage import shift as nd_shift
    aspect = size_mm[0] / size_mm[1]
    border_mm = max(abs(s) for s in shifts_mm) if (mask_edges and shifts_mm) else 0.0
    views = []
    for k, spec in enumerate(specs):
        f = scenes.load_grey(spec if isinstance(spec, str) else spec["file"])
        if crop is not None:
            x0, y0, x1, y1 = crop_box((f.shape[1], f.shape[0]), crop, aspect)
            f = f[y0:y1, x0:x1]
        f = scenes.fit_to(f, aspect)
        if shifts_mm is not None:
            dx = shifts_mm[k] * f.shape[1] / size_mm[0]                    # px
            f = nd_shift(f, (0.0, dx), order=1, mode="constant", cval=0.0)
        if border_mm:
            n = int(np.ceil(border_mm * f.shape[1] / size_mm[0]))
            f[:, :n] = 0.0
            f[:, f.shape[1] - n:] = 0.0
        views.append(f)
    return views, border_mm


def shift_on_cells(views, shifts_mm, cell_mm, mask_edges=False):
    """"cells" sampling: shift linear views on the cell grid (edge column repeated). With mask_edges the
    shifts are centred, so that both sides lose the same strip, and those strips are set to zero.
    Returns (views, masked strip in cells)."""
    shifts, border = shift_plan(shifts_mm, cell_mm, mask_edges)
    if shifts is None:
        return [shift_one(v, None, 0) for v in views], 0
    return [shift_one(v, dx, border) for v, dx in zip(views, shifts)], border


def shift_plan(shifts_mm, cell_mm, mask_edges=False):
    """What shift_on_cells() does to every view, worked out from the shifts alone: (shift of each view in cells,
    or None for no shifting; masked strip in cells). With it the views can be shifted one at a time (shift_one)."""
    if shifts_mm is None:
        return None, 0
    shifts = [s / cell_mm for s in shifts_mm]                              # cells
    border = 0
    if mask_edges:
        middle = 0.5 * (max(shifts) + min(shifts))
        shifts = [s - middle for s in shifts]
        border = int(np.ceil(max(abs(s) for s in shifts)))
    return shifts, border


def shift_one(v, dx, border):
    """One view as shift_on_cells() makes it: shifted by dx cells (None: not at all), clipped to 0..1, the strips
    of `border` cells at both sides set to zero."""
    from scipy.ndimage import shift as nd_shift
    if dx is None:
        return np.clip(v, 0.0, 1.0)
    v = np.clip(nd_shift(v, (0.0, dx), order=1, mode="nearest"), 0.0, 1.0)
    if border:
        v[:, :border] = 0.0
        v[:, v.shape[1] - border:] = 0.0
    return v


def file_names(specs):
    return [os.path.basename(spec_path(s)) for s in specs]


__all__ = ["CHANNELS", "LUMA", "channel_of", "crop_box", "file_names", "linear_rgb_cells", "mask_cells", "open_image",
           "open_rgb", "resample", "shift_on_cells", "spec_path", "split_spec", "spread_shifts", "views_at_source"]
