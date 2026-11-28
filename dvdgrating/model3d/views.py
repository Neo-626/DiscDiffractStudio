"""A model object: the views along its arc as pictures (for the preview, the checks and placing it, like any 黑白动画),
and, when the image is written, the mapping from the model onto the disc where it is placed.

The views are rendered once, at import, for a nominal picture at 12 o'clock (NOMINAL_H_MM high): camera v is the eye
of view v carried round the axis by (s - 1) times its angle from the middle eye's (render.Renderer.cameras), the
picture each projects onto the disc plane (points on the plane through the pivot stay put from view to view). Frame 0
is the leftmost camera (the viewer's left). Their framing (the model-plane rectangle the frames show) goes into the
object, so that the hologram is made from the model's own geometry, not the frames, wherever the picture is placed."""
import hashlib
import math
import os

import numpy as np

from ..presets import ProjectError
from . import arc as arcs
from .scene import ModelError, open_model

N_VIEWS = 32                      # 32 eye positions, brightness interpolated between them
NOMINAL_H_MM = 36.0
MAX_FRAME_PX = 1200
MARGIN = 0.06                     # of the model's size, round its outline in the frames


def available():
    """(True, "") when models can be made here (a CUDA card for CuPy), else (False, why in words)."""
    from .. import gpu
    if gpu.card() is None:
        return False, ("3D 模型要在 NVIDIA 显卡上算，这台电脑上用不了：" + (gpu.check().get("why") or gpu.why or "没找到 CUDA"))
    return True, ""


def nominal_design(n, eye_mm, lamp_distance_mm, band="default"):
    """(eyes_x (n,), aim): the eyes of the n views of a 3D model at the 12 o'clock slot, seen from eye_mm, as the
    engine designs one (presets._animation with the model's band, presets.MODEL_BANDS; holo.post.geometry)."""
    from ..holo.post import eye_x_for_u
    from ..presets import MODEL_BANDS, RADIUS, custom_periods, slot_centre, u_for
    from ..viewing import facing_pose
    periods = custom_periods(MODEL_BANDS[band], n)
    u = np.array([u_for(p) for p in periods])
    aim = slot_centre(12, RADIUS)
    pose = facing_pose(aim, 0.5 * (u[0] + u[-1]), eye_mm, lamp_side="right", lamp_distance=lamp_distance_mm)
    xs = np.array([eye_x_for_u(float(x), pose.lamp, aim, eye_mm) for x in u])
    return np.sort(xs), aim


def eye_span_deg(eyes_x, eye_z, pivot_x=0.0, pivot_z=0.0):
    a = [math.atan2(x - pivot_x, eye_z - pivot_z) for x in (min(eyes_x), max(eyes_x))]
    return math.degrees(a[1] - a[0])


def window(model, hidden, arc):
    """(u0, u1, v0, v1) model-plane rectangle round the shown model as the middle camera sees it (model units, from
    the pivot), with room for what the end cameras see beside it."""
    B = arcs.basis(arc)
    p = model.pos[model.shown(hidden)].reshape(-1, 3).astype(np.float64) - np.asarray(arc["pivot"])
    q = p @ B.T
    u0, u1 = q[:, 0].min(), q[:, 0].max()
    v0, v1 = q[:, 1].min(), q[:, 1].max()
    depth = np.abs(q[:, 2]).max()
    side = depth * math.tan(math.radians(arcs.span_deg(arc) / 2))
    m = MARGIN * max(u1 - u0, v1 - v0)
    return u0 - m - side, u1 + m + side, v0 - m, v1 + m


FRAME_SS = 2                      # a drawing's preview frames: drawn this many times finer than their pixels


def frame_scale(size_px, size_mm, crop):
    """How big one pixel of a model object's frames is on the disc (mm), for a picture of size_mm (w, h, upright)
    showing `crop` of them."""
    from ..frames import crop_box
    W, H = size_px
    a, b, c, d = crop_box((W, H), crop, float(size_mm[0]) / float(size_mm[1]))
    return float(size_mm[1]) / max(d - b, 1), (a, b, c, d)


