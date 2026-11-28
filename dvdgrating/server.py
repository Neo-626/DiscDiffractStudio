"""A local editing service: the engine behind a small web page.

It listens on 127.0.0.1 only. Every request to /api/ must carry the token that the page it serves was given
(a header for the page's own requests, a query parameter for the pictures it shows), so that no other web
page open in the browser can drive it: the service reads pictures from and writes ISO files to this machine.

Everything it does goes through dvdgrating/project.py and importer.py.
"""
import io
import json
import os
import re
import secrets
import sys
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

from . import adjust, burn, depth, frames, health, importer, presets
from . import project as pj
from .presets import Place, ProjectError

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
PREVIEW_PX = 220
SLOT_PRESETS = {12: ("stereo", "animation", "color", "single", "chart"), 6: ("stereo", "animation", "color", "single", "chart"),
                3: ("flip", "colorflip", "animation", "single"), 9: ("flip", "colorflip", "animation", "single")}
PRESET_NAMES = {"stereo": "立体", "animation": "黑白动画", "color": "彩色动画",
                "flip": "黑白两帧切换", "colorflip": "彩色两帧切换", "single": "单张图", "chart": "测试图"}
EDITABLE = ("name", "slot", "brightness", "mask_edges", "crop", "converge", "sampling", "design", "eye_distance_mm",
            "track_stagger", "c_write", "spin_ways")
# "period_range": "wide" on an object: the widest carrier range the channel code writes (experimental). Fewer
# frames mix in one eye and fewer lie between the eyes: less smear, less depth.
# A wide colour object always writes 9 carriers, whatever number of frames it has (spread over them).
WIDE = {"animation": {"periods": {"from": 20.4, "to": 7.5, "spacing": "geometric"}, "untested_periods": True},
        "color": {"periods": {"from": 20.4, "to": 8.0}, "untested_periods": True, "green_nm": 525, "carriers": 9}}
WIDE_KEYS = ("periods", "untested_periods", "green_nm", "carriers")
COLOR_FRAMES = {"standard": 6, "wide": 9}         # the most frames a colour object takes (its carriers); at least 2
# where an object sits: the page sends {"center_mm", "size_mm", "rotation"} or {"center_mm", "size_mm", "arrow_deg"}
# and these keys are written from it
PLACE_KEYS = ("slot", "center_mm", "size_mm", "radius_mm", "rotation", "drawn_for", "arrow_deg", "cell_mm")
COARSE_FROM_MM = 60.0            # unused
FLOAT_CELL_MM = 0.025            # cell size of 人物浮动 objects
NEW_CELL_MM = 0.025              # cell size of every newly placed object
VIEW_PRESETS = {"sideways": SLOT_PRESETS[12], "upright": SLOT_PRESETS[3]}
REIMPORT_KEYS = ("preset", "count", "first", "last", "flip_vertical", "turn", "pick", "depth3d", "float", "model")   # changes that take the frames again
_KEEP = object()                 # update_object: "leave the convergence as the other rules make it"
REDRAW_RATIO = 1.15              # a drawn 3D model's preview frames are drawn again when its size moved further than this


def _crop_key(crop):
    """A crop as something to compare: None for the whole picture."""
    return tuple(round(float(v), 5) for v in crop) if crop else None


def _frame_specs(res):
    """The frames an object was imported with, in order: what importer.import_object measured its automatic
    convergence on. None for objects that have no such frames."""
    preset = res.get("preset")
    if preset == "stereo" and "left" in res and "right" in res:
        return [res["left"], res["right"]]
    if preset in ("flip", "colorflip") and "a" in res and "b" in res:
        return [res["a"], res["b"]]
    if preset in ("animation", "color") and isinstance(res.get("frames"), list):
        return list(res["frames"])
    return None


def placed(obj, place):
    """`obj` (changed in place, and returned) put where the page says: {"center_mm": [x, y], "size_mm": [w, h],
    "rotation": 0 | 90 | 180 | 270}. A centre on one of the four clock positions becomes "slot", so that such
    an object is written the same as one put on that slot; any other centre becomes "center_mm".

    Or with "arrow_deg" (the direction from the picture to the viewer, any angle, see presets.Place) instead of
    "rotation": then "size_mm" is the picture's own width and height. An arrow that turns the picture by a
    multiple of 90 degrees is written as "rotation" (the rectangle on the disc as its size); any other as
    "arrow_deg", to a tenth of a degree."""
    arrow = None
    try:
        cx, cy = (float(v) for v in place["center_mm"])
        w, h = (float(v) for v in place["size_mm"])
        if place.get("arrow_deg") is not None:
            arrow = round(float(place["arrow_deg"]) * 10) / 10 % 360.0
            if not np.isfinite(arrow):
                raise ValueError
            turn = (arrow - presets.ARROW_UPRIGHT) % 360.0
            if min(turn % 90.0, 90.0 - turn % 90.0) < 1e-6:          # a quarter turn: written as "rotation"
                turn, arrow = int(round(turn / 90.0)) % 4 * 90, None
                if turn % 180:
                    w, h = h, w
        else:
            turn = int(place.get("rotation") or 0) % 360
    except (KeyError, TypeError, ValueError):
        raise ApiError("位置要给出中心和尺寸，单位毫米。") from None
    if not (2.0 <= w <= 130.0 and 2.0 <= h <= 130.0 and abs(cx) <= 90.0 and abs(cy) <= 90.0) or (arrow is None and turn not in presets.ROTATIONS):
        raise ApiError("尺寸要在 2 到 130 mm 之间，中心不能离开盘面，朝向只能是 0、90、180、270 度或者给箭头角度。")
    w, h = round(w * 10) / 10, round(h * 10) / 10
    cell = obj.get("cell_mm")
    for k in PLACE_KEYS:
        obj.pop(k, None)
    slot = next((s for s in presets.SLOTS if np.hypot(cx - presets.slot_centre(s)[0], cy - presets.slot_centre(s)[1]) <= 0.051), None)
    if slot is not None:
        obj["slot"] = slot
    else:
        obj["center_mm"] = [round(cx, 2), round(cy, 2)]
    if (w, h) != presets.SIZE:
        obj["size_mm"] = [w, h]
    if arrow is not None:
        obj["arrow_deg"] = arrow
    elif turn:
        obj["rotation"] = turn
    # the object keeps its cells wherever it goes and whatever its size (the window's checks build large objects
    # coarser by themselves, studio.model.check_cell)
    if cell is not None:
        obj["cell_mm"] = cell
    return float_cell(obj)


def float_cell(obj):
    """人物浮动 is written on cells of FLOAT_CELL_MM, unless the object has cells of its own. `obj` is changed in
    place, and returned."""
    src = obj.get("source")
    if isinstance(src, dict) and isinstance(src.get("float"), dict) and obj.get("cell_mm") in (None, presets.CELL):
        obj["cell_mm"] = FLOAT_CELL_MM
    return obj


def _c_write_auto(obj):
    """"c_write": "auto": the object gets 无横纹写法 when its effect can have it (立体, 黑白动画 and what is made into
    them, turned left and right, no colour) and this computer has a graphics card for it. Without a card nothing is
    set and the object is written turn by turn (export.export_layout does the same for a c_write project)."""
    # switched off by hand, "c_write" is false and stays so
    if "model" in obj or "c_write" in obj or presets.c_write_problem(obj) is not None:
        return
    from . import gpu
    if gpu.card() is not None:
        obj["c_write"] = True


def _model_aspect(obj):
    """A 3D model keeps the shape of its views (the window places it with its own default box): the picture's height
    as placed, its width from the views' framing (size_mm is the picture's own, upright, size). An object without
    size_mm has the default SIZE: the window's box for a model is that square, and placed() leaves it out."""
    model = obj.get("model")
    if not isinstance(model, dict):
        return
    w_px, h_px = model["framing"]["size_px"]
    try:
        p = Place(obj)
    except ProjectError:
        return
    h = float(p.own_size[1])
    w = round(h * w_px / h_px, 3)
    sideways = p.quarter % 2 and obj.get("arrow_deg") is None      # "size_mm" is then the canvas box, turned
    obj["size_mm"] = [h, w] if sideways else [w, h]


def _eye_distance(value, model=False):
    """A viewing distance asked for, in mm: None for none or 50 cm (what every object is designed for anyway), else
    the number rounded to 0.1 mm; ApiError outside EYE_DISTANCE_RANGE (a 3D model: MODEL_EYE_DISTANCE_RANGE)."""
    if value in (None, ""):
        return None
    try:
        d = round(float(value), 1)
    except (TypeError, ValueError):
        d = float("nan")
    lo, hi = presets.MODEL_EYE_DISTANCE_RANGE if model else presets.EYE_DISTANCE_RANGE
    if isinstance(value, bool) or not lo <= d <= hi:
        raise ApiError(f"观看距离要在 {lo / 10:g} 到 {hi / 10:g} 厘米之间。")
    return None if abs(d - presets.EYE_DISTANCE_MM) < 1e-9 else d


def track_stagger_fits(obj):
    """Whether "track_stagger" (沿轨道错开, experimental) can be on for this object: its views alternate by track
    (not the chart's cells) and it carries no tint (presets.build_object refuses it otherwise)."""
    preset = obj.get("preset")
    return (preset != "chart" and not obj.get("tint")
            and obj.get("interleave", "cells" if preset == "chart" else "tracks") == "tracks")


def period_range(obj):
    """"standard", "wide" or "custom": which carrier range an object uses (None for presets without the choice).
    A 3D model: "default" (20.4T..7.5T) or "full" (presets.MODEL_BANDS), "custom" when the file gives its own."""
    if isinstance(obj.get("model"), dict):
        if obj.get("periods") is not None:
            return "custom"
        band = obj["model"].get("band") or "default"
        return band if band in presets.MODEL_BANDS else "custom"
    if obj.get("preset") not in WIDE:
        return None
    if obj.get("periods") is None:
        return "standard"
    return "wide" if obj.get("periods") == WIDE[obj["preset"]]["periods"] else "custom"


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _png(array_or_image):
    from PIL import Image
    im = array_or_image if isinstance(array_or_image, Image.Image) else Image.fromarray(array_or_image)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


