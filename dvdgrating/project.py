"""Project files: one disc as a list of objects, each a preset applied to some images.

A project is a JSON file (*.ddstudio.json; *.holo.json is still read); paths in it are relative to the file. Version 1:

    {"version": 1,
     "calibration": "auto",
     "objects": [
       {"slot": 12, "preset": "animation", "frames": ["head/0.png", ...], "converge": {"mm_per_frame": 0.3}},
       {"slot": 6,  "preset": "color",     "frames": ["c/0.png", ...], "mask_edges": true},
       {"slot": 9,  "preset": "flip",      "a": "closed.png", "b": "open.png",
        "tint": {"view": 2, "mask": "iris.png", "color": "from_image"}},
       {"slot": 3,  "preset": "stereo",    "left": "L.png", "right": "R.png"}]}

"calibration": "auto" (the newest calibration in DiscImageStudio's user presets), the path of a *.discproj, a
preset id, or the numbers themselves: {"inner_mm": ..., "outer_mm": ..., "total_sectors": ..., "pitch_linear":
..., "pitch_quadratic": ..., "pitch_cubic": ..., "source": "where they are from"}.

Every object: "slot" (12, 3, 6 or 9 o'clock) or "center_mm": [x, y] (anywhere; experimental), "preset" and its
images (see presets.py), and optionally "name", "size_mm" (any size: what lies outside the recordable ring is not
written), "rotation" (90, 180 or 270: the picture turned counter-clockwise on the disc, designed for the place
it has once the disc is turned until it is upright) or "arrow_deg" (any angle: the direction from the picture to
the viewer, counter-clockwise from 3 o'clock, the picture's bottom edge facing it; 270 is upright; with it
"size_mm" is the picture's own width and height; see presets.Place), "cell_mm", "crop" [left, top, right, bottom as fractions
of the image], "converge" (mm per frame, or {"shift_mm": [...]}), "mask_edges", "sampling" ("cells" or
"source", see frames.py), "brightness", "tint" (without "mask": the coloured part of that view's own picture,
frames.local_colour; the importer adds it with "auto": true), "design" {"u_cyclopean": ...}. Instead of a preset an object
may list its "views": [{"image": ..., "u": ..., "nm": ...}, ...] or with an explicit "carrier" ("0x92", "12.02T").

Experimental, for test discs: "periods" gives an animation or colour object its own
carrier periods at its centre, a list or {"from": 20.4, "to": 7.5, "spacing": "geometric" | "equal_u"}; periods
outside 8T .. 17.24T also need "untested_periods": true; a colour object with "periods" may say at which
wavelength an eye sees a trio's green carrier ("green_nm", default 535). "drawn_for": 6 on an object at slot 3 designs and draws
it for 6 o'clock and lays it on its side at 3: turn the disc a quarter turn and it is an upright 6 o'clock picture.

The same project file, the same images and the same calibration give the same ISO, byte for byte.

    load / save / validate / build / preview / export / check
"""
import copy
import glob
import hashlib
import json
import os
import re
import time

import numpy as np

from . import frames, presets, strings
from .export import calibration_is_stale, describe_calibration, export_layout, file_sha256
from .geometry import DiscPreset, Spiral, resolve_preset
from .multiview import DiscLayout
from .presets import Place, ProjectError

VERSION = 1
EXTENSION = ".ddstudio.json"                      # the program is Disc Diffraction Studio
OLD_EXTENSION = ".holo.json"                      # an older extension: still read
EXTENSIONS = (EXTENSION, OLD_EXTENSION)


def is_project_file(path):
    return str(path).lower().endswith(EXTENSIONS)


def stem(path):
    """A project file's name without its extension (either kind)."""
    name = os.path.basename(path)
    for ext in EXTENSIONS:
        if name.lower().endswith(ext):
            return name[:-len(ext)]
    return os.path.splitext(name)[0]
NOMINAL_RADII = (24.0, 58.0)                      # recordable area when no calibration is at hand
EDGE_MARGIN_MM = 0.5                              # kept free inside the outer radius
MIN_U_STEP = 0.0325                               # the closest neighbouring views that have been on a real disc
FACING_SNAP_DEG = 3.0                             # the arrow snaps to the best direction within this
FILLER_LINE_T = 32.0 / 3                          # the filler 0xA5 has a weak line at 10.67T
LEVELS = ("error", "experimental", "hint")
_IMAGE_KEYS = ("left", "right", "a", "b", "image", "depth")


class Project:
    """A loaded project: `data` is the JSON content, `base` the folder its paths are relative to."""

    def __init__(self, data=None, path=None):
        self.data = {"version": VERSION, "calibration": "auto", "objects": []} if data is None else data
        self.path = os.path.abspath(path) if path else None
        self.base = os.path.dirname(self.path) if self.path else os.getcwd()

    @property
    def objects(self):
        return self.data.setdefault("objects", [])

    def names(self):
        """Names of the objects: their "name", or A, B, C ... by position."""
        return [str(o.get("name") or _letter(k)) for k, o in enumerate(self.objects)]

    def resolved(self, index):
        """Object `index` with its image paths made absolute and frame patterns written out. The project's own
        picture adjustment ("adjust", applied to every object before the object's) comes along as "adjust_all"."""
        out = _resolve(self.objects[index], self.base)
        if self.data.get("adjust"):
            out["adjust_all"] = copy.deepcopy(self.data["adjust"])
        return out

    def materials(self):
        """Absolute paths of every image the project names, in order, without repeats."""
        out = []
        for k in range(len(self.objects)):
            try:
                specs = presets.material_specs(self.resolved(k))
            except ProjectError:
                continue
            for s in specs:
                p = frames.spec_path(s)
                if p not in out:
                    out.append(p)
        return out


