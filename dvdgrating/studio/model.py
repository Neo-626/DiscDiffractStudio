"""The program's document and the work done behind it.

Document is server.Editor (the same rules) with undo, a few more operations (taking material off the shelf,
duplicating, reordering, cropping that keeps the scale), and without the full state report that the web page
needs after every change: the program asks for what it shows.

Pictures makes what is drawn on the disc from the source pictures (cropped as the object crops them, adjusted,
grey for the grey presets), small, cached; no building. Worker runs the slow things (building an object, its
diffraction preview, its health check, the project check) in one background thread on copies of the project;
only the newest result of each kind is handed back.
"""
import collections
import contextlib
import copy
import json
import os
import threading
import time
import traceback

import numpy as np

from .. import adjust, frames, health, importer, presets
from .. import project as pj
from ..presets import Place, ProjectError, arrow_for, needed_view, view_kind, view_note   # noqa: F401
from ..server import (PRESET_NAMES, SLOT_PRESETS, VIEW_PRESETS, WIDE, ApiError, Editor,  # noqa: F401
                      period_range, placed)

UPRIGHT = presets.ARROW_UPRIGHT
DEFAULT_AREA_MM2 = 24.0 * 24.0         # a new picture gets about this area, in the shape of its source
SIZE_LIMITS = (2.0, 130.0)
CENTRE_LIMIT = 62.0
UNDO_DEPTH = 100
PRESET_FRAMES = {"stereo": 2, "flip": 2, "single": 1, "color": 6, "animation": 8}


def wrap360(a):
    return float(a) % 360.0


def wrap180(a):
    return (float(a) + 180.0) % 360.0 - 180.0


class Frame:
    """Where a picture sits: its centre (mm, hub at 0, y up), its own size upright (w, h) and its turn
    (degrees counter-clockwise; the arrow from the picture to the viewer is at 270 + turn, see presets.Place)."""
    __slots__ = ("c", "size", "turn")

    def __init__(self, c, size, turn=0.0):
        self.c = (float(c[0]), float(c[1]))
        self.size = (float(size[0]), float(size[1]))
        self.turn = wrap360(turn)

    @classmethod
    def of_place(cls, place):
        return cls(place.centre, place.own_size, place.turn_deg)

    def copy(self, **kw):
        f = Frame(self.c, self.size, self.turn)
        for k, v in kw.items():
            setattr(f, k, v)
        return f

    @property
    def arrow(self):
        return wrap360(UPRIGHT + self.turn)

    def corners(self):
        """Bottom left, bottom right, top right, top left (as seen upright), on the disc."""
        w, h = self.size
        a = np.radians(self.turn)
        c, s = np.cos(a), np.sin(a)
        return [(self.c[0] + u * c - v * s, self.c[1] + u * s + v * c)
                for u, v in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2))]

    def to_disc(self, u, v):
        a = np.radians(self.turn)
        return (self.c[0] + u * np.cos(a) - v * np.sin(a), self.c[1] + u * np.sin(a) + v * np.cos(a))

    def local(self, x, y):
        """A disc point in the picture's own coordinates (u right, v up, as seen upright)."""
        dx, dy = x - self.c[0], y - self.c[1]
        a = np.radians(self.turn)
        return (dx * np.cos(a) + dy * np.sin(a), -dx * np.sin(a) + dy * np.cos(a))

    def contains(self, x, y):
        u, v = self.local(x, y)
        return abs(u) <= self.size[0] / 2 and abs(v) <= self.size[1] / 2

    def arrow_tip(self, extra=9.0):
        a = np.radians(self.arrow)
        r = self.size[1] / 2 + extra
        return (self.c[0] + r * np.cos(a), self.c[1] + r * np.sin(a))

    def place(self):
        """What server.placed() takes."""
        return {"center_mm": [round(self.c[0], 2), round(self.c[1], 2)],
                "size_mm": [round(self.size[0], 1), round(self.size[1], 1)], "arrow_deg": round(self.arrow, 1)}

    def key(self):
        return (round(self.c[0], 3), round(self.c[1], 3), round(self.size[0], 3), round(self.size[1], 3), round(self.turn, 3))