def render_views(model, hidden, arc, eye_mm=500.0, lamp_distance_mm=1000.0, n=N_VIEWS, drawing=None, size_mm=None, crop=None,
                 band="default", lighting=None):
    """The n views (luminance, (H, W) float32 each, frame 0 the viewer's left), the exposure found, and the framing
    {"u0", "v1", "m_per_px", "size_px"}.

    drawing: {"tone", "line"} (toon.py): the views drawn as outlines and flat tones instead; the lines' widths are
    millimetres on the disc, so they are drawn for a picture size_mm (w, h; None: the nominal height) showing `crop`
    of the frames, and the two light levels are found on that part. The framing then has "mm_per_px" as well: how big
    a pixel of these frames was taken to be. band: the model's carrier range (presets.MODEL_BANDS). lighting: the
    object's "lighting" (model3d.lighting; None: the rig that turns with the camera)."""
    from .render import Mapping, Renderer
    eyes_x, aim = nominal_design(n, eye_mm, lamp_distance_mm, band)
    u0, u1, v0, v1 = window(model, hidden, arc)
    k = NOMINAL_H_MM / (v1 - v0)
    cell = max(0.025, max(u1 - u0, v1 - v0) * k / MAX_FRAME_PX)
    W, H = int(math.ceil((u1 - u0) * k / cell)), int(math.ceil((v1 - v0) * k / cell))
    box = (aim[0] - W * cell / 2, aim[0] + W * cell / 2, aim[1] - H * cell / 2, aim[1] + H * cell / 2)
    uc, vc = 0.5 * (u0 + u1), 0.5 * (v0 + v1)
    mp = Mapping(arcs.basis(arc), arc["pivot"], k, (aim[0] - k * uc, aim[1] - k * vc))
    R = Renderer.from_model(model, hidden, mp, box, eye_mm, cell=cell, lighting=lighting)
    s = arcs.turning_s(arc, eye_span_deg(eyes_x, eye_mm, R.pivot[0], R.pivot[2]))
    middle = len(eyes_x) // 2
    cams = R.cameras(eyes_x, s, middle)
    R.exposure = R.auto_exposure(cams[middle])
    import cupy as cp
    framing = {"u0": float((box[0] - mp.at[0]) / k), "v1": float((box[3] - mp.at[1]) / k), "m_per_px": float(cell / k),
               "size_px": [int(R.W), int(R.H)]}
    exposure = float(R.exposure)
    if drawing:
        from . import toon
        del R
        # without a crop the picture is the whole frame at the given height (its width follows from the frames:
        # server._model_aspect); with one, size_mm is the size of what the crop shows
        h_mm = float(size_mm[1]) if size_mm else NOMINAL_H_MM
        size = (float(size_mm[0]), h_mm) if (size_mm and crop) else (h_mm * W / H, h_mm)
        mm_per_px, (a, b, c, d) = frame_scale((W, H), size, crop)
        D = toon.Drawer(model, hidden, mp, box, eye_mm, exposure, cell=cell, mm_per_cell=mm_per_px, ss=FRAME_SS,
                        lighting=lighting)
        if drawing["tone"] in ("texture2", "flat3"):
            D.find_levels(cams[middle], (box[0] + a * cell, box[0] + c * cell, box[3] - d * cell, box[3] - b * cell), cell)
        combo = [(drawing["tone"], drawing["line"])]
        imgs = [cp.asnumpy(D.draw(cam, combo)[0]) for cam in cams]
        D.close()
        framing["mm_per_px"] = float(mm_per_px)
    else:
        imgs = [cp.asnumpy(R.view_luma(c)) for c in cams]
        del R
    cp.get_default_memory_pool().free_all_blocks()
    return imgs, exposure, framing, s


def _srgb8(lum):
    v = np.clip(np.asarray(lum, dtype=np.float64), 0.0, 1.0)
    s = np.where(v <= 0.0031308, 12.92 * v, 1.055 * v ** (1 / 2.4) - 0.055)
    return np.round(s * 255).astype(np.uint8)


RENDER_VERSION = 2                # in the views' file names: a change of the renderer makes new files
TOON_VERSION = 1                  # likewise for drawn views (toon.py)