def _letter(k):
    return chr(ord("A") + k) if k < 26 else f"O{k + 1}"


def _natural(text):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", text)]


def _abs(spec, base):
    if isinstance(spec, dict):
        return {**spec, "file": _abs(spec["file"], base)}
    path, index = frames.split_spec(spec)
    path = os.path.normpath(path if os.path.isabs(path) else os.path.join(base, path))
    return path if index is None else f"{path}[{index}]"


def expand_frames(entry, base, count=None):
    """"frames" of an object: a list of images, or a pattern such as "head/*.png" (sorted the natural way,
    2 before 10). `count` picks that many, evenly spread, the first and the last included."""
    if isinstance(entry, str):
        pattern = entry if os.path.isabs(entry) else os.path.join(base, entry)
        found = sorted(glob.glob(pattern), key=lambda p: _natural(os.path.basename(p)))
        if not found:
            raise ProjectError(f"no image matches {entry!r}")
        entry = found
    entry = [_abs(s, base) for s in entry]
    if count and count != len(entry):
        if count > len(entry) or count < 1:
            raise ProjectError(f"count {count}: there are {len(entry)} frames")
        picks = [0] if count == 1 else [int(round(k * (len(entry) - 1) / (count - 1))) for k in range(count)]
        entry = [entry[k] for k in picks]
    return entry


def _resolve(obj, base):
    out = copy.deepcopy(obj)
    for key in _IMAGE_KEYS:
        if key in out:
            out[key] = _abs(out[key], base)
    if "frames" in out:
        out["frames"] = expand_frames(out["frames"], base, out.get("count"))
    if isinstance(out.get("tint"), dict) and "mask" in out["tint"]:
        out["tint"]["mask"] = _abs(out["tint"]["mask"], base)
    for v in out.get("views", []):
        if "image" in v:
            v["image"] = _abs(v["image"], base)
    return out


# ---------------------------------------------------------------- files
def load(path):
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not isinstance(data.get("objects", []), list):
        raise ProjectError(f"{path}: not a project file (an object with a list \"objects\" is expected)")
    if data.get("version", VERSION) != VERSION:
        raise ProjectError(f"{path}: project version {data.get('version')!r}, this program reads version {VERSION}")
    return Project(data, path)


def save(project, path=None):
    path = path or project.path
    if not path:
        raise ProjectError("the project has no file name yet")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(project.data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)
    project.path = os.path.abspath(path)
    project.base = os.path.dirname(project.path)
    return project.path


# ---------------------------------------------------------------- calibration
def calibration(project):
    """(DiscPreset, where it comes from as text, True if DiscImageStudio holds a different newer one)."""
    c = project.data.get("calibration", "auto")
    if isinstance(c, dict):
        try:
            preset = DiscPreset(str(c.get("id", "project")), float(c["inner_mm"]), float(c["outer_mm"]), int(c["total_sectors"]),
                                pitch_linear=float(c.get("pitch_linear", 0.0)), pitch_quadratic=float(c.get("pitch_quadratic", 0.0)),
                                pitch_cubic=float(c.get("pitch_cubic", 0.0)))
        except (KeyError, TypeError, ValueError) as e:
            raise ProjectError(f"calibration: inner_mm, outer_mm and total_sectors are needed ({e})") from None
        text = "工程文件里写明的数值" + (f"（{c['source']}）" if c.get("source") else "")
        return preset, text, calibration_is_stale(preset)
    name = str(c)
    if name.lower().endswith(".discproj") and not os.path.isabs(name):
        name = os.path.join(project.base, name)
    try:
        preset = resolve_preset(name)
    except (KeyError, OSError, ValueError) as e:
        raise ProjectError(f"calibration {c!r}: {e}") from None
    return preset, describe_calibration(preset, name), calibration_is_stale(preset)


def calibration_lines(preset, text, stale):
    """What to show the user before an export: where the calibration is from and its six numbers."""
    lines = [f"标定：{text}",
             f"  内径 {preset.inner_mm!r} mm，外径 {preset.outer_mm!r} mm，{preset.total_sectors} 扇区",
             f"  轨距系数 {preset.pitch_linear!r}、{preset.pitch_quadratic!r}、{preset.pitch_cubic!r}"]
    if stale:
        lines.append("  注意：DiscImageStudio 里有一份与此不同的更新标定。用错标定，画面会被旋转并斜切。")
    return lines


# ---------------------------------------------------------------- validation
def _issue(level, obj, code, message):
    return {"level": level, "object": obj, "code": code, "message": message}