def best_arrows(c):
    """The best directions for a picture at centre c: upright as the disc is held, to the hub and away from it
    (looked at by turning the disc once it is upright), along the circle (by tilting it)."""
    out = [(UPRIGHT, "正放")]
    if np.hypot(*c) < 0.5:
        return out
    phi = np.degrees(np.arctan2(c[1], c[0]))
    return out + [(wrap360(phi + 180), "指向盘心"), (wrap360(phi), "背向盘心"), (wrap360(phi + 90), "沿圆周"), (wrap360(phi - 90), "沿圆周")]


def shape_of(aspect, area=DEFAULT_AREA_MM2, longest=60.0):
    """Width and height (mm) of a new picture in the shape of its source (aspect = w / h), of about `area`."""
    aspect = max(float(aspect), 1e-3)
    w, h = np.sqrt(area * aspect), np.sqrt(area / aspect)
    k = min(1.0, longest / max(w, h))
    w, h = max(SIZE_LIMITS[0], w * k), max(SIZE_LIMITS[0], h * k)
    return round(w, 1), round(h, 1)


def turn_words(turn):
    t = wrap360(turn)
    if t < 0.05 or t > 359.95:
        return ""
    if abs(t - 180) < 0.05:
        return "看时把盘转 180°"
    return f"看时把盘顺时针转 {t:.0f}°" if t < 180 else f"看时把盘逆时针转 {360 - t:.0f}°"


# ---------------------------------------------------------------- the document
class Document(Editor):
    """One project with its material shelf (server.Editor) and an undo history."""

    def __init__(self, workspace, project_path=None):
        self.revision = 0
        self.undo_stack, self.redo_stack = [], []
        super().__init__(workspace, project_path)
        self.undo_stack, self.redo_stack = [], []

    def state(self, selected=None):                     # the web page's full report: not needed here
        return {}

    # ---- undo ----------------------------------------------------------------------------------
    def snapshot(self):
        return json.dumps(self.project.data, ensure_ascii=False, sort_keys=True)

    def checkpoint(self):
        """Call before a change: what the project is now goes on the undo stack."""
        s = self.snapshot()
        if not self.undo_stack or self.undo_stack[-1] != s:
            self.undo_stack.append(s)
            del self.undo_stack[:-UNDO_DEPTH]
        self.redo_stack.clear()

    def _restore(self, s):
        self.project.data = json.loads(s)
        self._built = {}
        self.changed()

    def undo(self):
        if not self.undo_stack:
            return False
        self.redo_stack.append(self.snapshot())
        self._restore(self.undo_stack.pop())
        return True

    def redo(self):
        if not self.redo_stack:
            return False
        self.undo_stack.append(self.snapshot())
        self._restore(self.redo_stack.pop())
        return True

    def changed(self):
        self.revision += 1
        self.saved = False

    def touch(self):                                    # every Editor change goes through here
        self.changed()

    def new(self, name=None):
        out = super().new(name)
        self.undo_stack, self.redo_stack = [], []
        self.revision += 1
        return out

    def open(self, path):
        out = super().open(path)
        self.undo_stack, self.redo_stack = [], []
        self.revision += 1
        return out

    # ---- objects --------------------------------------------------------------------------------
    @property
    def objects(self):
        return self.project.objects

    def resolved(self, index):
        return self.project.resolved(index)

    def frame(self, index):
        try:
            return Frame.of_place(Place(self.resolved(index)))
        except (ProjectError, KeyError, TypeError, ValueError):
            return None

    def set_frame(self, index, frame):
        self.update_object(index, {"place": frame.place()})

    def name(self, index):
        return self.project.names()[index]

    def delete(self, index):
        self.delete_object(index)

    def duplicate(self, index):
        obj = copy.deepcopy(self.objects[index])
        obj["name"] = self._free_name()
        f = self.frame(index)
        self.objects.append(obj)
        new = len(self.objects) - 1
        if f is not None:
            self.update_object(new, {"place": f.copy(c=(min(CENTRE_LIMIT, f.c[0] + 4), max(-CENTRE_LIMIT, f.c[1] - 4))).place()})
        self.changed()
        return new

    def move_order(self, index, delta):
        """Put object `index` delta places further down the list (drawn later, on top). Returns its new index."""
        j = max(0, min(len(self.objects) - 1, index + delta))
        if j != index:
            obj = self.objects.pop(index)
            self.objects.insert(j, obj)
            self._built = {}
            self.changed()
        return j

    def remove_material(self, mid):
        """Take a material off the shelf. Objects made from it keep their pictures."""
        m = self.material(mid)
        self.materials.remove(m)
        for key in [k for k in self._thumbs if k[0] == m["id"]]:
            del self._thumbs[key]
        return m

    def material_aspect(self, m, turn=0):
        w, h = m["size"]
        return (h / w) if int(turn or 0) % 180 else (w / h)

    def crop_to(self, index, box, frame):
        """Crop object `index` to `box` (fractions left, top, right, bottom of its first picture) and put it in
        `frame`, both worked out by the caller so that the picture keeps its scale on the disc."""
        box = [round(min(max(float(v), 0.0), 1.0), 5) for v in box]
        full = box[0] <= 1e-4 and box[1] <= 1e-4 and box[2] >= 1 - 1e-4 and box[3] >= 1 - 1e-4
        self.update_object(index, {"crop": None if full else box, "place": frame.place()})

    def first_spec(self, index):
        """The picture an object is shown with (its first view's image), or None (the built-in chart)."""
        res = self.resolved(index)
        specs = self._picture_frames(res) if res.get("preset") != "chart" else []
        return specs[0] if specs else None

    def calibration_ring(self):
        """(inner, outer) radius in mm of what is written."""
        return self.ring()

    def start_export(self, out, calibration_id, overwrite=False, check="quick", dry_run=False, jobs=0):
        # an empty file name means the default one (the Editor finds it in the full state report, not made here)
        return super().start_export(out or self.state_default_iso(), calibration_id, overwrite, check, dry_run, jobs)


