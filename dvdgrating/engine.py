"""The engine behind the .NET window (desktop/DiscDiffractStudio): one JSON request per line in, one answer per line out.

The window holds the project; every request carries the project as it is then (its JSON, the path of its file,
which the relative paths in it are relative to, and the window's revision number of it), and the engine works it
out from that:

    {"id": 7, "cmd": "update_object", "project": {...}, "path": "D:/.../x.ddstudio.json", "rev": 12, "index": 1,
     "changes": {"place": {"center_mm": [3.2, 41.0], "size_mm": [24.0, 30.0], "arrow_deg": 270.0}}}
    -> {"id": 7, "ok": true, "result": {"project": {...}}, "rev": 12}
    -> {"id": 7, "ok": false, "error": "白话中文", "rev": 12}

Errors: the words of server.ApiError and presets.ProjectError as they are; anything else goes to the log (stderr)
and is answered "后台出错：……".

FOREGROUND commands are done one after the other, in the order they arrive (one thread; "ping" is answered at
once, even while a long one runs):

  ping            {"pong", "protocol": 1, "version": 2, "pid", "commands", "frozen"}
  ring            {"inner_mm", "outer_mm", "inner", "outer"}: what can be written (server.Editor.ring)
  update_object   index, changes -> {"project"}: server.Editor.update_object (moving, scaling, turning, the effect,
                  the frames taken, "eye_distance_mm", ...)
  frames          {"objects": [...]}: every object's studio.model.Frame
  add_object      spec -> {"project", "index", "notice"}: the 放到盘上 dialog's spec, with
                  "source" (a path, or a list of pictures taken as one sequence) instead of a material id; dark
                  material is brightened after adding (unless "auto_brighten": false)
  probe           source -> {"kind", "frames", "size", "name", ...} (importer.probe; a video's frame count is kept
                  in %APPDATA%/DiscDiffractStudio/video_info.json)
  thumbs          source, frames [n, ...], height, turn -> {"pngs": [base64 PNG or null, ...]}
  arrow_for       centre, preset, old_arrow (old_centre, size, ring) -> {"arrow", "kind": "turn" | "tilt", "name",
                  "changed", "note", "why", "status"}: the arrow an effect needs there and how to look at it, in
                  plain words (presets.arrow_for / view_note)
  calibration     server.Editor.calibration(): {"lines", "inner_mm", "outer_mm", "stale", "id", "setting"} or {"error"}
  set_calibration choice -> {"project", "calibration"}
  set_project_adjust  adjust -> {"project"}: the adjustments of every picture (server.Editor.set_project_adjust)
  auto_adjust     index -> {"project", "notice"}: the automatic brightening (server.Editor.auto_adjust)
  auto_span       index -> {"project", "notice"}: 缩小 / 放宽取帧范围 (server.Editor.auto_span; takes the frames again)
  turn_picture    index, by (90 clockwise, -90, 180) or to (0, 90, 180, 270: the 画面方向 box) -> {"project", "turn"}:
                  画面转 90°: the picture turns under its arrow, width and height swap, the crop turns with it, the
                  convergence is measured again (one update_object)
  export_start    path, out, calibration_id, overwrite, check ("quick" | "full" | "none") -> export_status: the
                  project file as the window saved it is exported by project.export, unchanged (server.Editor)
  export_status   {"state", "phase", "progress", "log", "sha256", "verdict", "iso", ...}
  burn_check      iso; burn_start iso, confirmed; burn_status; burn_verify iso, log_dir: server.Editor's (burn.py)

BACKGROUND commands carry a "key" too (e.g. "preview:3"; default: the command and the index). Two worker threads
take them, the most urgent first (a quick preview, then the project check and the place report, then the fine
preview and the hints, then the health check); a third takes only quick previews, so that one never waits behind
a check or a fine preview already being worked out. A request whose key comes again before it was started is answered
at once as stale, without being worked out; one that was being worked out when a newer one with its key came is
answered as stale when done. A stale answer is {"ok": true, "stale": true, "result": {"stale": true, ...}}: the
window drops it. Every background answer carries "rev", "key", "stale" and "ms" (also inside its result).

  issues          {"issues": project.validate, "levels": {"index": "error" | "experimental"}, "errors": n}
  fit             presets.fit_report + "facing" (presets.facing_report), and
                  "view_note": how the object is looked at, in plain words
  health          the material health check (health.check); {"available": false,
                  "error"} when it cannot be made
  hints           {"rows": hints.hint_rows(...), "pending"}: at most five rows of plain words for the 提示 section
  preview         index, turn, tilt, size, quality ("quick" | "fine"), white -> {"left", "right" (base64 PNG),
                  "quality", "size", "white", "own_white", "cell_mm"}. "quick" builds on 0.15 mm cells (the same
                  picture, coarser; kept apart from the fine builds), unless the object is built finely already (only
                  the view changed): then the fine picture comes at once, "quality": "fine". A quick and a fine request
                  do not make each other stale. "white": the exposure of an earlier answer, to keep it (default: the
                  picture's own).

The engine keeps no project between requests (a pure function of what it is sent), only what makes the next answer
quicker: built objects, frames worked out for the cells, health measurements (studio.model.speed_up), video frame
counts. The export, the check and the burn are server.Editor's own, unchanged. It reads its
requests and writes its answers on private copies of its standard input and output; the process's own standard
input is NUL and its standard output the log (stderr), so that nothing but answers reaches the window and no DLL or
child process can block on the input pipe (see _private_pipes). Start it with scripts/holo_engine.py.

Environment: HOLO_ENGINE_SETTINGS (instead of %APPDATA%/DiscDiffractStudio), HOLO_STRINGS_CACHE (the carrier strings
kept elsewhere than data/string_carriers.json), HOLO_ENGINE_BURNER ("module:Class" or "file.py:Class", a stand-in
for burn.Burner), HOLO_ENGINE_WORKERS (2).
"""
import base64
import collections
import copy
import importlib
import itertools
import json
import math
import os
import queue
import sys
import tempfile
import threading
import time
import traceback

import numpy as np

from . import frames, hints, importer, presets, strings, viewing
from . import lang
from . import project as pj
from . import server
from .presets import Place, ProjectError

PROTOCOL = 1
VERSION = 2
_UNUSED_WORKSPACE = os.path.join(tempfile.gettempdir(), "holo_engine_unused")   # Editor wants one; nothing is made there
PREVIEW_SIZE = 220
QUALITIES = ("quick", "fine")


class Sheet(server.Editor):
    """server.Editor around a project handed over by the window: the same rules, no material shelf, no state
    report (as studio.model.Document, which does not need it either)."""

    def __init__(self, data, path=None):
        super().__init__(_UNUSED_WORKSPACE)               # starts a new, empty project that is never saved
        self.project = pj.Project(data, path)
        self.saved = True

    def state(self, selected=None):
        return {}


def _sheet(req):
    data = req.get("project")
    if not isinstance(data, dict) or not isinstance(data.get("objects", []), list):
        raise server.ApiError("请求里要带上整个工程：一个带 objects 列表的 JSON 对象。")
    path = req.get("path")
    if path is not None and not isinstance(path, str):
        raise server.ApiError("工程文件的路径要是文字。")
    return Sheet(data, path or None)


def _index(req, sheet):
    index = req.get("index")
    if isinstance(index, bool) or not isinstance(index, int):
        raise server.ApiError("要说明是哪个对象（从 0 数起的序号）。")
    if not 0 <= index < len(sheet.project.objects):
        raise server.ApiError("没有这个对象。")
    return index


def _with_folder(sheet):
    """Commands that take frames out of a video or render a model write them next to the project file."""
    if not sheet.project.path:
        raise server.ApiError("工程还没有文件名：先保存工程（从视频、动图取出的帧要放在工程文件夹里）。")


def _b64png(array_or_image):
    return base64.b64encode(server._png(array_or_image)).decode("ascii")


def _clean(value):
    """Plain JSON: numpy numbers and arrays as Python ones, NaN and infinity as null."""
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if hasattr(value, "tolist"):                          # numpy scalars and arrays
        return _clean(value.tolist())
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return value


def _off(a, b):
    return abs((float(a) - float(b) + 180.0) % 360.0 - 180.0)


# ---------------------------------------------------------------- what the engine keeps between requests
def settings_dir():
    folder = os.environ.get("HOLO_ENGINE_SETTINGS") or os.path.join(
        os.environ.get("APPDATA") or os.path.expanduser("~"), "DiscDiffractStudio")
    os.makedirs(folder, exist_ok=True)
    return folder


