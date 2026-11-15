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


@contextlib.contextmanager
def fresh_frames():
    """Within this block (in this thread, and the frames it hands to other threads) frames are read from their
    files, never taken from what was kept: the exporter's builds."""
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


def open_image(spec):
    """The image of a spec as Pillow has it. A frame index picks a frame of an animated file."""
    from PIL import Image
    path, index = split_spec(spec)
    im = Image.open(path)
    if index is not None:
        im.seek(index)
    return im


def open_rgb(spec):
    """8-bit sRGB image; transparent parts become black; 16-bit grey keeps only its top 8 bits."""
    from PIL import Image
    im = open_image(spec)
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
    srgb8 = _srgb_kept.get(base) if base is not None else None
    if srgb8 is None:
        im = open_rgb(spec)
        box = crop_box(im.size, crop, nx / ny)
        if box != (0, 0) + im.size:
            im = im.crop(box)
        im = im.resize((nx, ny), _pil_filter("lanczos"))
        srgb8 = np.asarray(im)
        if base is not None:
            _srgb_kept.put(base, srgb8)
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
    from scipy.ndimage import shift as nd_shift
    if shifts_mm is None:
        return [np.clip(v, 0.0, 1.0) for v in views], 0
    shifts = [s / cell_mm for s in shifts_mm]                              # cells
    border = 0
    if mask_edges:
        middle = 0.5 * (max(shifts) + min(shifts))
        shifts = [s - middle for s in shifts]
        border = int(np.ceil(max(abs(s) for s in shifts)))
    out = []
    for v, dx in zip(views, shifts):
        v = np.clip(nd_shift(v, (0.0, dx), order=1, mode="nearest"), 0.0, 1.0)
        if border:
            v[:, :border] = 0.0
            v[:, v.shape[1] - border:] = 0.0
        out.append(v)
    return out, border


def file_names(specs):
    return [os.path.basename(spec_path(s)) for s in specs]


__all__ = ["CHANNELS", "LUMA", "channel_of", "crop_box", "file_names", "linear_rgb_cells", "mask_cells", "open_image",
           "open_rgb", "resample", "shift_on_cells", "spec_path", "split_spec", "spread_shifts", "views_at_source"]