def speed_up(settings_dir=None, threads=None):
    """What the desktop program turns on to stay quick (the exporter leaves it off): frames kept
    once worked out for the cell grid, several frames worked at once, frame comparisons of the health check kept,
    the channel's noise spectrum kept in a file. The numbers that come out are the same as without."""
    from .. import viewing
    n = threads if threads is not None else max(1, min(8, (os.cpu_count() or 2) - 1))
    frames.enable_cell_cache(threads=n)
    health.enable_measure_cache()
    if settings_dir:
        viewing.PSD_FILE = os.path.join(settings_dir, "random_psd.npz")


# ---------------------------------------------------------------- what is drawn on the disc
class Pictures:
    """Small pictures of the objects as they go onto the disc, made from their sources. Not thread-safe: call it
    from one thread only."""

    def __init__(self, doc, width=480):
        self.doc = doc
        self.width = width
        self._base = collections.OrderedDict()           # (spec, mtime, crop, aspect, width) -> sRGB float (h, w, 3)
        self._full = collections.OrderedDict()           # (spec, mtime, width) -> (sRGB float, (W, H))
        self._lin = collections.OrderedDict()            # (base key, adjustments, colour?) -> linear light before brightness
        self._shown = collections.OrderedDict()          # key -> PIL image

    @staticmethod
    def _stamp(spec):
        p = frames.spec_path(spec)
        try:
            return os.path.getmtime(p)
        except OSError:
            return 0.0

    def _remember(self, store, key, value, most=48):
        store[key] = value
        store.move_to_end(key)
        while len(store) > most:
            store.popitem(last=False)
        return value

    SOURCE_PX = 1600                    # a source picture is read once and kept this large (longest side) for drawing

    def base(self, spec, crop, aspect, width=None):
        """sRGB 0..1 array of the picture as the object crops it (the crop given, cut to the aspect around its
        middle, as frames.crop_box does), `width` pixels on its longer side. Made from the kept copy of the
        source, so that changing the crop or the shape does not read the file again."""
        from PIL import Image
        width = int(width or self.width)
        key = (spec, self._stamp(spec), json.dumps(crop), round(float(aspect), 5), width)
        if key in self._base:
            self._base.move_to_end(key)
            return self._base[key]
        im, (W, H) = self._source(spec)
        k = im.width / W
        x0, y0, x1, y1 = frames.crop_box((W, H), crop, aspect)
        part = im.crop((x0 * k, y0 * k, max(x1 * k, x0 * k + 1), max(y1 * k, y0 * k + 1)))
        w, h = (width, max(4, int(round(width / aspect)))) if aspect >= 1 else (max(4, int(round(width * aspect))), width)
        part = part.resize((w, h), Image.BILINEAR if part.width > w else Image.BICUBIC)
        return self._remember(self._base, key, np.asarray(part, dtype=np.float64) / 255.0)

    def _source(self, spec):
        """The source picture as a PIL image no larger than SOURCE_PX, and its own size."""
        from PIL import Image
        key = ("src", spec, self._stamp(spec))
        if key in self._full:
            self._full.move_to_end(key)
            return self._full[key]
        im = frames.open_rgb(spec)
        size = im.size
        if max(size) > self.SOURCE_PX:
            s = self.SOURCE_PX / max(size)
            im.draft("RGB", (int(size[0] * s), int(size[1] * s)))
            im = im.resize((max(2, int(round(size[0] * s))), max(2, int(round(size[1] * s)))), Image.LANCZOS)
        return self._remember(self._full, key, (im, size), 24)

    def full(self, spec, width=None):
        """The whole first picture (no crop), small, and its size in pixels."""
        from PIL import Image
        width = int(width or self.width)
        key = (spec, self._stamp(spec), width)
        if key in self._full:
            self._full.move_to_end(key)
            return self._full[key]
        im, size = self._source(spec)
        scale = width / max(size)
        im = im.resize((max(2, int(round(size[0] * scale))), max(2, int(round(size[1] * scale)))), Image.LANCZOS)
        return self._remember(self._full, key, (np.asarray(im, dtype=np.float64) / 255.0, size))

    @staticmethod
    def is_colour(obj):
        return obj.get("preset") == "color" or bool(obj.get("tint"))

    def linear(self, srgb, obj, layers, key=None):
        """Linear light of the adjusted picture (grey for the grey presets), before the object's brightness. Kept by
        `key` (the picture's own key), so that trying out brightnesses only multiplies (otherwise each step of the
        brightness slider re-runs all adjustments, 72-86 ms)."""
        from ..multiview import srgb_to_linear
        k = None if key is None else (key, json.dumps(layers, sort_keys=True, default=repr) if layers else None,
                                      self.is_colour(obj))
        if k is not None and k in self._lin:
            self._lin.move_to_end(k)
            return self._lin[k]
        out = adjust.apply(srgb, layers) if layers else np.asarray(srgb, dtype=np.float64)
        lin = srgb_to_linear(np.clip(out, 0, 1))
        if not self.is_colour(obj):
            lin = np.repeat((lin @ adjust.LUMA)[..., None], 3, axis=-1)
        return lin if k is None else self._remember(self._lin, k, lin, 8)

    def finish(self, srgb, obj, layers, key=None):
        """sRGB 0..1 -> what the disc shows: adjusted, grey for the grey presets, dimmed by the object's brightness."""
        from ..multiview import linear_to_srgb
        lin = self.linear(srgb, obj, layers, key)
        b = float(obj.get("brightness", 1.0))
        if b != 1.0:
            lin = lin * b
        return (np.clip(linear_to_srgb(np.clip(lin, 0, 1)), 0, 1) * 255 + 0.5).astype(np.uint8)

    def shown(self, index, adjust_override=None, project_override=None, width=None, brightness=None):
        """PIL RGB picture of object `index` as it goes onto the disc, upright, in the shape of its own size.
        adjust_override / project_override: adjustments being tried out (the object's own / the project's);
        brightness: a brightness being tried out."""
        from PIL import Image
        doc = self.doc
        res = doc.resolved(index)
        obj = doc.objects[index]
        if brightness is not None:
            obj = {**obj, "brightness": float(brightness)}
        f = doc.frame(index)
        aspect = (f.size[0] / f.size[1]) if f else 1.0
        layers_key = json.dumps([project_override if project_override is not None else res.get("adjust_all"),
                                 adjust_override if adjust_override is not None else obj.get("adjust")], sort_keys=True)
        if res.get("preset") == "chart":
            key = ("chart", round(aspect, 4))
        else:
            spec = doc.first_spec(index)
            if spec is None:
                return Image.new("RGB", (64, 64), (60, 64, 72))
            key = (spec, self._stamp(spec), json.dumps(res.get("crop")), round(aspect, 5), layers_key,
                   self.is_colour(obj), obj.get("brightness", 1.0), width or self.width)
        if key in self._shown:
            self._shown.move_to_end(key)
            return self._shown[key]
        if res.get("preset") == "chart":
            from .. import scenes
            from ..multiview import linear_to_srgb
            size = f.size if f else (24.0, 24.0)
            left, _, _ = scenes.chart_views(size, max(4, int(240 / max(size))))
            img = Image.fromarray((np.clip(linear_to_srgb(np.clip(left, 0, 1)), 0, 1) * 255 + 0.5).astype(np.uint8)).convert("RGB")
            return self._remember(self._shown, key, img, 64)
        try:
            srgb = self.base(spec, res.get("crop"), aspect, width)
            layers = adjust.chain(project_override if project_override is not None else res.get("adjust_all"),
                                  adjust_override if adjust_override is not None else obj.get("adjust"))
        except (OSError, ValueError, adjust.AdjustError, ProjectError):
            return Image.new("RGB", (64, 64), (90, 40, 40))
        base_key = (spec, self._stamp(spec), json.dumps(res.get("crop")), round(float(aspect), 5), int(width or self.width))
        img = Image.fromarray(self.finish(srgb, obj, layers, base_key))
        return self._remember(self._shown, key, img, 64)