def _carrier_plan(obj, place):
    """Carriers an object will use, without touching its images: [(what, byte value or period in channel
    bits, u where it shows 550 nm), ...] for the views, then for the tint carriers."""
    plan = []
    if "views" in obj:
        for k, v in enumerate(obj["views"]):
            c = presets.parse_carrier(v["carrier"]) if "carrier" in v else presets.period_for(float(v["u"]), float(v.get("nm", 550.0)))
            plan.append((f"视图 {k + 1}", c, float(v["u"]) if "u" in v else presets.carrier_u(c)))
    else:
        preset = obj.get("preset")
        n_frames = len(obj["frames"]) if isinstance(obj.get("frames"), list) else 0
        if preset == "animation" and obj.get("periods") is not None:
            for k, p in enumerate(presets.animation_periods(obj, n_frames)):
                plan.append((f"视图 {k + 1}", p, presets.u_for(p)))
        elif preset == "animation" and isinstance(obj.get("frames"), list) and len(obj["frames"]) != 2:
            steps_mm, _ = presets.animation_eye_mm(obj, place)
            for k, u in enumerate(presets.animation_u(len(obj["frames"]), steps_mm)):
                plan.append((f"视图 {k + 1}", presets.period_for(u), u))
        elif preset == "color":
            for k, p in enumerate(presets.color_plan(obj, n_frames)[0]):
                plan.append((f"视图 {k + 1}", p, presets.u_for(p)))
        elif preset == "colorflip":
            for k, p in enumerate(presets.colorflip_plan()[0]):
                plan.append((f"视图 {k + 1}", p, presets.u_for(p)))
        elif preset == "single" and not place.sideways:
            plan.append(("视图 1", 0x92, presets.U_BYTE[0x92]))
        elif preset == "stereo" and presets.stereo_eye_mm(obj, place) is not None:
            for k, u in enumerate(presets.animation_u(2, presets.stereo_eye_mm(obj, place))):
                plan.append((f"视图 {k + 1}", presets.period_for(u), u))
        else:
            plan += [("视图 1", 0x92, presets.U_BYTE[0x92]), ("视图 2", 0xB9, presets.U_BYTE[0xB9])]
    n_views = len(plan)
    t = obj.get("tint")
    if isinstance(t, dict):
        view = int(t.get("view", n_views)) - 1
        own = plan[view][1] if 0 <= view < n_views else None
        if isinstance(own, int):
            u = presets.U_BYTE[own]
            color = t.get("color", "from_image")
            if color == "from_image":
                periods = [presets.period_for(u, presets.TINT_NM[0]), presets.period_for(u, presets.TINT_NM[2])]
            elif isinstance(color, dict) and "carriers" in color:
                periods = [presets.parse_carrier(c) for c in color["carriers"]]
            elif isinstance(color, dict) and "nm" in color:
                periods = [presets.period_for(u, float(nm)) for nm in color["nm"]]
            else:
                periods = []
            plan += [(f"上色载波 {k + 1}", p, None) for k, p in enumerate(periods)]
    return plan, n_views


def validate(project, preset=None, hints=True):
    """Problems of a project as a list of {"level", "object", "code", "message"}; level is "error" (it cannot be
    exported), "experimental" (it can, but nothing like it has been on a real disc) or "hint".
    preset: the calibration, for the recordable radii (default: the project's, or nominal radii)."""
    issues = []
    if preset is None:
        try:
            preset = calibration(project)[0]
        except ProjectError as e:
            issues.append(_issue("error", None, "calibration", str(e)))
    r_in, r_out = (preset.inner_mm, preset.outer_mm) if preset is not None else NOMINAL_RADII
    if not project.objects:
        issues.append(_issue("error", None, "empty", "工程里还没有对象。"))
    if project.data.get("adjust") is not None:
        from .adjust import AdjustError, normalise
        try:
            normalise(project.data["adjust"])
        except AdjustError as e:
            issues.append(_issue("error", None, "adjust", f"全部图的调色：{e}"))
    places = []
    for k, (name, raw) in enumerate(zip(project.names(), project.objects)):
        try:
            obj = project.resolved(k)
            place = Place(obj)
        except ProjectError as e:
            issues.append(_issue("error", name, "object", str(e)))
            places.append(None)
            continue
        places.append(place)
        issues += _validate_object(name, obj, place, r_in, r_out, hints)
    for a in range(len(places)):
        for b in range(a + 1, len(places)):
            if places[a] is None or places[b] is None:
                continue
            if places[a].overlaps(places[b]):            # the turned rectangles, not the boxes around them
                issues.append(_issue("error", project.names()[b], "overlap",
                                     f"与对象 {project.names()[a]} 重叠。"))
    names = project.names()
    for n in sorted({n for n in names if names.count(n) > 1}):
        issues.append(_issue("error", n, "name", f"有 {names.count(n)} 个对象都叫 {n}。"))
    return issues


