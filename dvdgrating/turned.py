"""The frames of the part of a picture that is looked at with the disc turned clockwise in its own plane (presets.
turn90_cells). Turned by ψ, the picture's direction (cos ψ, sin ψ) (x right, y up) is the viewer's left-right, so a
人物浮动's background slides and a photograph made 立体 gets its parallax along it: frame k (for the k-th eye from the
left) moved along it as the own frames move along the picture's left-right. With 90 degrees that is the picture's
up-down (frame 0 moved furthest down). The directions come in steps of presets.FRAME_SPIN_STEP_DEG. They are made
once from the files the object already has and kept next to its frames (a frame's name with "_v" for 90 degrees,
"_w30" for 30 and so on). The frames of any other picture are the same either way."""
import hashlib
import os
import re
import threading

import numpy as np

from . import frames

_making = {}                                               # the turned frames being made: their files -> a lock
_making_lock = threading.Lock()

_NUM = r"\d+(?:\.\d+)?"
FLOAT_NAME = re.compile(rf"^float_(?P<placed>.+?)_(?P<depth>{_NUM})mm_(?P<w>{_NUM})w(?:_(?P<d>{_NUM})d)?(?:_(?P<n>\d+)n)?"
                        r"_(?P<letter>[fb])(?P<k>\d+)\.png$")
DEPTH_NAME = re.compile(rf"^depth3d_r(?P<turn>\d+)_(?P<key>[0-9a-f]{{8}})_(?P<depth>{_NUM})mm_(?P<w>{_NUM})w(?:_(?P<d>{_NUM})d)?"
                        r"_(?P<n>\d+)n_(?P<k>\d+)\.png$")


def turned_name(path, deg=90.0):
    """Where the frame of the frame file `path` for the disc turned `deg` degrees is kept."""
    stem, ext = os.path.splitext(path)
    deg = float(deg)
    return f"{stem}_v{ext}" if abs(deg - 90.0) < 1e-9 else f"{stem}_w{deg:g}{ext}"


def _paths(specs):
    """The frames' files, or None when any of them is not a whole file (a frame of a video, a dict spec)."""
    out = []
    for s in specs:
        if not isinstance(s, str):
            return None
        path, index = frames.split_spec(s)
        if index is not None:
            return None
        out.append(path)
    return out


def _matches(paths):
    """("float" | "depth3d", [match of each frame]) when the frames are a 人物浮动's or a photograph's views as this
    program makes them, all of one making and in order; (None, None) for any other frames."""
    if not paths:
        return None, None
    for kind, rx in (("float", FLOAT_NAME), ("depth3d", DEPTH_NAME)):
        ms = [rx.match(os.path.basename(p)) for p in paths]
        if not all(ms):
            continue
        makings = {(os.path.normcase(os.path.dirname(p)),) + tuple(m.group(g) for g in rx.groupindex if g != "k")
                   for p, m in zip(paths, ms)}
        n = ms[0].group("n")
        if (len(makings) == 1 and [int(m.group("k")) for m in ms] == list(range(len(paths)))
                and (n is None and len(paths) == 8 or n is not None and int(n) == len(paths))):
            return kind, ms
    return None, None


def kind_of(specs):
    """"float" (人物浮动), "depth3d" (a photograph made 立体) or None (frames that are the same either way)."""
    paths = _paths(specs)
    return None if paths is None else _matches(paths)[0]


def frames_for(specs, obj=None, deg=90.0):
    """The frames for the disc turned `deg` degrees clockwise (files, in the order of specs) of a 人物浮动 or a
    photograph made 立体, made where they are not there yet; None for other frames, or when what they are made from is
    not there (an older 人物浮动 with a grey figure kept no picture and cut-out of its own; a photograph that cannot be
    found). obj: the resolved object ("_source_files": where its photograph is)."""
    paths = _paths(specs)
    if paths is None:
        return None
    kind, ms = _matches(paths)
    if kind is None:
        return None
    out = [turned_name(p, deg) for p in paths]
    if all(frames.exists(p) for p in out):
        return out
    # one thread makes them; another that asks for the same frames meanwhile (the preview and the checks are asked
    # together) waits and takes them
    key = tuple(os.path.normcase(os.path.abspath(p)) for p in out)
    with _making_lock:
        lock = _making.setdefault(key, threading.Lock())
    try:
        with lock:
            if all(frames.exists(p) for p in out):
                return out
            try:
                made = (_float if kind == "float" else _depth3d)(paths, ms, out, obj or {}, float(deg))
            except (OSError, ValueError):
                return None
            return out if made else None
    finally:
        with _making_lock:
            if _making.get(key) is lock and not lock.locked():
                del _making[key]