# ---------------------------------------------------------------- the background
class Worker:
    """One background thread. submit(kind, fn, done): fn() runs there, done(result) or done(error) on the thread
    that calls poll(); a newer job of the same kind replaces one that has not started, and the result of
    an older one is dropped."""

    def __init__(self):
        self.lock = threading.Condition()
        self.pending = collections.OrderedDict()          # kind -> (seq, fn, done)
        self.latest = {}                                   # kind -> seq
        self.results = collections.deque()
        self.busy = None
        self.seq = 0
        self.stopped = False
        self.thread = threading.Thread(target=self._run, name="studio-worker", daemon=True)
        self.thread.start()

    def submit(self, kind, fn, done=None):
        with self.lock:
            self.seq += 1
            self.latest[kind] = self.seq
            self.pending.pop(kind, None)
            self.pending[kind] = (self.seq, fn, done)
            self.lock.notify()

    def cancel(self, kind):
        with self.lock:
            self.pending.pop(kind, None)
            self.latest[kind] = -1

    def _run(self):
        while True:
            with self.lock:
                while not self.pending and not self.stopped:
                    self.lock.wait()
                if self.stopped:
                    return
                kind, (seq, fn, done) = self.pending.popitem(last=False)
                self.busy = kind
            try:
                result, error = fn(), None
            except Exception as e:                        # handed back; the thread goes on
                result, error = None, (e, traceback.format_exc())
            with self.lock:
                self.busy = None
                self.results.append((kind, seq, done, result, error))

    def poll(self):
        """Hand the finished results to their callbacks (on the calling thread). Returns how many."""
        n = 0
        while True:
            with self.lock:
                if not self.results:
                    return n
                kind, seq, done, result, error = self.results.popleft()
                current = self.latest.get(kind) == seq
            if current and done is not None:
                done(result, error)
                n += 1

    def idle(self):
        with self.lock:
            return not self.pending and self.busy is None

    def stop(self):
        with self.lock:
            self.stopped = True
            self.lock.notify()


