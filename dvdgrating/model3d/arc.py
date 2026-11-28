"""The camera arc of a model object and where it puts the model on the disc (the arc's axis is the disc's radial
direction).

Model space is glTF's: metres, +Y up, the model's front towards +Z. An arc is
    {"pivot": [x, y, z], "axis": [x, y, z] (unit), "start_deg": t1, "end_deg": t2},  1 <= t2 - t1 <= 90.
The angle t turns about the axis by the right-hand rule; the camera looks from the direction
    c(t) = cos t r0 + sin t (axis x r0),   r0 = the unit part of f = +Z square to the axis (f = +X if that is too short).
On the disc (the design frame: the disc held so that this picture is looked at square-on): Y = the axis (outwards
along the radius), Z = c(t_mid) (towards the person looking), X = Y x Z; the axis is reversed first when it points
down (axis . +Y < 0: the picture is turned half round on the disc so that the model's top is outwards).
A model whose up (+Y) comes out more along X than along Y lies along the track ("laid": an axis across the model,
e.g. its own X): it is looked at by turning the disc a quarter so that the figure stands, the track then running
up-down, and tilting the disc. The frame is the same as for any arc: which end of the track the head is at follows
from the axis's sign. head_side says it: +1 the head on the picture's right, the lamp's side of the track
(viewing.facing_pose "right"), so that the lamp is above the head once the figure stands (the axis -X, 选弧线's 横躺
button); -1 on its left (the axis +X), the lamp then below the feet. The plane
through the pivot with normal c(t_mid) is the disc surface: that layer of the model does not move. The true
hologram can only turn the model about a line along the disc's radius lying in the disc surface (horizontal parallax
only); with this choice of frame every arc is such a turn. The turning angle s is the arc's span over the eyes'
angular span (set by the carrier range and the viewing distance; about 20 degrees at 50 cm with the default range)."""
import math

import numpy as np

MIN_SPAN_DEG, MAX_SPAN_DEG = 1.0, 90.0
TESTED_SPAN_DEG = 40.0             # widest recommended arc (s up to about 3)
BLUR_SPAN_DEG = 60.0


def default(bounds):
    """The arc a model opens with: about the vertical line through the middle of its box, 20 degrees each way
    (s about 3)."""
    lo, hi = (np.asarray(b, dtype=np.float64) for b in bounds)
    return {"pivot": [float(v) for v in 0.5 * (lo + hi)], "axis": [0.0, 1.0, 0.0], "start_deg": -20.0, "end_deg": 20.0}


def _unit(v):
    v = np.asarray(v, dtype=np.float64)
    n = float(np.linalg.norm(v))
    if not np.isfinite(n) or n < 1e-12:
        raise ValueError("a zero vector")
    return v / n


def problems(arc):
    """What is wrong with an arc (Chinese sentences), [] if nothing."""
    out = []
    try:
        p = np.asarray(arc["pivot"], dtype=np.float64)
        a = np.asarray(arc["axis"], dtype=np.float64)
        t1, t2 = float(arc["start_deg"]), float(arc["end_deg"])
    except (KeyError, TypeError, ValueError):
        return ["弧线要有 pivot、axis、start_deg、end_deg"]
    if p.shape != (3,) or a.shape != (3,) or not (np.isfinite(p).all() and np.isfinite(a).all()):
        out.append("弧线的轴心和轴方向要各是三个数")
    elif np.linalg.norm(a) < 1e-9:
        out.append("弧线的轴方向不能是零")
    if not (np.isfinite(t1) and np.isfinite(t2)):
        out.append("弧线的起点和终点要是数")
    elif not (MIN_SPAN_DEG - 1e-9 <= t2 - t1 <= MAX_SPAN_DEG + 1e-9):
        out.append(f"弧线要转 {MIN_SPAN_DEG:g}° 到 {MAX_SPAN_DEG:g}°，现在是 {t2 - t1:g}°")
    return out


def checked(arc):
    """The arc as plain floats (axis made unit), or ValueError with the problems."""
    bad = problems(arc)
    if bad:
        raise ValueError("；".join(bad))
    return {"pivot": [float(v) for v in arc["pivot"]], "axis": [float(v) for v in _unit(arc["axis"])],
            "start_deg": float(arc["start_deg"]), "end_deg": float(arc["end_deg"])}


def reference(axis):
    """r0: the unit part of +Z square to the axis (of +X when +Z is too nearly along it)."""
    a = _unit(axis)
    for f in ((0.0, 0.0, 1.0), (1.0, 0.0, 0.0)):
        f = np.asarray(f)
        r = f - float(f @ a) * a
        if np.linalg.norm(r) >= 1e-3:
            return r / np.linalg.norm(r)
    raise ValueError("no reference direction")                # cannot happen: +Z and +X are not both along a


def camera_dir(arc, t_deg):
    """c(t): the unit direction from the pivot to the camera at angle t."""
    a = _unit(arc["axis"])
    r0 = reference(a)
    t = math.radians(t_deg)
    return math.cos(t) * r0 + math.sin(t) * np.cross(a, r0)


def span_deg(arc):
    return float(arc["end_deg"]) - float(arc["start_deg"])


def mid_deg(arc):
    return 0.5 * (float(arc["start_deg"]) + float(arc["end_deg"]))


def basis(arc):
    """(3, 3) rows X, Y, Z of the design frame in model space (a rotation: X x Y = Z)."""
    a = _unit(arc["axis"])
    z = camera_dir(arc, mid_deg(arc))
    if a[1] < 0:
        a = -a
    x = np.cross(a, z)
    return np.stack([x / np.linalg.norm(x), a, z])


def side_of(B):
    """head_side from a frame (basis rows in model space): 0 when the model's up (+Y) comes out more up the picture than
    across it; else +1 / -1 as it points to the picture's right / left."""
    across, up = float(B[0][1]), float(B[1][1])
    if abs(across) > abs(up) + 1e-9:
        return 1 if across > 0 else -1
    return 0


def head_side(arc):
    """0: the model stands along the radius (looked at by turning the disc); +1 / -1: it lies along the track with its
    head on the picture's right (the lamp's side: the lamp above the head once it stands) / left (see the top)."""
    return side_of(basis(arc))


def laid(arc):
    """True when the arc lays the model along the track (head_side not 0)."""
    return head_side(arc) != 0


def turning_s(arc, eye_span_deg):
    """s: how many times the true turn the model turns while the eye sweeps the views."""
    return span_deg(arc) / float(eye_span_deg)


def notes_for(arc):
    """Warnings about the arc's width (Chinese)."""
    w = span_deg(arc)
    if w > BLUR_SPAN_DEG:
        return [f"弧线转 {w:g}°：超过 {BLUR_SPAN_DEG:g}°，离轴远的地方越来越糊，深度也越来越不准，超出推荐范围"]
    if w > TESTED_SPAN_DEG + 0.5:
        return [f"弧线转 {w:g}°：推荐不超过 {TESTED_SPAN_DEG:g}°"]
    return []