def _locked(fn, lock):
    def run(*args, **kw):
        with lock:
            return fn(*args, **kw)
    run.__wrapped__, run.__doc__, run.__name__ = fn, fn.__doc__, fn.__name__
    return run


_probe_lock = threading.RLock()
_probe_kept = collections.OrderedDict()
_probe_plain = importer.probe


def _probe_key(source):
    try:
        if isinstance(source, (list, tuple)):
            paths = [os.path.abspath(str(s)) for s in source]
            return ("list", tuple(paths), tuple((st.st_mtime_ns, st.st_size) for st in map(os.stat, paths)))
        path = os.path.abspath(str(source))
        st = os.stat(path)
        return ("one", path, st.st_mtime_ns, st.st_size)
    except (OSError, TypeError, ValueError):               # not there, a pattern: importer.probe says what it is
        return None


def _probe(source):
    """importer.probe, kept by path, time and size (the thumbnails, the probe and every import ask again), one at
    a time (its video frame counts go into one file)."""
    key = _probe_key(source)
    with _probe_lock:
        if key is not None and key in _probe_kept:
            _probe_kept.move_to_end(key)
            return copy.deepcopy(_probe_kept[key])
        info = _probe_plain(source)
        if key is not None:
            _probe_kept[key] = copy.deepcopy(info)
            while len(_probe_kept) > 256:
                _probe_kept.popitem(last=False)
        return info


_set_up = False


def set_up():
    """What the engine turns on before it answers (once): the desktop program's speed-ups (studio.model.speed_up),
    the video frame counts kept, and locks around the caches that several threads share in this process."""
    global _set_up
    if _set_up:
        return
    _set_up = True
    from .studio import model
    folder = settings_dir()
    if os.environ.get("HOLO_STRINGS_CACHE"):
        strings._CACHE_PATH = os.path.abspath(os.environ["HOLO_STRINGS_CACHE"])
    importer.PROBE_CACHE = os.path.join(folder, "video_info.json")
    model.speed_up(folder)
    # several threads build at once here: the carrier strings (one cache file), the noise spectrum (one file) and
    # the probe (one file of video frame counts) are each worked out by one thread at a time
    lock = threading.RLock()
    strings.get = _locked(strings.get, lock)
    strings.save_cache = _locked(strings.save_cache, lock)
    viewing.random_data_psd = _locked(viewing.random_data_psd, threading.Lock())
    importer.probe = _probe


def _builds():
    """(fine, quick): the objects built for previews and checks, on their own cells and on the quick preview's."""
    from .studio import model
    global FINE, QUICK
    with _builds_lock:
        if FINE is None:
            FINE, QUICK = model.Builds(6), model.Builds(8)
    return FINE, QUICK


FINE = QUICK = None
_builds_lock = threading.Lock()


# ---------------------------------------------------------------- the ring and the objects
def cmd_ping(req):
    return {"pong": True, "protocol": PROTOCOL, "pid": os.getpid(), "version": VERSION,
            "commands": sorted(set(FOREGROUND) | set(BACKGROUND) | {"ping"}), "frozen": bool(getattr(sys, "frozen", False))}


def cmd_ring(req):
    inner, outer = _sheet(req).ring()
    return {"inner_mm": float(inner), "outer_mm": float(outer), "inner": float(inner), "outer": float(outer)}


def cmd_update_object(req):
    sheet = _sheet(req)
    index, changes = req.get("index"), req.get("changes")
    if isinstance(index, bool) or not isinstance(index, int):
        raise server.ApiError("要说明改哪个对象（从 0 数起的序号）。")
    if not isinstance(changes, dict):
        raise server.ApiError("要说明改什么（一个 JSON 对象）。")
    auto = isinstance(changes.get("converge"), str) and changes["converge"].startswith("auto")
    if not sheet.project.path and (auto or any(k in changes for k in server.REIMPORT_KEYS + ("period_range",))):
        _with_folder(sheet)                                 # the frames are taken again: next to the project file
    sheet.update_object(index, changes)
    out = {"project": sheet.project.data}
    if 0 <= index < len(sheet.project.objects):
        note = converge_note(sheet.project.objects[index])
        too_far = _too_far(sheet.project.objects[index])
        if note and (auto or (too_far and any(k in changes for k in server.REIMPORT_KEYS))):
            out["notice"] = note
    return out


def _too_far(obj):
    c = obj.get("converge") if isinstance(obj, dict) else None
    return isinstance(c, dict) and isinstance(c.get("auto"), dict) and bool(c["auto"].get("too_far"))


REGION_WORDS = {"top": "上部不动", "middle": "中部不动", "bottom": "下部不动", "whole": "整幅对得最齐"}


def converge_note(obj):
    """What an automatic convergence measured, in plain words (the status bar after it is chosen, the panel)."""
    c = obj.get("converge") if isinstance(obj, dict) else None
    a = c.get("auto") if isinstance(c, dict) else None
    if not isinstance(a, dict):
        return None
    words = REGION_WORDS.get(a.get("region") or "top", "")
    if a.get("too_far"):
        return (f"自动会聚（{words}）：这一块在第一帧和最后一帧之间移动太大，量不出来，现在没有平移。"
                "可以把取帧范围缩小，或者选“每帧固定平移”自己填。")
    travel = float(a.get("travel_mm") or 0.0)
    if abs(travel) < 1e-9:
        return f"自动会聚（{words}）：量出来各帧在这一块已经对齐，不用平移。"
    return f"自动会聚（{words}）：这一块从第一帧到最后一帧移动了 {abs(travel):.2f} mm，已经平均分到各帧反向平移。"


def _frame_entry(sheet, k, name):
    """What is shown of object k: its Frame (studio.model.Document.frame), its first picture
    (Document.first_spec) and whether it is shown in colour (studio.model.Pictures.is_colour)."""
    from .studio.model import Frame
    obj = sheet.project.objects[k]
    entry = {"name": name, "frame": None, "first": None, "first_path": None,
             "colour": isinstance(obj, dict) and (obj.get("preset") in ("color", "colorflip") or bool(obj.get("tint")))}
    try:
        f = Frame.of_place(Place(sheet.project.resolved(k)))
        entry["frame"] = {"c": [float(v) for v in f.c], "size": [float(v) for v in f.size], "turn": float(f.turn),
                          "arrow": float(f.arrow), "corners": [[float(x), float(y)] for x, y in f.corners()],
                          "arrow_tip": [float(v) for v in f.arrow_tip()], "place": f.place()}
    except Exception as e:                                  # Document.frame: such an object is not drawn
        entry["frame_error"] = f"{type(e).__name__}: {e}"
    try:
        res = sheet.project.resolved(k)
        specs = sheet._picture_frames(res) if res.get("preset") != "chart" else []
        if specs:
            entry["first"] = specs[0]
            entry["first_path"] = frames.spec_path(specs[0])
    except Exception as e:                                  # drawn as a grey box
        entry["first_error"] = f"{type(e).__name__}: {e}"
    return entry


def cmd_frames(req):
    sheet = _sheet(req)
    try:
        names = sheet.project.names()
    except Exception:
        names = [pj._letter(k) for k in range(len(sheet.project.objects))]
    return {"objects": [_frame_entry(sheet, k, names[k]) for k in range(len(sheet.project.objects))]}


# ---------------------------------------------------------------- material
def _source(req):
    source = req.get("source")
    if isinstance(source, str) and source.strip():
        return os.path.abspath(source.strip().strip('"'))
    if isinstance(source, list) and source and all(isinstance(s, str) and s.strip() for s in source):
        return [os.path.abspath(s.strip().strip('"')) for s in source]
    raise server.ApiError("要给出素材：一个文件或文件夹的路径，或者一组图片的路径。")


def _material(source):
    """{"source", "name", "kind", "frames", "size", "info"} of a picture, a sequence, a GIF, a video or a stack."""
    one = source if isinstance(source, str) else source[0]
    try:
        info = importer.probe(source)
    except ProjectError as e:
        text = str(e)
        if "is not there" in text:
            raise server.ApiError(f"找不到这个文件：{os.path.basename(one)}") from None
        if "no pictures" in text:
            raise server.ApiError("这个文件夹里没有图片。") from None
        if "imageio-ffmpeg" in text:
            raise server.ApiError("读视频要用 imageio-ffmpeg，这个程序里没有。") from None
        raise server.ApiError(f"{os.path.basename(one)} 不是这个程序能读的图片、动图、视频或数组。") from None
    except OSError as e:
        raise server.ApiError(f"读不了 {os.path.basename(one)}：{e.strerror or e}") from None
    name = os.path.basename(source.rstrip("\\/")) if isinstance(source, str) else f"{os.path.basename(source[0])} 等 {len(source)} 张"
    return {"source": source, "name": name, "kind": info["kind"], "frames": int(info["frames"]),
            "size": [int(v) for v in info["size"]], "info": info}


