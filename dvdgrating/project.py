"""Project files: one disc as a list of objects, each a preset applied to some images.

A project is a JSON file (*.ddstudio.json; *.holo.json is also read); paths in it are relative to the file. Version 1:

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

Experimental: "periods" gives an animation or colour object its own
carrier periods at its centre, a list or {"from": 20.4, "to": 7.5, "spacing": "geometric" | "equal_u"}; periods
outside 8T .. 17.24T also need "untested_periods": true; a colour object with "periods" may say at which
wavelength an eye sees a trio's green carrier ("green_nm", default 535). "drawn_for": 6 on an object at slot 3 designs and draws
it for 6 o'clock and lays it on its side at 3: turn the disc a quarter turn and it is an upright 6 o'clock picture.
"stagger": 5 (0 to 31; absent or 0: off) moves the threshold number of a view's turns on by that much per
view, so that the views an eye sees together are not lit and dark on the same turns (multiview.Picture.stagger).
"grid_variants": true takes an animation's period
variants from the string grid shared by all carriers, so that many frames need no long synthesis first.
An animation of more than 8 frames (up to presets.MAX_FRAMES) without "periods" does both by itself: the span of
the 8-frame one in equal steps of u, variants from the shared grid, and a stagger unless the object gives one.
"c_write": true (a stereo pair or a grey animation turned left and right, up to 64 frames) writes the picture the
stripe-free way (无横纹写法) after the image is made (dvdgrating.holo, needs an NVIDIA card): every stretch of track carries all views, so
there are no horizontal lines.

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
from .multiview import DiscLayout, with_partners
from .presets import Place, ProjectError

VERSION = 1
EXTENSION = ".ddstudio.json"                      # the program is Disc Diffraction Studio
OLD_EXTENSION = ".holo.json"                      # an older extension: still read
VIEWS_CACHE_DIR = "view_cache"                    # next to the project: 3D models' drawn views kept between exports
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
MIN_U_STEP = 0.00089                              # the closest neighbouring views tested (255 frames)
ON_DISC_FRAMES = (2, 8, 32, 64, 128, 255)         # tested frame counts of 黑白动画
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
        if self.data.get("viewing"):                       # the lamp distance and turning order of the whole project
            out["viewing_all"] = copy.deepcopy(self.data["viewing"])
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
    if isinstance(out.get("model"), dict) and isinstance(out["model"].get("path"), str):
        out["model"]["path"] = _abs(out["model"]["path"], base)
    # a 3D model's carriers are those of its band (presets.MODEL_BANDS), unless the file gives "periods"
    # of its own; "_model_band" says which band it was (a wrong band is reported by _validate_object)
    if isinstance(out.get("model"), dict) and out.get("periods") is None:
        band = out["model"].get("band") or "default"
        if band in presets.MODEL_BANDS:
            out["periods"] = dict(presets.MODEL_BANDS[band])
            out["untested_periods"] = True
            out["_model_band"] = band
    if isinstance(out.get("figure_layer"), dict):
        for key in ("image", "alpha", "shown"):
            if key in out["figure_layer"]:
                out["figure_layer"][key] = _abs(out["figure_layer"][key], base)
    for v in out.get("views", []):
        if "image" in v:
            v["image"] = _abs(v["image"], base)
    # where the picture it was made from is (turned.py: a photograph's views for the disc turned 90 degrees)
    src = out.get("source")
    if isinstance(src, dict) and isinstance(src.get("path"), (str, list)) and src["path"]:
        p = src["path"]
        out["_source_files"] = [_abs(x, base) for x in p] if isinstance(p, list) else _abs(p, base)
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
        # (the source as engine.cmd_read_calibration wrote it: "file, date, SHA-256 abcd…"; the fingerprint not shown)
        source = re.sub(r",?\s*SHA-256\s*\S*$", "", str(c.get("source") or "")).strip()
        text = "工程文件里写明的数值" + (f"，来自 {source}" if source else "")
        return preset, text, calibration_is_stale(preset)
    name = str(c)
    if name.lower().endswith(".discproj") and not os.path.isabs(name):
        name = os.path.join(project.base, name)
    try:
        preset = resolve_preset(name)
    except (KeyError, OSError, ValueError) as e:
        # reported in Chinese, not with resolve_preset's English message
        if name == "auto":
            raise ProjectError("DiscImageStudio 里还没有做过标定：先在 DiscImageStudio 里标定，再用“DIS 标定…”选它。") from None
        if name.lower().endswith(".discproj"):
            why = e.strerror if isinstance(e, OSError) and e.strerror else "文件里没有能用的标定"
            raise ProjectError(f"标定文件 {os.path.basename(name)} 读不出来：{why}。用“DIS 标定…”重新选一份。") from None
        raise ProjectError(f"找不到叫“{c}”的标定：用“DIS 标定…”重新选一份。") from None
    return preset, describe_calibration(preset, name), calibration_is_stale(preset)


def calibration_lines(preset, text, stale):
    """Lines shown before an export: where the calibration is from and its six numbers."""
    from .export import calibration_notes
    lines = [f"标定：{text}",
             f"  内径 {preset.inner_mm!r} mm，外径 {preset.outer_mm!r} mm，{preset.total_sectors} 扇区",
             f"  轨距系数 {preset.pitch_linear!r}、{preset.pitch_quadratic!r}、{preset.pitch_cubic!r}"]
    # which calibration made in DiscImageStudio these numbers are, and the newest when it differs
    notes, _ = calibration_notes(preset)
    lines += notes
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
    exported), "experimental" (it can, but it is untested) or "hint".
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
    if project.data.get("viewing") is not None:
        try:
            presets.viewing_of({"viewing_all": project.data["viewing"]})
        except ProjectError as e:
            issues.append(_issue("error", None, "viewing", str(e)))
    if project.data.get("writing") is not None:
        try:
            w = presets.writing_of(project.data["writing"])
        except ProjectError as e:
            issues.append(_issue("error", None, "writing", str(e)))
        else:
            if w["steer_po"]:
                issues.append(_issue("experimental", None, "steer-po",
                                     "管住纠错字节：生成 ISO 要 NVIDIA 显卡，多花约一分钟。"))
            if w["dark_bg"]:
                issues.append(_issue("experimental", None, "dark-bg",
                                     "暗背景：图以外的地方写暗填充，背景更暗。"))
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
    # pictures may overlap: the one later in the list, drawn above, is written there (cover()); only a
    # picture written cell by cell (a test chart) cannot have a part of it left out
    for a in range(len(places)):
        for b in range(a + 1, len(places)):
            if places[a] is None or places[b] is None:
                continue
            raw = project.objects[a] if isinstance(project.objects[a], dict) else {}
            if (raw.get("interleave", "cells" if raw.get("preset") == "chart" else "tracks") != "tracks"
                    and places[a].overlaps(places[b])):              # the turned rectangles, not the boxes around them
                issues.append(_issue("error", project.names()[a], "overlap",
                                     f"被对象 {project.names()[b]} 盖住了一部分，测试图不能被盖住。把其中一幅拖开一点。"))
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
        add("error", "preset", f"不认识的预设 {preset!r}。可用的是 {'、'.join(presets.PRESETS)}，或者直接写 views。")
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
    if preset == "animation" and not own_periods and not 2 <= (n_frames or 0) <= presets.MAX_FRAMES:
        add("error", "frames", f"黑白动画要 2 到 {presets.MAX_FRAMES} 帧，现在是 {n_frames} 帧。")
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
            add("experimental", "distance", f"按 {eye_mm / 10:g} cm 设计的黑白动画没有上过实盘，上过的都按 50 cm 设计。")
            if place.sideways and not own_periods and n_frames in presets.ANIMATION_STEPS:
                fit = presets.animation_fit(n_frames, eye_mm)
                if not fit["fits"]:
                    most = (f"最多 {fit['max_frames']} 帧，或者" if fit["max_frames"] else "")
                    add("hint", "distance",
                        f"按 {eye_mm / 10:g} cm 看，{n_frames} 帧在试过的范围里排不下：两只眼会差约 {fit['frames_apart']:.1f} 帧，"
                        f"两只眼都看得到画面的角度变小，转到头时跳得更厉害。"
                        f"这么近看，{most}按 {np.ceil(fit['min_distance_mm'] / 10):.0f} cm 以上设计。")
        if preset == "stereo" and place.sideways and abs(eye_mm - presets.EYE_DISTANCE_MM) > 1e-9:
            add("experimental", "distance", f"按 {eye_mm / 10:g} cm 设计的立体没有上过实盘，上过的都按 50 cm 设计。")
            fit = presets.animation_fit(2, eye_mm)
            if not fit["fits"]:
                add("hint", "distance",
                    f"按 {eye_mm / 10:g} cm 看，立体的两张图在试过的周期范围里排不下，两只眼不能同时看到各自那一张。"
                    f"按 {np.ceil(fit['min_distance_mm'] / 10):.0f} cm 以上设计。")
    if preset == "color" and not place.sideways:
        add("error", "place", presets.COLOR_NEEDS_TURN)
    if preset == "colorflip" and place.sideways:
        add("error", "colorflip-place", presets.COLORFLIP_NEEDS_TILT)
    figure = presets.figure_layer(obj)
    grey_figure = figure is not None and figure.get("kind") == "bw"
    if figure is not None:
        # 人物浮动 with the figure written apart: an 黑白动画 whose figure cells are written by a 彩色动画 of one picture,
        # or a 彩色动画 of two frames whose figure cells are written by a 黑白动画 of one picture
        if preset != ("color" if grey_figure else "animation") or "image" not in figure or "alpha" not in figure:
            add("error", "figure", "人物那一层只能用在人物浮动上。")
            return out
        if not place.sideways:
            add("error", "figure-place", "人物或背景勾了彩色的人物浮动要左右转着看，现在这个观看方向只能上下俯仰着看。把箭头转到“指向盘心”或“背向盘心”。")
    src = obj.get("source") if isinstance(obj.get("source"), dict) else {}
    if isinstance(src.get("float"), dict):
        colour_figure = figure is not None and not grey_figure or figure is None and preset == "color"
        colour_back = preset == "color"
        if colour_figure and not colour_back:
            add("experimental", "figure", "人物彩色：人物的颜色只在正对着的角度对，左右一转就变色。")
        elif colour_back:
            add("experimental", "figure", ("全彩" if colour_figure else "背景彩色") + "：背景只在左右眼两个位置之间换，"
                "拿稳在一个角度看最好。")
    if obj.get("stagger"):
        try:
            presets.stagger_of(obj)
        except ProjectError as e:
            add("error", "stagger", str(e))
            return out
        if figure is not None or obj.get("tint") or obj.get("interleave", "cells" if preset == "chart" else "tracks") != "tracks":
            add("error", "stagger", presets.STAGGER_ONLY_PLAIN)
            return out
        add("experimental", "stagger", "每帧错开节拍只上过两张实盘。")
    if "grid_variants" in obj:
        try:
            on = presets.grid_variants_of(obj)
        except ProjectError as e:
            add("error", "grid-variants", str(e))
            return out
        if on and preset != "animation":
            add("error", "grid-variants", "“grid_variants”只用于黑白动画。")
            return out
        if on:
            add("experimental", "grid-variants", "周期版本取自共用的字节串：按 50 cm 设计的对象这样只上过一张实盘。")
    if obj.get("track_stagger") not in (None, False):
        try:
            presets.track_stagger_of(obj)
        except ProjectError as e:
            add("error", "track-stagger", str(e))
            return out
        if obj.get("tint") or obj.get("interleave", "cells" if preset == "chart" else "tracks") != "tracks":
            add("error", "track-stagger", "沿轨道错开只能用在按圈轮流、不带上色的对象上。")
            return out
        add("experimental", "track-stagger", "沿轨道错开把横纹打成一段一段。")
    if obj.get("c_write") not in (None, False):
        try:
            presets.c_write_of(obj)
        except ProjectError as e:
            add("error", "c-write", str(e))
            return out
        # where it cannot be had the object is written turn by turn (presets.build_object): not an error
        if obj.get("c_write") is True and presets.c_write_problem(obj) is None:
            add("experimental", "c-write", "无横纹写法：生成 ISO 时每幅图多花半分钟到两分钟，要 NVIDIA 显卡；没有显卡时按一圈写一帧来写。"
                                           "预览里看不出横纹的差别。")
    if isinstance(obj.get("model"), dict) and obj["model"].get("drawing") is not None:
        from .model3d import toon                          # 光栅拼接
        try:
            toon.checked(obj["model"]["drawing"])
        except ValueError as e:
            add("error", "drawing", str(e))
            return out
        add("experimental", "drawing", "光栅拼接：生成 ISO 要 NVIDIA 显卡。")
    if isinstance(obj.get("model"), dict) and obj["model"].get("lighting") is not None:
        from .model3d import lighting as lt                # 选光照
        try:
            lt.checked(obj["model"]["lighting"])
        except ValueError as e:
            add("error", "lighting", str(e))
            return out
        if not lt.is_default(obj["model"]["lighting"]):
            add("experimental", "lighting", "自定的光照：" + lt.words(obj["model"]["lighting"]) + "。")
    if (obj.get("c_write") is True and presets.c_write_problem(obj) is None) or isinstance(obj.get("model"), dict):
        # the stripe-free pass counts a picture's frames on one side of the hub (holo.post.pieces_of): checked here,
        # before the image is written
        from .holo.post import hub_problem
        why = hub_problem(place.bounds(), place.centre, r_in, name)
        if why:
            add("error", "hub", why)
            return out
    if "frames_by_place" in obj:
        try:
            on = presets.frames_by_place_of(obj)
        except ProjectError as e:
            add("error", "by-place", str(e))
            return out
        if on and preset != "animation":
            add("error", "by-place", "按位置取帧“frames_by_place”只用于黑白动画。")
            return out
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
        add("error", "adjust", "调色只能用于按格子取样的对象，这个对象用的是原分辨率取样。")
    # --- place ---
    lo, hi = place.radii()
    fit = presets.fit_report(obj, r_in, r_out - EDGE_MARGIN_MM)
    if not fit["inside_share"]:
        add("error", "area", f"整个对象都在可记录区域之外：它占半径 {lo:.2f} 到 {hi:.2f} mm，可用的是 {r_in:.2f} 到 {r_out - EDGE_MARGIN_MM:.2f} mm。")
        return out
    if lo < r_in or hi > r_out - EDGE_MARGIN_MM:
        add("hint", "area", f"有 {max(1, round(100 * (1 - fit['inside_share']))):.0f}% 的面积在半径 {r_in:.2f} 到 "
                            f"{r_out - EDGE_MARGIN_MM:.2f} mm 的可记录区域之外，那部分不写。")
    face = presets.facing_report(obj)
    if face is not None and face["delta_deg"] > FACING_SNAP_DEG:
        clock = {12: "12", 6: "6", 3: "3", 9: "9"}[face["aim_slot"]]
        best = {12: "指向盘心", 6: "背向盘心"}.get(face["aim_slot"], "沿圆周")
        if face["sideways"]:
            cost = f"两眼的差别剩约 {100 * face['eyes_share']:.0f}%"
        else:
            cost = f"两只眼睛不是同时切换，一只眼先换"
        # the arrow that suits the effect: one that keeps this way of looking, unless the
        # effect needs the other one (a stereo pair told to turn along the circle would lose its depth)
        need = presets.needed_view(preset)
        if need is not None and need != ("turn" if face["sideways"] else "tilt"):
            arrow = presets.arrow_for(preset, place.centre, face["arrow_deg"])
            fix = (f"{presets.EFFECT_WORDS[preset]}要{presets.VIEW_WORDS[need]}着看：箭头转到 {arrow:.0f}°"
                   f"，{presets.arrow_name(place.centre, arrow) or '斜着'}。")
        else:
            fix = f"箭头转到 {face['best_arrow_deg']:.0f}°，{best}，就没有这些损失。"
        add("hint", "facing", f"看时把盘转到箭头朝着自己，这幅图离 {clock} 点钟线偏 {face['delta_deg']:.0f}°：{cost}，"
                              f"中间的颜色也会偏。{fix}")
    if preset in ("stereo", "chart") and not place.sideways:
        add("hint", "place", "现在这个观看方向只能上下俯仰着看，两只眼睛看到的一样，没有立体感。"
                             "要立体，把箭头转到“指向盘心”或“背向盘心”。")
    if preset == "flip" and place.sideways:
        add("hint", "flip-place", "现在这个观看方向是左右转着看，两幅图会分给左右眼，俯仰盘面不会切换。"
                                  "要黑白两帧切换，把箭头转到“沿圆周”。")
    # (places off the clock positions, other sizes and radii are not flagged)
    # --- carriers ---
    try:
        plan, n_views = _carrier_plan(obj, place)
        if figure is not None and place.sideways:          # the figure layer's carriers reach as far as the object's
            plan = list(plan) + [(f"人物那一层的{what}", c, x) for what, c, x in _carrier_plan(presets.figure_object(obj), place)[0]]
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
            add("error", "period", f"{what}的载波周期是 {p:.2f}T，不在 {presets.PERIOD_MIN:g}T 到 {presets.PERIOD_MAX:g}T 之间。")
    is_model = isinstance(obj.get("model"), dict)
    if is_model:
        # a 3D model: 20.4T..7.5T is its default band; "full" and periods of the file's own are experimental
        try:
            presets.model_band(obj)
        except ProjectError as e:
            add("error", "model", str(e))
        band = obj.get("_model_band")
        if band == "full":                                 # (presets.MODEL_BANDS["full"]: 22T..6.4T)
            add("experimental", "periods", "3D 模型的载波范围选了“用满”：没有上过实盘。"
                "短周期那一头会被冲淡，长周期那一头偏暗、带重影。")
        elif band is None and own_periods:
            add("experimental", "periods", "工程文件给这个 3D 模型自定了载波周期，没有上过实盘。")
    elif untested:
        add("experimental", "period", "、".join(untested) + f" 在上过实盘的 {presets.PERIOD_MIN:g}T 到 {presets.PERIOD_MAX:g}T 之外："
            "长于 16T 的越来越暗并带重影，短于 8T 的会被填充字节的光盖住。")
    if own_periods and not is_model:
        add("experimental", "periods", "自定的载波周期只上过一张实盘。")
    # --- how far it reaches from the clock line it is designed for ---
    periods = [p for _, p in strings_used]
    if periods:
        fit = presets.fit_report(obj, r_in, r_out - EDGE_MARGIN_MM, periods)
        need, top = fit["needed_T"][1], presets.PERIOD_WRITABLE[1]
        if fit.get("turn90_share"):
            # what the design pose cannot write is written for the disc turned in its own plane (presets.turn90_cells)
            text = (f"画面离它的中线最远 {fit['half_angle_deg']:.0f}°。能刻上的面积里{_share(fit['turn90_share'])}（图的左右两边）"
                    f"按转盘看来写（盘面正对自己，像拧方向盘那样在盘面内转）：离中线越远转得越多，最多约{fit.get('spin_max_deg', 90.0):.0f}°，"
                    + ("都往右转" if fit.get("spin_ways") == "clockwise" else "有的地方往右转、有的往左转")
                    + "；先把盘转到那里，再一样左右转着看。")
            short = fit.get("short_share", 0.0)
            if short >= 0.005:
                text += (f"{_share(short)}怎么转都写不全，"
                         + ("那里只在能亮出对的帧的那段角度里亮。" if obj.get("frames_by_place") is True else "那里的颜色和帧会往边上漂。"))
            add("hint", "turn90", text)
        elif fit["clamped_longest"] > 0:
            text = (f"画面离它的中线最远 {fit['half_angle_deg']:.0f}°。{_share(fit['clamped_longest'])}的面积上，最长的载波要比 {top:g}T 还长，"
                    f"写不出来，停在 {top:g}T")
            if fit["clamped_all"] > 0:
                text += f"；其中{_share(fit['clamped_all'])}连最短的载波也到了头"
            if preset == "animation" and obj.get("frames_by_place") is True:
                add("experimental", "reach", text + "。按位置取帧：那里只在能亮出对的帧的那段角度里亮，其余角度是暗的。")
            else:
                add("experimental", "reach", text + "。那里的颜色和帧会往边上漂，像一道彩虹。")
        elif need > presets.PERIOD_MAX + 0.05 and max(periods) <= presets.PERIOD_MAX + 1e-9:
            add("experimental", "reach", f"画面离它的中线最远 {fit['half_angle_deg']:.0f}°，边上最长的载波要拉到 {need:.1f}T，中线上是 {max(periods):.2f}T。"
                                         f"超过 {presets.PERIOD_MAX:g}T 的只在周期极限测试盘上出过一次：越长越暗并带重影。")
    elif fit.get("half_angle_deg", 0) > 25:
        add("hint", "reach", f"画面离它的中线最远 {fit['half_angle_deg']:.0f}°。这个预设用单字节载波，周期不随位置补偿："
                             "离中线越远颜色越偏蓝，约 45° 以外就看不到了。")
    if place.free:
        add("experimental", "turned", "按任意角度放置的画法没有上过实盘。")
        if obj.get("interleave", "cells" if preset == "chart" else "tracks") != "tracks":
            add("error", "turned", "测试图只能转整 90°。")
    elif place.quarter and place.drawn_for is None:
        add("experimental", "turned", f"转了 {place.quarter * 90}° 放置的画法只在钟点位置上过一张实盘。")
    elif place.quarter:
        add("experimental", "turned", f"按 {place.drawn_for} 点钟设计、横躺放在 {place.slot} 点钟的画法只上过一张实盘。")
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
            add("error", "tint", "只有立体、黑白两帧切换、单张图和两帧的黑白动画能上色。")
    if preset == "animation" and n_frames not in ON_DISC_FRAMES:
        add("experimental", "frames", f"{n_frames} 帧的黑白动画没有上过实盘。")
    # (单张图 works as 立体 and 黑白两帧切换 do; a 2-frame 彩色动画 and a 彩色两帧切换 are not flagged)
    us =[u for _, _, u in plan[:n_views] if u is not None]
    steps = [abs(b - a) for a, b in zip(us, us[1:])]
    if steps and min(steps) < MIN_U_STEP - 1e-9:
        add("experimental", "spacing", f"相邻两个视图的 u 只差 {min(steps):.4f}，小于上过实盘的 {MIN_U_STEP:g}。")
    if not hints:
        return out
    # --- hints ---
    # (no model values: the white of many views, how near the design angle the colours hold, the filler's line)
    if preset == "animation" and (n_frames or 0) >= presets.STRIPES_FROM:
        add("hint", "stripes", f"{n_frames} 帧：凑近看横纹会明显，50 cm 看不影响。")
    if us:
        d_u = 0.5 * (min(us) + max(us)) if place.sideways or len(us) == 1 else us[-1]
        design = {"lamp_side": place.lamp_side, "eye_distance_mm": 500.0, "u_cyclopean": d_u,
                  "lamp_distance_mm": place.lamp_mm}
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
        laid = presets.model_laid(obj)
        if laid:                                           # a 3D model along the track: stood up, tilted
            net = presets.laid_turn(place.turn_deg, laid)
            where = "视线正上方、人物头顶那边" if laid > 0 else "视线正下方、人物脚下那边"
            move = "上下俯仰盘面"
            if min(net, 360.0 - net) >= 0.06:
                first = f"先把盘在自己的平面内{presets.turn_words(net)}，让人物头朝上；"
        elif place.turned:
            to = f"这幅图到 {place.drawn_for} 点钟" if place.drawn_for else "让箭头朝着自己"
            first = f"先把盘在自己的平面内{presets.turn_words(place.turn_deg)}，{to}；"
        add("hint", "viewing", f"怎么看：{first}灯在{where}约 {angle:.0f}°、离盘约 {place.lamp_mm / 10:.0f} cm，"
                               f"眼睛离盘约 {design['eye_distance_mm'] / 10:.0f} cm，{move}。")
    if getattr(place, "reverse_skipped", False):
        add("hint", "reverse", "带一小块原色的图不跟着“转向反转”，反过来颜色会没了。")
    return out


def _share(x):
    """A share of an area in words: "约 12% " or "不到 1% "."""
    return "不到 1% " if x < 0.01 else f"约 {100 * x:.0f}% "


def _white_estimate(n_views):
    """White of an object with n equal views relative to a two-view stereo picture. Each view gets 2 / n of the
    turns it would have there; the neighbours that show at the same time give some of it back. Only the value
    for 8 views (0.44) is the viewing model's number; the others are read off a line between
    that and 1 for two views, and are rough."""
    # past 8 views the neighbours seen together make up for the smaller share: the same as 8
    return {3: 0.86, 4: 0.75, 5: 0.66, 6: 0.57, 7: 0.50}.get(n_views, 0.44)


def errors(issues):
    return [i for i in issues if i["level"] == "error"]


# ---------------------------------------------------------------- build, preview, export, check
def build(project, only=None, export=False, progress=None):
    """Expand the presets. Returns (pictures, notes): the built multiview.Picture of every object and the
    notes for the layout file, {name: {...}}. only: indices of the objects to build (default: all).
    export: for writing the image: a 3D model's views are not read (its picture is written from the model after the
    image, holo.post; in the image it is a dark picture of the same place and carriers).
    progress(i, fraction): how far the i-th object built (of those built) is, 0..1."""
    pictures, notes = [], {}
    names = project.names()
    for i, k in enumerate(range(len(project.objects)) if only is None else only):
        try:
            with presets.reporting((lambda f, i=i: progress(i, f)) if progress is not None else (lambda f: None)):
                pic, note = presets.build_object(project.resolved(k), names[k], export=export)
        except ProjectError as e:
            raise ProjectError(f"对象 {names[k]}：{e}") from None
        except OSError as e:
            raise ProjectError(f"对象 {names[k]} 的素材读不了：{e}") from None
        pictures.append(pic)
        notes[names[k]] = note
    strings.save_cache()
    if only is None:
        cover(pictures, notes)
    return pictures, notes


def _written(p):
    """(ny, nx) bool: where picture p (with its partner on the same place) writes and is opaque."""
    w = np.ones((p.ny, p.nx), dtype=bool) if p.mask is None else p.mask.copy()
    part = getattr(p, "partner", None)
    if part is not None and part.mask is not None:
        w |= part.mask
    opaque = getattr(p, "opaque", None)
    if opaque is not None:
        w &= opaque
    return w


def cover(pictures, notes):
    """Pictures that overlap: where a picture later in the list (drawn above it in the window) covers one before it,
    only the later one is written. The earlier one's cells there are left out: its mask (multiview.Picture.mask: what
    the image writer, the stripe-free pass and the layout file go by) and its levels made dark (the previews in the layout file). A transparent part of the picture above
    (Picture.opaque) does not cover. Changes the pictures in place; the notes say how much is covered and by what."""
    n = len(pictures)
    tops = [None] * n
    for i in range(n - 1):
        low = pictures[i]
        x0, x1, y0, y1 = low.bounds()
        covered, by = None, []
        for j in range(i + 1, n):
            top = pictures[j]
            tx0, tx1, ty0, ty1 = top.bounds()
            if tx0 >= x1 or tx1 <= x0 or ty0 >= y1 or ty1 <= y0:
                continue
            # the cells of the lower picture whose centres lie in the upper one's box
            c = low.cell_mm
            i0, i1 = max(0, int(np.floor((tx0 - x0) / c))), min(low.nx, int(np.ceil((tx1 - x0) / c)))
            j0, j1 = max(0, int(np.floor((y1 - ty1) / c))), min(low.ny, int(np.ceil((y1 - ty0) / c)))
            if i0 >= i1 or j0 >= j1:
                continue
            X = x0 + (np.arange(i0, i1) + 0.5) * c
            Y = y1 - (np.arange(j0, j1) + 0.5) * c
            XX, YY = np.meshgrid(X, Y)
            inside = (XX >= tx0) & (XX < tx1) & (YY > ty0) & (YY <= ty1)
            ii = np.clip(np.floor((XX - tx0) / top.cell_mm).astype(np.int64), 0, top.nx - 1)
            jj = np.clip(np.floor((ty1 - YY) / top.cell_mm).astype(np.int64), 0, top.ny - 1)
            if tops[j] is None:
                tops[j] = _written(top)
            hit = inside & tops[j][jj, ii]
            if not hit.any():
                continue
            if covered is None:
                covered = np.zeros((low.ny, low.nx), dtype=bool)
            covered[j0:j1, i0:i1] |= hit
            by.append(top.name)
        if covered is None:
            continue
        for p in (low, getattr(low, "partner", None)):
            if p is None:
                continue
            if p.interleave != "tracks":
                raise ProjectError(f"对象 {p.name} 被别的图盖住了一部分，它的写法不能少写一部分格子：把其中一幅拖开一点。")
            p.mask = np.ascontiguousarray((np.ones((p.ny, p.nx), dtype=bool) if p.mask is None else p.mask) & ~covered)
            if getattr(p, "levels", None) is not None:
                p.levels[:, covered] = 0.0
        share = float(covered.mean())
        words = "、".join(f"“{b}”" for b in by)
        note = notes.get(low.name)
        if isinstance(note, dict):
            note["covered"] = {"by": by, "share": round(share, 4)}
            note["source"] += f"；被上面的{words}盖住 {100 * share:.0f}%，那里只写上面的"
            if isinstance(note.get("partner"), dict):
                note["partner"]["covered"] = {"by": by, "share": round(share, 4)}


def preview(project, index, turn=0.0, tilt=0.0, size=240, built=None, lamp="led", white=None, cache=None, spin=0.0):
    """What the two eyes see of object `index` at its design pose, the disc turned and tilted by some degrees.

    Returns {"left": (size, size, 3) uint8 sRGB, "right": ..., "white": the exposure used}. built: (picture,
    note) from an earlier build of the object, to skip building it again. white: the exposure (default: the
    object's own white at its design pose). cache: a dict kept by the caller between calls on the same built
    picture; the viewing tables and the object's own white are remembered in it. spin: the disc first turned that many
    degrees clockwise in its own plane (any angle: the cells written for such a turn, presets.turn90_cells); the
    pictures are shown upright all the same."""
    from .viewing import Response, carrier_key, facing_pose, plane_turned, quarter_turned, render_eye, render_grid, xyz_to_srgb8
    pic, note = built if built is not None else _build_one(project, index)
    cache = {} if cache is None else cache
    layout = DiscLayout(with_partners([pic]))
    key = ("response", lamp, tuple(str(carrier_key(c)) for c in layout.carriers_used()))
    if key not in cache:
        cache[key] = Response(layout.carriers_used(), lamp, 0.01)
    resp = cache[key]
    d = preview_design(note)
    # an object drawn for another slot is looked at with the disc turned so that it sits there: the pose is
    # worked out for that slot, carried to where the object really is, and the pictures are turned upright
    k = int(d.get("quarter_turns", 0))
    if "aim_mm" in d:                                      # an object off the clock positions: the point its pose is made for
        x, y = d["aim_mm"]
    else:
        x, y = pic.center_mm
        for _ in range(k):
            x, y = y, -x
    pose = facing_pose((x, y), d["u_cyclopean"], d["eye_distance_mm"], lamp_side=d["lamp_side"],
                       lamp_distance=presets.lamp_mm_of(d))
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

    spin = float(spin) % 360.0                             # (the disc spun in its own plane, any angle)

    def eyes(q, spin_deg):
        if spin_deg:
            q = plane_turned(q, spin_deg)
        if free:
            q = plane_turned(q, d["turn_deg"])
            return [render_grid(layout, resp, e, q.lamp, GX, GY, step, blur) for e in (q.eye_left, q.eye_right)]
        q = quarter_turned(q, k)
        seen = [render_eye(layout, resp, e, q.lamp, region, step, blur) for e in (q.eye_left, q.eye_right)]
        return [np.ascontiguousarray(np.rot90(s, -k)) for s in seen] if k % 4 else seen

    nominal = None
    if ("white", size) not in cache:                       # (the object's own white is that of its design pose)
        design_seen = eyes(pose, 0.0)
        nominal = None if spin else design_seen
        cache[("white", size)] = float(np.percentile(np.stack(design_seen)[..., 1], 99.7))
    own = cache[("white", size)]
    white = own if white is None else white
    left, right = eyes(pose.turned(turn_deg=turn, tilt_deg=tilt), spin) if (turn or tilt) else (nominal or eyes(pose, spin))
    return {"left": xyz_to_srgb8(left, white), "right": xyz_to_srgb8(right, white), "white": white, "own_white": own}


def _build_one(project, index):
    pictures, notes = build(project, [index])
    return pictures[0], notes[project.names()[index]]


def preview_design(note):
    """The design the previews look from. An object with a colour figure layer is looked at from where that layer's
    colours are right; the place and the turn are the object's own."""
    d = note["design"]
    if isinstance(note.get("partner"), dict):
        p = note["partner"]["design"]
        d = {**d, **{k: p[k] for k in ("u_cyclopean", "eye_distance_mm", "lamp_side", "lamp_distance_mm") if k in p}}
    return d


def flat(pictures, notes):
    """(pictures, notes) with every figure layer as a picture and a note of its own, as the layout file lists them."""
    out = {}
    for name, note in notes.items():
        partner = note.get("partner")
        out[name] = {k: v for k, v in note.items() if k != "partner"}
        if isinstance(partner, dict):
            out[partner["name"]] = {k: v for k, v in partner.items() if k != "name"}
    return with_partners(pictures), out


OUTPUT_SUFFIXES = (".iso", "_layout.json", "_layout.md", "_cells.npz", "_design.png", "_disc.png",
                   "_holo.npz")                            # the frames of the stripe-free pass (only with "c_write" objects)


def output_files(out):
    """Every file an export to `out` writes."""
    stem = os.path.splitext(os.path.abspath(out))[0]
    return [stem + s for s in OUTPUT_SUFFIXES]


def export(project, out, preset=None, progress=None, jobs=0, dry_run=False, say=None, overwrite=False, log=None,
           views_cache=None, stage=None):
    """Write the ISO (unless dry_run), <name>_layout.json and the preview pictures.

    say, log: progress lines for the window and for the log (export.export_layout).
    views_cache: where 3D models' drawn views are kept between exports (default: VIEWS_CACHE_DIR next to the project).

    preset: (DiscPreset, text, stale) as calibration() returns it; default: the project's. Existing files are not
    replaced unless overwrite is set (an ISO and its layout files are the record of a disc).
    Returns {"iso", "sha256", "layout", "issues", "seconds"}."""
    t0 = time.time()
    there = [p for p in output_files(out) if os.path.exists(p)]
    if there and not overwrite:
        raise ProjectError("不覆盖已有的文件：" + "、".join(os.path.basename(p) for p in there) + "。换一个输出名，或明确要求覆盖。")
    # a <name>_layout.md left by an earlier export would describe the old image
    old_md = os.path.splitext(os.path.abspath(out))[0] + "_layout.md"
    if overwrite and not dry_run and os.path.exists(old_md):
        os.remove(old_md)
    cal, text, stale = preset if preset is not None else calibration(project)
    issues = validate(project, cal, hints=False)
    bad = errors(issues)
    if bad:
        raise ProjectError("工程有错误，不能生成 ISO：" + "；".join(f"{i['object'] or '工程'}：{i['message']}" for i in bad))
    # what cannot be done without an NVIDIA card: a 3D model, 管住纠错字节 (an object with 无横纹写法 is written turn by
    # turn without one, export.export_layout)
    c_write = any(isinstance(o.get("model"), dict) for o in project.objects if isinstance(o, dict))
    steer = presets.writing_of(project.data.get("writing"))["steer_po"]
    if not dry_run and (c_write or steer):
        from . import gpu
        if gpu.card() is None:
            what = "、".join(w for w, on in (("工程里有 3D 模型", c_write), ("工程打开了管住纠错字节", steer)) if on)
            said = (gpu.check().get("why") or "没找到能用的 NVIDIA 显卡。").rstrip("。")      # (in words, not CuPy's English)
            raise ProjectError(f"{what}：生成 ISO 要用 NVIDIA 显卡，这台电脑用不了：{said}。"
                               "把它关掉，或者换一台有 NVIDIA 显卡的电脑生成。")
    from .frames import fresh_frames
    # what the window shows from the start: each object prepared,
    # the layout, then export_layout's own steps (写 ISO, the pictures written stripe-free, the whole disc)
    names = project.names()
    prep = [f"准备“{names[k]}”" for k in range(len(project.objects))] + ["排版"]
    total = len(prep)
    if not dry_run:
        from . import gpu
        card = gpu.card() is not None
        holo = 0
        for k in range(len(project.objects)):
            res = project.resolved(k)
            if isinstance(res.get("model"), dict) or (card and presets.c_write_of(res) and presets.c_write_problem(res) is None):
                holo += 1
        w = presets.writing_of(project.data.get("writing"))
        total += 1 + holo + (1 if (w["steer_po"] or w["dark_bg"]) else 0)

    def prep_stage(i, fraction):
        if stage is not None:
            stage(f"第 {i + 1}/{total} 步：{prep[i]}", fraction)
    prep_stage(0, 0.0)
    with fresh_frames():                                   # what goes onto a disc is read from the files themselves
        pictures, notes = build(project, export=True, progress=prep_stage)
    prep_stage(len(prep) - 1, 0.0)
    resolved = [project.resolved(k) for k in range(len(project.objects))]
    extra = {"project": {"file": os.path.basename(project.path) if project.path else None, "data": project.data},
             "materials": [{"file": os.path.relpath(p, project.base).replace("\\", "/") if _same_drive(p, project.base) else p,
                            "sha256": file_sha256(p)} for p in project.materials()],
             "issues": issues}
    view_text = presets.how_to_view(resolved, notes)        # one entry per object; then the figure layers as pictures
    pictures, notes = flat(pictures, notes)
    # 3D models' drawn views are kept next to the project for its next export
    if views_cache is None and project.path:
        views_cache = os.path.join(os.path.dirname(os.path.abspath(project.path)), VIEWS_CACHE_DIR)
    meta = export_layout(out, pictures, notes, cal, Spiral(cal), text, stale, t0, how_to_view=view_text,
                         extra=extra, progress=progress, jobs=jobs, dry_run=dry_run, say=say, log=log, hash_iso=True,
                         writing=presets.writing_of(project.data.get("writing")), views_cache=views_cache, stage=stage,
                         layout_md=False, steps_before=prep)
    # the objects written turn by turn after all (无横纹写法 without a graphics card), for the window to report
    tail = presets.FIGURE_NAME.format("")                  # "图1·人物" is a layer of 图1
    skipped = sorted({name[:-len(tail)] if name.endswith(tail) else name for name, n in notes.items()
                      if isinstance(n, dict) and n.get("c_write_skipped")})
    return {"iso": None if dry_run else os.path.abspath(out), "sha256": meta.get("iso_sha256"), "layout": meta["layout_path"],
            "issues": issues, "seconds": time.time() - t0, "c_write_skipped": skipped}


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
                          ("unknown_state_before_stretch", "字节串从未知状态起头"),
                          ("c_frames_differ", "无横纹写法的同步帧没有被刻录机原样写出")):
            if ch.get(key):
                problems.append(f"图 {name}：{what} {ch[key]} 处")
        if ch.get("c_write") and not ch.get("c_frames_checked") and result.get("iso"):
            problems.append(f"图 {name}：抽查的块里没有无横纹写法写的同步帧，没有核对上")
    wr = result.get("writing")
    if wr:
        for key, what in (("po_bytes_wrong", "管住纠错字节：纠错字节没有算成要的样子"), ("frames_differ", "暗背景或纠错字节的同步帧没有被原样写出"),
                          ("rll_violations", "暗背景或纠错字节所在的块里游程超出 3T–11T")):
            if wr.get(key):
                problems.append(f"{what} {wr[key]} 处")
        if wr.get("steer_po") and not wr.get("po_bytes"):
            problems.append("管住纠错字节：抽查的块里没有核对到纠错字节")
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