def thumbnail(source, height=96):
    """A small grey picture of the model seen from the front of its default arc (PIL image), made on the processor in
    a few milliseconds (the shelf asks for it while the window waits): the triangles' corners and centres splatted
    nearest-first, shaded by how much they face the viewer."""
    from PIL import Image
    m = open_model(source)
    sel = m.shown()
    arc = arcs.default(m.bounds())
    B = arcs.basis(arc)
    p = m.pos[sel].astype(np.float64)
    pts = np.concatenate([p.reshape(-1, 3), p.mean(axis=1)]) - np.asarray(arc["pivot"])
    nrm = np.concatenate([m.nrm[sel].reshape(-1, 3), m.nrm[sel].mean(axis=1)]).astype(np.float64)
    q = pts @ B.T
    shade = 0.25 + 0.75 * np.clip(np.abs(nrm @ B[2]), 0.0, 1.0)
    u0, u1, v0, v1 = q[:, 0].min(), q[:, 0].max(), q[:, 1].min(), q[:, 1].max()
    H = int(height)
    s = (H - 2) / max(v1 - v0, 1e-9)
    W = max(2, int(math.ceil((u1 - u0) * s)) + 2)
    i = np.clip(((q[:, 0] - u0) * s + 1).astype(np.int64), 0, W - 1)
    j = np.clip(((v1 - q[:, 1]) * s + 1).astype(np.int64), 0, H - 1)
    order = np.argsort(q[:, 2])                        # far first: the nearest written last wins
    img = np.zeros(H * W)
    img[j[order] * W + i[order]] = shade[order]
    return Image.fromarray(np.round(img.reshape(H, W) * 255).astype(np.uint8)).convert("RGB")


def model_spec(value):
    """An object's "model" checked: {"path", "arc", "frame", "hidden", "exposure_ev", "framing"} (ProjectError)."""
    if not isinstance(value, dict):
        raise ProjectError("“model” 要是一个对象，里面写模型文件、弧线等。")
    for key in ("path", "arc", "framing"):
        if key not in value:
            raise ProjectError(f"“model” 少了 {key}。")
    try:
        arc = arcs.checked(value["arc"])
    except ValueError as e:
        raise ProjectError(str(e)) from None
    fr = value["framing"]
    try:
        framing = {"u0": float(fr["u0"]), "v1": float(fr["v1"]), "m_per_px": float(fr["m_per_px"]),
                   "size_px": [int(fr["size_px"][0]), int(fr["size_px"][1])]}
    except (KeyError, TypeError, ValueError, IndexError):
        raise ProjectError("“model.framing” 不对。") from None
    frame = value.get("frame")
    if frame is not None and (isinstance(frame, bool) or not isinstance(frame, int) or frame < 0):
        raise ProjectError("“model.frame” 要是不小于 0 的整数或 null。")
    hidden = value.get("hidden")
    if hidden is not None and (not isinstance(hidden, list) or not all(isinstance(h, str) for h in hidden)):
        raise ProjectError("“model.hidden” 要是部件名的列表。")
    out = {"path": value["path"], "arc": arc, "frame": frame, "hidden": hidden,
           "exposure_ev": float(value.get("exposure_ev", 0.0)), "framing": framing}
    if value.get("drawing") is not None:                   # toon.py; only there when set, so that an object
        from . import toon                                 # without one has no such key
        try:
            out["drawing"] = toon.checked(value["drawing"])
        except ValueError as e:
            raise ProjectError(str(e)) from None
    if value.get("lighting") is not None:                  # lighting.py: likewise only when set
        from . import lighting as lt
        try:
            lighting = lt.checked(value["lighting"])
        except ValueError as e:
            raise ProjectError(str(e)) from None
        if not lt.is_default(lighting):
            out["lighting"] = lighting
    if value.get("write") is not None:                     # 二值全息 / 光栅拼接, apart from the drawing
        if value["write"] not in WRITES:
            raise ProjectError("“model.write” 只能是 \"hologram\"（二值全息）或 \"mosaic\"（光栅拼接）。")
        out["write"] = value["write"]
    return out


WRITES = ("hologram", "mosaic")


def mosaic(nm):
    """Whether a model object (its "model", or the note made of it) is written as a grating mosaic (光栅拼接: every view
    a picture of its own on the cells, holo.field) rather than as a binary hologram (二值全息: the model's points at their
    own depths, holo.points). Its "write" when there is one; without it a mosaic exactly when it has a drawing.
    Either way can have a drawing or none (the model's light as it is)."""
    nm = nm or {}
    w = nm.get("write")
    return w == "mosaic" if w is not None else bool(nm.get("drawing"))


def write_key(write, drawing):
    """The "write" a model object keeps: only when it is not what its drawing alone says (mosaic() reads it back);
    None when it is."""
    if write is None:
        return None
    if write not in WRITES:
        raise ProjectError("写法只能是 \"hologram\"（二值全息）或 \"mosaic\"（光栅拼接）。")
    return None if (write == "mosaic") == bool(drawing) else write