def cmd_probe(req):
    m = _material(_source(req))
    out = {k: m[k] for k in ("kind", "frames", "size", "name")}
    for k in ("fps", "seconds"):
        if k in m["info"]:
            out[k] = float(m["info"][k])
    out["source"] = m["source"]
    return out


_thumbs = collections.OrderedDict()


def _thumb(m, frame, height, turn):
    """server.Editor.material_thumb for a material given by its source."""
    from PIL import Image
    frame = max(0, min(int(frame), m["frames"] - 1))
    key = (json.dumps(m["source"]), repr(_probe_key(m["source"])), frame, height, turn)
    if key in _thumbs:
        _thumbs.move_to_end(key)
        return _thumbs[key]
    w, h = m["size"]
    if turn in (90, 270):
        w, h = h, w
    size = (max(2, int(round(w * height / h / 2)) * 2), height)
    im = importer.frame_images(m["source"], [frame], m["info"], size=None if turn in (90, 270) else size, depth=8,
                               turn=turn)[0].convert("RGB")
    if im.size != size:
        im = im.resize(size, Image.BILINEAR)
    _thumbs[key] = _b64png(im)
    while len(_thumbs) > 1500:
        _thumbs.popitem(last=False)
    return _thumbs[key]


def cmd_thumbs(req):
    m = _material(_source(req))
    wanted = req.get("frames")
    wanted = [0] if wanted in (None, []) else wanted
    if not isinstance(wanted, list) or not all(isinstance(f, int) and not isinstance(f, bool) for f in wanted):
        raise server.ApiError("frames 要是一组帧号（整数）。")
    height = max(16, min(int(req.get("height") or 96), 600))
    turn = int(req.get("turn") or 0) % 360
    if turn not in importer.TURNS:
        raise server.ApiError("画面方向只能转 0、90、180 或 270 度。")
    pngs = []
    for f in wanted[:64]:
        try:
            pngs.append(_thumb(m, f, height, turn))
        except (ProjectError, OSError, ValueError) as e:  # that frame is shown as a grey box
            print(f"thumb {m['name']} frame {f}: {e}", file=sys.stderr, flush=True)
            pngs.append(None)
    return {"pngs": pngs, "frames": m["frames"], "size": m["size"]}


def cmd_add_object(req):
    """The 放到盘上 dialog's spec with "source" in place of a material id; then, after adding, dark material is
    brightened (studio.model.job_auto_adjust, only_if_dark)."""
    from .studio import model
    sheet = _sheet(req)
    spec = req.get("spec")
    if not isinstance(spec, dict):
        raise server.ApiError("要说明放什么（一个 JSON 对象 spec）。")
    spec = dict(spec)
    brighten = spec.pop("auto_brighten", True) is not False
    spec.pop("no_auto_adjust", None)                         # brightened afterwards, below
    if spec.get("preset") != "chart":
        _with_folder(sheet)
        m = _material(_source(spec))
        spec.pop("source", None)
        spec["material"] = sheet._add_material(m["source"])["id"]
    sheet.add_object({**spec, "no_auto_adjust": True})
    index = len(sheet.project.objects) - 1
    notice = own_colour_notice(sheet, index)
    if brighten and spec.get("preset") != "chart":
        fine, _ = _builds()
        snap = pj.Project(json.loads(json.dumps(sheet.project.data)), sheet.project.path)
        try:
            new = model.job_auto_adjust(fine, snap, index, only_if_dark=True)
        except Exception:                                   # no brightening, no message
            traceback.print_exc(file=sys.stderr)
            new = None
        if new is not None:
            sheet.update_object(index, {"adjust": new})
            notice = (notice or "") + "自动拉亮了这幅图（调色里的曝光和阴影）。"
    return {"project": sheet.project.data, "index": index, "notice": notice}


OWN_COLOUR_SAID = "第 {view} 张图是灰的、只有一小块带颜色：这一块按原图的颜色上色。"
OWN_COLOUR_ONLY_ONE = "两张图都带一小块颜色，只有第 2 张能上色，第 1 张按灰度刻。"
OWN_COLOUR_FIRST = "第 1 张图带一小块颜色，但只有第 2 张能上色，这次按灰度刻。要保留颜色，把带颜色的图排在第 2 张。"
OWN_COLOUR_SINGLE = "这张图带一小块颜色，但单张图不能上色，这次按灰度刻。要保留颜色，和一张灰图一起做成黑白两帧切换，带颜色的排在第 2 张。"


def own_colour_notice(sheet, index):
    """What the window says about a material that brings its own colour (importer.own_colour_tint): tinted, or why
    not; None when the object has no such picture (or a tint of its own mask)."""
    obj = sheet.project.objects[index]
    preset = obj.get("preset")
    t = obj.get("tint")
    if preset not in importer.OWN_COLOUR_PRESETS + ("single",) or (isinstance(t, dict) and "mask" in t):
        return None
    try:
        specs = presets.material_specs(sheet.project.resolved(index))
        if preset == "animation" and len(specs) != 2:
            return None
        found = dict(importer.coloured_frames(specs))
    except (ProjectError, OSError, KeyError):
        return None
    if isinstance(t, dict) and t.get("auto"):
        return OWN_COLOUR_ONLY_ONE if len(found) > 1 else OWN_COLOUR_SAID.format(view=int(t.get("view", 2)))
    if not found:
        return None
    return OWN_COLOUR_SINGLE if preset == "single" else OWN_COLOUR_FIRST


# ---------------------------------------------------------------- arrows
def cmd_arrow_for(req):
    c = req.get("centre", req.get("center", req.get("center_mm")))
    try:
        c = (float(c[0]), float(c[1]))
        old = float(req.get("old_arrow", presets.ARROW_UPRIGHT))
        old_c = req.get("old_centre")
        old_c = None if old_c is None else (float(old_c[0]), float(old_c[1]))
    except (TypeError, ValueError, IndexError, KeyError):
        raise server.ApiError("arrow_for 要给出 centre（[x, y] 毫米），可以带 old_arrow（度）。") from None
    preset = req.get("preset")
    if preset not in presets.PRESETS:
        raise server.ApiError(f"不认识的效果：{preset!r}。")
    arrow = round(presets.arrow_for(preset, c, old, old_c), 1) % 360.0
    kind = presets.view_kind(c, arrow)
    name = presets.arrow_name(c, arrow)
    changed = _off(arrow, old) > 0.05
    note = presets.view_note(preset, c, arrow)
    size = req.get("size")
    if size is not None:
        try:
            w, h = float(size[0]), float(size[1])
            ring = req.get("ring") or [pj.NOMINAL_RADII[0], pj.NOMINAL_RADII[1] - pj.EDGE_MARGIN_MM]
            fit = presets.fit_report({"center_mm": list(c), "size_mm": [w, h], "arrow_deg": arrow}, float(ring[0]), float(ring[1]))
            outside = 1.0 - fit["inside_share"]
            if outside >= 0.01:
                note += (f" Placed like this, about {100 * outside:.0f}% falls outside the recordable area." if lang.english()
                         else f"这样放约 {100 * outside:.0f}% 落在能刻的范围外。")
        except (TypeError, ValueError, IndexError, ProjectError):
            pass
    need = presets.needed_view(preset)
    why = status = None
    if changed and need is not None:
        why = f"{presets.EFFECT_WORDS[preset]}要{presets.VIEW_WORDS[need]}着看"
        turn = (arrow - presets.ARROW_UPRIGHT) % 360.0
        how = "正放" if _off(turn, 0.0) < 0.05 else (name or f"箭头 {arrow:.1f}°")
        status = f"{why}：观看方向改成了{how}" + (f"（看的时候先把盘{presets.turn_words(turn)}）" if _off(turn, 0.0) >= 0.05 else "") + "。"
        if lang.english():                                  # written whole in English (Geometry.ArrowStatus says the same)
            view_en = "turning the disc left and right" if need == "turn" else "tilting the disc up and down"
            how_en = ("upright" if _off(turn, 0.0) < 0.05 else
                      presets.ARROW_NAMES_EN.get(name, name) if name else f"arrow {arrow:.1f}°")
            why = f"{lang.t(presets.EFFECT_WORDS[preset])} is viewed by {view_en}"
            status = (f"{why}: the viewing direction is now {how_en}"
                      + (f" (when viewing, first turn the disc {presets.turn_words_en(turn)})" if _off(turn, 0.0) >= 0.05 else "") + ".")
    return {"arrow": arrow, "kind": kind, "name": name, "changed": changed, "note": note, "why": why, "status": status}


