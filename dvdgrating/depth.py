"""Stereo depth against sharpness of an object made of several frames: the numbers the program shows.

Neighbouring frames show the scene from slightly different sides. Whatever still moves from one frame to the
next after the convergence shift is seen twice over:

  * an eye sees a few frames at once (a carrier's colours fan out over about as much of u as lies between the
    eyes), so their contours lie that far apart: smear;
  * the two eyes see frames some steps apart, so they see that part of the picture in different places:
    disparity, which is what makes it stand in front of or behind the disc.

Both are the same residual shift per frame step, times a number of frames. The convergence shift only chooses
which part of the picture has none (lies on the disc surface, sharp); taking the frames from a narrower range
of the source, or spreading the carriers wider, shrinks both together.

report() measures the residual in three horizontal bands of the picture (importer.REGIONS) and takes the two
numbers of frames from the viewing model (white LED, the object's own carriers and shares, picture centre).
Model only.
"""
import numpy as np

from . import frames, importer, presets
from .viewing import Response

EYE_SEP_MM = 65.0
BANDS = ("top", "middle", "bottom")


def _mix(pic, frame_of, n_frames, response, u_from, u_to, steps=121):
    """Over the eye positions u_from .. u_to (weighted with the luminance of white): the share of the luminance
    that comes from the strongest frame, and how many frame steps the rest lies from it on average."""
    white = np.array([pic.gains[v] * pic.turn_counts[v] / sum(pic.turn_counts) for v in range(pic.n_views)])
    index = np.arange(n_frames)
    total = top_sum = away_sum = 0.0
    for u in np.linspace(u_from, u_to, steps):
        off = float(response.luminance(pic.off_byte, u))
        per_frame = np.zeros(n_frames)
        lum = (1.0 - white.sum()) * off
        for v, c in enumerate(pic.carriers):
            y = float(response.luminance(c, u))
            per_frame[frame_of[v]] += white[v] * abs(y - off)
            lum += white[v] * y
        if per_frame.sum() <= 0:
            continue
        w = per_frame / per_frame.sum()
        k = int(np.argmax(w))
        total += lum
        top_sum += lum * w[k]
        away_sum += lum * float((w * np.abs(index - k)).sum())
    return (top_sum / total, away_sum / total) if total else (1.0, 0.0)


def report(obj, pic, note, response=None):
    """Numbers for one object: obj as project.resolved() gives it (absolute paths), pic and note from its build.

    Returns {"available": False, "reason": ...} for objects without a sequence of frames, else
      frames, shift_mm (first to last, as the object applies it), eye_distance_mm,
      frames_between_eyes, top_share, frames_mixed (see _mix),
      bands: [{"region", "rows", "travel_mm", "residual_mm", "per_step_mm", "per_step_arcmin", "smear_mm",
               "smear_arcmin", "disparity_mm", "depth_mm", "at_limit"}, ...]
    travel: how far the band moves from the first frame to the last; residual: what the shift leaves of it;
    per step: the residual between neighbouring frames, which is how far apart the contours of two frames
    lie that an eye sees together (in arc minutes as seen from eye_distance_mm; an eye resolves about one);
    smear = |per step| x frames_mixed, the average over everything the eye sees; disparity = |per step| x
    frames_between_eyes; depth: how far from the disc surface that disparity puts the band (small-angle value)."""
    specs = obj.get("frames") if obj.get("preset") in ("animation", "color") else None
    if not isinstance(specs, list) or len(specs) < 2:
        return {"available": False, "reason": "frames"}
    n = len(specs)
    design = note.get("design") or {}
    place = presets.Place(obj).as_drawn()
    shifts = frames.spread_shifts(obj.get("converge"), n)
    applied = float(shifts[-1] - shifts[0]) if shifts else 0.0
    nv = pic.n_views
    frame_of = [v * n // nv for v in range(nv)]                # as the presets hand the frames to the carriers
    carriers = list(pic.carriers) + [pic.off_byte]
    try:
        if response is None:
            raise KeyError
        for c in carriers:
            response.luminance(c, 0.3)
    except KeyError:
        response = Response(carriers, "led", 0.01)
    eye_mm = float(design.get("eye_distance_mm", 500.0))
    u_views = [float(u) for u in design.get("u_views", [])]
    if obj.get("preset") == "color":
        trios = [float(u) for u in design.get("u_trios", [design.get("u_left"), design.get("u_right")]) if u is not None]
        u_from, u_to = (min(trios), max(trios)) if trios else (min(u_views), max(u_views))
        between = float(frame_of[min(3, nv - 1)] - frame_of[0])  # neighbouring trios go to the two eyes
    else:
        u_from, u_to = min(u_views), max(u_views)
        centre, du = float(design.get("u_cyclopean", 0.5 * (u_from + u_to))), EYE_SEP_MM / eye_mm
        order = np.argsort(u_views)
        at = lambda u: float(np.interp(u, np.array(u_views)[order], np.arange(len(u_views))[order]))   # noqa: E731
        between = abs(at(centre + du / 2) - at(centre - du / 2))
    top_share, mixed = _mix(pic, frame_of, n, response, u_from, u_to)
    small = importer.first_and_last(specs, place.size, obj.get("crop"))
    bands = []
    for region in BANDS:
        rows = importer.REGIONS[region]
        # searched over as far as the automatic convergence on that region searches, so that the region an
        # object is converged on shows no residual
        travel, at_limit = importer.band_travel(small, rows, place.size, None if region == "top" else importer.WIDE_REACH)
        residual = travel + applied
        step = residual / (n - 1)
        smear = abs(step) * mixed
        disparity = abs(step) * between
        bands.append({"region": region, "rows": [float(r) for r in rows], "travel_mm": float(travel), "residual_mm": float(residual),
                      "per_step_mm": float(step), "per_step_arcmin": float(np.degrees(np.arctan(abs(step) / eye_mm)) * 60.0),
                      "smear_mm": float(smear),
                      "smear_arcmin": float(np.degrees(np.arctan(smear / eye_mm)) * 60.0),
                      "disparity_mm": float(disparity), "depth_mm": float(disparity * eye_mm / EYE_SEP_MM), "at_limit": bool(at_limit)})
    return {"available": True, "frames": n, "shift_mm": applied, "eye_distance_mm": eye_mm, "frames_between_eyes": float(between),
            "top_share": float(top_share), "frames_mixed": float(mixed), "bands": bands}
