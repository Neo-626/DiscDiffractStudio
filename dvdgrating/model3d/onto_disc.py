"""The true hologram C of a model object where it is placed (called by holo.post.rewrite when the image is written).

From the object's note (presets.build_object): the model file, frame, hidden parts, arc, exposure, the framing of its
views and where the picture is: its upright rectangle in the design frame and the part of the frames it shows (the
crop). That gives the mapping model -> design frame (render.Mapping), the renderer over the picture's box, the turning
angle s from the arc's span over the eyes' span, the point cloud (render.Renderer.point_cloud, about the middle eye),
"fully lit" s_full from a white surface 3 mm behind the disc (white_s_full), and the field (holo.points.PointsField).
With the project's turning reversal on, the design is flipped (eyes mirrored, the lamp to the mirror side)."""
import math
import os

import numpy as np

from . import arc as arcs
from .render import CELL_MM, Mapping, Renderer
from .scene import open_model


def flipped(eyes_x, gains, lamp):
    """The design mirrored: the lamp to the mirror side, each view to the mirror eye position."""
    eyes_x = np.asarray(eyes_x, dtype=np.float64)
    lamp = np.asarray(lamp, dtype=np.float64) * np.array([-1.0, 1.0, 1.0])
    return -eyes_x[::-1], np.asarray(gains, dtype=np.float64)[::-1], lamp


def mapping_of(nm):
    """(Mapping, design box) for a note's "model" (presets.build_object adds window_px, design_centre, own_size_mm)."""
    fr = nm["framing"]
    a, b, c, d = nm["window_px"]
    mpp = fr["m_per_px"]
    u_left, u_right = fr["u0"] + a * mpp, fr["u0"] + c * mpp
    v_top, v_bottom = fr["v1"] - b * mpp, fr["v1"] - d * mpp
    w, h = nm["own_size_mm"]
    cx, cy = nm["design_centre"]
    k = 0.5 * (w / (u_right - u_left) + h / (v_top - v_bottom))
    at = (cx - k * 0.5 * (u_left + u_right), cy - k * 0.5 * (v_top + v_bottom))
    box = (cx - w / 2, cx + w / 2, cy - h / 2, cy + h / 2)
    return Mapping(arcs.basis(nm["arc"]), nm["arc"]["pivot"], k, at), box


def eye_span_deg(eyes_x, eye_z, pivot_x, pivot_z):
    a = [math.atan2(x - pivot_x, eye_z - pivot_z) for x in (min(eyes_x), max(eyes_x))]
    return math.degrees(a[1] - a[0])


def white_s_full(pic, eyes_x, eye_z, lamp_d, deg, n_views, preset, spiral, theta_ref, t_mm, comp=None):
    """What a white surface 3 mm behind the disc gives at the picture's centre (the scale of "fully lit").
    comp: the compensation the picture's own points get (white_comp), applied to the white points as well."""
    import cupy as cp
    from ..holo.pieces import Pieces
    from ..holo.points import SPOT_MM, PointsField, white_points
    from ..holo.post import box_turned_back, quarter_of, turned
    cx, cy = (float(v) for v in pic.center_mm)
    small = (cx - SPOT_MM, cx + SPOT_MM, cy - SPOT_MM, cy + SPOT_MM)
    q = quarter_of(pic)
    P = Pieces(preset, box_turned_back(small, q), theta_ref=theta_ref + q * math.pi / 2, spiral=spiral)
    f, piece = P.frames()
    r, th = P.frame_starts(f)
    turn = P.pieces[piece, 0]
    cd = turned(np.array([[cx, cy, 0.0]]), -deg)[0]
    pts, dbox = white_points((cd[0], cd[1]), eyes_x, eye_z, CELL_MM, n_views)
    if comp is not None:
        pts = (*pts[:4], comp(pts[4]))
    F = PointsField(*pts, eyes_x, eye_z, lamp_d, 1.0, dbox, CELL_MM, small, turned(lamp_d[None], deg)[0], deg)
    _, Pw = F.fields(r, th, turn, theta_ref, t_mm)
    vals = cp.asnumpy(Pw).reshape(f.size, 1488)
    s = np.arange(1488)
    th_s = th[:, None] + s[None, :] * t_mm / r[:, None] - (theta_ref - math.radians(deg))
    Xd, Yd = r[:, None] * np.sin(th_s), r[:, None] * np.cos(th_s)
    inner = (np.abs(Xd - cd[0]) < SPOT_MM - 0.2) & (np.abs(Yd - cd[1]) < SPOT_MM - 0.3)
    return float(vals[inner].mean())