def cmd_turn_picture(req):
    """画面转 90°: the picture turns under its arrow. The arrow and the centre stay, the
    picture's own width and height swap, the crop turns with the picture, and the frames are taken again turned
    (the convergence measured on them): one server.Editor.update_object."""
    sheet = _sheet(req)
    index = _index(req, sheet)
    obj = sheet.project.objects[index]
    src = obj.get("source")
    if not isinstance(src, dict):
        raise server.ApiError("这个对象不是从素材放上去的，没法转画面方向。")
    if req.get("to") is not None:                          # the 画面方向 box: the direction itself
        if req["to"] not in importer.TURNS:
            raise server.ApiError("画面方向只有不转、顺时针转 90°、转 180°、逆时针转 90°。")
        by = (int(req["to"]) - int(src.get("turn") or 0)) % 360
        if not by:
            return {"project": sheet.project.data, "turn": int(src.get("turn") or 0)}
    else:
        by = req.get("by", 90)
        if by not in (90, -90, 180, 270):
            raise server.ApiError("画面只能转 90°（顺时针）、-90°（逆时针）或 180°。")
        by %= 360
    _with_folder(sheet)
    try:
        place = Place(sheet.project.resolved(index))
    except ProjectError as e:
        raise server.ApiError(str(e)) from None
    w, h = place.own_size
    if by != 180:
        w, h = h, w
    changes = {"turn": (int(src.get("turn") or 0) + by) % 360,
               "place": {"center_mm": [round(place.centre[0], 2), round(place.centre[1], 2)], "size_mm": [round(w, 1), round(h, 1)],
                         "arrow_deg": round((presets.ARROW_UPRIGHT + place.turn_deg) % 360.0, 1)}}
    crop = obj.get("crop")
    if crop:
        l, t, r, b = (float(v) for v in crop)
        crop = {90: (1 - b, l, 1 - t, r), 270: (t, 1 - r, b, 1 - l), 180: (1 - r, 1 - b, 1 - l, 1 - t)}[by]
        changes["crop"] = [round(min(max(v, 0.0), 1.0), 5) for v in crop]
    sheet.update_object(index, changes)
    out = {"project": sheet.project.data, "turn": changes["turn"]}
    if _too_far(sheet.project.objects[index]):                 # the convergence could not be measured on the turned frames
        out["notice"] = converge_note(sheet.project.objects[index])
    return out


# ---------------------------------------------------------------- the project's settings, adjustments
def cmd_calibration(req):
    return _sheet(req).calibration()


def cmd_read_discproj(req):
    """path -> the calibration of a DiscImageStudio project (*.discproj) as a project writes it in ("calibration": the
    six numbers and where they are from), and the lines that show it. The start window and DIS 标定… read the file here
    and write the numbers into the project."""
    import datetime
    from . import geometry
    path = str(req.get("path") or "")
    if not path.lower().endswith(".discproj") or not os.path.isfile(path):
        raise server.ApiError("要选一个 DiscImageStudio 工程文件（.discproj）。")
    try:
        p = geometry.load_discproj(path)
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise server.ApiError(f"这个文件读不出标定：{e}") from None
    stamp = datetime.datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M:%S")
    digest = pj.file_sha256(path)
    cal = {"inner_mm": p.inner_mm, "outer_mm": p.outer_mm, "total_sectors": p.total_sectors, "pitch_linear": p.pitch_linear,
           "pitch_quadratic": p.pitch_quadratic, "pitch_cubic": p.pitch_cubic,
           "source": f"{os.path.basename(path)}, {stamp}, SHA-256 {digest[:16]}"}
    return {"calibration": cal, "file": os.path.basename(path), "modified": stamp,
            "lines": pj.calibration_lines(p, f"DiscImageStudio 工程文件 {os.path.basename(path)}", False)}


def cmd_set_calibration(req):
    sheet = _sheet(req)
    choice = req.get("choice", req.get("value"))
    if not (choice in (None, "", "auto") or isinstance(choice, (str, dict))):
        raise server.ApiError("标定要选“自动”，或者给一个 .discproj 文件。")
    sheet.set_calibration(choice)
    return {"project": sheet.project.data, "calibration": sheet.calibration()}


def cmd_set_project_adjust(req):
    sheet = _sheet(req)
    sheet.set_project_adjust(req.get("adjust"))
    return {"project": sheet.project.data}


def cmd_auto_adjust(req):
    """The 自动拉亮 button: server.Editor.auto_adjust (the object built once here, kept for its previews)."""
    from .studio import model
    sheet = _sheet(req)
    index = _index(req, sheet)
    if sheet.project.objects[index].get("preset") == "chart":
        raise server.ApiError("测试图不用拉亮。")
    fine, _ = _builds()
    try:
        new = model.job_auto_adjust(fine, sheet.project, index, only_if_dark=False)
    except (ProjectError, OSError, ValueError, KeyError) as e:
        raise server.ApiError(f"算不出自动拉亮：{e}") from None
    sheet.update_object(index, {"adjust": new})
    return {"project": sheet.project.data, "notice": "自动拉亮了这幅图（调色里的曝光和阴影）。"}


def cmd_auto_span(req):
    """缩小 / 放宽取帧范围: server.Editor.auto_span takes the frames again from a stretch of the source chosen so that
    neighbouring frames move apart by the middle of the good range (health.SPREAD)."""
    import re
    sheet = _sheet(req)
    index = _index(req, sheet)
    _with_folder(sheet)
    r = sheet.auto_span(index)
    src = sheet.project.objects[index].get("source") or {}
    target = re.search(r"目标每对远近错开 ([\d.]+) mm", r.get("notice") or "")
    notice = (f"重新取了帧：现在取素材第 {src.get('first')} 到 {src.get('last')} 帧"
              + (f"，让相邻两帧远近错开约 {target.group(1)} 毫米" if target else "") + "。可以撤销。")
    return {"project": sheet.project.data, "notice": notice}


# ---------------------------------------------------------------- export and burning (server.Editor's, unchanged)
class Desk(server.Editor):
    """The engine's one export and one burner, as long as it runs: server.Editor.start_export / _export and the
    burn steps, on the project file the window saved (so it is not saved again here)."""

    def __init__(self, burner=None):
        super().__init__(_UNUSED_WORKSPACE)
        self.saved = True
        if burner is not None:
            self.burner = burner

    def state(self, selected=None):
        return {}

    def save(self, path=None):                             # the window saved the project before it asked
        return {}


def _make_burner():
    """burn.Burner, or the stand-in named by HOLO_ENGINE_BURNER for testing ("module:Class", or "file.py:Class",
    which the packaged engine can load too): nothing here ever burns a disc unless the person at the window
    confirmed it."""
    spec = os.environ.get("HOLO_ENGINE_BURNER")
    if not spec:
        return None
    module, _, name = spec.rpartition(":")
    if module.lower().endswith(".py"):
        import importlib.util
        found = importlib.util.spec_from_file_location("holo_engine_burner", module)
        mod = importlib.util.module_from_spec(found)
        found.loader.exec_module(mod)
    else:
        mod = importlib.import_module(module)
    return getattr(mod, name)()


_desk = None


def _the_desk():
    global _desk
    if _desk is None:
        _desk = Desk(_make_burner())
    return _desk


def cmd_export_start(req):
    path = req.get("path")
    if not isinstance(path, str) or not path:
        raise server.ApiError("先保存工程：导出的是存好的工程文件。")
    desk = _the_desk()
    with desk.lock:
        if desk.export_state.get("state") == "running":
            raise server.ApiError("正在导出，等它结束。")
        try:
            desk.project = pj.load(path)
        except OSError as e:
            raise server.ApiError(f"打不开工程文件：{e.strerror or e}") from None
        except ValueError as e:
            raise server.ApiError(f"工程文件读不了：{e}") from None
        check = req.get("check") or "quick"
        if check not in ("quick", "full", "none"):
            raise server.ApiError("导出后的核对只有“抽块”（quick）、“整盘”（full）和“不核对”（none）。")
        out = req.get("out") or desk.state_default_iso()
        return desk.start_export(out, req.get("calibration_id"), bool(req.get("overwrite")), check,
                                 bool(req.get("dry_run")), int(req.get("jobs") or 0))