# ---------------------------------------------------------------- jobs (run in the worker, on copies)
QUICK_CELL_MM = 0.15                   # the quick diffraction preview builds on cells this large (9 times fewer than 0.05)
# what the window builds for its checks and fine previews is held in memory (up to six objects): an object of many
# frames on many fine cells (255 frames of 48 x 33 mm on 0.025 mm cells: 2.6 GB) is built for them on coarser cells,
# at most this many cells x frames (some 160 MB). The export always builds on the object's own cells.
FINE_MOST = 40_000_000


def check_cell(project, index):
    """The cell the window's checks and fine previews build object `index` on: its own, or coarser when it would hold
    more than FINE_MOST cells x frames (None: its own)."""
    res = project.resolved(index)
    try:
        place = Place(res).as_drawn()
        n = max(1, len(presets.material_specs(res)))
    except (ProjectError, KeyError, TypeError, ValueError):
        return None
    if place.nx * place.ny * n <= FINE_MOST:
        return None
    return round(float(place.cell * np.sqrt(place.nx * place.ny * n / FINE_MOST)) + 0.0005, 3)


def with_cells(project, index, cell_mm):
    """A copy of the project whose object `index` is built on cells of cell_mm (never coarser cells made finer):
    the same picture, only coarser, for a quick preview. The project itself is not changed."""
    data = json.loads(json.dumps(project.data))
    obj = data["objects"][index]
    obj["cell_mm"] = max(float(cell_mm), float(obj.get("cell_mm", presets.CELL)))
    return pj.Project(data, project.path)