def _validate_object(name, obj, place, r_in, r_out, hints):
    out = []

    def add(level, code, message):
        out.append(_issue(level, name, code, message))

    preset = obj.get("preset")
    if "views" not in obj and preset not in presets.PRESETS:
        add("error", "preset", f"不认识的预设 {preset!r}（可用：{'、'.join(presets.PRESETS)}，或直接写 views）。")
        return out
    if place.nx < 8 or place.ny < 8:
        add("error", "size", f"尺寸 {place.size[0]:g} × {place.size[1]:g} mm 太小。")
        return out
    # --- material ---
    try:
        specs = presets.material_specs(obj)
    except ProjectError as e:
        add("error", "material", str(e))
        return out
    missing = [os.path.basename(frames.spec_path(s)) for s in specs if not os.path.exists(frames.spec_path(s))]
    if missing:
        add("error", "material", "找不到素材：" + "、".join(missing))
    n_frames = len(obj["frames"]) if isinstance(obj.get("frames"), list) else None
    own_periods = preset in ("animation", "color") and obj.get("periods") is not None
    if preset == "animation" and not own_periods and n_frames not in presets.ANIMATION_STEPS:
        add("error", "frames", f"黑白动画要 2 到 {max(presets.ANIMATION_STEPS)} 帧，现在是 {n_frames} 帧。")
        return out
    if preset == "animation" and own_periods and (n_frames or 0) < 2:
        add("error", "frames", "黑白动画至少要 2 帧。")
        return out
    if preset == "color":
        # any number of frames up to the carriers, spread evenly over them
        try:
            most = presets.colour_carriers(obj, n_frames or 0)
        except ProjectError as e:
            add("error", "frames", str(e))
            return out
        if not 1 <= (n_frames or 0) <= most:
            add("error", "frames", f"彩色动画要 1 到 {most} 帧，现在是 {n_frames} 帧。")
            return out
    # --- the viewing distance an animation is designed for (only when the object asks for one) ---
    if obj.get("eye_distance_mm") is not None:
        try:
            eye_mm = presets.eye_distance_of(obj)
        except ProjectError as e:
            add("error", "distance", str(e))
            return out
        if preset == "animation" and (own_periods or n_frames != 2) and abs(eye_mm - presets.EYE_DISTANCE_MM) > 1e-9:
            add("experimental", "distance", f"按 {eye_mm / 10:g} cm 的观看距离设计的黑白动画没有上过实盘（上过的都按 50 cm 设计）。")
            if place.sideways and not own_periods and n_frames in presets.ANIMATION_STEPS:
                fit = presets.animation_fit(n_frames, eye_mm)
                if not fit["fits"]:
                    most = (f"最多 {fit['max_frames']} 帧，或者" if fit["max_frames"] else "")
                    add("hint", "distance",
                        f"按 {eye_mm / 10:g} cm 看，{n_frames} 帧在试过的范围里排不下：两只眼会差约 {fit['frames_apart']:.1f} 帧"
                        f"（设计是 {fit['designed_apart']} 帧），两只眼都看得到画面的角度变小，转到头时跳得更厉害。"
                        f"这么近看，{most}按 {np.ceil(fit['min_distance_mm'] / 10):.0f} cm 以上设计。")
        if preset == "stereo" and place.sideways and abs(eye_mm - presets.EYE_DISTANCE_MM) > 1e-9:
            add("experimental", "distance", f"按 {eye_mm / 10:g} cm 的观看距离设计的立体没有上过实盘（上过的都按 50 cm 设计）。")
            fit = presets.animation_fit(2, eye_mm)
            if not fit["fits"]:
                add("hint", "distance",
                    f"按 {eye_mm / 10:g} cm 看，立体的两张图在试过的周期范围里排不下，两只眼不能同时看到各自那一张。"
                    f"按 {np.ceil(fit['min_distance_mm'] / 10):.0f} cm 以上设计。")
    if preset == "color" and not place.sideways:
        add("error", "place", presets.COLOR_NEEDS_TURN)
    if preset == "colorflip" and place.sideways:
        add("error", "colorflip-place", presets.COLORFLIP_NEEDS_TILT)
    if "views" in obj and not all(("carrier" in v or "u" in v) and "image" in v for v in obj["views"]):
        add("error", "views", "views 里每个视图都要有 image，以及 carrier 或 u。")
        return out
    # --- picture adjustments (the project's layer is checked once, in validate) ---
    from .adjust import AdjustError, normalise
    layers = []
    for key in ("adjust_all", "adjust"):
        try:
            layers.append(normalise(obj.get(key)))
        except AdjustError as e:
            if key == "adjust":                            # the project's layer is reported once, by validate
                add("error", "adjust", str(e))
    if any(layers) and obj.get("sampling") == "source":
        add("error", "adjust", "调色只能用于按格子取样（sampling: cells）的对象；这个对象用的是原分辨率取样。")
    # --- place ---
    lo, hi = place.radii()
    fit = presets.fit_report(obj, r_in, r_out - EDGE_MARGIN_MM)
    if not fit["inside_share"]:
        add("error", "area", f"整个对象都在可记录区域之外：它占半径 {lo:.2f} 到 {hi:.2f} mm，可用的是 {r_in:.2f} 到 {r_out - EDGE_MARGIN_MM:.2f} mm。")
        return out
    if lo < r_in or hi > r_out - EDGE_MARGIN_MM:
        add("hint", "area", f"有 {max(1, round(100 * (1 - fit['inside_share']))):.0f}% 的面积在可记录区域（半径 {r_in:.2f} 到 "
                            f"{r_out - EDGE_MARGIN_MM:.2f} mm）之外，那部分不写。")
    face = presets.facing_report(obj)
    if face is not None and face["delta_deg"] > FACING_SNAP_DEG:
        clock = {12: "12", 6: "6", 3: "3", 9: "9"}[face["aim_slot"]]
        best = {12: "指向盘心", 6: "背向盘心"}.get(face["aim_slot"], "沿圆周")
        if face["sideways"]:
            cost = f"两眼的差别（立体、换帧）剩约 {100 * face['eyes_share']:.0f}%"
        else:
            cost = f"两只眼睛的 u 差 {face['eyes_du']:.3f}（黑白两帧切换的两帧相差 0.129），切换时一只眼先换"
        # the arrow that suits the effect: one that keeps this way of looking, unless the
        # effect needs the other one (a stereo pair told to turn along the circle would lose its depth)
        need = presets.needed_view(preset)
        if need is not None and need != ("turn" if face["sideways"] else "tilt"):
            arrow = presets.arrow_for(preset, place.centre, face["arrow_deg"])
            fix = (f"{presets.EFFECT_WORDS[preset]}要{presets.VIEW_WORDS[need]}着看：箭头转到 {arrow:.0f}°"
                   f"（{presets.arrow_name(place.centre, arrow) or '斜着'}）。")
        else:
            fix = f"箭头转到 {face['best_arrow_deg']:.0f}°（{best}）就没有这些损失。"
        add("hint", "facing", f"看时把盘转到箭头朝着自己，这幅图离 {clock} 点钟线偏 {face['delta_deg']:.0f}°：{cost}；"
                              f"单字节载波（立体、黑白两帧切换、单张）中心的颜色从 550 nm 变成约 {face['centre_nm']:.0f} nm。{fix}")
    if preset in ("stereo", "chart") and not place.sideways:
        add("hint", "place", "现在这个观看方向只能上下俯仰着看，两只眼睛看到的一样，没有立体感。"
                             "要立体，把箭头转到“指向盘心”或“背向盘心”。")
    if preset == "flip" and place.sideways:
        add("hint", "flip-place", "现在这个观看方向是左右转着看，两幅图会分给左右眼，俯仰盘面不会切换。"
                                  "要黑白两帧切换，把箭头转到“沿圆周”。")
    odd = []
    if not place.snapped:
        odd.append("位置不在 12 / 3 / 6 / 9 点钟")
    if tuple(round(s, 6) for s in place.as_drawn().size) != presets.SIZE:
        odd.append(f"尺寸不是 {presets.SIZE[0]:g} × {presets.SIZE[1]:g} mm")
    if abs(float(np.hypot(*place.centre)) - presets.RADIUS) > 1e-6:
        odd.append(f"中心离盘心不是 {presets.RADIUS:g} mm")
    if odd:
        add("experimental", "place", "，".join(odd) + "。没有上过实盘，要花一张盘去试。")
    # --- carriers ---
    try:
        plan, n_views = _carrier_plan(obj, place)
    except (ProjectError, KeyError, TypeError, ValueError) as e:
        add("error", "carrier", str(e))
        return out
    strings_used = [(what, c) for what, c, _ in plan if not isinstance(c, int)]
    lo, hi = presets.PERIOD_WRITABLE
    untested = []
    for what, p in strings_used:
        if presets.PERIOD_MIN - 1e-9 <= p <= presets.PERIOD_MAX + 1e-9:
            continue
        if obj.get("untested_periods") and lo - 1e-9 <= p <= hi + 1e-9:
            untested.append(f"{what} {p:.2f}T")
        elif obj.get("untested_periods"):
            add("error", "period", f"{what}的载波周期是 {p:.2f}T，不在写得出来的 {lo:g}T 到 {hi:g}T 之间。")
        else:
            add("error", "period", f"{what}的载波周期是 {p:.2f}T，不在 {presets.PERIOD_MIN:g}T 到 {presets.PERIOD_MAX:g}T 之间"
                                    "（这个范围以外的字节串没有验证过）。")
    if untested:
        add("experimental", "period", "、".join(untested) + f" 在上过实盘的 {presets.PERIOD_MIN:g}T 到 {presets.PERIOD_MAX:g}T 之外："
            "长于 16T 的越来越暗并带重影，短于 8T 的会被填充字节的光盖住。")
    if own_periods:
        add("experimental", "periods", "自定的载波周期只上过一张实盘（周期极限测试盘：20.4T 到 7.5T 的 8 帧动画和 20.4T 到 8T 的 9 载波彩色，"
            "都能出画面，与标准范围相比差别不大）。")
    # --- how far it reaches from the clock line it is designed for ---
    periods = [p for _, p in strings_used]
    if periods:
        fit = presets.fit_report(obj, r_in, r_out - EDGE_MARGIN_MM, periods)
        need, top = fit["needed_T"][1], presets.PERIOD_WRITABLE[1]
        if fit["clamped_longest"] > 0:
            text = (f"画面离它的中线最远 {fit['half_angle_deg']:.0f}°。{_share(fit['clamped_longest'])}的面积上，最长的载波要比 {top:g}T 还长，"
                    f"写不出来，停在 {top:g}T")
            if fit["clamped_all"] > 0:
                text += f"；其中{_share(fit['clamped_all'])}连最短的载波也到了头"
            add("experimental", "reach", text + "。那里的颜色和帧会往边上漂，像一道彩虹。")
        elif need > presets.PERIOD_MAX + 0.05 and max(periods) <= presets.PERIOD_MAX + 1e-9:
            add("experimental", "reach", f"画面离它的中线最远 {fit['half_angle_deg']:.0f}°，边上最长的载波要拉到 {need:.1f}T（中线上是 {max(periods):.2f}T）。"
                                         f"超过 {presets.PERIOD_MAX:g}T 的只在周期极限测试盘上出过一次：越长越暗并带重影。")
    elif fit.get("half_angle_deg", 0) > 25:
        add("hint", "reach", f"画面离它的中线最远 {fit['half_angle_deg']:.0f}°。这个预设用单字节载波，周期不随位置补偿："
                             "离中线越远颜色越偏蓝，约 45° 以外就看不到了。")
    if place.free:
        add("experimental", "turned", f"按任意角度（逆时针 {place.turn_deg:.1f}°）放置的画法没有上过实盘：格子按角度重新取样，"
                                      "转过的矩形四角之外让给别的对象。")
        if obj.get("interleave", "cells" if preset == "chart" else "tracks") != "tracks":
            add("error", "turned", "按小格交错的对象（诊断图）只能转整 90°。")
    elif place.quarter and place.drawn_for is None:
        add("experimental", "turned", f"转了 {place.quarter * 90}° 放置的画法只在钟点位置上过一张实盘（周期极限测试盘）。")
    elif place.quarter:
        add("experimental", "turned", f"横躺画法（按 {place.drawn_for} 点钟设计，放在 {place.slot} 点钟）只上过一张实盘（周期极限测试盘，转过来是端正的）。")
    interleave = obj.get("interleave", "cells" if preset == "chart" else "tracks")
    if strings_used and int(obj.get("off_byte", 0xA5)) != 0xA5:
        add("error", "filler", "用了字节串载波，填充字节必须是 0xA5。")
    if interleave == "cells" and (strings_used or n_views > 4 or obj.get("tint")):
        add("error", "interleave", "按小格交错只能用单字节载波、最多 4 个视图，不能上色。")
    if isinstance(obj.get("tint"), dict):
        view = int(obj["tint"].get("view", n_views)) - 1
        if not 0 <= view < n_views:
            add("error", "tint", f"tint.view 要在 1 到 {n_views} 之间。")
        elif not isinstance(plan[view][1], int):
            add("error", "tint", "上色的那个视图必须用单字节载波（立体、黑白两帧切换、单张图或两帧的黑白动画）。")
    if preset == "animation" and n_frames not in (2, 8):
        add("experimental", "frames", f"{n_frames} 帧的黑白动画没有上过实盘（上过的是 2 帧和 8 帧）。")
    if preset == "single":
        add("experimental", "preset", "单张图预设没有单独上过实盘；机制与立体、黑白两帧切换相同。")
    if preset == "color" and n_frames == 2:
        add("experimental", "frames", "彩色动画预设用 2 张图（左右眼各一张）的用法没有上过实盘（上过的是 6 张）。")
    if preset == "colorflip":
        add("experimental", "preset", "彩色两帧切换没有上过实盘：彩色只在左右转着看的方向上刻过。")
    us = [u for _, _, u in plan[:n_views] if u is not None]
    steps = [abs(b - a) for a, b in zip(us, us[1:])]
    if steps and min(steps) < MIN_U_STEP - 1e-9:
        add("experimental", "spacing", f"相邻两个视图的 u 只差 {min(steps):.4f}，小于上过实盘的 {MIN_U_STEP:g}。")
    if not hints:
        return out
    # --- hints ---
    if n_views > 2:
        white = 0.35 if preset in ("color", "colorflip") else _white_estimate(n_views)       # colour: the viewing model's value, with its white balance
        add("hint", "brightness", f"{n_views} 个视图分摊盘面，白场大约是两视图立体图的 {white:.2f} 倍（模型值）。")
    if preset in ("color", "colorflip"):
        add("hint", "colour", "颜色只在设计角度附近正确：偏离约 0.6° 整幅就偏色（模型值）。")
    if obj.get("tint"):
        add("hint", "colour", "上色区域的颜色只在该视图呈黄绿色的角度附近约 ±0.5° 内正确（模型值）。")
    near = [what for what, p in strings_used if abs(p / FILLER_LINE_T - 1) < 0.01]
    if near:
        add("hint", "filler-line", "、".join(near) + " 的载波周期落在 10.67T 附近，与填充字节的弱谱线重合，这个视图的底光最高。")
    if us:
        d_u = 0.5 * (min(us) + max(us)) if place.sideways or len(us) == 1 else us[-1]
        design = {"lamp_side": place.lamp_side, "eye_distance_mm": 500.0, "u_cyclopean": d_u}
        if preset == "animation" and (own_periods or n_frames != 2):
            _, pose_mm = presets.animation_eye_mm(obj, place)
            if pose_mm is not None:
                design["eye_distance_mm"] = pose_mm
        if preset == "stereo" and presets.stereo_eye_mm(obj, place) is not None:
            design["eye_distance_mm"] = presets.stereo_eye_mm(obj, place)
        if preset == "color":
            u_l, u_r = presets.color_plan(obj, n_frames or 0)[1][-2:]
            design.update(u_cyclopean=0.5 * (u_l + u_r), eye_distance_mm=65.0 / (u_r - u_l))
        if preset == "colorflip":
            design["u_cyclopean"] = presets.colorflip_plan()[1][1]
        if isinstance(obj.get("design"), dict):
            design.update(obj["design"])
        angle = presets.lamp_angle(place.as_drawn(), design)
        where = "视线右侧、与盘心同高" if place.sideways else "视线正上方"
        move = "左右慢转盘面" if place.sideways else "俯仰盘面"
        first = ""
        if place.turned:
            to = f"这幅图到 {place.drawn_for} 点钟" if place.drawn_for else "让箭头朝着自己"
            first = f"先把盘在自己的平面内{presets.turn_words(place.turn_deg)}（{to}），"
        add("hint", "viewing", f"怎么看：{first}灯在{where}约 {angle:.0f}°，眼睛离盘约 {design['eye_distance_mm'] / 10:.0f} cm，{move}。")
    return out