def cmd_export_status(req):
    return _the_desk().export_status()


def cmd_burn_check(req):
    return _the_desk().burn_check(req.get("iso"))


def cmd_burn_start(req):
    return _the_desk().burn_start(req.get("iso"), req.get("confirmed"),
                                  req.get("who") or "在 Disc Diffraction Studio 的刻录窗口里勾选确认后点击开始")


def cmd_burn_status(req):
    return _the_desk().burn_status()


def cmd_burn_verify(req):
    return _the_desk().burn_verify(req.get("iso"), req.get("log_dir"))


# ---------------------------------------------------------------- background: checks, hints, previews
def cmd_issues(req):
    sheet = _sheet(req)
    issues = pj.validate(sheet.project)
    names = sheet.project.names()
    rank = {"experimental": 1, "error": 2}
    levels = {}
    for i in issues:
        if i["level"] not in rank:
            continue
        for k, n in enumerate(names):
            if n == i["object"] and rank[i["level"]] > rank.get(levels.get(str(k)), 0):
                levels[str(k)] = i["level"]
    return {"issues": issues, "levels": levels, "errors": sum(1 for i in issues if i["level"] == "error")}


def _fit(sheet, index):
    from .studio import model
    r = model.job_fit(sheet.project, index, sheet.ring())
    res = sheet.project.resolved(index)
    place = Place(res)
    arrow = (presets.ARROW_UPRIGHT + place.turn_deg) % 360.0
    r["view_note"] = presets.view_note(res.get("preset"), place.centre, arrow)
    r["arrow_name"] = presets.arrow_name(place.centre, arrow, 3.0)       # within the arrow's snap
    return r


def cmd_fit(req):
    sheet = _sheet(req)
    index = _index(req, sheet)
    try:
        return _fit(sheet, index)
    except (KeyError, TypeError, ValueError) as e:
        if isinstance(e, ProjectError):
            raise
        raise server.ApiError(f"这个对象的位置读不出来：{e}") from None


def _health(sheet, index, wait=True):
    """The material health check of an object (studio.model.job_health); {"available": False,
    "error"} when the object cannot be built; None when not wait and it is not worked out yet."""
    from .studio import model
    fine, _ = _builds()
    if not wait:
        try:
            hit = fine.peek(sheet.project, index)
        except (ProjectError, OSError, KeyError, TypeError, ValueError):
            hit = None
        return hit[2].get("health") if hit is not None else None
    try:
        return model.job_health(fine, sheet.project, index)
    except (ProjectError, OSError, ValueError, KeyError) as e:
        return {"available": False, "error": str(e), "build_error": True}


def cmd_health(req):
    sheet = _sheet(req)
    return _health(sheet, _index(req, sheet))


def cmd_hints(req):
    sheet = _sheet(req)
    index = _index(req, sheet)
    project = sheet.project
    obj = project.objects[index]
    issues = pj.validate(project)
    try:
        fit = _fit(sheet, index)
    except (ProjectError, KeyError, TypeError, ValueError):
        fit = None
    chart = obj.get("preset") == "chart"
    health = None if chart else _health(sheet, index, wait=req.get("wait_health", True) is not False)
    src = obj.get("source") if isinstance(obj.get("source"), dict) else None
    try:
        total = sheet._source_frames(src) if src else None
    except Exception:                                      # the source is gone: no 取帧范围 buttons
        total = None
    rows = hints.hint_rows(issues, health, fit, obj, name=project.names()[index], source_frames=total)
    return {"rows": rows, "pending": health is None and not chart}


def cmd_preview(req):
    from .studio import model
    sheet = _sheet(req)
    index = _index(req, sheet)
    quality = req.get("quality", "fine")
    if quality not in QUALITIES:
        raise server.ApiError("预览的质量只有 quick（粗）和 fine（细）。")
    try:
        turn, tilt = float(req.get("turn") or 0.0), float(req.get("tilt") or 0.0)
        size = max(32, min(int(req.get("size") or PREVIEW_SIZE), 1024))
    except (TypeError, ValueError):
        raise server.ApiError("预览的角度和大小要是数字。") from None
    white = req.get("white")
    if white is not None:
        try:
            white = float(white)
        except (TypeError, ValueError):
            white = None
        white = white if white is not None and math.isfinite(white) and white > 0 else None
    fine, quick = _builds()
    hit = fine.peek(sheet.project, index) if quality == "quick" else None
    if hit is not None:                                    # built finely already (only the view changed): that, as quick
        pic, note, cache = hit
        quality = "fine"
    elif quality == "quick":
        pic, note, cache = quick.get(sheet.project, index, cell_mm=model.QUICK_CELL_MM)
    else:
        pic, note, cache = fine.get(sheet.project, index)
    v = pj.preview(sheet.project, index, turn, tilt, size, built=(pic, note), cache=cache, white=white)
    return {"left": _b64png(v["left"]), "right": _b64png(v["right"]), "quality": quality, "white": float(v["white"]),
            "own_white": float(v["own_white"]), "size": [int(v["left"].shape[1]), int(v["left"].shape[0])],
            "cell_mm": float(pic.cell_mm)}


# ---------------------------------------------------------------- the frame picker: every frame of a material, small
_strips = collections.OrderedDict()
_strips_lock = threading.Lock()


def cmd_frame_strip(req):
    """source, height, turn, flip_vertical, most -> {"frames": [frame numbers], "jpgs": [base64 JPEG], "total", "fps",
    "step", "size": [w, h]}: every frame of a material (every step-th when it has more than `most`, default 600),
    `height` pixels high, turned upright as chosen, for the window's frame picker (it plays them and shows them on
    a time line). A video is read in one pass (importer.video_strip). Kept for the last few materials."""
    import io
    from PIL import Image
    m = _material(_source(req))
    info, n = m["info"], int(m["frames"])
    try:
        height = max(32, min(int(req.get("height") or 240), 720))
        most = max(2, min(int(req.get("most") or 600), 2000))
    except (TypeError, ValueError):
        raise server.ApiError("小图的高度要是数字。") from None
    try:
        turn = importer._turn_of(req.get("turn") or 0)
    except ProjectError as e:
        raise server.ApiError(str(e)) from None
    flip = bool(req.get("flip_vertical"))
    step = max(1, math.ceil(n / most))
    key = (json.dumps(m["source"]), repr(_probe_key(m["source"])), height, turn, flip, step)
    with _strips_lock:
        if key in _strips:
            _strips.move_to_end(key)
            return _strips[key]
    w, h = m["size"]
    if turn in (90, 270):
        w, h = h, w
    shown = (max(2, int(round(w * height / h / 2)) * 2), height)
    if info["kind"] == "video":
        read = (shown[1], shown[0]) if turn in (90, 270) else shown
        pairs = []
        for k, a in importer.video_strip(m["source"], read, step):
            im = Image.fromarray(a)
            if flip:
                im = im.transpose(Image.FLIP_TOP_BOTTOM)
            pairs.append((k, im.rotate(-turn, expand=True) if turn else im))
    else:
        indices = list(range(0, n, step))
        pairs = list(zip(indices, importer.frame_images(m["source"], indices, info, flip, depth=8, turn=turn)))
    numbers, jpgs = [], []
    for k, im in pairs:
        im = im.convert("RGB")
        if im.size != shown:
            im = im.resize(shown, Image.BILINEAR)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        numbers.append(int(k))
        jpgs.append(base64.b64encode(buf.getvalue()).decode("ascii"))
    out = {"frames": numbers, "jpgs": jpgs, "total": n, "fps": float(info["fps"]) if info.get("fps") else None, "step": step,
           "size": [int(shown[0]), int(shown[1])]}
    with _strips_lock:
        _strips[key] = out
        while len(_strips) > 4:
            _strips.popitem(last=False)
    return out


# ---------------------------------------------------------------- the preview kit: what the window draws the preview from
# The window draws the diffraction preview itself, at once, for any pose and any adjustment (no waiting for the
# engine while a slider moves). What viewing.render_grid works out is, for every point of the
# preview,
#     (1 - sum of shares) * response(filler, u) + sum over the views of share * response(carrier, u * stretch)
# with share = (the view's level, in 32 steps) * (the view's share of the turns), and
#     level = gain * brightness * channel(adjusted picture)        (presets, multiview.Picture.build).
# The kit is everything in there that does not depend on the pose or on the adjustments: the response tables, the
# nominal pose, and per view the picture BEFORE the adjustments (as 8-bit sRGB, already shifted, masked and turned
# the way the object is built), its channel, gain and share of the turns. An object whose views cannot be followed
# back to its pictures (a tint, "source" sampling, cells or tone interleave) gets its shares as built instead
# ("tone": false): the window then asks again whenever the adjustments change.
KIT_VERSION = 1
_kit_lock = threading.Lock()                               # one object is followed at a time
_kit_trace = threading.local()
_kits = collections.OrderedDict()
_kits_lock = threading.Lock()
_kit_plain = set()                                         # keys (without adjustments) of objects that cannot be followed
_tables = {}
_tables_lock = threading.Lock()
TONE_KEYS = ("adjust", "adjust_all", "brightness")
_FOLLOWED = ("cells_of", "linear_rgb_cells", "channel_of", "shift_on_cells")