VIEWS_CACHE_VERSION = 1          # raise when the drawing changes: every kept drawing is made again


def _model_sha(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()


def _views_key(nm, eyes_x, eye_z, dbox):
    """What a drawing's views follow from: the model file (its content), everything of the object's model note (frame,
    hidden parts, arc, framing, exposure, lighting, drawing ...), the eyes and the design box."""
    import hashlib
    import json
    what = {"v": VIEWS_CACHE_VERSION, "model_sha": _model_sha(nm["path"]), "nm": nm,
            "eyes_x": [float(x) for x in eyes_x], "eye_z": float(eye_z), "dbox": [float(x) for x in dbox]}
    return hashlib.sha256(json.dumps(what, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def _views_file(cache_dir, name):
    import re
    return os.path.join(cache_dir, re.sub(r'[\\/:*?"<>|\s]+', "_", str(name)) + ".npz")


def _kept_views(cache_dir, name, key):
    """(amp, info, s) kept by an earlier export with the same key, else None."""
    import json
    path = _views_file(cache_dir, name)
    try:
        with np.load(path, allow_pickle=False) as z:
            if str(z["key"]) != key:
                return None
            return np.array(z["amp"]), json.loads(str(z["info"])), float(z["s"])
    except (OSError, KeyError, ValueError, EOFError):
        return None


def _keep_views(cache_dir, name, key, amp, info, s):
    """The drawn views of one object, one file per object (the next drawing of it takes its place); never fatal."""
    import json
    path = _views_file(cache_dir, name)
    tmp = path + ".part"
    try:
        os.makedirs(cache_dir, exist_ok=True)
        # compressed: the drawn views are a thousand values in flat areas, 1.2 GB -> some 20 MB in a few seconds
        with open(tmp, "wb") as f:
            np.savez_compressed(f, key=np.array(key), amp=amp, info=np.array(json.dumps(info, ensure_ascii=False)), s=np.float64(s))
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _key_nm(nm):
    """What of a model note the drawn views follow from: all of it but "write" (the two ways of writing a model share
    the same drawings)."""
    return {k: v for k, v in nm.items() if k != "write"}


def drawn_views(nm, name, eyes_x, eye_z, mp, dbox, cache_dir=None, t0=None):
    """Every view of a model note drawn on its picture's cells: (amp (views, ny, nx) float32 0..1, info, s, kept).
    Its drawing (toon.Drawer.draw) or, without one, the model's light as rendered (Drawer.realistic). Taken from
    cache_dir when an export with the same model, drawing, lighting, arc, size and place drew them (kept: True)."""
    import time
    import cupy as cp
    from . import toon
    t0 = time.time() if t0 is None else t0
    drawing = nm.get("drawing")
    key = kept = None
    if cache_dir:
        key = _views_key(_key_nm(nm), eyes_x, eye_z, dbox)
        kept = _kept_views(cache_dir, name, key)
    if kept is not None:
        amp, info, s = kept
        info["views_kept"] = True
        return amp, info, s, True
    model = open_model(nm["path"], nm.get("frame"))
    D = toon.Drawer(model, nm.get("hidden"), mp, dbox, eye_z, float(nm.get("exposure_ev", 0.0)), lighting=nm.get("lighting"))
    s = arcs.span_deg(nm["arc"]) / eye_span_deg(eyes_x, eye_z, D.R.pivot[0], D.R.pivot[2])
    cams = D.cameras(eyes_x, s)
    if drawing and drawing["tone"] in ("texture2", "flat3"):     # (flat3: its top is found with the levels)
        D.find_levels(cams[len(cams) // 2])
    amp = np.empty((len(cams), D.ny, D.nx), dtype=np.float32)
    if drawing:
        combo = [(drawing["tone"], drawing["line"])]
        for v, cam in enumerate(cams):
            amp[v] = cp.asnumpy(D.draw(cam, combo)[0])
    else:
        for v, cam in enumerate(cams):
            amp[v] = cp.asnumpy(D.realistic(cam))
    info = {"drawing": dict(drawing) if drawing else None, "views": len(cams), "cells": [int(D.ny), int(D.nx)],
            "strips": len(D._strips()),
            "levels_lit_shadow_per_group": None if D.levels is None else np.round(D.levels, 4).tolist()}
    if drawing and drawing["tone"] == "flat3":                  # (flat3 only: other drawings' info keeps its keys)
        info["flat3_top"] = round(float(D.flat_top), 5)
    D.close()
    np.clip(amp, 0.0, 1.0, out=amp)
    info["draw_seconds"] = round(time.time() - t0, 1)
    if cache_dir:
        tk = time.time()
        _keep_views(cache_dir, name, key, amp, info, s)
        info["keep_seconds"] = round(time.time() - tk, 1)
    return amp, info, s, False


def drawn_field(item, preset, spiral, theta_ref, t_mm, say=print, cache_dir=None):
    """The field of a model picture with a drawing (its model's "drawing": toon.py's outlines and flat tones) and what
    went into it. Not the point cloud: every view is drawn on its own on the picture's cells (the lines belong to a
    view: a silhouette is somewhere else from the next eye), the views' powers are compensated for white light with
    the smoothing term, and the picture is written as a multi-view one, the C' way (holo.field).
    cache_dir: where the drawn views are kept (one file per object); an export with the same model, drawing, lighting,
    arc, size and place takes them from there instead of drawing them again."""
    import time
    from ..holo.field import TurnedViewsField
    from ..holo.post import design_geometry, turned
    from ..holo.white_comp import SMOOTH, compensate_views
    t0 = time.time()
    pic, nm, design = item["picture"], item["model"], item["design"]
    eyes_d, lamp_d, deg = design_geometry(pic, design)
    eye_z = float(eyes_d[0, 2])
    eyes_x = eyes_d[:, 0]
    gains = np.asarray(pic.gains, dtype=np.float64)
    order = np.argsort(eyes_x, kind="stable")
    eyes_x, gains = eyes_x[order], gains[order]
    if nm.get("reverse_turn"):
        eyes_x, gains, lamp_d = flipped(eyes_x, gains, lamp_d)
    mp, dbox = mapping_of(nm)
    amp, info, s, kept = drawn_views(nm, pic.name, eyes_x, eye_z, mp, dbox, cache_dir, t0)
    n_views = int(amp.shape[0])
    info["lit_cells"] = int((amp.max(axis=0) > 0).sum())
    amp *= gains.astype(np.float32)[:, None, None]
    np.sqrt(amp, out=amp)                                  # sqrt(brightness x gain) of each view
    centre = (0.5 * (dbox[0] + dbox[1]), 0.5 * (dbox[2] + dbox[3]))
    amp = compensate_views(amp, gains, eyes_x, eye_z, lamp_d, centre)
    eyes3 = np.stack([eyes_x, np.zeros_like(eyes_x), np.full_like(eyes_x, eye_z)], 1)
    lamp_c = turned(np.asarray(lamp_d)[None], deg)[0]
    F = TurnedViewsField(amp, (*dbox, CELL_MM), eyes3, lamp_d, gains, pic.bounds(), lamp_c, deg)
    info.update({"s": round(s, 4), "s_full": F.s_full, "k_mm_per_unit": round(mp.k, 4), "white_comp_smooth": SMOOTH,
                 "design_box_mm": [round(v, 3) for v in dbox], "seconds": round(time.time() - t0, 2)})
    if kept:
        say(f"对象“{pic.name}”的 3D 模型：光栅拼接，{n_views} 个视角和上次生成 ISO 时一样，直接取用（{time.time() - t0:.0f} 秒），"
            f"转角放大 {s:.2f} 倍，开始搜字节")
    else:
        say(f"对象“{pic.name}”的 3D 模型：光栅拼接，{n_views} 个视角画好，用了 {time.time() - t0:.0f} 秒，"
            f"转角放大 {s:.2f} 倍，开始搜字节")
    return F, info


def points_field(item, preset, spiral, theta_ref, t_mm, say=print, cache_dir=None):
    """The PointsField of a model picture (item from holo.post.plan) and what went into it. With a drawing (二值全息
    with outlines and flat tones) every view is first drawn as 光栅拼接 draws it (drawn_views, the same kept
    drawings), and each point takes, in each view, the drawing's value where that view's camera sees it."""
    import time
    from ..holo.points import PointsField
    from ..holo.post import design_geometry, turned
    t0 = time.time()
    pic, nm, design = item["picture"], item["model"], item["design"]
    eyes_d, lamp_d, deg = design_geometry(pic, design)
    eye_z = float(eyes_d[0, 2])
    eyes_x = eyes_d[:, 0]
    gains = np.asarray(pic.gains, dtype=np.float64)
    order = np.argsort(eyes_x, kind="stable")
    eyes_x, gains = eyes_x[order], gains[order]
    if nm.get("reverse_turn"):
        eyes_x, gains, lamp_d = flipped(eyes_x, gains, lamp_d)
    model = open_model(nm["path"], nm.get("frame"))
    mp, dbox = mapping_of(nm)
    R = Renderer.from_model(model, nm.get("hidden"), mp, dbox, eye_z, lighting=nm.get("lighting"))
    R.exposure = float(nm.get("exposure_ev", 0.0))
    s = arcs.span_deg(nm["arc"]) / eye_span_deg(eyes_x, eye_z, R.pivot[0], R.pivot[2])
    drawn, dinfo = None, None
    if nm.get("drawing"):
        drawn, dinfo, s_d, kept = drawn_views(nm, pic.name, eyes_x, eye_z, mp, dbox, cache_dir)
        if abs(s_d - s) > 1e-9:
            raise RuntimeError(f"the drawings were made for turning {s_d}, the points for {s}")
        say(f"对象“{pic.name}”的 3D 模型：二值全息，{drawn.shape[0]} 个视角的画" + ("和上次生成 ISO 时一样，直接取用" if kept else "画好")
            + f"（{time.time() - t0:.0f} 秒）")
    px, py, d, ycr, amp, info = R.point_cloud(eyes_x, gains, s, about_middle=True, drawn=drawn)
    del R, drawn
    if dinfo is not None:
        info["drawing"] = dinfo
    comp = None
    if nm.get("white_comp"):                         # opt-in: the views' powers compensated for white light
        from ..holo.white_comp import compensate
        centre = (0.5 * (dbox[0] + dbox[1]), 0.5 * (dbox[2] + dbox[3]))

        def comp(a):
            return compensate(a, gains, eyes_x, eye_z, lamp_d, centre)

        amp = comp(amp)
        info["white_comp"] = True
    s_full = white_s_full(pic, eyes_x, eye_z, lamp_d, deg, len(eyes_x), preset, spiral, theta_ref, t_mm, comp=comp)
    lamp_c = turned(np.asarray(lamp_d)[None], deg)[0]
    F = PointsField(px, py, d, ycr, amp, eyes_x, eye_z, lamp_d, s_full, dbox, CELL_MM, pic.bounds(), lamp_c, deg)
    info.update({"s": round(s, 4), "s_full": s_full, "k_mm_per_unit": round(mp.k, 4), "design_box_mm": [round(v, 3) for v in dbox]})
    say(f"对象“{pic.name}”的 3D 模型：{info['points']} 个点，转角放大 {s:.2f} 倍，开始计算")
    return F, info