def _share(x):
    """A share of an area in words: "约 12% " or "不到 1% "."""
    return "不到 1% " if x < 0.01 else f"约 {100 * x:.0f}% "


def _white_estimate(n_views):
    """White of an object with n equal views relative to a two-view stereo picture. Each view gets 2 / n of the
    turns it would have there; the neighbours that show at the same time give some of it back. Only the value
    for 8 views (0.44) is the viewing model's number; the others are read off a line between
    that and 1 for two views, and are rough."""
    return {3: 0.86, 4: 0.75, 5: 0.66, 6: 0.57, 7: 0.50, 8: 0.44}.get(n_views, 2.0 / n_views)


def errors(issues):
    return [i for i in issues if i["level"] == "error"]


# ---------------------------------------------------------------- build, preview, export, check
def build(project, only=None):
    """Expand the presets. Returns (pictures, notes): the built multiview.Picture of every object and the
    notes for the layout file, {name: {...}}. only: indices of the objects to build (default: all)."""
    pictures, notes = [], {}
    names = project.names()
    for k in (range(len(project.objects)) if only is None else only):
        try:
            pic, note = presets.build_object(project.resolved(k), names[k])
        except ProjectError as e:
            raise ProjectError(f"对象 {names[k]}：{e}") from None
        except OSError as e:
            raise ProjectError(f"对象 {names[k]}：读不了素材（{e}）") from None
        pictures.append(pic)
        notes[names[k]] = note
    strings.save_cache()
    return pictures, notes