def _noted(name, fn):
    def run(*args, **kw):
        out = fn(*args, **kw)
        log = getattr(_kit_trace, "log", None)
        if log is not None:
            log.append((name, args, kw, out))
        return out
    run.__wrapped__ = fn
    return run


class _Followed:
    """While it is open, what THIS thread asks of frames.cells_of, linear_rgb_cells, channel_of and shift_on_cells
    is noted (arguments and results); every other thread gets the plain functions' answers, unchanged. The plain
    functions are back on the module when it closes."""

    def __enter__(self):
        _kit_lock.acquire()
        self.plain = {n: getattr(frames, n) for n in _FOLLOWED}
        for n, fn in self.plain.items():
            setattr(frames, n, _noted(n, fn))
        _kit_trace.log = self.log = []
        return self

    def __exit__(self, *exc):
        _kit_trace.log = None
        for n, fn in self.plain.items():
            setattr(frames, n, fn)
        _kit_lock.release()
        return False


def _bound(fn, args, kw):
    import inspect
    b = inspect.signature(fn).bind(*args, **kw)
    b.apply_defaults()
    return b.arguments


def _follow(log, pic, where, place):
    """Per view of a built picture: (linear RGB of its picture before any adjustment, how much of each cell is the
    picture's (0..1), the channel), all on the picture's cells and carried the way the object's views were (shifted,
    its edge strips masked, turned); None when the views cannot be followed back to pictures that way. It is tried
    on what was built: the same steps on the views as built must give the picture's levels."""
    from .multiview import resample
    if pic.interleave != "tracks" or pic.overlays:
        return None
    shifted = [e for e in log if e[0] == "shift_on_cells"]
    if len(shifted) != 1:
        return None
    a = _bound(frames.shift_on_cells, shifted[0][1], shifted[0][2])
    views_in = list(a["views"])
    if not views_in:
        return None
    channel_of = {id(e[3]): (e[1][0], e[1][1] if len(e[1]) > 1 else e[2].get("channel")) for e in log if e[0] == "channel_of"}
    cells = {}
    for name, args, kw, out in log:
        if name == "cells_of":
            b = _bound(frames.cells_of, args, kw)
            for s, arr in zip(list(b["specs"]), out):
                cells[id(arr)] = (s, b["nx"], b["ny"], b["crop"])
        elif name == "linear_rgb_cells":
            b = _bound(frames.linear_rgb_cells, args, kw)
            cells[id(out)] = (b["spec"], b["nx"], b["ny"], b["crop"])
    per_view = []
    for v in views_in:
        hit = channel_of.get(id(v))
        src = cells.get(id(hit[0])) if hit is not None else None
        if src is None:
            return None
        ch = hit[1]
        ch = "luminance" if ch in (None, "luminance", "grey", "gray") else ch
        if ch not in ("luminance", "R", "G", "B"):
            return None
        per_view.append((src, ch))
    plain = {}
    for (spec, nx, ny, crop), _ in per_view:
        k = (json.dumps(spec, sort_keys=True, default=repr), nx, ny, repr(crop))
        if k not in plain:
            plain[k] = (frames.linear_rgb_cells(spec, nx, ny, crop, None), k)
    rgb_of = [plain[(json.dumps(s[0], sort_keys=True, default=repr), s[1], s[2], repr(s[3]))][0] for s, _ in per_view]

    def carried(images):
        out, _ = frames.shift_on_cells(images, a["shifts_mm"], a["cell_mm"], a["mask_edges"])
        if where.free:
            out = presets._freely_turned({"views": out, "carriers": ()}, [], place, where)[0]["views"]
        elif where.quarter:
            out = [np.ascontiguousarray(np.rot90(np.asarray(o), where.quarter)) for o in out]
        done = []
        for o in out:
            o = np.asarray(o, dtype=np.float64)
            if o.shape != (pic.ny, pic.nx):
                o = resample(o, (pic.ny, pic.nx))
            o = np.clip(o, 0.0, 1.0)
            if pic.mask is not None:
                o = np.where(pic.mask, o, 0.0)
            done.append(o)
        return done

    planes = [carried([np.ascontiguousarray(rgb[..., m]) for rgb in rgb_of]) for m in range(3)]
    whole = carried([np.ones(rgb.shape[:2]) for rgb in rgb_of])
    made = []
    for s, (_, ch) in enumerate(per_view):
        rgb = np.stack([planes[m][s] for m in range(3)], axis=-1)
        made.append((rgb, whole[s], ch, frames.channel_of(rgb, ch)))
    out = []
    for v in range(pic.n_views):                           # a picture may be shown by two views (单张图, left and right)
        for s in ([v] if v < len(made) else []) + [s for s in range(len(made)) if s != v]:
            if float(np.max(np.abs(np.clip(made[s][3] * pic.gains[v], 0.0, 1.0) - pic.levels[v]))) <= 2e-3:
                out.append(made[s][:3])
                break
        else:
            return None                                    # not how this object's views were made
    return out


def _response_tables(carriers):
    """{key: (n, 3) float32} of viewing.Response's tables for these carriers (LED lamp, 0.01 acceptance, as the
    previews), each worked out once, and the u the tables run over (0 .. u_max in n steps)."""
    need = {str(viewing.carrier_key(c)): c for c in carriers}
    with _tables_lock:
        missing = [c for k, c in need.items() if k not in _tables]
    if missing:
        r = viewing.Response(missing, "led", 0.01)
        with _tables_lock:
            for c in missing:
                _tables[str(viewing.carrier_key(c))] = np.ascontiguousarray(r.table[viewing.carrier_key(c)], dtype=np.float32)
            _tables["u"] = (float(r.u[-1]), int(r.u.size))
    with _tables_lock:
        return {k: _tables[k] for k in need}, _tables["u"]


def _b64(array, dtype):
    return base64.b64encode(np.ascontiguousarray(array, dtype=dtype).tobytes()).decode("ascii")


def _kit_cell(res, size):
    """The cell the kit's object is built on: about one preview pixel (never finer than the object's own cells)."""
    where = Place(res)
    w = where.own_size[0] if where.free else where.size[0]
    own = float(res.get("cell_mm", presets.CELL))
    return max(own, round(min(max(w / size, 0.10), 0.40), 2))


