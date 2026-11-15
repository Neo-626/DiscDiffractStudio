"""One photograph made into a stereo pair.

The depth is estimated by Depth Anything V2 Small (onnx-community/depth-anything-v2-small, onnx/model.onnx,
Apache-2.0; 99,060,839 bytes, SHA-256 afb6a5c2...1df10c, in tools/downloads/depth_anything_v2_small; run by
onnxruntime 1.31.1 on the CPU). It gives a relative depth (larger = nearer) without a scale; it is spread over
`depth_mm` millimetres in front of and behind the disc, the middle of the picture (where a subject usually is)
on the surface. The two views are made by moving every pixel sideways by its disparity at 50 cm (scenes'
depth-image based rendering, the nearest surface winning, holes filled from the farther neighbour), in colour.

The views are written as two pictures next to the project; the object is an ordinary stereo object made of them
(so the adjustments, the previews, the checks and the export treat it as any other), and its source remembers the
photograph and "depth3d" so that the views can be made again with another depth or picture direction.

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
MOST_PX = 1400                              # the views are made at most this wide (the cells are 0.05 mm: 1400 px is 70 mm)

_session = None
_lock = threading.Lock()


def model_path():
    """Where the model is: HOLO_DEPTH_MODEL, the packaged engine's models folder, or tools/downloads in the project."""
    wish = os.environ.get("HOLO_DEPTH_MODEL")
    if wish:
        return wish
    here = getattr(sys, "_MEIPASS", None)
    if here and os.path.exists(os.path.join(here, "models", "depth_anything_v2_small", "model.onnx")):
        return os.path.join(here, "models", "depth_anything_v2_small", "model.onnx")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "tools", "downloads", "depth_anything_v2_small", "model.onnx")


def available():
    """(True, None) when the depth can be estimated here, else (False, why in plain words)."""
    try:
        import onnxruntime  # noqa: F401
    except ImportError:
        return False, "缺少深度估计的运行库（onnxruntime），一张照片做不了立体。"
    if not os.path.exists(model_path()):
        return False, "找不到深度估计模型（depth_anything_v2_small），一张照片做不了立体。"
    return True, None


def _get_session():
    global _session
    with _lock:
        if _session is None:
            ok, why = available()
            if not ok:
                raise ProjectError(why)
            import onnxruntime as ort
            opts = ort.SessionOptions()
            opts.log_severity_level = 3
            _session = ort.InferenceSession(model_path(), opts, providers=["CPUExecutionProvider"])
        return _session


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
    session = _get_session()
    with _lock:                                                      # one inference at a time (it uses every core)
        out = session.run(None, {session.get_inputs()[0].name: x})[0]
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
                  assets=None, distance_mm=500.0):
    """A stereo object made from one photograph and its estimated depth (see the top of this file). The views and
    the depth map are written into <base>/assets/<the photo's name>/ (names that say how they were made, so that an
    earlier state of the project, undone to, still finds its own). distance_mm: the viewing distance the disparity is
    made for (the object is then built for it too: "eye_distance_mm", set by the caller); 500 by default."""
    from PIL import Image
    from . import importer
    try:
        depth_mm = float(depth_mm)
    except (TypeError, ValueError):
        raise ProjectError("立体感（前后深度）要是一个毫米数。") from None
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
    tag = f"r{turn}_{key}_{depth_mm:g}mm_{float(size_mm[0]):g}w" + ("" if abs(distance_mm - 500.0) < 1e-9 else f"_{distance_mm:g}d")
    files = [os.path.join(folder, f"depth3d_{tag}_{eye}.png") for eye in ("L", "R")]
    if not all(os.path.exists(f) for f in files):
        left, right = make_views(rgb8 / 255.0, depth01, depth_mm, size_mm, distance=distance_mm)
        for f, v in zip(files, (left, right)):
            Image.fromarray(np.round(v * 255).astype(np.uint8)).save(f)
    obj = {"slot": slot, "preset": "stereo", "left": importer.relative(files[0], base), "right": importer.relative(files[1], base)}
    if name:
        obj["name"] = name
    if tuple(size_mm) != (24.0, 24.0):
        obj["size_mm"] = [float(v) for v in size_mm]
    return obj