def preview(project, index, turn=0.0, tilt=0.0, size=240, built=None, lamp="led", white=None, cache=None):
    """What the two eyes see of object `index` at its design pose, the disc turned and tilted by some degrees.

    Returns {"left": (size, size, 3) uint8 sRGB, "right": ..., "white": the exposure used}. built: (picture,
    note) from an earlier build of the object, to skip building it again. white: the exposure (default: the
    object's own white at its design pose). cache: a dict kept by the caller between calls on the same built
    picture; the viewing tables and the object's own white are remembered in it."""
    from .viewing import Response, carrier_key, facing_pose, plane_turned, quarter_turned, render_eye, render_grid, xyz_to_srgb8
    pic, note = built if built is not None else _build_one(project, index)
    cache = {} if cache is None else cache
    layout = DiscLayout([pic])
    key = ("response", lamp, tuple(str(carrier_key(c)) for c in layout.carriers_used()))
    if key not in cache:
        cache[key] = Response(layout.carriers_used(), lamp, 0.01)
    resp = cache[key]
    d = note["design"]
    # an object drawn for another slot is looked at with the disc turned so that it sits there: the pose is
    # worked out for that slot, carried to where the object really is, and the pictures are turned upright
    k = int(d.get("quarter_turns", 0))
    if "aim_mm" in d:                                      # an object off the clock positions: the point its pose is made for
        x, y = d["aim_mm"]
    else:
        x, y = pic.center_mm
        for _ in range(k):
            x, y = y, -x
    pose = facing_pose((x, y), d["u_cyclopean"], d["eye_distance_mm"], lamp_side=d["lamp_side"])
    region = pic.bounds()
    step = (region[1] - region[0]) / size
    free = "turn_deg" in d                                 # turned by any angle: look along a grid turned with it
    if free:
        w, h = d["own_size_mm"]
        step = w / size
        a = np.radians(d["turn_deg"])
        lx = -w / 2 + (np.arange(size) + 0.5) * step
        ly = h / 2 - (np.arange(int(round(h / step))) + 0.5) * step
        LX, LY = np.meshgrid(lx, ly)
        GX = pic.center_mm[0] + LX * np.cos(a) - LY * np.sin(a)
        GY = pic.center_mm[1] + LX * np.sin(a) + LY * np.cos(a)
    blur = 0.06 if step < 0.12 else 0.0

    def eyes(q):
        if free:
            q = plane_turned(q, d["turn_deg"])
            return [render_grid(layout, resp, e, q.lamp, GX, GY, step, blur) for e in (q.eye_left, q.eye_right)]
        q = quarter_turned(q, k)
        seen = [render_eye(layout, resp, e, q.lamp, region, step, blur) for e in (q.eye_left, q.eye_right)]
        return [np.ascontiguousarray(np.rot90(s, -k)) for s in seen] if k else seen

    nominal = None
    if ("white", size) not in cache:
        nominal = eyes(pose)
        cache[("white", size)] = float(np.percentile(np.stack(nominal)[..., 1], 99.7))
    own = cache[("white", size)]
    white = own if white is None else white
    left, right = eyes(pose.turned(turn_deg=turn, tilt_deg=tilt)) if (turn or tilt) else (nominal or eyes(pose))
    return {"left": xyz_to_srgb8(left, white), "right": xyz_to_srgb8(right, white), "white": white, "own_white": own}