def _make_kit(res, name, size, toned):
    """The kit of one object (resolved, on the kit's cells). toned: built with its adjustments and brightness, the
    shares as built (the window cannot change them)."""
    from .multiview import CELL_DITHER, TURN_LEVELS, DiscLayout, linear_to_srgb
    if toned:
        pic, note = presets.build_object(res, name)
        followed = None
    else:
        with _Followed() as f:
            pic, note = presets.build_object(res, name)
        where = Place(res)
        followed = _follow(f.log, pic, where, where.as_drawn())
        if followed is None:
            return None
    strings.save_cache()
    d = note["design"]
    layout = DiscLayout([pic])
    tables, (u_max, n) = _response_tables(layout.carriers_used())
    k = int(d.get("quarter_turns", 0))
    if "aim_mm" in d:
        x, y = d["aim_mm"]
    else:
        x, y = pic.center_mm
        for _ in range(k):
            x, y = y, -x
    pose = viewing.facing_pose((x, y), d["u_cyclopean"], d["eye_distance_mm"], lamp_side=d["lamp_side"])
    x0, x1, y0, y1 = pic.bounds()
    free = "turn_deg" in d
    if free:                                               # as project.preview: a grid turned with the picture
        w, h = d["own_size_mm"]
        step = w / size
        nx, ny = size, int(round(h / step))
        a = np.radians(d["turn_deg"])
        lx = -w / 2 + (np.arange(nx) + 0.5) * step
        ly = h / 2 - (np.arange(ny) + 0.5) * step
        LX, LY = np.meshgrid(lx, ly)
        X = pic.center_mm[0] + LX * np.cos(a) - LY * np.sin(a)
        Y = pic.center_mm[1] + LX * np.sin(a) + LY * np.cos(a)
        grid = {"kind": "turned", "cx": float(pic.center_mm[0]), "cy": float(pic.center_mm[1]), "w_mm": float(w), "h_mm": float(h),
                "deg": float(d["turn_deg"])}
    else:
        step = (x1 - x0) / size
        nx, ny = int(round((x1 - x0) / step)), int(round((y1 - y0) / step))
        X, Y = np.meshgrid(x0 + (np.arange(nx) + 0.5) * step, y1 - (np.arange(ny) + 0.5) * step)
        grid = {"kind": "box", "x0": float(x0), "y1": float(y1)}
    j, i, inside = pic.cell_index(X, Y)

    def stretch_of(c):
        s = c.stretch() if hasattr(c, "strings") else None
        return None if s is None else _b64(s[j, i], np.float32)

    def key_of(c):
        return str(viewing.carrier_key(c))

    views, extra = [], []
    if followed is not None:
        for v in range(pic.n_views):
            rgb, whole, ch = followed[v]
            srgb = np.clip(linear_to_srgb(rgb[j, i]) * 255.0 + 0.5, 0, 255)
            views.append({"table": key_of(pic.carriers[v]), "factor": float(pic._count[v] / pic.cycle_turns), "gain": float(pic.gains[v]),
                          "channel": ch, "rgb": _b64(srgb, np.uint8), "valid": _b64(np.clip(whole[j, i] * 255.0 + 0.5, 0, 255), np.uint8),
                          "stretch": stretch_of(pic.carriers[v])})
    else:
        shares = pic.area_shares()
        for v in range(pic.n_views):
            views.append({"table": key_of(pic.carriers[v]), "share": _b64(shares[v][j, i], np.float32), "stretch": stretch_of(pic.carriers[v])})
        for o, ov in enumerate(getattr(pic, "overlays", None) or []):
            sh = pic.overlay_shares(o)
            for s, c in enumerate(ov.carriers):
                extra.append({"table": key_of(c), "share": _b64(sh[s][j, i], np.float32), "stretch": stretch_of(c)})
    return {"version": KIT_VERSION, "tone": followed is not None, "w": int(nx), "h": int(ny), "step": float(step),
            "blur_px": float(0.06 / step) if step < 0.12 else 0.0, "grid": {**grid, "step": float(step)},
            "pose": {"left": [float(v) for v in pose.eye_left], "right": [float(v) for v in pose.eye_right],
                     "lamp": [float(v) for v in pose.lamp], "plane_deg": float(d["turn_deg"]) if free else None, "quarter": k},
            "u_max": u_max, "n": n, "tables": {key: _b64(t, np.float32) for key, t in tables.items()},
            "off_layout": str(viewing.carrier_key(layout.off_byte)), "off_picture": str(viewing.carrier_key(pic.off_byte)),
            "inside": _b64(inside, np.uint8), "dither": _b64(CELL_DITHER[j % 4, i % 4], np.float32), "levels": int(TURN_LEVELS),
            "views": views, "extra": extra, "cell_mm": float(pic.cell_mm)}


def cmd_preview_kit(req):
    """index, size -> the kit of that object (see above). "tone": true: it holds for every adjustment and brightness
    (the window works them in itself); false: for the ones the project has now. "key": what it was made from."""
    sheet = _sheet(req)
    index = _index(req, sheet)
    try:
        size = max(32, min(int(req.get("size") or PREVIEW_SIZE), 512))
    except (TypeError, ValueError):
        raise server.ApiError("预览的大小要是数字。") from None
    project = sheet.project
    res = project.resolved(index)
    name = project.names()[index]
    stamps = []
    for s in presets.material_specs(res):
        p = frames.spec_path(s)
        stamps.append((p, os.path.getmtime(p) if os.path.exists(p) else 0))
    res["cell_mm"] = _kit_cell(res, size)
    toned_res = {k: v for k, v in res.items() if k != "source"}
    plain_res = {k: v for k, v in toned_res.items() if k not in TONE_KEYS}
    tail = repr(stamps) + name + f"|{size}|kit {KIT_VERSION}"
    plain_key = json.dumps(plain_res, sort_keys=True, ensure_ascii=False) + tail
    toned_key = json.dumps(toned_res, sort_keys=True, ensure_ascii=False) + tail + "|toned"

    def kept(key):
        with _kits_lock:
            hit = _kits.get(key)
            if hit is not None:
                _kits.move_to_end(key)
            return hit

    def keep(key, kit):
        with _kits_lock:
            _kits[key] = kit
            while len(_kits) > 6:
                _kits.popitem(last=False)
        return kit

    with _kits_lock:
        plain_only = plain_key in _kit_plain
    if not plain_only:
        hit = kept(plain_key)
        if hit is not None:
            return hit
        kit = _make_kit(dict(plain_res), name, size, toned=False)
        if kit is not None:
            return keep(plain_key, kit)
        with _kits_lock:
            _kit_plain.add(plain_key)
    hit = kept(toned_key)
    if hit is not None:
        return hit
    return keep(toned_key, _make_kit(res, name, size, toned=True))


# ---------------------------------------------------------------- the commands
FOREGROUND = {"ring": cmd_ring, "update_object": cmd_update_object, "frames": cmd_frames, "add_object": cmd_add_object,
              "probe": cmd_probe, "thumbs": cmd_thumbs, "arrow_for": cmd_arrow_for, "turn_picture": cmd_turn_picture,
              "calibration": cmd_calibration, "set_calibration": cmd_set_calibration, "read_discproj": cmd_read_discproj,
              "set_project_adjust": cmd_set_project_adjust, "auto_adjust": cmd_auto_adjust, "auto_span": cmd_auto_span,
              "export_start": cmd_export_start, "export_status": cmd_export_status, "burn_check": cmd_burn_check,
              "burn_start": cmd_burn_start, "burn_status": cmd_burn_status, "burn_verify": cmd_burn_verify}
BACKGROUND = {"issues": cmd_issues, "fit": cmd_fit, "health": cmd_health, "hints": cmd_hints, "preview": cmd_preview,
              "preview_kit": cmd_preview_kit, "frame_strip": cmd_frame_strip}
COMMANDS = {"ping": cmd_ping, **FOREGROUND, **BACKGROUND}


def priority(req):
    """Which background request is taken first: lower first."""
    cmd = req.get("cmd")
    if cmd == "preview":
        return 0 if req.get("quality") == "quick" else 2
    if cmd == "preview_kit":                               # the selected object's at once; the others' (prefetch) after the rest
        return 3 if req.get("prefetch") else 0
    return {"frame_strip": 0, "issues": 1, "fit": 1, "hints": 2, "health": 3}.get(cmd, 3)


def queue_key(req):
    """The key a background request is made stale by: its "key" (default: the command and the object), and for a
    preview its quality, so that the quick and the fine preview of one change do not cancel each other."""
    key = req.get("key")
    if not isinstance(key, str) or not key:
        key = f"{req.get('cmd')}:{req.get('index')}" if "index" in req else str(req.get("cmd"))
    return f"{key}#{req.get('quality', 'fine')}" if req.get("cmd") == "preview" else key


# ---------------------------------------------------------------- one line in, one line out
def _error_text(e):
    if isinstance(e, (server.ApiError, ProjectError)):
        return str(e)
    traceback.print_exception(type(e), e, e.__traceback__, file=sys.stderr)
    return f"后台出错：{type(e).__name__}：{e}（详细情况记在日志里）"


def run(req):
    """(ok, result or error text) of one request."""
    fn = COMMANDS.get(req.get("cmd"))
    if fn is None:
        return False, f"引擎不认识“{req.get('cmd')}”这个命令。"
    try:
        return True, fn(req)
    except Exception as e:                                 # the engine goes on; the details go to the log
        return False, _error_text(e)


def answer(line):
    """The answer (a dict) to one request line, worked out at once (serve() queues them)."""
    try:
        req = json.loads(line)
    except ValueError:
        return {"id": None, "ok": False, "error": "收到的请求不是一行完整的 JSON。"}
    if not isinstance(req, dict):
        return {"id": None, "ok": False, "error": "请求要是一个 JSON 对象。"}
    ok, value = run(req)
    out = {"id": req.get("id"), "ok": ok, ("result" if ok else "error"): value}
    if "rev" in req:
        out["rev"] = req["rev"]
    return out