def import_object(source, base, arc, frame=None, hidden=None, height_mm=None, name=None, slot=12, eye_mm=500.0,
                  lamp_distance_mm=1000.0, drawing=None, size_mm=None, crop=None, band=None, lighting=None, write=None):
    """A model object (a 黑白动画 of N_VIEWS views plus its "model") from a model file and an arc. The views go into
    <base>/assets/<the file's name>/ with names that say how they were made. band: None (the default carrier range)
    or "full" (presets.MODEL_BANDS), written into "model" when it is not the default.

    drawing: {"tone", "line"} or None (toon.py): the model is drawn as outlines and flat tones, in the views here and
    on the disc; size_mm (w, h) and crop then say how big the picture is and what it shows of the frames (the lines
    of the preview frames are drawn for that size). lighting: the object's "lighting" (model3d.lighting), written
    into "model" when it is not the default. write: "hologram" (二值全息) or "mosaic" (光栅拼接), written into "model"
    when the drawing alone does not say it (write_key); the preview frames are the same for both."""
    from .. import importer
    from ..frames import save_pngs
    ok, why = available()
    if not ok:
        raise ProjectError(why)
    try:
        arc = arcs.checked(arc)
    except ValueError as e:
        raise ProjectError(str(e)) from None
    if drawing is not None:
        from . import toon
        try:
            drawing = toon.checked(drawing)
        except ValueError as e:
            raise ProjectError(str(e)) from None
    write_key(write, drawing)                              # (a write that is not one is said before anything is made)
    try:
        model = open_model(source, frame)
    except ModelError as e:
        raise ProjectError(str(e)) from None
    if hidden is not None:
        hidden = sorted({str(h) for h in hidden})
        known = {p["name"] for p in model.parts}
        if not model.shown(hidden).any():
            raise ProjectError("模型的部件全都隐藏了。")
        hidden = [h for h in hidden if h in known]
    from . import lighting as lt
    try:
        lighting = lt.checked(lighting)
    except ValueError as e:
        raise ProjectError(str(e)) from None
    if lt.is_default(lighting):
        lighting = None
    from ..presets import MODEL_BANDS
    band = band or "default"
    if band not in MODEL_BANDS:
        raise ProjectError(f"3D 模型的载波范围只有 {' / '.join(MODEL_BANDS)}，现在是 {band!r}。")
    stem = os.path.splitext(os.path.basename(str(source)))[0]
    folder = os.path.join(base, "assets", stem)
    os.makedirs(folder, exist_ok=True)
    st = os.stat(source)
    what = (os.path.basename(source), st.st_size, st.st_mtime_ns, arc, frame, hidden, float(eye_mm),
            float(lamp_distance_mm), N_VIEWS, RENDER_VERSION)
    if drawing:                                            # (only with a drawing)
        what += (drawing["tone"], drawing["line"], None if size_mm is None else [round(float(v), 3) for v in size_mm],
                 None if crop is None else [round(float(v), 5) for v in crop], TOON_VERSION)
    if band != "default":
        what += (band,)
    if lighting is not None:
        what += (("lighting", repr(sorted(lighting.items()))),)
    if arcs.laid(arc):                                     # a model along the track has the lights on the
        what += ("laid: lights on the figure",)            # figure (lighting.camera_frame)
    key = hashlib.sha1(repr(what).encode("utf-8")).hexdigest()[:10]
    files = [os.path.join(folder, f"model_{key}_{N_VIEWS}n_{k}.png") for k in range(N_VIEWS)]
    imgs, exposure, framing, s = render_views(model, hidden, arc, eye_mm, lamp_distance_mm, drawing=drawing,
                                              size_mm=size_mm, crop=crop, band=band, lighting=lighting)
    if not all(os.path.exists(f) for f in files):
        save_pngs(files, (_srgb8(im) for im in imgs))
    W, H = framing["size_px"]
    h = float(height_mm or NOMINAL_H_MM)
    mm_per_px = framing.pop("mm_per_px", None)
    obj = {"slot": slot, "preset": "animation", "frames": [importer.relative(f, base) for f in files],
           "size_mm": [round(h * W / H, 3), h],
           "model": {"path": importer.relative(source, base), "arc": arc, "frame": frame, "hidden": hidden,
                     "exposure_ev": round(exposure, 6), "framing": framing}}
    if drawing:
        obj["model"]["drawing"] = drawing
        obj["model"]["frames_mm_per_px"] = round(mm_per_px, 6)
    if band != "default":
        obj["model"]["band"] = band
    if lighting is not None:
        obj["model"]["lighting"] = lighting
    if write_key(write, drawing) is not None:
        obj["model"]["write"] = write
    if name:
        obj["name"] = name
    return obj, {"turning_s": round(s, 3), "warnings": list(model.warnings) + arcs.notes_for(arc)}