def _build_one(project, index):
    pictures, notes = build(project, [index])
    return pictures[0], notes[project.names()[index]]


OUTPUT_SUFFIXES = (".iso", "_layout.json", "_layout.md", "_cells.npz", "_design.png", "_disc.png")


def output_files(out):
    """Every file an export to `out` writes."""
    stem = os.path.splitext(os.path.abspath(out))[0]
    return [stem + s for s in OUTPUT_SUFFIXES]


def export(project, out, preset=None, progress=None, jobs=0, dry_run=False, say=None, overwrite=False):
    """Write the ISO (unless dry_run), <name>_layout.json / .md and the preview pictures.

    preset: (DiscPreset, text, stale) as calibration() returns it; default: the project's. The caller shows
    it to the user and asks before calling this. Files that are already there are not replaced unless
    overwrite is set: an ISO that was burned and its layout files are the record of that disc.
    Returns {"iso", "sha256", "layout", "issues", "seconds"}."""
    t0 = time.time()
    there = [p for p in output_files(out) if os.path.exists(p)]
    if there and not overwrite:
        raise ProjectError("不覆盖已有的文件：" + "、".join(os.path.basename(p) for p in there) + "。换一个输出名，或明确要求覆盖。")
    cal, text, stale = preset if preset is not None else calibration(project)
    issues = validate(project, cal, hints=False)
    bad = errors(issues)
    if bad:
        raise ProjectError("工程有错误，不能导出：" + "；".join(f"{i['object'] or '工程'}：{i['message']}" for i in bad))
    from .frames import fresh_frames
    with fresh_frames():                                   # what goes onto a disc is read from the files themselves
        pictures, notes = build(project)
    resolved = [project.resolved(k) for k in range(len(project.objects))]
    extra = {"project": {"file": os.path.basename(project.path) if project.path else None, "data": project.data},
             "materials": [{"file": os.path.relpath(p, project.base).replace("\\", "/") if _same_drive(p, project.base) else p,
                            "sha256": file_sha256(p)} for p in project.materials()],
             "issues": issues}
    meta = export_layout(out, pictures, notes, cal, Spiral(cal), text, stale, t0, how_to_view=presets.how_to_view(resolved, notes),
                         extra=extra, progress=progress, jobs=jobs, dry_run=dry_run, say=say, hash_iso=True)
    return {"iso": None if dry_run else os.path.abspath(out), "sha256": meta.get("iso_sha256"), "layout": meta["layout_path"],
            "issues": issues, "seconds": time.time() - t0}