class _Job:
    __slots__ = ("seq", "req", "qkey", "priority", "arrived")

    def __init__(self, seq, req):
        self.seq, self.req, self.qkey, self.priority, self.arrived = seq, req, queue_key(req), priority(req), time.perf_counter()


class Engine:
    """Reads requests, answers them: foreground ones in order on one thread, background ones on `workers` threads,
    only the newest of each key."""

    def __init__(self, out, workers=2):
        self.out = out
        self.out_lock = threading.Lock()
        self.front = queue.Queue()
        self.cond = threading.Condition()
        self.pending = {}                                  # queue key -> _Job not started yet
        self.latest = {}                                   # queue key -> seq of the newest request
        self.seq = itertools.count(1)
        self.stopping = False
        self.broken = False
        self.threads = [threading.Thread(target=self._front_loop, name="engine-front", daemon=True)]
        self.threads += [threading.Thread(target=self._worker, name=f"engine-back-{k}", daemon=True) for k in range(workers)]
        # one more worker that only takes quick previews: a quick preview never waits behind a running check or fine
        # preview of the change before (the coarse picture within half a second)
        self.threads.append(threading.Thread(target=self._worker, args=(True,), name="engine-quick", daemon=True))
        for t in self.threads:
            t.start()

    # ---- writing answers
    def send(self, reply):
        try:
            text = json.dumps(reply, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as e:               # something that is not JSON in a result
            traceback.print_exc(file=sys.stderr)
            text = json.dumps({"id": reply.get("id"), "ok": False, "error": f"结果写不成 JSON（{type(e).__name__}：{e}），这一步没做成。",
                               **{k: reply[k] for k in ("rev", "key") if k in reply}}, ensure_ascii=False)
        with self.out_lock:
            if self.broken:
                return
            try:
                self.out.write(text + "\n")
                self.out.flush()
            except (OSError, ValueError):                  # the window is gone
                self.broken = True

    def _reply(self, req, ok, value, extra=None):
        out = {"id": req.get("id"), "ok": ok}
        if ok:
            out["result"] = _clean(value)
        else:
            out["error"] = value
        if "rev" in req:
            out["rev"] = req["rev"]
        if extra:
            out.update(extra)
        return out

    # ---- reading requests
    def take(self, line):
        line = line.strip()
        if not line:
            return
        try:
            req = json.loads(line)
        except ValueError:
            self.send({"id": None, "ok": False, "error": "收到的请求不是一行完整的 JSON。"})
            return
        if not isinstance(req, dict):
            self.send({"id": None, "ok": False, "error": "请求要是一个 JSON 对象。"})
            return
        cmd = req.get("cmd")
        if cmd == "ping":
            ok, value = run(req)
            self.send(self._reply(req, ok, value))
        elif cmd in BACKGROUND:
            self.submit(req)
        elif cmd in FOREGROUND:
            self.front.put(req)
        else:
            self.send(self._reply(req, False, f"引擎不认识“{cmd}”这个命令。"))

    def serve(self, inp):
        for line in inp:
            self.take(line)
            if self.broken:
                break
        self.stop()

    def stop(self, wait=10.0):
        with self.cond:
            self.stopping = True
            self.pending.clear()
            self.cond.notify_all()
        self.front.put(None)
        end = time.time() + wait
        for t in self.threads:
            t.join(max(0.0, end - time.time()))

    # ---- foreground
    def _front_loop(self):
        while True:
            req = self.front.get()
            if req is None:
                return
            t = time.perf_counter()
            ok, value = run(req)
            self.send(self._reply(req, ok, value, {"ms": round((time.perf_counter() - t) * 1000, 1)}))

    # ---- background
    def submit(self, req):
        job = _Job(next(self.seq), req)
        with self.cond:
            old = self.pending.pop(job.qkey, None)
            self.latest[job.qkey] = job.seq
            self.pending[job.qkey] = job
            self.cond.notify_all()                         # the quick-only worker may be the one this is for
        if old is not None:                                # never started: answered as stale at once
            self._send_stale(old, superseded=True)

    def _send_stale(self, job, superseded, ms=None):
        mark = {"stale": True, "superseded": superseded, "key": job.req.get("key") or job.qkey}
        if "rev" in job.req:
            mark["rev"] = job.req["rev"]
        if ms is not None:
            mark["ms"] = ms
        self.send(self._reply(job.req, True, dict(mark), {k: v for k, v in mark.items() if k != "superseded"}))

    def _worker(self, quick_only=False):
        def ready():
            return [j for j in self.pending.values() if not quick_only or j.priority == 0]

        while True:
            with self.cond:
                while not self.stopping and not ready():
                    self.cond.wait()
                if self.stopping:
                    return
                job = min(ready(), key=lambda j: (j.priority, j.seq))
                del self.pending[job.qkey]
            t = time.perf_counter()
            ok, value = run(job.req)
            ms = round((time.perf_counter() - t) * 1000, 1)
            with self.cond:
                stale = self.latest.get(job.qkey) != job.seq
            if stale:
                self._send_stale(job, superseded=False, ms=ms)
                continue
            mark = {"stale": False, "key": job.req.get("key") or job.qkey, "ms": ms,
                    "waited_ms": round((t - job.arrived) * 1000, 1)}
            if "rev" in job.req:
                mark["rev"] = job.req["rev"]
            if ok and isinstance(value, dict):
                value = {**value, **mark}
            self.send(self._reply(job.req, ok, value, {k: v for k, v in mark.items() if k != "waited_ms"}))


def serve(inp, out, workers=None):
    """Answer request lines from `inp` on `out` until `inp` ends."""
    set_up()
    n = workers if workers is not None else int(os.environ.get("HOLO_ENGINE_WORKERS") or 2)
    engine = Engine(out, max(1, n))
    threading.Thread(target=_warm_up, name="engine-warm-up", daemon=True).start()
    engine.serve(inp)
    return engine


def _warm_up():
    """What the first build and preview would wait for, done while nothing is asked yet: scipy's modules (their
    first import takes about half a second) and the channel's noise spectrum (viewing.random_data_psd)."""
    try:
        import scipy.interpolate                            # noqa: F401
        import scipy.linalg                                 # noqa: F401
        import scipy.ndimage                                # noqa: F401
        viewing.random_data_psd()
    except Exception:                                      # only a head start: the work is done when it is needed
        traceback.print_exc(file=sys.stderr)


def _private_pipes():
    """(input, output) for the requests and the answers, kept to the engine alone. The process's own standard input
    becomes NUL and its standard output the log (stderr). On Windows a read waiting on a pipe blocks every other use
    of that pipe: a DLL's C runtime starting up (scipy's BLAS, imported by a build in another thread) or a child
    process (ffmpeg) asks the standard input for its file type and waits until a request arrives, which
    never comes while the window waits for that very answer. And nothing a
    library or a child process prints can get into the answers."""
    try:
        in_fd, out_fd = os.dup(sys.stdin.fileno()), os.dup(sys.stdout.fileno())
    except (AttributeError, OSError, ValueError):          # no real handles: use them as they are
        return sys.stdin, sys.stdout
    nul = os.open(os.devnull, os.O_RDWR)
    try:
        err_fd = sys.stderr.fileno()
    except (AttributeError, OSError, ValueError):
        err_fd = nul
    os.dup2(nul, 0)
    os.dup2(err_fd, 1)
    if os.name == "nt":
        import ctypes
        import msvcrt
        from ctypes import wintypes
        set_std = ctypes.windll.kernel32.SetStdHandle
        set_std.argtypes = (wintypes.DWORD, wintypes.HANDLE)
        set_std(-10 & 0xFFFFFFFF, msvcrt.get_osfhandle(0))          # STD_INPUT_HANDLE
        set_std(-11 & 0xFFFFFFFF, msvcrt.get_osfhandle(1))          # STD_OUTPUT_HANDLE
    sys.stdin = open(os.devnull, "r", encoding="utf-8")
    return (open(in_fd, "r", encoding="utf-8", errors="replace"),
            open(out_fd, "w", encoding="utf-8", newline="\n"))


def main():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    if sys.stderr is None:                                 # a program without a console that was given no log
        sys.stderr = open(os.path.join(settings_dir(), "engine.log"), "a", encoding="utf-8")
    if sys.stdin is None or sys.stdout is None:
        print("holo engine: no input or output to answer on", file=sys.stderr, flush=True)
        return 2
    inp, out = _private_pipes()
    sys.stdout = sys.stderr                                 # whatever the library prints must not reach the window
    print(f"holo engine {PROTOCOL}.{VERSION} started, pid {os.getpid()}", file=sys.stderr, flush=True)
    serve(inp, out)
    return 0