def _save(out, arrays):
    """The frames into their files, each written under another name first: a half-written set is never taken for one.
    Outside the exporter the files are written on a thread of their own and the frames read from memory meanwhile
    (frames.save_pngs later=True: a picture turned does not wait for them): they can always be
    made again from the object's own files."""
    if not frames.fresh():
        frames.save_pngs(out, arrays, later=True)
        return
    part = [f"{os.path.splitext(p)[0]}.part.png" for p in out]
    frames.save_pngs(part, arrays)
    for a, b in zip(part, out):
        os.replace(a, b)


def _float(paths, ms, out, obj, deg=90.0):
    """A 人物浮动's frames with the background slid along the picture's direction `deg` (cutout.iter_float_bytes; 90:
    up-down), from the picture and the cut-out it was made from (written next to its frames: float_<placed>_picture /
    _alpha)."""
    from PIL import Image
    from . import cutout
    m = ms[0]
    folder = os.path.dirname(paths[0])
    picture = os.path.join(folder, f"float_{m.group('placed')}_picture.png")
    alpha_file = os.path.join(folder, f"float_{m.group('placed')}_alpha.png")
    if not (os.path.exists(picture) and os.path.exists(alpha_file)):
        return False
    rgb = np.asarray(Image.open(picture).convert("RGB"))
    alpha = np.asarray(Image.open(alpha_file).convert("L"), dtype=np.float32) / 255.0
    if alpha.shape != rgb.shape[:2]:
        return False
    n = len(paths)
    distance = float(m.group("d")) if m.group("d") else 500.0
    step = cutout.slide_px(n, float(m.group("depth")), rgb.shape[1] / float(m.group("w")), distance)
    _save(out, cutout.iter_float_bytes(rgb, alpha, n, step, m.group("letter") == "f", slide_deg=deg))
    return True


def _depth3d(paths, ms, out, obj, deg=90.0):
    """A photograph's views with the parallax along the picture's direction `deg` (depth3d.iter_views; 90: up-down),
    from the photograph (kept next to its views as depth3d_r<turn>_<key>_picture.png, or read from
    obj["_source_files"] and kept so) and its depth map."""
    from PIL import Image
    from . import depth3d
    m = ms[0]
    folder = os.path.dirname(paths[0])
    base = f"depth3d_r{m.group('turn')}_{m.group('key')}"
    depth_file = os.path.join(folder, base + "_depth.png")
    picture = os.path.join(folder, base + "_picture.png")
    if not os.path.exists(depth_file):
        return False
    if os.path.exists(picture):
        rgb8 = np.asarray(Image.open(picture).convert("RGB"))
    else:
        src = obj.get("_source_files")
        if not src:
            return False
        rgb8 = depth3d._picture(src, int(m.group("turn")), None)
        if hashlib.sha1(rgb8.tobytes()[::97]).hexdigest()[:8] != m.group("key"):
            return False                                   # not the photograph the views were made from
        Image.fromarray(rgb8).save(picture)
    depth01 = np.asarray(Image.open(depth_file), dtype=np.float64) / 65535.0
    if depth01.shape != rgb8.shape[:2]:
        return False
    distance = float(m.group("d")) if m.group("d") else 500.0
    _save(out, (np.round(v * 255).astype(np.uint8)
                for v in depth3d.iter_views(rgb8 / 255.0, depth01, float(m.group("depth")), (float(m.group("w")), 0.0),
                                            len(paths), distance=distance, direction_deg=deg)))
    return True