class Builds:
    """Built objects (multiview.Picture and notes) by what they were built from. Thread-safe: an object that one
    thread is building is waited for by the others instead of being built twice."""

    def __init__(self, most=6):
        self.most = most
        self.cache = collections.OrderedDict()
        self.lock = threading.Lock()
        self.making = {}                                  # key -> threading.Event, while one thread builds it

    @staticmethod
    def key(project, index):
        res = project.resolved(index)
        stamps = []
        for s in presets.material_specs(res):
            p = frames.spec_path(s)
            stamps.append((p, os.path.getmtime(p) if os.path.exists(p) else 0))
        res.pop("source", None)
        # the cell size is part of what is built (a quick preview builds on coarser cells, see with_cells)
        return (json.dumps(res, sort_keys=True, ensure_ascii=False) + repr(stamps) + project.names()[index]
                + f"|cells {float(res.get('cell_mm', presets.CELL))!r}")

    def peek(self, project, index):
        """What get() would give at once, or None when the object is not built yet (nothing is built here)."""
        cell = check_cell(project, index)
        if cell is not None:
            project = with_cells(project, index, cell)
        key = self.key(project, index)
        with self.lock:
            hit = self.cache.get(key)
            if hit is not None:
                self.cache.move_to_end(key)
            return hit

    def get(self, project, index, cell_mm=None):
        """(picture, note, cache dict) of object `index`; cell_mm: built on cells this large (with_cells); without
        it on the object's own, or on coarser ones when it is very large (check_cell)."""
        if cell_mm is None:
            cell_mm = check_cell(project, index)
        if cell_mm is not None:
            project = with_cells(project, index, cell_mm)
        key = self.key(project, index)
        while True:
            with self.lock:
                hit = self.cache.get(key)
                if hit is not None:
                    self.cache.move_to_end(key)
                    return hit
                busy = self.making.get(key)
                if busy is None:
                    busy = self.making[key] = threading.Event()
                    break
            busy.wait()                                    # built by another thread: take it (or build it if that failed)
        try:
            pic, note = pj._build_one(project, index)
            keep_tables(pic)
            if getattr(pic, "partner", None) is not None:  # its figure layer (presets.build_object)
                keep_tables(pic.partner)
            hit = (pic, note, {"_lock": threading.Lock()})
            with self.lock:
                self.cache[key] = hit
                while len(self.cache) > self.most:
                    self.cache.popitem(last=False)
            return hit
        finally:
            with self.lock:
                self.making.pop(key, None)
            busy.set()


def keep_tables(pic):
    """A picture built for the previews is not changed afterwards: remember what every preview of it asks for again,
    its area shares and its carriers' period stretch (previews about three times quicker, the same images). The
    arrays are made read-only, so that nothing can change them behind the previews' back."""
    shares = pic.area_shares()
    shares.flags.writeable = False
    pic.area_shares = lambda: shares
    if getattr(pic, "overlays", None):
        kept, own = {}, pic.overlay_shares

        def overlay_shares(i):
            if i not in kept:
                kept[i] = own(i)
                kept[i].flags.writeable = False
            return kept[i]
        pic.overlay_shares = overlay_shares
    carriers = list(pic.carriers) + [c for ov in (getattr(pic, "overlays", None) or []) for c in ov.carriers]
    for c in carriers:
        if hasattr(c, "strings") and "stretch" not in vars(c):
            s = c.stretch()
            if s is not None:
                s.flags.writeable = False
            c.stretch = (lambda s=s: s)


def snapshot_project(doc):
    """A copy of the project that the worker can use while the program goes on changing the real one."""
    return pj.Project(json.loads(json.dumps(doc.project.data)), doc.project.path)