class Editor:
    """The state behind the page: one project, the material shelf, what was built for the previews, the export."""

    def __init__(self, workspace, project_path=None):
        self.workspace = os.path.abspath(workspace)                    # where new projects are made
        self.token = secrets.token_urlsafe(18)
        self.lock = threading.RLock()
        self.materials = []                                            # [{"id", "source", "name", "kind", "frames", "size", ...}]
        self._next_id = 1
        self._built = {}                                               # object index -> (key, picture, note, preview cache)
        self._thumbs = {}
        self.export_state = {"state": "idle"}
        self.burner = burn.Burner()
        self.project = None
        self.saved = True
        if project_path and os.path.exists(project_path):
            self.open(project_path)
        else:
            self.new(pj.stem(project_path) if project_path else None)

    # ---- project --------------------------------------------------------------------------------
    def new(self, name=None):
        name = re.sub(r'[\\/:*?"<>|]+', "_", (name or time.strftime("新工程-%Y%m%d-%H%M%S")).strip()) or "新工程"
        folder = os.path.join(self.workspace, name)
        path = os.path.join(folder, name + pj.EXTENSION)
        if os.path.exists(path):
            raise ApiError(f"{path} 已经存在，换一个名字，或者打开它。")
        self.project = pj.Project(path=path)
        self.materials, self._built, self._thumbs, self.saved = [], {}, {}, False
        return self.state()

    def open(self, path):
        try:
            self.project = pj.load(path)
        except (OSError, ValueError) as e:
            raise ApiError(f"打不开 {path}：{e}") from None
        self.materials, self._built, self._thumbs, self.saved = [], {}, {}, True
        # what the project already uses goes on the shelf: the sources objects were imported from as they
        # were (a folder or a list as one sequence), then every other picture on its own
        covered = set()
        for obj in self.project.objects:
            src = obj.get("source") if isinstance(obj.get("source"), dict) else None
            if not src or "path" not in src:
                continue
            p = src["path"]
            source = [os.path.join(self.project.base, q) for q in p] if isinstance(p, list) else os.path.join(self.project.base, p)
            try:
                m = self._add_material(source)
                covered.update(os.path.normcase(os.path.abspath(f)) for f in m["info"].get("files", []))
            except ProjectError:
                pass
        assets = os.path.normcase(os.path.join(self.project.base, "assets") + os.sep)
        uploads = os.path.normcase(os.path.join(self.project.base, "assets", "uploads") + os.sep)
        for p in self.project.materials():
            full = os.path.normcase(os.path.abspath(p))
            if full in covered or (full.startswith(assets) and not full.startswith(uploads)):
                continue                                               # frames written out of a GIF or video: their source is on the shelf
            try:
                self._add_material(p)
            except ProjectError:
                pass
        return self.state()

    def save(self, path=None):
        if path:
            path = os.path.abspath(path if pj.is_project_file(path) else path + pj.EXTENSION)
            if path != self.project.path:
                self._rebase(os.path.dirname(path))
        os.makedirs(os.path.dirname(path or self.project.path), exist_ok=True)
        pj.save(self.project, path)
        self.saved = True
        return self.state()

    def _rebase(self, new_base):
        """Rewrite the relative paths of the project for a file saved into another folder."""
        old = self.project.base
        for k, obj in enumerate(self.project.objects):
            res = self.project.resolved(k)
            for key in ("left", "right", "a", "b", "image", "depth"):
                if key in obj:
                    obj[key] = importer.relative(res[key], new_base)
            if isinstance(obj.get("frames"), list):
                obj["frames"] = [importer.relative(p, new_base) for p in res["frames"]]
            if isinstance(obj.get("tint"), dict) and "mask" in obj["tint"]:
                obj["tint"]["mask"] = importer.relative(res["tint"]["mask"], new_base)
            src = obj.get("source")
            if isinstance(src, dict) and "path" in src:
                p = src["path"]
                src["path"] = [importer.relative(os.path.join(old, q), new_base) for q in p] if isinstance(p, list) \
                    else importer.relative(os.path.join(old, p), new_base)
        self.project.base = new_base

    def touch(self):
        self.saved = False

    # ---- materials ------------------------------------------------------------------------------
    def _add_material(self, source):
        source = os.path.abspath(source) if isinstance(source, str) else [os.path.abspath(s) for s in source]
        for m in self.materials:
            if m["source"] == source:
                return m
        info = importer.probe(source)
        name = os.path.basename(source.rstrip("\\/")) if isinstance(source, str) else f"{os.path.basename(source[0])} 等 {len(source)} 张"
        m = {"id": self._next_id, "source": source, "name": name, "kind": info["kind"], "frames": info["frames"],
             "size": list(info["size"]), "info": info}
        self._next_id += 1
        self.materials.append(m)
        return m

    def add_materials(self, paths, together=False):
        """Put files on the shelf. together: several pictures as one sequence."""
        paths = [p.strip().strip('"') for p in paths if p and p.strip()]
        if not paths:
            raise ApiError("没有给出素材的路径。")
        try:
            if together and len(paths) > 1:
                self._add_material(paths)
            else:
                for p in paths:
                    self._add_material(p)
        except ProjectError as e:
            raise ApiError(str(e)) from None
        return self.state()

    def upload(self, name, data):
        """A file dropped on the page: kept in the project's folder, then put on the shelf."""
        name = re.sub(r'[\\/:*?"<>|]+', "_", os.path.basename(name)) or "upload.bin"
        folder = os.path.join(self.project.base, "assets", "uploads")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        stem, ext = os.path.splitext(path)
        k = 1
        while os.path.exists(path):
            with open(path, "rb") as f:
                if f.read() == data:
                    break
            k += 1
            path = f"{stem}-{k}{ext}"
        else:
            with open(path, "wb") as f:
                f.write(data)
        try:
            self._add_material(path)
        except ProjectError as e:
            os.remove(path)
            raise ApiError(f"{name}：{e}") from None
        return self.state()

    def material(self, mid):
        for m in self.materials:
            if m["id"] == int(mid):
                return m
        raise ApiError("没有这个素材。", 404)

    def material_thumb(self, mid, frame=0, height=96, turn=0):
        m = self.material(mid)
        frame, height, turn = int(frame), max(16, min(int(height), 600)), int(turn or 0) % 360
        key = (m["id"], frame, height, turn)
        if key not in self._thumbs:
            frame = max(0, min(frame, m["frames"] - 1))
            w, h = m["size"]
            if turn in (90, 270):                          # shown upright: the other way round
                w, h = h, w
            size = (max(2, int(round(w * height / h / 2)) * 2), height)
            try:
                im = importer.frame_images(m["source"], [frame], m["info"], size=None if turn in (90, 270) else size, depth=8,
                                           turn=turn)[0].convert("RGB")
            except ProjectError as e:
                raise ApiError(str(e)) from None
            if im.size != size:
                from PIL import Image
                im = im.resize(size, Image.BILINEAR)
            self._thumbs[key] = _png(im)
        return self._thumbs[key]

    # ---- objects --------------------------------------------------------------------------------
    def _free_name(self, wanted=None):
        """The name a new object gets: 图1, 图2 …, the first number not used (the window
        sends 图n / Picture n itself)."""
        used = set(self.project.names())
        if wanted and wanted not in used:
            return wanted
        k = 1
        while f"图{k}" in used:
            k += 1
        return f"图{k}"

    def _source_path(self, m):
        s = m["source"]
        return [importer.relative(p, self.project.base) for p in s] if isinstance(s, list) else importer.relative(s, self.project.base)

    def _import(self, m, spec, name):
        """An object from a shelf entry and what the page asked for."""
        preset = spec.get("preset")
        if m.get("kind") == "model" or isinstance(spec.get("model"), dict):   # a 3D model: before anything that takes pictures
            return self._import_model(m, spec, name)
        # one photograph made 立体 (an animation when it has more than two views)
        if (preset == "stereo" and (spec.get("depth3d") or int(m["frames"]) < 2)
                or preset == "animation" and isinstance(spec.get("depth3d"), dict)):
            return self._import_depth3d(m, spec, name)
        # 人物浮动 (an 黑白动画, or a 彩色动画 when its background is in colour)
        if preset in ("animation", "color") and isinstance(spec.get("float"), dict):
            return self._import_float(m, spec, name)
        tint = None
        if spec.get("tint") and spec["tint"].get("material"):
            tm = self.material(spec["tint"]["material"])
            if isinstance(tm["source"], list) or tm["kind"] != "image":
                raise ApiError("上色蒙版要用一张图片。")
            tint = {"view": int(spec["tint"].get("view", 2)), "mask": tm["source"], "color": spec["tint"].get("color", "from_image")}
        conv = spec.get("converge")
        conv = (None if conv in (None, "", "none", 0) else conv if isinstance(conv, dict) or self._is_auto(conv) else float(conv))
        pick = spec.get("pick") or None
        if pick is not None:
            try:
                pick = importer.check_pick(pick, int(m["frames"]), preset)
            except ProjectError as e:
                raise ApiError(str(e)) from None
            most = COLOR_FRAMES["wide" if spec.get("wide") else "standard"]
            if preset == "color" and not 1 <= len(pick) <= most:
                raise ApiError(f"彩色动画最多 {most} 帧，选了 {len(pick)} 帧。"
                               + ("" if spec.get("wide") else "载波范围选“加宽”时最多 9 帧。"))
        try:
            obj = importer.import_object(m["source"], preset, self.project.base, int(spec.get("slot", 12)),
                                         spec.get("count") or None, int(spec.get("first") or 0),
                                         None if spec.get("last") in (None, "") else int(spec["last"]), name=name,
                                         flip_vertical=bool(spec.get("flip_vertical")), crop=spec.get("crop") or None,
                                         converge=conv, mask_edges=spec.get("mask_edges"), tint=tint,
                                         size_mm=tuple(float(v) for v in (spec.get("size_mm") or presets.SIZE)),
                                         turn=int(spec.get("turn") or 0), pick=pick)
        except ProjectError as e:
            raise ApiError(str(e)) from None
        if pick is not None:                               # what the page shows of it: how many, from, to
            spec = {**spec, "count": len(pick), "first": pick[0], "last": pick[-1]}
        obj["source"] = {"path": self._source_path(m), "count": spec.get("count") or None, "first": int(spec.get("first") or 0),
                         "last": None if spec.get("last") in (None, "") else int(spec["last"]),
                         "flip_vertical": bool(spec.get("flip_vertical")), "converge": spec.get("converge") or None}
        if pick is not None:
            obj["source"]["pick"] = pick
        if int(spec.get("turn") or 0) % 360:
            obj["source"]["turn"] = int(spec["turn"]) % 360
        if spec.get("brightness") not in (None, "", 1, 1.0):
            obj["brightness"] = float(spec["brightness"])
        return obj

    def add_object(self, spec):
        """spec: {"material": id, "preset", "slot", "count", "first", "last", "converge", "mask_edges", "crop", ...},
        or {"preset": "chart", "slot"} for the built-in chart."""
        slot = int(spec.get("slot", 12))
        name = self._free_name(spec.get("name"))
        where = None
        if spec.get("place"):                               # dropped somewhere on the disc: its place, and the size
            where = placed({}, spec["place"])               # its picture has before it is turned
            try:
                spec = {**spec, "size_mm": list(Place(where).as_drawn().size)}
            except ProjectError as e:
                raise ApiError(str(e)) from None
        if spec.get("preset") == "chart":
            obj = {"name": name, "slot": slot, "preset": "chart"}
        else:
            obj = self._import(self.material(spec.get("material")), spec, name)
        if where is not None:
            for k in PLACE_KEYS:
                obj.pop(k, None)
            obj.update(where)
            _model_aspect(obj)
        float_cell(obj)
        if obj.get("preset") != "chart":
            obj.setdefault("cell_mm", NEW_CELL_MM)
        if obj.get("preset") == "animation":             # frames chosen by position where the periods stop
            obj["frames_by_place"] = True
        if spec.get("c_write") == "auto":                 # the window's default (see _c_write_auto)
            _c_write_auto(obj)
        self.project.objects.append(obj)
        self.touch()
        index = len(self.project.objects) - 1
        if obj.get("preset") != "chart" and not spec.get("no_auto_adjust") and "model" not in obj:
            self._brighten_if_dark(index)          # (a 3D model's brightness is its exposure: the hologram ignores picture adjustments)
        return self.state(index)

    def _import_depth3d(self, m, spec, name):
        """立体 from one photograph: its depth estimated, two views made from it (depth3d.py). spec["depth3d"]:
        {"depth_mm": total depth in front of and behind the disc, "frames": how many views (2: the left / right pair;
        3 to 255: a 黑白动画 of views for eyes in a row)}; the defaults when they are not given."""
        from . import depth3d
        d3 = spec.get("depth3d") if isinstance(spec.get("depth3d"), dict) else {}
        depth_mm = d3.get("depth_mm", depth3d.DEFAULT_DEPTH_MM)
        n = d3.get("frames", 2)
        turn = int(spec.get("turn") or 0) % 360
        # the viewing distance: the disparity is made for it, and the pair is built for it
        distance = _eye_distance(spec.get("eye_distance_mm"))
        try:
            obj = depth3d.import_object(m["source"], self.project.base, depth_mm,
                                        tuple(float(v) for v in (spec.get("size_mm") or presets.SIZE)), turn, name,
                                        int(spec.get("slot", 12)), distance_mm=distance or presets.EYE_DISTANCE_MM, frames=n)
        except ProjectError as e:
            raise ApiError(str(e)) from None
        except OSError as e:
            raise ApiError(f"读不了这张照片：{e}") from None
        if spec.get("crop"):
            obj["crop"] = [float(v) for v in spec["crop"]]
        obj["source"] = {"path": self._source_path(m), "count": 1, "first": int(spec.get("first") or 0), "last": None,
                         "flip_vertical": False, "converge": None, "depth3d": {"depth_mm": float(depth_mm)}}
        if n != 2:
            obj["source"]["depth3d"]["frames"] = int(n)
        if turn:
            obj["source"]["turn"] = turn
        if distance is not None:
            obj["eye_distance_mm"] = distance
        if spec.get("brightness") not in (None, "", 1, 1.0):
            obj["brightness"] = float(spec["brightness"])
        return obj

    def _import_float(self, m, spec, name):
        """人物浮动 from one picture: its figure cut out with the strokes painted on it, eight frames in which the
        background slides behind the figure (cutout.py), given to the 黑白动画. spec["float"]: {"strokes": the strokes,
        "depth_mm": how far the background lies behind the figure, "turn" / "flip_vertical": how the picture was
        turned when the strokes were painted}."""
        from . import cutout
        fl = spec["float"]
        depth_mm = fl.get("depth_mm", cutout.DEFAULT_DEPTH_MM)
        n = fl.get("frames", cutout.FRAMES)
        turn = int(spec.get("turn") or 0) % 360
        flip = bool(spec.get("flip_vertical"))
        painted = {"turn": int(fl.get("turn", turn)) % 360, "flip_vertical": bool(fl.get("flip_vertical", flip))}
        distance = _eye_distance(spec.get("eye_distance_mm"))
        ok, why = cutout.available()
        if not ok:
            raise ApiError(why)
        try:
            strokes = cutout.check_strokes(fl.get("strokes") or [])
            figure = cutout.figure_kind(fl.get("figure"))
            background = cutout.figure_kind(fl.get("background"), "背景")
            obj = cutout.import_object(m["source"], self.project.base, strokes, depth_mm,
                                       tuple(float(v) for v in (spec.get("size_mm") or presets.SIZE)), turn, flip, name,
                                       int(spec.get("slot", 12)), distance_mm=distance or presets.EYE_DISTANCE_MM,
                                       painted=painted, figure=figure, frames=n, background=background)
        except ProjectError as e:
            raise ApiError(str(e)) from None
        except OSError as e:
            raise ApiError(f"读不了这张图：{e}") from None
        if spec.get("crop"):
            obj["crop"] = [float(v) for v in spec["crop"]]
        if spec.get("mask_edges") is not None:
            obj["mask_edges"] = spec["mask_edges"]
        obj["source"] = {"path": self._source_path(m), "count": 1, "first": 0, "last": None, "flip_vertical": flip,
                         "converge": None, "float": {"depth_mm": float(depth_mm), "strokes": strokes, **painted}}
        if figure != "bw":                                 # 人物彩色 (no entry: black and white)
            obj["source"]["float"]["figure"] = figure
        if background != "bw":                             # 背景彩色
            obj["source"]["float"]["background"] = background
        if int(n) != cutout.FRAMES:                        # another number of frames than 8
            obj["source"]["float"]["frames"] = int(n)
        if turn:
            obj["source"]["turn"] = turn
        if distance is not None:
            obj["eye_distance_mm"] = distance
        if spec.get("brightness") not in (None, "", 1, 1.0):
            obj["brightness"] = float(spec["brightness"])
        return obj

    def _import_model(self, m, spec, name):
        """A 3D model (dvdgrating.model3d): the true hologram from the model, its views along the arc as a 黑白动画 for
        the preview. spec["model"]: {"arc": the camera arc (model3d.arc), "frame": the animation frame or None,
        "hidden": part names left out or None (the model's own guess)}; the default arc when none is given."""
        from .model3d import scene, views
        if m.get("kind") != "model":
            raise ApiError("“3D 模型”要用一个 .glb 模型文件。")
        # its views are rendered upright along the arc: a picture turn (画面转 90°) would be lost here, and the swapped
        # box would only shrink it (_model_aspect keeps the new, shorter height)
        if int(spec.get("turn") or 0) % 360:
            raise ApiError("3D 模型的朝向由弧线定，画面不能转 90°；要换朝向就改观看方向，或在“选弧线…”里改轴。")
        ms = spec.get("model") if isinstance(spec.get("model"), dict) else {}
        frame = ms.get("frame")
        if frame is not None:
            try:
                frame = int(frame)
            except (TypeError, ValueError):
                raise ApiError("模型的帧要是整数。") from None
        hidden = ms.get("hidden")
        source = m["source"]
        try:
            model = scene.open_model(source, frame)
        except scene.ModelError as e:
            raise ApiError(str(e)) from None
        arc = ms.get("arc") or model.info(hidden)["default_arc"]
        distance = _eye_distance(spec.get("eye_distance_mm"), model=True)
        size = spec.get("size_mm") or presets.SIZE
        lamp = presets.viewing_of({"viewing_all": self.project.data.get("viewing") or {}})["lamp_mm"]
        # "drawing": {"tone", "line"} (model3d.toon): outlines and flat tones instead of the true hologram;
        # its preview frames are drawn for the picture's size and crop (the lines are millimetres on the disc)
        drawing = ms.get("drawing")
        crop = [float(v) for v in spec["crop"]] if spec.get("crop") else None
        band = ms.get("band") or None                      # the carrier range (presets.MODEL_BANDS; None: the default)
        lighting = ms.get("lighting")                      # 选光照 (model3d.lighting; None: the default rig)
        write = ms.get("write")                            # 二值全息 / 光栅拼接 (None: as its drawing says)
        try:
            obj, made = views.import_object(source, self.project.base, arc, frame, hidden, float(size[1]), name,
                                            int(spec.get("slot", 12)), distance or presets.EYE_DISTANCE_MM, float(lamp),
                                            drawing=drawing, size_mm=[float(size[0]), float(size[1])], crop=crop,
                                            band=None if band == "default" else band, lighting=lighting, write=write)
        except ProjectError as e:
            raise ApiError(str(e)) from None
        if crop:
            obj["crop"] = crop
        obj["source"] = {"path": self._source_path(m), "count": 1, "first": 0, "last": None, "flip_vertical": False,
                         "converge": None, "model": {"arc": obj["model"]["arc"], "frame": frame, "hidden": obj["model"]["hidden"]}}
        if obj["model"].get("drawing"):
            obj["source"]["model"]["drawing"] = dict(obj["model"]["drawing"])
        if obj["model"].get("band"):
            obj["source"]["model"]["band"] = obj["model"]["band"]
        if obj["model"].get("lighting"):
            obj["source"]["model"]["lighting"] = json.loads(json.dumps(obj["model"]["lighting"]))
        if obj["model"].get("write"):
            obj["source"]["model"]["write"] = obj["model"]["write"]
        if distance is not None:
            obj["eye_distance_mm"] = distance
        if spec.get("brightness") not in (None, "", 1, 1.0):
            obj["brightness"] = float(spec["brightness"])
        self.last_model = made
        return obj

    def _brighten_if_dark(self, index):
        """Dark material is brightened at once; the numbers go into the object's own layer, where the page shows
        them and they can be changed."""
        res = self.project.resolved(index)
        try:
            pic, _, _ = self.built(index)
            dark = health.subject_brightness(pic.levels, pic.mask)[0] < adjust.AUTO_TARGET * 0.95
        except ApiError:
            dark = False
        if dark and res.get("sampling", "cells") == "cells":
            self.auto_adjust(index, quiet=True)

    def _object(self, index):
        index = int(index)
        if not 0 <= index < len(self.project.objects):
            raise ApiError("没有这个对象。", 404)
        return index, self.project.objects[index]

    @staticmethod
    def _is_auto(converge):
        """Is this an automatic convergence ("auto", "auto:middle", ...)? An unknown region is an error."""
        try:
            return importer.auto_region(converge) is not None
        except ProjectError as e:
            raise ApiError(str(e)) from None

    def update_object(self, index, changes):
        """Change fields of an object (_update_object). "c_write": "auto" with the changes (the window sends it with a
        new effect): once they are made, the object gets 无横纹写法 when it can have it and has not (_c_write_auto)."""
        changes = dict(changes)
        auto = changes.get("c_write") == "auto"
        if auto:
            changes.pop("c_write")
        out = self._update_object(index, changes)
        if auto:
            i, obj = self._object(index)
            before = obj.get("c_write")
            _c_write_auto(obj)
            if obj.get("c_write") != before:
                self.touch()
                out = self.state(i)
        return out

    def _update_object(self, index, changes):
        """Change fields of an object. Changing the preset or the frames taken imports the object again from
        its source; the other fields are set as they are. "period_range": "standard" or "wide" sets the carrier
        range (a colour object keeps its frames when they fit: up to 6, or 9 with the wide range)."""
        index, obj = self._object(index)
        changes = dict(changes)
        wanted = changes.pop("period_range", None)
        src_m = obj.get("source").get("model") if isinstance(obj.get("source"), dict) else None
        if wanted is not None and isinstance(src_m, dict):
            # a 3D model: its band, in its source's "model" (the views are rendered again for the band's eyes);
            # periods of the file's own go (wanted "model": _update drops the carrier-range keys)
            if wanted not in presets.MODEL_BANDS:
                raise ApiError("3D 模型的载波范围只有“默认”和“用满”两档。")
            m = {**src_m, **(changes.get("model") or {})}
            m["band"] = None if wanted == "default" else wanted
            changes["model"] = m
            wanted = "model"
        elif wanted is not None:
            if wanted not in ("standard", "wide") or obj.get("preset") not in WIDE:
                raise ApiError("载波范围只有“标准”和“加宽”两档，只用于黑白动画和彩色动画。")
            # a colour object keeps its frames when they fit the new range (any number up to its carriers); only more
            # frames than the standard range writes are taken again, fewer and evenly (the window asks for the frames
            # first and sends "pick" with the change)
            if (obj.get("preset") == "color" and len(obj.get("frames") or []) > COLOR_FRAMES[wanted]
                    and "pick" not in changes and "count" not in changes):
                changes["count"] = COLOR_FRAMES[wanted]
                src = obj.get("source") if isinstance(obj.get("source"), dict) else {}
                total = self._source_frames(src)
                if total is not None:
                    first = int(changes.get("first", src.get("first") or 0))
                    last = changes.get("last", src.get("last"))
                    have = abs((total - 1 if last in (None, "") else int(last)) - first) + 1
                    if have < COLOR_FRAMES[wanted]:
                        raise ApiError(f"这一档要 {COLOR_FRAMES[wanted]} 帧，现在的取帧范围里只有 {have} 帧；先把取帧范围放宽。")
                if isinstance(src, dict) and src.get("pick") and "pick" not in changes:
                    changes.setdefault("first", src["pick"][0])                   # the chosen frames' span, spread evenly
                    changes.setdefault("last", src["pick"][-1])
        # a stereo pair made from one photograph has its disparity made for its viewing distance: another distance makes
        # its two views again (the window asks first, it takes a few seconds)
        src0 = obj.get("source") if isinstance(obj.get("source"), dict) else {}
        if ("eye_distance_mm" in changes and obj.get("preset") in ("stereo", "animation") and isinstance(src0.get("depth3d"), dict)
                and "depth3d" not in changes and "preset" not in changes):
            _eye_distance(changes["eye_distance_mm"])                      # a wrong number is refused before anything is made
            changes["depth3d"] = dict(src0["depth3d"])
        # only its depth, or only its number of views: the rest of what it was made with stays
        if isinstance(changes.get("depth3d"), dict) and isinstance(src0.get("depth3d"), dict):
            changes["depth3d"] = {**src0["depth3d"], **changes["depth3d"]}
        # the same for 人物浮动: how far its background slides is worked out for the viewing distance
        if ("eye_distance_mm" in changes and obj.get("preset") == "animation" and isinstance(src0.get("float"), dict)
                and "float" not in changes and "preset" not in changes):
            _eye_distance(changes["eye_distance_mm"])
            changes["float"] = dict(src0["float"])
        # only its depth, or new strokes: the rest of what it was made with stays
        if isinstance(changes.get("float"), dict) and isinstance(src0.get("float"), dict):
            changes["float"] = {**src0["float"], **changes["float"]}
        # a 3D model: only the true hologram; a new arc, frame or hidden parts (or viewing distance) renders its views again
        if isinstance(src0.get("model"), dict):
            if changes.get("preset") not in (None, "animation"):
                raise ApiError("3D 模型的效果不能换；画法在“选画法…”里改。")
            if changes.get("c_write") is False:
                raise ApiError("3D 模型一定用无横纹写法，不能关掉。")
            changes.pop("c_write", None)
            if "eye_distance_mm" in changes and "model" not in changes:
                _eye_distance(changes["eye_distance_mm"], model=True)
                changes["model"] = dict(src0["model"])
            if isinstance(changes.get("model"), dict):
                changes["model"] = {**src0["model"], **changes["model"]}
                if changes["model"].get("drawing") is None:        # "drawing": null = the realistic true hologram
                    changes["model"].pop("drawing", None)
                if changes["model"].get("band") in (None, "default"):   # the default carrier range is written as nothing
                    changes["model"].pop("band", None)
                from .model3d import lighting as lt               # so is the default lighting (选光照)
                if lt.is_default(changes["model"].get("lighting")):
                    changes["model"].pop("lighting", None)
                else:
                    try:
                        changes["model"]["lighting"] = lt.checked(changes["model"]["lighting"])
                    except ValueError as e:
                        raise ApiError(str(e)) from None
                # 二值全息 / 光栅拼接: kept only when the drawing does not say it (model3d.views.write_key)
                from .model3d import views as mviews
                try:
                    w = mviews.write_key(changes["model"].get("write"), changes["model"].get("drawing"))
                except ProjectError as e:
                    raise ApiError(str(e)) from None
                if w is None:
                    changes["model"].pop("write", None)
                else:
                    changes["model"]["write"] = w
                # only the way of writing changed: the preview frames are the same for both, nothing is made again
                rest = lambda d: {k: v for k, v in d.items() if k != "write"}
                if rest(changes["model"]) == rest(src0["model"]) and "eye_distance_mm" not in changes:
                    for m in (obj.get("model"), src0["model"]):
                        if isinstance(m, dict):
                            if w is None:
                                m.pop("write", None)
                            else:
                                m["write"] = w
                    changes.pop("model")
        # "place": {"center_mm", "size_mm", "rotation"}: where the object sits. A convergence is written in mm of
        # the picture: when the picture changes size or crop, an automatic one is measured again, a given one is
        # scaled. The new measurement is made on the frames the object already has, with the new size and the
        # NEW crop (taking the frames again from a video takes 1.7-2.1 s while the window waits); only changes
        # that take other frames import again.
        # A crop on its own counts as well: what is kept of the picture changed.
        place, target, scale, measured, remeasured = changes.pop("place", None), None, None, False, _KEEP
        recropped = "crop" in changes and _crop_key(changes["crop"]) != _crop_key(obj.get("crop"))
        if place is not None or recropped:
            res = self.project.resolved(index)
            target = placed(dict(obj), place) if place is not None else None
            try:
                before = Place(res).as_drawn().size
                after = Place(target).as_drawn().size if target is not None else before
            except ProjectError as e:
                raise ApiError(str(e)) from None
            conv, src = obj.get("converge"), obj.get("source")
            resized = any(abs(a - b) > 1e-6 for a, b in zip(before, after))
            if (resized or recropped) and isinstance(conv, dict) and "converge" not in changes:
                crop = changes["crop"] if "crop" in changes else obj.get("crop")
                auto = bool(conv.get("auto")) and isinstance(src, dict) and self._is_auto(src.get("converge"))
                again = any(k in changes for k in REIMPORT_KEYS)
                if auto and not again:
                    try:
                        remeasured = self._measure_auto(res, src["converge"], after, crop)
                    except ApiError:
                        pass            # the picture moves too far in the new shape: keep its convergence, scaled
                if remeasured is _KEEP:
                    # source pixels per mm before, and after with the new crop
                    a, b = self._mm_per_px(res, before), self._mm_per_px({**res, "crop": crop}, after)
                    scale = b / a if a and b else None
                    if auto and again:
                        changes["converge"], measured = src["converge"], True       # the new import measures it
            # a drawn 3D model's preview frames have their lines drawn for the picture's size and crop (the lines are
            # millimetres on the disc): drawn again when the crop changes, or when the size has moved further than
            # REDRAW_RATIO from the one they were drawn for (the image itself is always drawn for the real size)
            md = obj.get("model") if isinstance(obj.get("model"), dict) else None
            if md and md.get("drawing") and "model" not in changes and isinstance(src0.get("model"), dict):
                from .model3d.views import frame_scale
                crop = changes["crop"] if "crop" in changes else obj.get("crop")
                now = frame_scale(md["framing"]["size_px"], after, crop or None)[0]
                was = float(md.get("frames_mm_per_px") or 0.0)
                if recropped or was <= 0 or not 1 / REDRAW_RATIO <= now / was <= REDRAW_RATIO:
                    changes["model"] = dict(src0["model"])
        try:
            return self._update(index, obj, changes, wanted, target, None if measured or remeasured is not _KEEP else scale,
                                remeasured)
        except ApiError:
            if not measured or any(k in changes for k in REIMPORT_KEYS):
                raise
            # the new shape cannot be measured (the picture moves too far in it): keep the convergence it had,
            # scaled with the picture
            changes.pop("converge")
            return self._update(index, obj, changes, wanted, target, scale)

    def _measure_auto(self, res, converge, size, crop):
        """The automatic convergence `converge` ("auto", "auto:middle", ...) measured on the frames object `res`
        already has, for a picture of `size` mm with crop `crop`, written the way importer.import_object writes it;
        None when there is nothing to converge. ApiError when the picture moves further than is looked for."""
        region = importer.auto_region(converge)
        specs = _frame_specs(res)
        if region is None or not specs or len(specs) < 2:
            return None
        band = importer.REGIONS[region]
        try:
            shifts, travel = importer.auto_converge(specs, tuple(float(v) for v in size), band, crop=crop or None,
                                                    reach=None if region == "top" else importer.WIDE_REACH)
        except (ProjectError, OSError) as e:
            raise ApiError(str(e)) from None
        if shifts is None:
            return None
        if travel:
            out = {"shift_mm": shifts, "auto": {"band": list(band), "travel_mm": travel}}
        else:
            # nothing moves in the band now: no shift (a step of 0 is no convergence to the build), but the object
            # stays automatic, so that the next crop or size is measured again
            out = {"mm_per_frame": 0.0, "auto": {"band": list(band), "travel_mm": 0.0}}
        if region != "top":
            out["auto"]["region"] = region
        return out

    def _update(self, index, obj, changes, wanted, target, scale, converge=_KEEP):
        """converge: an automatic convergence measured again for the new place (update_object), or None for none;
        _KEEP leaves it to the other rules."""
        auto = self._is_auto(changes.get("converge"))
        carried = {k: obj[k] for k in WIDE_KEYS if k in obj}
        again = {k: changes[k] for k in REIMPORT_KEYS if k in changes}
        if again or auto:
            src = obj.get("source")
            if not isinstance(src, dict):
                raise ApiError("这个对象不是从素材放上来的，效果不能在这里换，也不能重新取帧；可以删掉后从素材重新放。")
            path = src["path"]
            source = [os.path.join(self.project.base, p) for p in path] if isinstance(path, list) else os.path.join(self.project.base, path)
            m = self._add_material(source)
            # the crop being set now, not the one from before (the convergence is measured on it)
            spec = {"preset": obj.get("preset"), "slot": obj.get("slot", 12),
                    **{k: src.get(k) for k in ("count", "first", "last", "flip_vertical", "converge", "turn", "pick", "depth3d", "float", "model")},
                    "mask_edges": obj.get("mask_edges"), "crop": changes["crop"] if "crop" in changes else obj.get("crop"),
                    "brightness": obj.get("brightness")}
            spec.update(again)
            # the viewing distance it is (or is to be) designed for: a photograph's views are made for it
            spec["eye_distance_mm"] = changes["eye_distance_mm"] if "eye_distance_mm" in changes else obj.get("eye_distance_mm")
            if "converge" in changes:
                spec["converge"] = changes["converge"]
            if "preset" in again:                          # another preset takes another number of frames
                spec["count"] = changes.get("count")
            # frames chosen one by one stay chosen when the picture is turned or flipped; a new count, range or effect
            # takes them evenly again, unless new ones are chosen with it
            if "pick" not in again and any(k in again for k in ("preset", "count", "first", "last")):
                spec["pick"] = None
            new_preset = spec.get("preset")
            spec["wide"] = new_preset == obj.get("preset") and bool(carried) and wanted != "standard" or wanted == "wide"
            stays = target if target is not None else obj  # the object keeps its place; its picture has that size
            try:
                spec["size_mm"] = list(Place(stays).as_drawn().size)
            except ProjectError as e:
                raise ApiError(str(e)) from None
            # a 3D model with another arc, frame or parts gets new views with a new framing: the old crop is not a
            # crop of those (said before they are made: a drawing's lines are drawn for what the picture shows)
            if isinstance(spec.get("model"), dict) and isinstance(src.get("model"), dict) and any(
                    spec["model"].get(k) != src["model"].get(k) for k in ("arc", "frame", "hidden")):
                spec["crop"] = None
            new = self._import(m, spec, obj.get("name") or self.project.names()[index])
            for k in PLACE_KEYS:
                new.pop(k, None)
            new.update({k: stays[k] for k in PLACE_KEYS if k in stays})
            if "model" in new:
                was = obj.get("model") if isinstance(obj.get("model"), dict) else {}
                if was.get("framing") != new["model"]["framing"]:   # new framing: its own shape, the height kept, no crop
                    new.pop("crop", None)
                    _model_aspect(new)
                # (the same framing: only the drawing, the size the lines are drawn for or the viewing
                # distance changed: the picture keeps its crop and its shape)
            # a tint with its own mask stays; one taken from the picture's own colour is found again by the import
            if (isinstance(obj.get("tint"), dict) and "mask" in obj["tint"] and "tint" not in new
                    and new["preset"] in ("flip", "stereo", "single")):
                new["tint"] = obj["tint"]
            if new["preset"] == obj.get("preset"):          # the carrier range stays with the object
                new.update(carried)
                if new["preset"] == "color" and new.get("periods") == WIDE["color"]["periods"]:
                    new.setdefault("carriers", WIDE["color"]["carriers"])     # wide without carriers: 9 frames, 9 carriers
            if obj.get("adjust") and "adjust" not in new:  # so do its picture adjustments
                new["adjust"] = obj["adjust"]
            if obj.get("eye_distance_mm") is not None and "eye_distance_mm" not in new:    # and its viewing distance
                new["eye_distance_mm"] = obj["eye_distance_mm"]
            # frames by position: kept by an animation that had it, given to one that was another effect before
            if new.get("preset") == "animation" and (obj.get("frames_by_place") or obj.get("preset") != "animation"):
                new["frames_by_place"] = True
            # 沿轨道错开 stays switched on, unless the new effect cannot have it (a tint taken from the picture's colour)
            if obj.get("track_stagger") and track_stagger_fits(new):
                new["track_stagger"] = obj["track_stagger"]
            # 无横纹写法 likewise: on or switched off by hand, it is the object's wish (presets.build_object writes it turn
            # by turn where the new effect cannot have it, and it comes back when the effect can)
            if "c_write" in obj and not new.get("tint"):
                new["c_write"] = obj["c_write"]
            # 大图's way of turning chosen by hand stays with an animation (the only effect that has it)
            if obj.get("spin_ways") and new.get("preset") == "animation":
                new["spin_ways"] = obj["spin_ways"]
            self.project.objects[index] = obj = new
        else:
            if target is not None:
                for k in PLACE_KEYS:
                    obj.pop(k, None)
                obj.update({k: target[k] for k in PLACE_KEYS if k in target})
            if converge is not _KEEP:                      # measured again for the new size / crop
                if converge is None:
                    obj.pop("converge", None)
                else:
                    obj["converge"] = converge
            elif scale and abs(scale - 1) > 1e-9:
                conv = obj["converge"]
                if "mm_per_frame" in conv:
                    conv["mm_per_frame"] = round(float(conv["mm_per_frame"]) * scale, 4)
                if "shift_mm" in conv:
                    conv["shift_mm"] = [round(float(v) * scale, 4) for v in conv["shift_mm"]]
                if isinstance(conv.get("auto"), dict) and "travel_mm" in conv["auto"]:
                    conv["auto"]["travel_mm"] = round(float(conv["auto"]["travel_mm"]) * scale, 4)
                src = obj.get("source")
                if isinstance(src, dict) and isinstance(src.get("converge"), (int, float)) and not isinstance(src["converge"], bool):
                    src["converge"] = round(float(src["converge"]) * scale, 4)
        if wanted is not None:
            for k in WIDE_KEYS:
                obj.pop(k, None)
            if wanted == "wide":
                obj.update(json.loads(json.dumps(WIDE[obj["preset"]])))
        for key in EDITABLE:
            if key in changes and not (key == "converge" and auto):
                value = changes[key]
                if value in (None, "", "none") or (key == "brightness" and float(value) == 1.0):
                    obj.pop(key, None)
                    if key == "converge" and isinstance(obj.get("source"), dict):
                        obj["source"]["converge"] = None   # 不做 stays 不做 when the frames are taken again
                elif key == "converge":
                    obj[key] = value if isinstance(value, dict) else {"mm_per_frame": float(value)}
                    if isinstance(obj.get("source"), dict):
                        obj["source"]["converge"] = value
                elif key == "slot":
                    obj[key] = int(value)
                    for k in ("center_mm", "radius_mm"):   # back onto a clock position
                        obj.pop(k, None)
                elif key == "brightness":
                    obj[key] = float(value)
                elif key == "eye_distance_mm":             # the viewing distance an animation / a stereo pair is designed for
                    d = _eye_distance(value, model=isinstance(obj.get("model"), dict))
                    if d is None:
                        obj.pop(key, None)                 # 50 cm is what every object is designed for anyway
                    else:
                        obj[key] = d
                elif key == "mask_edges":
                    obj[key] = bool(value)
                elif key == "track_stagger":               # 沿轨道错开 (experimental): true, or off (the key goes)
                    if value is False:
                        obj.pop(key, None)
                    elif not track_stagger_fits(obj):
                        raise ApiError("测试图和带素材自带颜色的图不能用沿轨道错开。")
                    else:
                        try:
                            presets.track_stagger_of({key: value})
                        except ProjectError as e:
                            raise ApiError(str(e)) from None
                        obj[key] = value
                elif key == "c_write":                     # 无横纹写法: true, or false when switched off by hand
                    if not isinstance(value, bool):        # (false stays: a new effect does not switch it on again)
                        raise ApiError("无横纹写法只能打开或者关掉。")
                    obj[key] = value                       # where it cannot be had, written turn by turn (build_object)
                elif key == "spin_ways":                   # 大图: 对称 "both" or 顺时针 "clockwise" (none: recommended)
                    if value not in presets.SPIN_WAYS:
                        raise ApiError("大图的转法只有对称和顺时针两种。")
                    obj[key] = value
                else:
                    obj[key] = value
        if "adjust" in changes:                            # the object's own picture adjustments (adjust.py)
            try:
                a = adjust.normalise(changes["adjust"])
            except adjust.AdjustError as e:
                raise ApiError(str(e)) from None
            if a:
                obj["adjust"] = a
            else:
                obj.pop("adjust", None)
        if "tint" in changes:
            t = changes["tint"]
            if not t:
                obj.pop("tint", None)
            else:
                tm = self.material(t["material"])
                obj["tint"] = {"view": int(t.get("view", 2)), "mask": importer.relative(tm["source"], self.project.base),
                               "color": t.get("color", "from_image")}
                obj.pop("track_stagger", None)             # a tinted picture cannot have 沿轨道错开
                obj.pop("c_write", None)                   # nor 无横纹写法
        self.touch()
        return self.state(index)

    def _mm_per_px(self, res, size):
        """Millimetres on the disc per pixel of an object's first source picture, when its picture is `size` mm."""
        specs = presets.material_specs(res)
        if not specs:
            return None
        try:
            im = frames.open_rgb(specs[0])
        except OSError:
            return None
        box = frames.crop_box(im.size, res.get("crop"), size[0] / size[1])
        return size[0] / max(box[2] - box[0], 1)

    def ring(self):
        """(inner, outer) radius in mm of what can be written, the margin at the edge taken off."""
        try:
            cal = pj.calibration(self.project)[0]
            return cal.inner_mm, cal.outer_mm - pj.EDGE_MARGIN_MM
        except ProjectError:
            return pj.NOMINAL_RADII[0], pj.NOMINAL_RADII[1] - pj.EDGE_MARGIN_MM

    def _fit(self, res):
        try:
            plan, _ = pj._carrier_plan(res, Place(res))
            periods = [c for _, c, _ in plan if not isinstance(c, int)]
        except (ProjectError, KeyError, TypeError, ValueError, IndexError):
            periods = []
        return presets.fit_report(res, *self.ring(), periods)

    def fit(self, index, place=None):
        """presets.fit_report of an object where it is, or where the page is about to put it (nothing is changed),
        with presets.facing_report as "facing"."""
        index, _ = self._object(index)
        res = self.project.resolved(index)
        if place is not None:
            placed(res, place)
        try:
            return {**self._fit(res), "facing": presets.facing_report(res)}
        except ProjectError as e:
            raise ApiError(str(e)) from None

    def delete_object(self, index):
        index, _ = self._object(index)
        del self.project.objects[index]
        self._built = {}
        self.touch()
        return self.state()

    # ---- building and looking ----------------------------------------------------------------------
    def _key(self, index):
        res = self.project.resolved(index)
        stamps = []
        for s in presets.material_specs(res):
            p = frames.spec_path(s)
            stamps.append((p, os.path.getmtime(p), os.path.getsize(p)) if os.path.exists(p) else (p, 0, 0))
        res.pop("source", None)
        return json.dumps(res, sort_keys=True, ensure_ascii=False) + repr(stamps) + self.project.names()[index]

    def built(self, index):
        index, _ = self._object(index)
        try:
            key = self._key(index)
            hit = self._built.get(index)
            if hit is None or hit[0] != key:
                pic, note = pj._build_one(self.project, index)
                self._built[index] = hit = (key, pic, note, {})
        except ProjectError as e:
            raise ApiError(str(e)) from None
        return hit[1], hit[2], hit[3]

    def preview_png(self, index, turn=0.0, tilt=0.0, size=PREVIEW_PX, white=None):
        pic, note, cache = self.built(index)
        v = pj.preview(self.project, int(index), float(turn), float(tilt), int(size), built=(pic, note), cache=cache, white=white)
        gap = np.full((v["left"].shape[0], 6, 3), 18, np.uint8)
        return _png(np.concatenate([v["left"], gap, v["right"]], axis=1))

    def depth_report(self, index):
        """Stereo depth against sharpness of an object (depth.report), worked out once per state of the object."""
        pic, note, cache = self.built(index)
        if "depth" not in cache:
            resp = next((v for k, v in cache.items() if isinstance(k, tuple) and k and k[0] == "response"), None)
            try:
                cache["depth"] = depth.report(self.project.resolved(int(index)), pic, note, resp)
            except (OSError, ValueError, KeyError) as e:
                cache["depth"] = {"available": False, "reason": "error", "error": str(e)}
        return cache["depth"]

    # ---- picture adjustments (adjust.py) -----------------------------------------------------------
    def _picture_frames(self, res):
        """The images an object's views are made from (not a depth map or a tint mask), in view order."""
        if "views" in res:
            return [v["image"] for v in res["views"]]
        if res.get("preset") == "stereo" and "depth" in res:
            return [res["image"]]
        return presets._frames_of(res, res.get("preset"))

    def auto_adjust(self, index, quiet=False):
        """Work out the automatic brightening of an object and write the numbers into its own layer
        (exposure and shadows; its other settings stay). quiet: when the object cannot be built, leave it."""
        index, obj = self._object(index)
        try:
            pic, _, _ = self.built(index)
            res = self.project.resolved(index)
            specs = self._picture_frames(res)
            size = Place(res).as_drawn().size
            small = adjust.small_frames(specs, res.get("crop"), size[0] / size[1])
            own = adjust.normalise(obj.get("adjust")) or {}
            values, report = adjust.auto_brighten(small, float(np.mean(pic.gains)), adjust.chain(res.get("adjust_all")), own)
        except (ApiError, ProjectError, OSError, ValueError) as e:
            if quiet:
                return None
            raise ApiError(f"算不出自动拉亮：{e}") from None
        # the numbers it gave go with the record, so that the window can tell when they were changed by hand
        report = {**report, "values": {k: values[k] for k in ("exposure", "shadows") if k in values}}
        new = {**{k: v for k, v in own.items() if k not in ("exposure", "shadows", "auto")}, **values, "auto": report}
        return self.update_object(index, {"adjust": new})

    def auto_span(self, index, rounds=3):
        """Choose the stretch of the source the frames are taken from so that near and far move apart by the middle
        of the good range per neighbouring pair (health.SPREAD; 0.2 mm for an animation turned left and right).
        The middle of the stretch stays; the span is scaled by target / measured and the frames taken again."""
        index, obj = self._object(index)
        src = obj.get("source")
        total = self._source_frames(src) if isinstance(src, dict) else None
        n = len(obj["frames"]) if isinstance(obj.get("frames"), list) else 2
        if not total or total <= n:
            raise ApiError("这个对象的素材只有这几帧，没有跨度可选。")
        steps = []
        for _ in range(rounds):
            res = self.project.resolved(index)
            place = Place(res)
            kind = health.kind_of(res, place)
            if kind not in health.SPREAD:
                raise ApiError("这种效果的帧和帧之间不需要按远近错开来选跨度。")
            lo, hi = health.SPREAD[kind][1], health.SPREAD[kind][2]
            target = 0.5 * (lo + hi) if kind != "tilt" else 0.5 * hi
            try:
                shifts = frames.spread_shifts(res.get("converge"), n)
            except (ValueError, TypeError):
                shifts = None
            rows, _ = health.measure(self._picture_frames(res), res.get("crop"), place.as_drawn().size, shifts)
            got = [abs(r["spread_mm"]) for r in rows if "spread_mm" in r]
            if not got:
                raise ApiError("画面纹理太少，量不出远近错开，没法自动选跨度。")
            med = float(np.median(got))
            src = self.project.objects[index]["source"]
            first = int(src.get("first") or 0)
            last = total - 1 if src.get("last") is None else int(src["last"])
            span = abs(last - first)
            steps.append((span, med))
            if med <= 1e-6 or abs(med / target - 1) < 0.15:
                break
            new = int(np.clip(round(span * target / med), n - 1, total - 1))
            if new == span:
                break
            a = int(np.clip(round((first + last) / 2 - new / 2), 0, total - 1 - new))
            first2, last2 = (a, a + new) if last >= first else (a + new, a)
            self.update_object(index, {"count": n, "first": first2, "last": last2})
        span, med = steps[-1]
        text = (f"自动选跨度：目标每对远近错开 {target:.2f} mm。" + "；".join(f"跨 {s} 帧时量到 {m:.3f} mm" for s, m in steps)
                + (f"。现在取素材第 {self.project.objects[index]['source'].get('first')} 到 {self.project.objects[index]['source'].get('last')} 帧。"))
        return {**self.state(index), "notice": text}

    def set_project_adjust(self, value):
        """The project's own layer of picture adjustments, applied to every object before the object's own."""
        try:
            a = adjust.normalise(value)
        except adjust.AdjustError as e:
            raise ApiError(str(e)) from None
        if a:
            self.project.data["adjust"] = a
        else:
            self.project.data.pop("adjust", None)
        self.touch()
        return self.state()

    def set_project_viewing(self, value):
        """The project's viewing settings: {"reverse_turn": bool, "lamp_mm": float} (presets.viewing_of). Keys at
        their defaults (not reversed, 1000 mm) are left out, so that a project without them is written unchanged."""
        if value is None:
            value = {}
        if not isinstance(value, dict):
            raise ApiError("观看设置要是一个字典。")
        try:
            v = presets.viewing_of({"viewing_all": value})
        except ProjectError as e:
            raise ApiError(str(e)) from None
        out = {}
        if v["reverse_turn"]:
            out["reverse_turn"] = True
        if v["lamp_mm"] != presets.LAMP_DISTANCE_MM:
            out["lamp_mm"] = v["lamp_mm"]
        if out:
            self.project.data["viewing"] = out
        else:
            self.project.data.pop("viewing", None)
        self.touch()
        return self.state()

    def set_project_writing(self, value):
        """The project's writing settings: {"steer_po": bool, "dark_bg": bool} (presets.writing_of). Switched off, the
        key is left out."""
        if value is None:
            value = {}
        if not isinstance(value, dict):
            raise ApiError("写法设置要是一个字典。")
        try:
            w = presets.writing_of(value)
        except ProjectError as e:
            raise ApiError(str(e)) from None
        out = {k: True for k, v in w.items() if v}
        if out:
            self.project.data["writing"] = out
        else:
            self.project.data.pop("writing", None)
        self.touch()
        return self.state()

    def adjusted_png(self, index, height=240, live=None, scope="object"):
        """The object's first frame as cropped, with its adjustments, next to it without them: what the disc gets,
        as grey for the grey presets. live: adjustment values the page is trying out (JSON), in place of the
        object's own layer (scope "object") or of the project's (scope "project"); nothing is saved."""
        from PIL import Image
        from .multiview import linear_to_srgb, srgb_to_linear
        index, obj = self._object(index)
        res = self.project.resolved(index)
        try:
            specs = self._picture_frames(res)
            size = Place(res).as_drawn().size
            aspect = size[0] / size[1]
            width = max(16, int(round(int(height) * aspect)))
            pic = adjust.small_frames(specs[:1], res.get("crop"), aspect, width)[0]
            proj, own = res.get("adjust_all"), obj.get("adjust")
            if live is not None:
                value = json.loads(live) if isinstance(live, str) else live
                proj, own = (value, own) if scope == "project" else (proj, value)
            layers = adjust.chain(proj, own)
        except (ProjectError, OSError, ValueError, KeyError) as e:
            raise ApiError(str(e)) from None
        colour = obj.get("preset") in ("color", "colorflip") or bool(obj.get("tint"))
        tiles = []
        for srgb in (pic, adjust.apply(pic, layers)):
            if not colour:
                srgb = np.repeat(linear_to_srgb(srgb_to_linear(srgb) @ adjust.LUMA)[..., None], 3, axis=-1)
            tiles.append((np.clip(srgb, 0, 1) * 255 + 0.5).astype(np.uint8))
        gap = np.full((tiles[0].shape[0], 6, 3), 18, np.uint8)
        return _png(np.concatenate([tiles[0], gap, tiles[1]], axis=1))

    def health_report(self, index):
        """The material health check of an object (health.check), worked out once per state of the object.
        Only advice: nothing here stops an export."""
        pic, note, cache = self.built(index)
        if "health" not in cache:
            res = self.project.resolved(int(index))
            try:
                cache["health"] = {"available": True, **health.check(res, Place(res), pic.levels, pic.mask)}
            except (OSError, ValueError, KeyError, ProjectError) as e:
                cache["health"] = {"available": False, "error": str(e)}
            if cache["health"].get("available"):
                cache["health"]["worst"] = health.worst(cache["health"])
        return cache["health"]

    def overview_png(self, size=180, common=True):
        """Every object at its own design pose, left and right eye; on one exposure, or each on its own."""
        from PIL import Image, ImageDraw
        n = len(self.project.objects)
        if not n:
            raise ApiError("工程里还没有对象。")
        views, whites = [], []
        for k in range(n):
            pic, note, cache = self.built(k)
            v = pj.preview(self.project, k, 0.0, 0.0, int(size), built=(pic, note), cache=cache)
            whites.append(v["own_white"])
            views.append((pic, note, cache))
        top = max(whites)
        sheet = Image.new("RGB", (n * (2 * size + 6) + (n - 1) * 14, size + 22), (18, 18, 18))
        draw = ImageDraw.Draw(sheet)
        for k, (pic, note, cache) in enumerate(views):
            v = pj.preview(self.project, k, 0.0, 0.0, int(size), built=(pic, note), cache=cache, white=top if common else None)
            x = k * (2 * size + 20)
            sheet.paste(Image.fromarray(v["left"]), (x, 22))
            sheet.paste(Image.fromarray(v["right"]), (x + size + 6, 22))
            draw.text((x + 4, 4), f"{self.project.names()[k]}  L / R   white x{whites[k] / top:.2f}", fill=(210, 210, 210))
        return _png(sheet)

    def object_source_png(self, index, height=300):
        """The first picture an object is made from, as it is before cropping: what a crop box is drawn on."""
        from PIL import Image
        index, _ = self._object(index)
        specs = presets.material_specs(self.project.resolved(index))
        if not specs:
            raise ApiError("这个对象没有素材。")
        try:
            im = frames.open_rgb(specs[0])
        except OSError as e:
            raise ApiError(f"读不了 {specs[0]}：{e}") from None
        height = max(32, min(int(height), 800))
        return _png(im.resize((max(2, int(round(im.width * height / im.height))), height), Image.BILINEAR))

    def object_thumb(self, index, height=96):
        from PIL import Image
        from .multiview import linear_to_srgb
        pic, note, _ = self.built(index)
        mean = np.mean([pic.levels[v] / max(pic.gains[v], 1e-9) for v in range(pic.n_views)], axis=0)
        im = Image.fromarray((linear_to_srgb(np.clip(mean, 0, 1)) * 255 + 0.5).astype(np.uint8))
        turn = note["design"].get("turn_deg")
        if turn is not None:                               # turned by any angle: the picture upright, the page turns it
            w, h = note["design"]["own_size_mm"]
            im = im.rotate(-turn, resample=Image.BILINEAR)   # PIL turns counter-clockwise; this turns it back
            cx, cy, k = im.width / 2, im.height / 2, 1.0 / pic.cell_mm
            im = im.crop((int(round(cx - w * k / 2)), int(round(cy - h * k / 2)), int(round(cx + w * k / 2)), int(round(cy + h * k / 2))))
        return _png(im.resize((max(2, int(round(height * im.width / im.height))), int(height)), Image.BILINEAR))

    # ---- state for the page --------------------------------------------------------------------
    def calibration(self):
        try:
            cal, text, stale = pj.calibration(self.project)
        except ProjectError as e:
            return {"error": str(e)}
        from .export import calibration_id
        return {"lines": pj.calibration_lines(cal, text, stale), "inner_mm": cal.inner_mm, "outer_mm": cal.outer_mm, "stale": bool(stale),
                "id": calibration_id(cal), "setting": self.project.data.get("calibration", "auto")}

    def state(self, selected=None):
        issues = pj.validate(self.project)
        objects = []
        for k, (name, obj) in enumerate(zip(self.project.names(), self.project.objects)):
            try:
                res = self.project.resolved(k)
                place = Place(res)
                box = list(place.bounds())
                slot = place.slot if place.snapped else None
                # size_mm: the rectangle on the disc (for a freely turned picture, the box around it); own_size_mm: the
                # picture itself, upright; arrow_deg: from the picture to the viewer (270 upright, see presets.Place)
                where = {"center_mm": list(place.centre), "size_mm": list(place.size), "rotation": place.quarter * 90,
                         "own_size_mm": [float(v) for v in place.own_size], "turn_deg": float(place.turn_deg), "free": place.free,
                         "arrow_deg": float((presets.ARROW_UPRIGHT + place.turn_deg) % 360.0),
                         "snapped": place.snapped, "sideways": place.sideways, "fit": self._fit(res),
                         "facing": presets.facing_report(res)}
            except ProjectError:
                box, slot, where = None, obj.get("slot"), None
            src = obj.get("source") if isinstance(obj.get("source"), dict) else None
            n_frames = len(obj["frames"]) if isinstance(obj.get("frames"), list) else None
            objects.append({"index": k, "name": name, "preset": obj.get("preset") or ("views" if "views" in obj else None),
                            "slot": slot, "box": box, "place": where, "frames": n_frames, "source": src, "data": obj,
                            "source_frames": self._source_frames(src), "period_range": period_range(obj),
                            "issues": [i for i in issues if i["object"] == name]})
        return {"path": self.project.path, "folder": self.project.base, "saved": self.saved, "project": self.project.data,
                "objects": objects, "issues": issues, "selected": selected,
                "materials": [{k: m[k] for k in ("id", "name", "kind", "frames", "size")}
                              | {"path": m["source"] if isinstance(m["source"], str) else m["source"][0]} for m in self.materials],
                "calibration": self.calibration(), "slot_presets": {str(k): list(v) for k, v in SLOT_PRESETS.items()},
                "view_presets": {k: list(v) for k, v in VIEW_PRESETS.items()}, "ring": list(self.ring()),
                "preset_names": PRESET_NAMES, "export": self.export_status(),
                "default_iso": os.path.join(self.project.base, pj.stem(self.project.path) + ".iso")}

    def _source_frames(self, src):
        """How many frames the source an object was imported from has (None when it is not known)."""
        if not src or "path" not in src:
            return None
        p = src["path"]
        source = [os.path.join(self.project.base, q) for q in p] if isinstance(p, list) else os.path.join(self.project.base, p)
        source = os.path.abspath(source) if isinstance(source, str) else [os.path.abspath(s) for s in source]
        for m in self.materials:
            if m["source"] == source:
                return m["frames"]
        try:
            return self._add_material(source)["frames"]
        except (ProjectError, OSError):
            return None

    def projects(self):
        out = []
        for root, _, files in os.walk(self.workspace):
            out += [os.path.join(root, f) for f in files if pj.is_project_file(f)]
        return sorted(out)

    def set_calibration(self, value):
        self.project.data["calibration"] = value or "auto"
        self.touch()
        return self.state()

    def listing(self, folder):
        """Folders and files of a folder, for choosing material by path."""
        folder = os.path.abspath(folder or self.project.base)
        if not os.path.isdir(folder):
            folder = os.path.dirname(folder)
        dirs, files = [], []
        try:
            for n in sorted(os.listdir(folder), key=str.lower):
                p = os.path.join(folder, n)
                if os.path.isdir(p):
                    dirs.append(n)
                elif n.lower().endswith(importer.IMAGE_EXT + importer.VIDEO_EXT + (".npy",) + pj.EXTENSIONS):
                    files.append(n)
        except OSError as e:
            raise ApiError(f"读不了 {folder}：{e}") from None
        return {"folder": folder, "parent": os.path.dirname(folder), "dirs": dirs, "files": files}

    # ---- export ---------------------------------------------------------------------------------
    def export_status(self):
        return dict(self.export_state)

    def start_export(self, out, calibration_id, overwrite=False, check="quick", dry_run=False, jobs=0):
        with self.lock:
            if self.export_state.get("state") == "running":
                raise ApiError("正在生成 ISO，等它结束。")
            cal = self.calibration()
            if cal.get("error"):
                raise ApiError(cal["error"])
            if calibration_id != cal["id"]:
                # the calibration changed since the window was opened: the window reads it again
                raise ApiError("打开这个窗口以后标定变了：上面的标定已经换成现在的，看一眼再点一次。", 409)
            bad = pj.errors(pj.validate(self.project, hints=False))
            if bad:
                raise ApiError("工程有错误，不能生成 ISO：" + "；".join(f"{i['object'] or '工程'}：{i['message']}" for i in bad))
            out = os.path.abspath(out or self.state()["default_iso"])
            if not out.lower().endswith(".iso"):
                out += ".iso"
            there = [p for p in pj.output_files(out) if os.path.exists(p)]
            if there and not overwrite:
                raise ApiError("这些文件已经存在：" + "、".join(os.path.basename(p) for p in there) + "。换一个文件名，或者勾选“覆盖已有的同名文件”。", 409)
            if self.project.path:                           # the file on disk is what was exported
                self.save()
            self.export_state = {"state": "running", "phase": "开始", "progress": 0.0, "out": out, "log": [], "started": time.time()}
            snapshot = pj.Project(json.loads(json.dumps(self.project.data)), self.project.path)
        threading.Thread(target=self._export, args=(snapshot, out, overwrite, check, dry_run, jobs), daemon=True).start()
        return self.export_status()

    # ---- burning (dvdgrating/burn.py: scripts/burn_iso.ps1 and verify_disc.py, step by step) -------------
    def burn_status(self):
        s = self.burner.state()
        last = self.export_state.get("iso") if self.export_state.get("state") == "done" else None
        default = self.state_default_iso()
        s["suggested"] = last or (default if os.path.exists(default) else None)
        return s

    def state_default_iso(self):
        return os.path.join(self.project.base, pj.stem(self.project.path) + ".iso")

    def _burn(self, what, *args):
        if self.export_state.get("state") == "running":
            raise ApiError("正在生成 ISO，等它结束再刻。")
        try:
            getattr(self.burner, what)(*args)
        except ValueError as e:
            raise ApiError(str(e)) from None
        return self.burn_status()

    def burn_check(self, iso, other_calibration=False):
        """other_calibration: this disc is confirmed to go with the image's calibration, not with
        DiscImageStudio's newest (burn.Burner.check)."""
        if not iso:
            raise ApiError("要刻哪个 ISO？")
        return self._burn("check", iso, True) if other_calibration is True else self._burn("check", iso)

    def burn_start(self, iso, confirmed, who=None):
        return self._burn("start", iso or "", confirmed, who)

    def burn_verify(self, iso, log_dir):
        return self._burn("verify", iso or "", log_dir or "")

    def _export(self, project, out, overwrite, check, dry_run, jobs):
        st = self.export_state

        def say(text):                                      # short plain lines: the window shows the last two
            st["log"] = (st["log"] + [str(text)])[-12:]

        def log(text):                                      # the developer's lines (sizes, cells, bytes, files): the log
            print(f"export: {text}", file=sys.stderr, flush=True)

        def progress(done, total):                          # (the window's bar comes from stage below)
            pass

        def stage(text, fraction):                          # the step at work and how far it is: all the window shows
            st["phase"], st["progress"] = text, fraction

        try:
            st["phase"], st["progress"] = "开始", 0.0
            res = pj.export(project, out, pj.calibration(project), progress, jobs, dry_run, say, overwrite, log=log, stage=stage)
            st.update(progress=1.0, sha256=res["sha256"], layout=res["layout"], iso=res["iso"],
                      c_write_skipped=res.get("c_write_skipped") or [])
            if not dry_run and check in ("quick", "full"):
                st["phase"] = "抽块核对" if check == "quick" else "整盘回读核对"
                _, verdict = pj.check(res["layout"], check, jobs=jobs)
                st["verdict"] = verdict
            st.update(state="done", phase="完成", seconds=time.time() - st["started"])
        except (Exception, SystemExit) as e:                # shown on the page; the service keeps running
            st.update(state="error", phase="出错", error=str(e), trace=traceback.format_exc()[-1500:])


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "DiscDiffractStudio/1"
    editor = None                                           # set by serve()

    def log_message(self, fmt, *args):                      # quiet: the page polls
        pass

    def _send(self, status, body, ctype="application/json; charset=utf-8"):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _authorised(self, query):
        token = self.headers.get("X-Holo-Token") or (query.get("t") or [""])[0]
        return secrets.compare_digest(token, self.editor.token)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def _handle(self, method):
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        if not self._host_ok():
            return self._send(403, {"error": "this service answers to 127.0.0.1 only"})
        try:
            if not url.path.startswith("/api/"):
                return self._static(url.path)
            if not self._authorised(query):
                return self._send(403, {"error": "missing or wrong token; open the page from the address the editor printed"})
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            with self.editor.lock:
                result = self._api(method, url.path[5:], query, raw)
            if isinstance(result, (bytes, bytearray)):
                return self._send(200, result, "image/png")
            return self._send(200, result)
        except ApiError as e:
            return self._send(e.status, {"error": str(e)})
        except ProjectError as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:                              # a bug: say so on the page instead of dropping the connection
            return self._send(500, {"error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-1500:]})

    def _static(self, path):
        name = {"/": "index.html", "/index.html": "index.html", "/app.js": "app.js", "/app.css": "app.css"}.get(path)
        if name is None:
            return self._send(404, {"error": "not found"})
        with open(os.path.join(WEB, name), "rb") as f:
            body = f.read()
        if name == "index.html":
            body = body.replace(b"{{TOKEN}}", self.editor.token.encode())
        ctype = {"html": "text/html; charset=utf-8", "js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8"}[name.rsplit(".", 1)[1]]
        return self._send(200, body, ctype)

    def _api(self, method, route, query, raw):
        ed = self.editor

        def q(name, default=None):
            return (query.get(name) or [default])[0]

        if method == "GET":
            if route == "state":
                return ed.state()
            if route == "material/thumb":
                return ed.material_thumb(q("id"), q("frame", 0), q("h", 96), q("turn", 0))
            if route == "object/thumb":
                return ed.object_thumb(q("index"), int(q("h", 96)))
            if route == "object/source":
                return ed.object_source_png(q("index"), int(q("h", 300)))
            if route == "preview":
                return ed.preview_png(q("index"), q("turn", 0), q("tilt", 0), q("size", PREVIEW_PX))
            if route == "overview":
                return ed.overview_png(int(q("size", 180)), q("common", "1") == "1")
            if route == "object/depth":
                return ed.depth_report(q("index"))
            if route == "object/health":
                return ed.health_report(q("index"))
            if route == "object/adjusted":
                return ed.adjusted_png(q("index"), int(q("h", 240)), q("live"), q("scope", "object"))
            if route == "export/status":
                return ed.export_status()
            if route == "burn/status":
                return ed.burn_status()
            if route == "projects":
                return {"projects": ed.projects(), "workspace": ed.workspace}
            if route == "ls":
                return ed.listing(q("dir"))
            raise ApiError("not found", 404)
        if route == "material/upload":
            return ed.upload(q("name", "upload.bin"), raw)
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            raise ApiError("the request body is not JSON") from None
        if route == "material/add":
            return ed.add_materials(body.get("paths", []), bool(body.get("together")))
        if route == "object/add":
            return ed.add_object(body)
        if route == "object/update":
            return ed.update_object(body.get("index"), body.get("set", {}))
        if route == "object/delete":
            return ed.delete_object(body.get("index"))
        if route == "object/fit":
            return ed.fit(body.get("index"), body.get("place"))
        if route == "object/auto_adjust":
            return ed.auto_adjust(body.get("index"))
        if route == "object/auto_span":
            return ed.auto_span(body.get("index"))
        if route == "project/adjust":
            return ed.set_project_adjust(body.get("adjust"))
        if route == "burn/check":
            return ed.burn_check(body.get("iso"))
        if route == "burn/start":
            return ed.burn_start(body.get("iso"), body.get("confirmed"), body.get("who"))
        if route == "burn/verify":
            return ed.burn_verify(body.get("iso"), body.get("log_dir"))
        if route == "project/new":
            return ed.new(body.get("name"))
        if route == "project/open":
            return ed.open(body.get("path", ""))
        if route == "project/save":
            return ed.save(body.get("path"))
        if route == "calibration":
            return ed.set_calibration(body.get("value"))
        if route == "export":
            return ed.start_export(body.get("out"), body.get("calibration_id"), bool(body.get("overwrite")),
                                   body.get("check", "quick"), bool(body.get("dry_run")), int(body.get("jobs") or 0))
        raise ApiError("not found", 404)


class LocalServer(ThreadingHTTPServer):
    """Takes a port only if nobody else has it. (The default of http.server, "reuse address", lets two
    programs listen on the same port on Windows: the page of one then shows up at the address of the other.)"""
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        import socket
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


DEFAULT_PORT = 8791


def serve(workspace, project_path=None, port=DEFAULT_PORT, quiet=False):
    """Start the service; returns (server, editor, address). Call server.serve_forever() to run it.
    port: the port wanted on 127.0.0.1; if another program has it, a free one is taken instead."""
    editor = Editor(workspace, project_path)
    handler = type("BoundHandler", (Handler,), {"editor": editor})
    server = None
    for p in ([port] if port else []) + [0]:                 # the wanted port, or any free one
        try:
            server = LocalServer(("127.0.0.1", p), handler)
            break
        except OSError:
            continue
    address = f"http://127.0.0.1:{server.server_address[1]}/"
    if not quiet:
        print(f"编辑器在 {address}（只在本机可以访问）。按 Ctrl+C 结束。", flush=True)
    return server, editor, address