def _same_drive(a, b):
    return os.path.splitdrive(os.path.abspath(a))[0].lower() == os.path.splitdrive(os.path.abspath(b))[0].lower()


def check(layout_path, mode="quick", out=None, iso=None, blocks=48, jobs=0):
    """Check an exported disc against its layout file (see check.py). mode "quick": sampled ECC blocks of the
    ISO through the whole recording chain; "full": that and the read-back of the whole ISO; "layout": the
    layout alone, no ISO. Returns (result, verdict) where verdict is {"ok": bool, "problems": [...]}."""
    from argparse import Namespace
    from . import check as checker
    if mode not in ("quick", "full", "layout"):
        raise ValueError("mode is 'quick', 'full' or 'layout'")
    out = out or os.path.join(os.path.dirname(os.path.abspath(layout_path)), os.path.basename(layout_path).replace("_layout.json", "") + "_check")
    result = checker.run(Namespace(layout=layout_path, iso=iso, no_iso=mode == "layout", out=out, blocks=blocks, lamp="led",
                                   skip_readback=mode != "full", jobs=jobs))
    return result, verdict(result)


def verdict(result):
    """Does a check result say the bytes and pits are as designed?"""
    problems = []
    for name, pic in result["pictures"].items():
        ch = pic["channel"]
        for key, what in (("transition_mismatch", "码字的跳变数不对"), ("rll_violations", "游程超出 3T–11T 的同步帧"),
                          ("string_stretches_wrong", "字节串的坑点序列与设计不一致"),
                          ("ambiguous_after_stretch", "字节串后面的填充有二选一"),
                          ("unknown_state_before_stretch", "字节串从未知状态起头")):
            if ch.get(key):
                problems.append(f"图 {name}：{what} {ch[key]} 处")
    rb = result.get("readback")
    if rb:
        differ = rb["differ_from_rule"] if rb.get("with_strings") else rb["differ_far_from_any_edge"]
        if differ:
            problems.append(f"回读：{differ} 个字节与布局不一致")
        if rb["outside_sectors_not_background"]:
            problems.append(f"回读：图片以外有 {rb['outside_sectors_not_background']} 个非背景字节")
        if rb.get("foreign_far_from_any_edge"):
            problems.append(f"回读：{rb['foreign_far_from_any_edge']} 个字节出现在别的视角的位置上")
    return {"ok": not problems, "problems": problems}


def sha256_of(data):
    return hashlib.sha256(data).hexdigest().upper()