def job_validate(project):
    return pj.validate(project)


def job_fit(project, index, ring):
    res = project.resolved(index)
    place = Place(res)
    try:
        plan, _ = pj._carrier_plan(res, place)
        periods = [c for _, c, _ in plan if not isinstance(c, int)]
    except (ProjectError, KeyError, TypeError, ValueError, IndexError):
        periods = []
    return {**presets.fit_report(res, ring[0], ring[1], periods), "facing": presets.facing_report(res)}


def job_preview(builds, project, index, turn, tilt, size):
    pic, note, cache = builds.get(project, index)
    v = pj.preview(project, index, float(turn), float(tilt), int(size), built=(pic, note), cache=cache)
    return v


def job_health(builds, project, index):
    pic, note, cache = builds.get(project, index)
    with cache.get("_lock") or contextlib.nullcontext():  # worked out once per build, also with several threads
        if "health" not in cache:
            res = project.resolved(index)
            try:
                h = {"available": True, **health.check(res, Place(res), pic.levels, pic.mask)}
                h["worst"] = health.worst(h)
            except (OSError, ValueError, KeyError, ProjectError) as e:
                h = {"available": False, "error": str(e)}
            cache["health"] = h
    return cache["health"]


def job_auto_adjust(builds, project, index, only_if_dark):
    """The automatic brightening of object `index` (Editor.auto_adjust, on a copy): the new "adjust" of the
    object, or None (only_if_dark and the object is bright enough, or it cannot be worked out)."""
    pic, note, cache = builds.get(project, index)
    res = project.resolved(index)
    obj = project.objects[index]
    if only_if_dark:
        if res.get("sampling", "cells") != "cells":
            return None
        if health.subject_brightness(pic.levels, pic.mask)[0] >= adjust.AUTO_TARGET * 0.95:
            return None
    if "views" in res:
        specs = [v["image"] for v in res["views"]]
    elif res.get("preset") == "stereo" and "depth" in res:
        specs = [res["image"]]
    else:
        specs = presets._frames_of(res, res.get("preset"))
    size = Place(res).as_drawn().size
    small = adjust.small_frames(specs, res.get("crop"), size[0] / size[1])
    own = adjust.normalise(obj.get("adjust")) or {}
    values, report = adjust.auto_brighten(small, float(np.mean(pic.gains)), adjust.chain(res.get("adjust_all")), own)
    return {**{k: v for k, v in own.items() if k not in ("exposure", "shadows", "auto")}, **values, "auto": report}


def health_text(h):
    """The health check in a few lines."""
    if not h:
        return ""
    if not h.get("available"):
        return "体检做不了：" + str(h.get("error") or h.get("reason") or "")
    marks = {"good": "✓", "ok": "△", "bad": "✗", "info": "·"}
    lines = [f"{marks.get(c['level'], '·')} {c['name']}：{c['text']}" for c in h.get("checks", [])]
    lines += ["建议：" + a for a in h.get("advice", [])]
    return "\n".join(lines)


def fit_text(f):
    if not f:
        return ""
    parts = []
    if f.get("inside_share", 1) < 0.9995:
        parts.append(f"{(1 - f['inside_share']) * 100:.0f}% 在可记录区域之外，不写")
    if f.get("half_angle_deg") is not None:
        parts.append(f"离它的中线最远 {f['half_angle_deg']:.0f}°")
    if f.get("needed_T"):
        top = f["needed_T"][1]
        if f.get("clamped_longest", 0) > 0:
            parts.append(f"{f['clamped_longest'] * 100:.0f}% 的面积上最长的载波停在 22T（那里颜色和帧会漂）")
        elif top is not None:
            parts.append(f"最长的载波要到 {top:.1f}T（上限 22T）")
    parts.append("左右转盘着看" if f.get("sideways") else "俯仰盘面着看")
    face = f.get("facing")
    if face and face.get("delta_deg", 0) > 3:
        parts.append(f"离最佳方向偏 {face['delta_deg']:.0f}°")
    return "；".join(parts)


def material_kind_text(m):
    return {"image": "图片", "sequence": "图片序列", "animation": "动图", "video": "视频", "stack": "数组"}.get(m["kind"], m["kind"])


def now():
    return time.time()
