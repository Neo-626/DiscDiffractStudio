"""Presets: what an object of a project becomes on the disc.

An object is a rectangle of the disc carrying a few views; each view is a picture written with its own
carrier, visible from its own direction u = sin(lamp) + sin(eye) along the track. A preset is a rule that
turns the object's material into views, carriers, lit-share gains, turn shares, period variants and the
pose it is designed for:

  stereo     two views on 0x92 / 0xB9, one per eye                                 (12 or 6 o'clock)
  animation  N frames at equal steps of u, seen one after the other while the disc turns
  color      six carriers from 16T to 8T, each one colour channel of one frame; full colour and stereo at the
             design position
  flip       two frames on 0x92 / 0xB9 that swap when the disc is tilted            (3 or 9 o'clock)
  single     one picture
  chart      the built-in diagnostic chart, on a checkerboard of cells

"tint" hands part of one view's turns to other carriers inside a mask: a coloured iris in a grey frame.
"""
import contextlib
import threading

import numpy as np

from . import frames, scenes, strings
from . import lang
from .export import default_gains
from .multiview import OFF_BYTE, TURN_LEVELS, Overlay, Picture, resample
from .viewing import Response, facing_pose, tangential_u

# ---------------------------------------------------------------- how far a build is (the export's 准备 steps)
_progress = threading.local()


@contextlib.contextmanager
def reporting(fn):
    """While inside, the objects built in this thread say how far they are: fn(fraction 0..1). For the window's
    progress bar while an ISO is made."""
    keep = getattr(_progress, "stack", None)
    _progress.stack = [(fn, 0.0, 1.0)]
    try:
        yield
    finally:
        _progress.stack = keep


@contextlib.contextmanager
def _span(a, b):
    """The work inside is the part a..b (of 0..1) of what is being reported."""
    st = getattr(_progress, "stack", None)
    if st:
        fn, lo, hi = st[-1]
        st.append((fn, lo + a * (hi - lo), lo + b * (hi - lo)))
    try:
        yield
    finally:
        if st:
            st.pop()


def _report(fraction):
    """How far the work being reported is (0..1)."""
    st = getattr(_progress, "stack", None)
    if st:
        fn, lo, hi = st[-1]
        try:
            fn(lo + max(0.0, min(1.0, float(fraction))) * (hi - lo))
        except Exception:                                 # (a progress line never stops a build)
            pass


T_UM = 0.1333                    # channel bit in um
RADIUS = 43.0                    # mm from the hub to a slot's centre
SIZE = (24.0, 24.0)              # mm
CELL = 0.05                      # mm
SLOTS = (12, 3, 6, 9)
U_16T = 0.2579                   # where 0x92 (16T) shows 550 nm
EYE_STEP = 0.13                  # difference in u between the eyes: 65 mm at 50 cm
U_BYTE = {0x92: 0.258, 0xB9: 0.387, 0x66: 0.516}        # where the single-byte carriers show 550 nm
PERIOD_MIN, PERIOD_MAX = 8.0, 17.24                     # string carrier periods used by default, in channel bits
# what the synthesiser can write at all (run lengths 3T..11T): clean from 6.4T to 16T, half the power and a ghost
# line at 22T, the filler's own line at 6.4T. Outside PERIOD_MIN..PERIOD_MAX an object has to ask for it with
# "untested_periods".
PERIOD_WRITABLE = (6.4, 22.0)
SLOT_ANGLE = {3: 0, 12: 90, 9: 180, 6: 270}             # degrees counter-clockwise from 3 o'clock
D65 = np.array([0.9505, 1.0, 1.089])
CHIRP_STEP = 1.005               # neighbouring period variants of a carrier differ by half a percent
OWN_STEPS = 16                   # variants this many steps from a carrier's period are its own; beyond, the shared grid
COLOR_Q = 2 ** (1 / 5)           # ratio of neighbouring carriers of the colour preset: 16T .. 8T in five steps
COLOR_U_LEFT = 0.288             # the left eye sees carriers 1-3 as 614 / 535 / 466 nm there
COLOR_CYCLE = 32                 # turns the colour preset shares out for its white balance
COLOR_GREEN_NM = 535.0           # with "periods": an eye sees a trio's middle carrier at this wavelength
TINT_NM = (620.0, 550.0, 460.0)  # red, green, blue of a tint taken from the image
TINT_CYCLE = 14
TINT_NO_COLOUR = "第 {view} 张图里没有带颜色的地方，没法按它自己的颜色上色。"
ANIMATION_STEPS = {2: 1, 3: 1, 4: 2, 5: 2, 6: 3, 7: 3, 8: 4}          # frames -> eyes are this many frames apart
# More frames than 8: the span of u of the 8-frame animation (16T to 8.5T at 50 cm) in equal steps of u, the period
# variants from the shared grid, and the frames' turns staggered (STAGGER_MANY). Frames do not change brightness, depth
# or the turn that plays them; more only make the motion smoother. From STRIPES_FROM frames on, lines show from close by.
MAX_FRAMES = 255
STRIPES_FROM = 65                # up to 64 frames clean at 15 cm
STAGGER_MANY = ((16, 13), (MAX_FRAMES, 5))              # (up to this many frames, stagger)
PRESETS = ("stereo", "animation", "color", "flip", "colorflip", "single", "chart")
# The viewing distance an animation may be designed for ("eye_distance_mm" on the object; without it 500 mm, and
# the object is built exactly as without the option). It sets the step of u between
# frames when the eyes get different frames (left-right viewing: the eyes are ANIMATION_STEPS[n] frames apart at that
# distance), and the pose the period compensation and the previews are made for. Stereo and colour keep their fixed
# single-byte carriers and colour trios, designed for 50 cm.
EYE_DISTANCE_MM = 500.0
EYE_SEP_MM = 65.0
EYE_DISTANCE_RANGE = (200.0, 1500.0)                    # mm that can be asked for
MODEL_EYE_DISTANCE_RANGE = (150.0, 1500.0)              # a 3D model may be looked at from closer
# what decides how a picture is looked at is its arrow against the radius through it, not its clock position
COLOR_NEEDS_TURN = ("彩色动画要左右转着看，现在这个观看方向只能上下俯仰着看。"
                    "把箭头转到“指向盘心”或“背向盘心”。")
COLORFLIP_NEEDS_TILT = ("彩色两帧切换要上下俯仰着看，现在这个观看方向是左右转着看。"
                        "把箭头转到“沿圆周”。")


LAMP_DISTANCE_MM = 1000.0                               # where the design pose puts the lamp by default
LAMP_DISTANCE_RANGE = (200.0, 2000.0)


def viewing_of(obj):
    """The project's viewing settings as the object got them from Project.resolved ("viewing_all"):
    {"reverse_turn": bool, "lamp_mm": float}. reverse_turn: the frames go onto the carriers in the other order, so that
    a picture turned left-right turns the other way; lamp_mm: the lamp's distance from the picture in the design pose.
    Absent: not reversed, 1000 mm."""
    v = obj.get("viewing_all") or {}
    if not isinstance(v, dict):
        raise ProjectError("工程的观看设置 viewing 要是一个字典。")
    rev = v.get("reverse_turn", False)
    if not isinstance(rev, bool):
        raise ProjectError(f"转向反转“reverse_turn”要是 true 或 false，现在是 {rev!r}。")
    lamp = v.get("lamp_mm", LAMP_DISTANCE_MM)
    try:
        d = float(lamp)
    except (TypeError, ValueError):
        d = float("nan")
    if isinstance(lamp, bool) or not np.isfinite(d) or not LAMP_DISTANCE_RANGE[0] <= d <= LAMP_DISTANCE_RANGE[1]:
        raise ProjectError(f"设计灯距要在 {LAMP_DISTANCE_RANGE[0] / 10:g} 到 {LAMP_DISTANCE_RANGE[1] / 10:g} 厘米之间，lamp_mm 现在是 {lamp!r}。")
    return {"reverse_turn": rev, "lamp_mm": d}


def writing_of(value):
    """The project's "writing" settings: {"steer_po": bool, "dark_bg": bool}.
    steer_po (管住纠错字节): every ECC block's PO rows are made to come out as wanted (filler, or a C' picture's own
    bytes) by solving 16 data rows of the block that lie 1 mm or more from every picture (holo.rows, holo.po); dark_bg
    (暗背景): every sync frame away from the pictures gets the dark filler 0xA7 0xB1 0xA5 instead of 0xA5. Both are done
    after the image is written (holo.post.finish); steer_po needs an NVIDIA card. Absent: both off."""
    v = value or {}
    if not isinstance(v, dict):
        raise ProjectError("工程的写法设置 writing 要是一个字典。")
    out = {}
    for key, word in (("steer_po", "管住纠错字节"), ("dark_bg", "暗背景")):
        x = v.get(key, False)
        if not isinstance(x, bool):
            raise ProjectError(f"{word}“{key}”要是 true 或 false，现在是 {x!r}。")
        out[key] = x
    unknown = set(v) - set(out)
    if unknown:
        raise ProjectError("写法设置里不认识的键：" + "、".join(sorted(unknown)))
    return out


def eye_distance_of(obj):
    """The viewing distance an object asks for in mm ("eye_distance_mm"), or None when it does not (500 mm).
    Only an animation on string carriers uses it."""
    value = obj.get("eye_distance_mm")
    if value is None:
        return None
    try:
        d = float(value)
    except (TypeError, ValueError):
        d = float("nan")
    lo, hi = MODEL_EYE_DISTANCE_RANGE if isinstance(obj.get("model"), dict) else EYE_DISTANCE_RANGE
    if isinstance(value, bool) or not np.isfinite(d) or not lo <= d <= hi:
        raise ProjectError(f"观看距离要在 {lo / 10:g} 到 {hi / 10:g} 厘米之间，eye_distance_mm 现在是 {value!r}。")
    return d


class ProjectError(ValueError):
    """Something in a project that cannot be built."""


# ---------------------------------------------------------------- where and how an object sits
def slot_centre(slot, radius=RADIUS):
    try:
        return {12: (0.0, radius), 3: (radius, 0.0), 6: (0.0, -radius), 9: (-radius, 0.0)}[int(slot)]
    except (KeyError, TypeError, ValueError):
        raise ProjectError(f"slot {slot!r}: one of 12, 3, 6, 9 (o'clock)") from None


def nearest_slot(centre):
    """The o'clock position a centre is nearest to: decides which way the tracks run through the object."""
    x, y = centre
    if abs(y) >= abs(x):
        return 12 if y >= 0 else 6
    return 3 if x > 0 else 9


ROTATIONS = (0, 90, 180, 270)
ARROW_UPRIGHT = 270.0            # the arrow of an upright picture points straight down, toward the viewer


def _bounding(size, deg):
    """Width and height of the axis-aligned box around a w x h rectangle turned by deg."""
    a = np.radians(deg)
    c, s = abs(np.cos(a)), abs(np.sin(a))
    return size[0] * c + size[1] * s, size[0] * s + size[1] * c


class Place:
    """Geometry of one object: centre, size, cells, and the kind of viewing it gets.

    "slot" (with "radius_mm") puts it on a clock position, "center_mm" anywhere. "size_mm" is its rectangle on
    the canvas; what falls outside the recordable ring is simply not written. "rotation": the picture is turned
    that many degrees counter-clockwise on the disc (90, 180, 270); "drawn_for" says the same for an object on
    a slot, by naming the slot it is designed for.

    "arrow_deg" (any angle): the direction from the picture to the person looking at it, counter-clockwise from
    3 o'clock; the picture's bottom edge faces it, 270 is an upright picture. With it, "size_mm" is the picture's
    own width and height, upright. The picture is turned arrow_deg - 270 degrees counter-clockwise; to look at it
    the disc is turned back until the arrow points at the viewer. A multiple of 90 degrees is the same as
    "rotation"; any other angle is a free turn: the object is built where it comes to when turned upright and its
    cells are resampled onto the canvas grid, inside the box around the turned rectangle (`mask`: which cells of
    that box are the picture's; the corners are left to other objects)."""

    def __init__(self, obj):
        self.cell = float(obj.get("cell_mm", CELL))
        self.size = tuple(float(v) for v in obj.get("size_mm", SIZE))
        self.own_size = self.size                          # the picture itself, upright
        self.turn_deg, self.free, self.arrow = 0.0, False, None
        if "center_mm" in obj:
            self.centre = tuple(float(v) for v in obj["center_mm"])
            self.slot = nearest_slot(self.centre)
            self.snapped = False
        else:
            radius = float(obj.get("radius_mm", RADIUS))
            self.slot = int(obj.get("slot", 12))
            self.centre = slot_centre(self.slot, radius)
            self.snapped = True
        # a turned object is designed and drawn for the place it comes to when the disc is turned in its own plane
        # until the picture is upright; there it is seen the way that place is seen, here it lies on its side
        self.drawn_for, self.quarter = None, 0             # quarter turns counter-clockwise from the place it is drawn for
        if obj.get("arrow_deg") is not None:
            if obj.get("rotation") or obj.get("drawn_for") is not None:
                raise ProjectError("\"arrow_deg\" says how the picture is turned: give it without \"rotation\" or \"drawn_for\"")
            try:
                arrow = float(obj["arrow_deg"])
            except (TypeError, ValueError):
                arrow = float("nan")
            if not np.isfinite(arrow):
                raise ProjectError(f"arrow_deg {obj['arrow_deg']!r}: an angle in degrees, counter-clockwise from 3 o'clock")
            self.arrow = arrow % 360.0
            turn = (self.arrow - ARROW_UPRIGHT) % 360.0
            q = turn / 90.0
            if abs(q - round(q)) < 1e-9:                   # a quarter turn: exactly what "rotation" does
                self.quarter = int(round(q)) % 4
                if self.quarter % 2:
                    self.size = (self.size[1], self.size[0])
                if self.snapped and self.quarter:
                    angle = (SLOT_ANGLE[self.slot] - 90 * self.quarter) % 360
                    self.drawn_for = next(s for s, a in SLOT_ANGLE.items() if a == angle)
            else:
                self.free = True
                w, h = _bounding(self.own_size, turn)
                # the box around the turned picture, in whole cells (a hair less, so that an exact fit is not a cell more)
                self.size = (np.ceil(w / self.cell - 1e-6) * self.cell, np.ceil(h / self.cell - 1e-6) * self.cell)
            self.turn_deg = 90.0 * self.quarter if not self.free else turn
        elif obj.get("drawn_for") is not None:
            if not self.snapped:
                raise ProjectError("\"drawn_for\" goes with \"slot\", not with \"center_mm\": use \"rotation\"")
            if obj.get("rotation"):
                raise ProjectError("\"drawn_for\" and \"rotation\" say the same thing: give one of them")
            slot_centre(obj["drawn_for"])
            self.drawn_for = int(obj["drawn_for"])
            self.quarter = (SLOT_ANGLE[self.slot] - SLOT_ANGLE[self.drawn_for]) // 90 % 4
        elif obj.get("rotation"):
            try:
                turn = int(obj["rotation"]) % 360
            except (TypeError, ValueError):
                turn = -1
            if turn not in ROTATIONS or float(obj["rotation"]) != int(obj["rotation"]):
                raise ProjectError(f"rotation {obj['rotation']!r}: 0, 90, 180 or 270 (degrees counter-clockwise)")
            self.quarter = turn // 90
            if self.snapped and self.quarter:
                angle = (SLOT_ANGLE[self.slot] - turn) % 360
                self.drawn_for = next(s for s, a in SLOT_ANGLE.items() if a == angle)
        if not self.free:
            self.turn_deg = 90.0 * self.quarter
            if self.quarter % 2 and obj.get("arrow_deg") is None:
                self.own_size = (self.size[1], self.size[0])
        self.nx, self.ny = int(round(self.size[0] / self.cell)), int(round(self.size[1] / self.cell))
        self._obj = obj
        # at 12 and 6 o'clock the tracks run left-right: the eyes get different u and turning the disc changes it;
        # at 3 and 9 they run up-down: both eyes get the same u and tilting the disc changes it
        self.sideways = self.as_drawn().slot in (12, 6)
        self.lamp_side = "right" if self.sideways else "top"
        self.sweep = "turn" if self.sideways else "tilt"
        viewing = viewing_of(obj)
        self.lamp_mm = viewing["lamp_mm"]
        # the order only matters where the eyes get different views: left-right turning. A tinted object keeps its
        # order: its colours can only be made on the right eye's carrier (0xB9; on 0x92 the tint's white balance has
        # no solution and the colours come out nil), and reversed the coloured picture would land on 0x92
        self.reverse_turn = viewing["reverse_turn"] and self.sideways and not obj.get("tint")
        self.reverse_skipped = viewing["reverse_turn"] and self.sideways and bool(obj.get("tint"))

    @property
    def turned(self):
        """Is the picture turned at all (by quarter turns or freely)?"""
        return bool(self.quarter) or self.free

    def as_drawn(self):
        """The place the object is designed and drawn for: this one, or for a turned object the same rectangle
        carried clockwise about the hub by its turn. What is built there is then turned into this place."""
        if not self.turned:
            return self
        twin = {k: v for k, v in self._obj.items() if k not in ("drawn_for", "rotation", "arrow_deg")}
        if self.free:
            for key in ("slot", "radius_mm"):
                twin.pop(key, None)
            a = np.radians(-self.turn_deg)
            x, y = self.centre
            twin["center_mm"] = (float(x * np.cos(a) - y * np.sin(a)), float(x * np.sin(a) + y * np.cos(a)))
            twin["size_mm"] = self.own_size
            return Place(twin)
        if self.snapped:
            twin["slot"] = self.drawn_for
        else:
            x, y = self.centre
            for _ in range(self.quarter):
                x, y = y, -x
            twin["center_mm"] = (x, y)
        if self.quarter % 2:
            twin["size_mm"] = (self.size[1], self.size[0])
        return Place(twin)

    @property
    def aim(self):
        """The point the design pose and the period compensation refer to. On a clock position: the object's
        centre. Anywhere else: the middle of the ring on the clock line it is nearest to, so that every object
        that is looked at the same way has the same pose, wherever it sits (u hardly changes along a radius)."""
        return self.centre if self.snapped else slot_centre(self.slot)

    def bounds(self):
        cx, cy = self.centre
        w, h = self.nx * self.cell, self.ny * self.cell
        return cx - w / 2, cx + w / 2, cy - h / 2, cy + h / 2

    def corners(self):
        """The picture's four corners on the canvas (turned with it), counter-clockwise from its bottom left."""
        w, h = self.own_size
        a = np.radians(self.turn_deg)
        c, s = np.cos(a), np.sin(a)
        local = np.array([(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)])
        return np.stack([local[:, 0] * c - local[:, 1] * s + self.centre[0], local[:, 0] * s + local[:, 1] * c + self.centre[1]], 1)

    def overlaps(self, other):
        """Do the two pictures (turned rectangles) share any area? Touching edges do not count."""
        pa, pb = self.corners(), other.corners()
        for poly in (pa, pb):
            for k in range(4):
                e = poly[(k + 1) % 4] - poly[k]
                n = np.array([-e[1], e[0]]) / np.hypot(*e)
                a, b = pa @ n, pb @ n
                if a.max() <= b.min() + 1e-9 or b.max() <= a.min() + 1e-9:
                    return False
        return True

    def radii(self):
        """(nearest, farthest) distance from the hub of any point of the rectangle."""
        if self.free:                                      # turning about the hub keeps every distance from it
            return self.as_drawn().radii()
        x0, x1, y0, y1 = self.bounds()
        nx_ = 0.0 if x0 <= 0 <= x1 else min(abs(x0), abs(x1))
        ny_ = 0.0 if y0 <= 0 <= y1 else min(abs(y0), abs(y1))
        return float(np.hypot(nx_, ny_)), float(np.hypot(max(abs(x0), abs(x1)), max(abs(y0), abs(y1))))


# ---------------------------------------------------------------- carriers
def period_for(u, nm=550.0):
    """Carrier period in channel bits that sends light of `nm` to an eye at `u`: nm / (u x 133.3)."""
    return nm / 1000 / u / T_UM


def u_for(period_bits, nm=550.0):
    return nm / 1000 / (period_bits * T_UM)


def parse_carrier(text):
    """"0x92" -> the byte 0x92; "12.02T" (or a number) -> a period in channel bits."""
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return float(text)
    t = str(text).strip()
    if t.lower().startswith("0x"):
        value = int(t, 16)
        if value not in U_BYTE:
            raise ProjectError(f"carrier {text!r}: the single-byte carriers are 0x92, 0xB9 and 0x66")
        return value
    if t.upper().endswith("T"):
        return float(t[:-1])
    raise ProjectError(f"carrier {text!r}: a byte like \"0x92\" or a period like \"12.02T\"")


def carrier_text(carrier):
    return f"0x{carrier:02X}" if isinstance(carrier, int) else f"{carrier!r}T"


def carrier_u(carrier):
    """Where a carrier (byte value or period) shows 550 nm."""
    return U_BYTE[carrier] if isinstance(carrier, int) else u_for(carrier)


def cell_centres(place):
    xs = place.centre[0] - place.size[0] / 2 + (np.arange(place.nx) + 0.5) * place.cell
    ys = place.centre[1] + place.size[1] / 2 - (np.arange(place.ny) + 0.5) * place.cell
    return np.meshgrid(xs, ys)


def stretch_map(place, eye, lamp):
    """Period factor per cell that makes the whole object show the wavelength its centre shows, for this eye
    and lamp: u falls off away from the object's middle radius line, and a period longer by u_centre / u_here
    makes up for it."""
    X, Y = cell_centres(place)
    return _stretch(place, X, Y, eye, lamp)


def _stretch(place, X, Y, eye, lamp):
    """u at the place's aim over u at the points (X, Y); infinite where the tracks do not deflect at all. X, Y numpy
    or cupy."""
    xp = _xp(X)
    with np.errstate(divide="ignore", invalid="ignore"):
        s = float(abs(tangential_u(place.aim[0], place.aim[1], eye, lamp))) / xp.abs(tangential_u(X, Y, eye, lamp))
    return xp.where(xp.isnan(s), xp.inf, s)


def _xp(a):
    """numpy, or cupy for an array on the graphics card."""
    from .multiview import xp_of
    return xp_of(a)


# ---------------------------------------------------------------- the disc turned in its own plane
# What the design pose cannot light (toward 3 and 9 o'clock of a picture looked at left-right the tracks run more and
# more toward the viewer: turning the disc changes less and less there) is written for the disc turned in its own
# plane by as much as that cell needs, the further out the more, either way round, whichever is less: the upper part
# comes toward 12 o'clock, the lower toward 6, both of which the left-right turning lights. Every cell keeps the
# smallest such turn, in steps of SPIN_STEP_DEG; it is then looked at by the same left-right turning. The arrays of
# these turns are called turn90 below: per cell the degrees, clockwise positive, counter-clockwise negative, 0 where
# the design pose writes it.
SPIN_STEP_DEG = 5.0              # the turns cells are written for: multiples of this
SPIN_MAX_DEG = 90.0
FRAME_SPIN_STEP_DEG = 15.0       # the direction a 人物浮动's background slides / a photograph's parallax: in these steps
TURN90_DEG = 90.0                # (the largest turn)
TURN90_PROBE_VIEWS = 9           # views the choice of a cell's turn looks at (evenly spread, the first and the last)


SPIN_WAYS = ("both", "clockwise")
SPIN_SPAN_RING = (24.0, 58.0)    # the ring the span of a picture about the hub is measured on (the recordable one, about)
SPIN_SPAN_CLOCKWISE = 180.0      # a picture spanning more than this about the hub: clockwise recommended


def spin_span_deg(obj, n=96):
    """How far (degrees) the picture reaches round the hub, on its part in the recordable ring, on a coarse grid (as
    fit_report): 360 less the largest gap between the directions of its points."""
    place = Place(obj).as_drawn()
    nx, ny = max(2, min(n, place.nx)), max(2, min(n, place.ny))
    xs = place.centre[0] - place.size[0] / 2 + (np.arange(nx) + 0.5) * place.size[0] / nx
    ys = place.centre[1] + place.size[1] / 2 - (np.arange(ny) + 0.5) * place.size[1] / ny
    X, Y = np.meshgrid(xs, ys)
    r = np.hypot(X, Y)
    ring = (r >= SPIN_SPAN_RING[0]) & (r <= SPIN_SPAN_RING[1])
    if not ring.any():
        return 0.0
    a = np.unique(np.round(np.degrees(np.arctan2(X[ring], Y[ring])) % 360.0, 1))
    gaps = np.diff(np.append(a, a[0] + 360.0))
    return float(360.0 - gaps.max())


def spin_recommended(obj):
    """The way of turning recommended for the object: "both" for a picture spanning up to SPIN_SPAN_CLOCKWISE about the hub, else "clockwise"."""
    return "clockwise" if spin_span_deg(obj) > SPIN_SPAN_CLOCKWISE else "both"


def spin_ways_of(obj):
    """An object's way of turning the disc for its parts the design pose cannot light (the window's 大图
    group): "both" (对称: the smaller turn either way round) or "clockwise" (顺时针: clockwise
    turns only, up to SPIN_MAX_DEG). Its "spin_ways" when it says, else the recommended one (spin_recommended)."""
    value = obj.get("spin_ways")
    if value is None:
        return spin_recommended(obj)
    if value not in SPIN_WAYS:
        raise ProjectError(f"“spin_ways” 要是 \"both\" 或 \"clockwise\"，现在是 {value!r}。")
    return value


def spin_info(obj, n=96):
    """What the window's 大图 group shows of a (resolved) object with a part written for the disc turned in its own plane,
    on a coarse grid: {"ways": the one used, "choice": the object's own ("spin_ways", None: the recommended one),
    "recommended", "span_deg" (how far it reaches round the hub), "from_deg" (how far from its clock line the part
    begins)}; None when it has no such part."""
    deg = _coarse_turns(obj, n)
    if deg is None:
        return None
    place = Place(obj).as_drawn()
    ny, nx = deg.shape
    xs = place.centre[0] - place.size[0] / 2 + (np.arange(nx) + 0.5) * place.size[0] / nx
    ys = place.centre[1] + place.size[1] / 2 - (np.arange(ny) + 0.5) * place.size[1] / ny
    X, Y = np.meshgrid(xs, ys)
    ax, ay = slot_centre(place.slot)
    r = np.hypot(X, Y)
    on = (deg != 0) & (r > 0)
    off_axis = np.degrees(np.arccos(np.clip(np.abs(X * ax + Y * ay)[on] / (r[on] * RADIUS), 0.0, 1.0)))
    return {"ways": spin_ways_of(obj), "choice": obj.get("spin_ways"), "recommended": spin_recommended(obj),
            "span_deg": round(spin_span_deg(obj), 1), "from_deg": round(float(off_axis.min()), 1) if off_axis.size else None}


def spun_points(X, Y, deg):
    """Where the points (X, Y) are once the disc is turned `deg` degrees clockwise in its own plane (a number, or one
    per point): 9 o'clock goes to 12 with 90. (Turning the eyes and the lamp the other way about the hub, as
    viewing.plane_turned does, gives the same u at the turned points.)"""
    xp = _xp(X)
    a = xp.radians(xp.asarray(deg, dtype=xp.float64)) if not np.isscalar(deg) else np.radians(float(deg))
    c, s = xp.cos(a), xp.sin(a)
    return X * c + Y * s, Y * c - X * s


def _stretch_spun(place, X, Y, eye, lamp, deg):
    """_stretch() of points written for the disc turned `deg` clockwise (per point or one number): u at the aim in the
    design pose (the view's own u) over u at the points with the disc turned."""
    Xs, Ys = spun_points(X, Y, deg)
    xp = _xp(X)
    with np.errstate(divide="ignore", invalid="ignore"):
        s = float(abs(tangential_u(place.aim[0], place.aim[1], eye, lamp))) / xp.abs(tangential_u(Xs, Ys, eye, lamp))
    return xp.where(xp.isnan(s), xp.inf, s)


def frame_spin(deg):
    """The slide / parallax direction (degrees, a multiple of FRAME_SPIN_STEP_DEG; 0: the object's own frames) of the
    frames for cells written for the disc turned `deg` (array or number)."""
    return np.round(np.asarray(deg, dtype=np.float64) / FRAME_SPIN_STEP_DEG) * FRAME_SPIN_STEP_DEG


def _reach_steps(period_bits):
    """How far (in steps of CHIRP_STEP, as log of the stretch) a carrier of this period can be stretched and still be
    written: half a step beyond the variants chirped() makes (the rule of frames_by_place)."""
    step = np.log(CHIRP_STEP)
    return (min(int(np.ceil(np.log(PERIOD_WRITABLE[0] / period_bits) / step - 1e-9)), 0) - 0.5,
            max(int(np.floor(np.log(PERIOD_WRITABLE[1] / period_bits) / step + 1e-9)), 0) + 0.5)


def turn90_cells(place, periods, pose_of_view, both=True):
    """How far (degrees, clockwise positive, (ny, nx) float32 of the picture as drawn) each cell is written for the disc
    turned in its own plane: the smallest multiple of SPIN_STEP_DEG up to SPIN_MAX_DEG, either way round (clockwise
    first), at which most views can be written in the periods that turn asks for, where that is more than the design
    pose writes (as many: 0, the design pose). None when every cell stays at 0: a picture within reach is built as if
    this did not exist. Only for a picture looked at by turning the disc left-right. pose_of_view(k): (eye, lamp) of
    view k, as _strings_for takes it. both: False for clockwise turns only (spin_ways_of)."""
    if not place.sideways or len(periods) < 2:
        return None
    X, Y = cell_centres(place)
    if _on_card():                                         # (the same on the graphics card)
        import cupy as cp
        try:
            out = cp.asnumpy(_turn90_counts(place, cp.asarray(X), cp.asarray(Y), periods, pose_of_view, both)[0])
        finally:
            cp.get_default_memory_pool().free_all_blocks()
    else:
        out = _turn90_counts(place, X, Y, periods, pose_of_view, both)[0]
    return out if out.any() else None


def _coarse_turns(obj, n=96):
    """turn90_cells() of a (resolved) object as _animation() asks it, on a coarse grid (n x n at most, as fit_report):
    the turns (degrees) of its points, or None when it has none or cannot have them."""
    if not turn90_applies(obj) or obj.get("_model_dark"):
        return None
    place = Place(obj).as_drawn()
    if not place.sideways:
        return None
    count = len(_frames_of(obj, "animation"))
    if count == 2 and obj.get("periods") is None:
        return None
    steps_mm, pose_mm = animation_eye_mm(obj, place)
    periods = animation_periods(obj, count, steps_mm)
    us = [0.55 / (p * T_UM) for p in periods]
    nx, ny = max(2, min(n, place.nx)), max(2, min(n, place.ny))
    xs = place.centre[0] - place.size[0] / 2 + (np.arange(nx) + 0.5) * place.size[0] / nx
    ys = place.centre[1] + place.size[1] / 2 - (np.arange(ny) + 0.5) * place.size[1] / ny
    X, Y = np.meshgrid(xs, ys)
    deg = _turn90_counts(place, X, Y, periods, lambda k: _cyclopean(place, us[k], pose_mm), spin_ways_of(obj) == "both")[0]
    return deg if deg.any() else None


def turn90_likely(obj, n=96):
    """Has the (resolved) object a part written for the disc turned in its own plane? On a coarse grid (_coarse_turns):
    for making its turned frames ahead (engine.cmd_turn_picture). A part too small for the coarse grid
    only has its frames made when a build first needs them."""
    return _coarse_turns(obj, n) is not None


def frame_spins_likely(obj, n=96):
    """The slide directions (frame_spin, > 0) the frames of a (resolved) object's turned part will want, on a coarse grid."""
    deg = _coarse_turns(obj, n)
    if deg is None:
        return []
    return sorted({float(b) for b in np.unique(frame_spin(deg[deg != 0])) if b != 0})


def _turn90_counts(place, X, Y, periods, pose_of_view, both=True):
    """turn90_cells() on any points (numpy or cupy): (turns (float32 degrees, 0: the design pose), views writable with
    the design pose, with the chosen turn (0 where the design pose writes them all: not looked at), views looked at).
    The turns are tried from SPIN_STEP_DEG up; a point keeps the first one that writes the most views."""
    xp = _xp(X)
    n = len(periods)
    probe = sorted({int(round(x)) for x in np.linspace(0, n - 1, min(n, TURN90_PROBE_VIEWS))})
    step = np.log(CHIRP_STEP)
    reach = [_reach_steps(periods[k]) for k in probe]
    poses = [pose_of_view(k) for k in probe]

    def writable(Xa, Ya, deg=None):
        ok = xp.zeros(Xa.shape, dtype=xp.int16)
        for (eye, lamp), (lo, hi) in zip(poses, reach):
            with np.errstate(divide="ignore"):
                s = _stretch(place, Xa, Ya, eye, lamp) if deg is None else _stretch_spun(place, Xa, Ya, eye, lamp, deg)
                w = xp.log(s) / step
            ok += (w >= lo) & (w <= hi)
        return ok
    ok0 = writable(X, Y)
    ys, xs = xp.nonzero(ok0 < len(probe))
    deg_out = xp.zeros(ok0.shape, dtype=xp.float32)
    turned = xp.zeros(ok0.shape, dtype=xp.int16)
    if not ys.size:
        return deg_out, ok0, turned, len(probe)
    Xs, Ys = X[ys, xs], Y[ys, xs]
    best = ok0[ys, xs].astype(xp.int16)
    best_deg = xp.zeros(ys.size, dtype=xp.float32)
    left = xp.arange(ys.size)
    for d in np.arange(SPIN_STEP_DEG, SPIN_MAX_DEG + 1e-9, SPIN_STEP_DEG):
        if not left.size:
            break
        full = xp.zeros(left.size, dtype=bool)
        for s in ((float(d), -float(d)) if both else (float(d),)):   # either way round, the smaller turn (clockwise first)
            got = writable(Xs[left], Ys[left], s)
            better = got > best[left]
            best[left[better]] = got[better]
            best_deg[left[better]] = s
            full |= got >= len(probe)
        left = left[~full]
    deg_out[ys, xs] = best_deg
    turned[ys, xs] = xp.where(best_deg != 0, best, 0)
    return deg_out, ok0, turned, len(probe)


def turn90_applies(obj):
    """Can this object have a part written for the disc turned 90 degrees (turn90_cells)? A 黑白动画 of three frames or
    more (or of its own periods) sampled by cells, not a 3D model; a 人物浮动's figure layer goes with its background."""
    if obj.get("preset") != "animation" or isinstance(obj.get("model"), dict) or "views" in obj:
        return False
    if obj.get("sampling", "cells") != "cells":
        return False
    fr = obj.get("frames")
    n = len(fr) if isinstance(fr, list) else None
    return obj.get("periods") is not None or n is None or n >= 3


def chirped(period_bits, stretch, shared=False):
    """A string carrier whose period follows `stretch` (per cell) in steps of CHIRP_STEP.

    The period stays inside PERIOD_WRITABLE: where the stretch asks for more, the cell gets the longest (or
    shortest) period that can be written, and shows another wavelength there.

    Up to OWN_STEPS steps from the nominal period the variants are that period times a power of CHIRP_STEP.
    Further out they are taken from one grid of periods shared by all carriers (grid_period): a wide object then
    needs no strings of its own, and the whole grid is synthesised once and cached."""
    step = np.log(CHIRP_STEP)
    w_lo = min(int(np.ceil(np.log(PERIOD_WRITABLE[0] / period_bits) / step - 1e-9)), 0)
    w_hi = max(int(np.floor(np.log(PERIOD_WRITABLE[1] / period_bits) / step + 1e-9)), 0)
    xp = _xp(stretch)                                     # (a stretch on the graphics card: the variants come back here)
    with np.errstate(divide="ignore"):
        w = xp.rint(xp.clip(xp.log(stretch) / step, w_lo, w_hi)).astype(int)
    lo, hi = min(int(w.min()), 0), max(int(w.max()), 0)
    variants = [strings.get(variant_period(period_bits, k, shared), save=False) for k in range(lo, hi + 1)]
    index = (w - lo).astype(np.uint8)
    return strings.CarrierGroup(variants, index if xp is np else xp.asnumpy(index), -lo)


def grid_period(j):
    """Period j of the grid shared by all carriers: from the shortest writable period up in steps of CHIRP_STEP."""
    return PERIOD_WRITABLE[0] * CHIRP_STEP ** int(j)


GRID_SIZE = int(np.floor(np.log(PERIOD_WRITABLE[1] / PERIOD_WRITABLE[0]) / np.log(CHIRP_STEP) + 1e-9)) + 1   # 248: 6.4T .. 21.94T


def grid_index(period_bits):
    """j when the period is exactly grid_period(j) (the same float), else None."""
    j = int(np.rint(np.log(float(period_bits) / PERIOD_WRITABLE[0]) / np.log(CHIRP_STEP)))
    return j if 0 <= j < GRID_SIZE and grid_period(j) == float(period_bits) else None


def snap_to_grid(period_bits):
    """The period of the shared grid nearest to `period_bits` (within the writable range)."""
    j = int(np.rint(np.log(float(period_bits) / PERIOD_WRITABLE[0]) / np.log(CHIRP_STEP)))
    return grid_period(min(max(j, 0), GRID_SIZE - 1))


def variant_period(period_bits, k, shared=False):
    """Period of the variant k steps of CHIRP_STEP from a carrier's nominal period. shared: every variant but the
    nominal one from the shared grid (the nearest grid period, at most 0.25 % off: the same size as the steps of the
    compensation themselves)."""
    if shared and k != 0:
        return snap_to_grid(period_bits * CHIRP_STEP ** k)
    if abs(k) <= OWN_STEPS:
        return period_bits * CHIRP_STEP ** k
    j = int(np.rint(np.log(period_bits * CHIRP_STEP ** k / PERIOD_WRITABLE[0]) / np.log(CHIRP_STEP)))
    return grid_period(min(max(j, 0), GRID_SIZE - 1))


def fit_report(obj, r_in, r_out, periods=(), n=96):
    """How an object sits on the disc, on a coarse grid: what share of it lies in the recordable ring, how far
    it reaches from the clock line it is designed for, and what that asks of its string carriers.

    periods: the nominal periods of its string carriers (none: single-byte carriers, which are not compensated).
    Returns {"inside_share", "half_angle_deg", "stretch": [least, most], "sideways", "quarter", "aim_slot", and
    with periods "needed_T": [shortest, longest] period the cells ask for (None: without end), "clamped_longest",
    "clamped_all": share of the written area where the longest / every carrier stops at the writable limit}."""
    where = Place(obj)
    place = where.as_drawn()
    nx, ny = max(2, min(n, place.nx)), max(2, min(n, place.ny))
    xs = place.centre[0] - place.size[0] / 2 + (np.arange(nx) + 0.5) * place.size[0] / nx
    ys = place.centre[1] + place.size[1] / 2 - (np.arange(ny) + 0.5) * place.size[1] / ny
    X, Y = np.meshgrid(xs, ys)
    r = np.hypot(X, Y)
    ring = (r >= r_in) & (r <= r_out)
    out = {"inside_share": float(ring.mean()), "sideways": bool(place.sideways), "quarter": int(where.quarter),
           "turn_deg": float(where.turn_deg), "aim_slot": int(place.slot), "snapped": bool(where.snapped)}
    if not ring.any():
        return out
    ax, ay = slot_centre(place.slot)
    cos = np.abs(X * ax + Y * ay)[ring] / (r[ring] * RADIUS)
    out["half_angle_deg"] = float(np.degrees(np.arccos(np.clip(cos.min(), 0.0, 1.0))))
    eye, lamp = _cyclopean(place, u_for(12.0))
    s = _stretch(place, X, Y, eye, lamp)[ring]
    out["stretch"] = [float(s.min()), float(s.max()) if np.isfinite(s.max()) else None]
    periods = [float(p) for p in periods]
    if periods:
        lo, hi = PERIOD_WRITABLE
        longest, shortest = max(periods), min(periods)
        out["nominal_T"] = [shortest, longest]
        out["needed_T"] = [float(shortest * s.min()), float(longest * s.max()) if np.isfinite(s.max()) else None]
        out["clamped_longest"] = float((s * longest > hi * 1.0026).mean())
        out["clamped_all"] = float((s * shortest > hi * 1.0026).mean())
        if place.sideways and turn90_applies(obj):
            # what is written for the disc turned in its own plane (turn90_cells), how far it is turned at most, and
            # what no turn writes in full
            pose_mm = animation_eye_mm(obj, place)[1]
            us = [u_for(p) for p in periods]
            t90, ok0, ok90, m = _turn90_counts(place, X, Y, periods, lambda k: _cyclopean(place, us[k], pose_mm),
                                               spin_ways_of(obj) == "both")
            if t90[ring].any():
                out["turn90_share"] = float((t90 != 0)[ring].mean())
                out["spin_max_deg"] = float(np.abs(t90[ring]).max())       # (either way round)
                out["spin_ways"] = spin_ways_of(obj)
                out["short_share"] = float((np.where(t90 != 0, ok90, ok0) < m)[ring].mean())
    return out


def chirp_note(carriers):
    groups = [c for c in carriers if isinstance(c, strings.CarrierGroup)]
    if not groups:
        return None
    amp = [s.amplitude for c in groups for s in c.strings]
    span = [(min(s.period_bits for s in c.strings) / c.period_bits, max(s.period_bits for s in c.strings) / c.period_bits)
            for c in groups]
    return {"step": CHIRP_STEP, "variants_per_carrier": [len(c.strings) for c in groups],
            "period_factor": [min(a for a, _ in span), max(b for _, b in span)],
            "amplitude_of_ideal": [min(amp), max(amp)]}


def white_balance(periods, eyes):
    """Share of the surface each string carrier needs so that equal R = G = B is D65 white.
    eyes: [(indices of the three carriers an eye sees as red, green, blue; that eye's u), ...]."""
    groups = [strings.group(p) for p in periods]
    resp = Response(groups, "led", 0.01)
    need = np.zeros(len(periods))
    for trio, u in eyes:
        M = np.stack([resp.signal_xyz(groups[k], u) for k in trio])
        need[list(trio)] = np.linalg.solve(M.T, D65)
    return need / need.sum()


def whole_turns(need, cycle):
    """Turn counts adding up to `cycle`, in proportion to `need`, at least one each."""
    counts = np.maximum(np.rint(np.asarray(need) * cycle).astype(int), 1)
    while counts.sum() != cycle:                               # hand the rounding error to whoever is furthest off
        err = counts / cycle - need
        k = int(np.argmax(err)) if counts.sum() > cycle else int(np.argmin(err))
        counts[k] += -1 if counts.sum() > cycle else 1
    return tuple(int(c) for c in counts)


def tint_balance(carriers, u, cycle=TINT_CYCLE):
    """How a tinted view's turns are shared among the tint carriers so that equal R = G = B gives D65 white at u.

    Returns (counts, scale, white): counts[s] turns of every `cycle` for carrier s, scale[s] the remaining
    lit-share factor (largest 1), and the luminance of that white relative to 0xB9 fully lit on all of the
    view's turns. Other than three carriers: equal shares, no balancing."""
    resp = Response([0xB9] + list(carriers), "led", 0.01)
    M = np.stack([resp.signal_xyz(c, u) for c in carriers])                 # (n, 3)
    if len(carriers) == 3:
        need = np.linalg.solve(M.T, D65)                                    # surface share per carrier, up to a factor
        need = np.clip(need / need.sum(), 0.02, 1.0)
        counts = np.maximum(np.rint(need * cycle).astype(int), 1)
    else:
        need = np.full(len(carriers), 1.0 / len(carriers))
        counts = np.ones(len(carriers), dtype=int)
    share = counts / counts.sum()
    scale = need / share
    scale = scale / scale.max()
    white_y = float(((share * scale)[:, None] * M).sum(axis=0)[1])
    return tuple(int(c) for c in counts), scale, white_y / float(resp.signal_xyz(0xB9, u)[1])


# ---------------------------------------------------------------- material
def _frames_of(obj, preset):
    """The object's image specs in view order, by the names the preset uses for them."""
    if preset == "stereo":
        if "left" in obj and "right" in obj:
            return [obj["left"], obj["right"]]
        if "image" in obj and "depth" in obj:
            return [obj["image"]]
        raise ProjectError("stereo takes \"left\" and \"right\", or \"image\" and \"depth\"")
    if preset in ("flip", "colorflip"):
        if "a" in obj and "b" in obj:
            return [obj["a"], obj["b"]]
        raise ProjectError(f"{preset} takes \"a\" and \"b\"")
    if preset == "single":
        if "image" in obj:
            return [obj["image"]]
        raise ProjectError("single takes \"image\"")
    if preset in ("animation", "color"):
        fr = obj.get("frames")
        if not isinstance(fr, list) or not fr:
            raise ProjectError(f"{preset} takes \"frames\": a list of images")
        return list(fr)
    return []


def material_specs(obj):
    """Every image an object names (frames, depth map, tint mask, views of the advanced form)."""
    preset = obj.get("preset")
    specs = [v["image"] for v in obj.get("views", [])] if "views" in obj else _frames_of(obj, preset)
    if preset == "stereo" and "depth" in obj:
        specs.append(obj["depth"])
    if isinstance(obj.get("tint"), dict) and "mask" in obj["tint"]:
        specs.append(obj["tint"]["mask"])
    if figure_layer(obj) is not None:
        specs += [figure_layer(obj)[k] for k in ("image", "alpha") if k in figure_layer(obj)]
    out = []
    for s in specs:
        s = s["file"] if isinstance(s, dict) else s
        if s not in out:
            out.append(s)
    return out


def _layers(obj):
    """The object's picture adjustments, the project's layer ("adjust_all", put there by Project.resolved) first."""
    from .adjust import AdjustError, chain
    try:
        return chain(obj.get("adjust_all"), obj.get("adjust"))
    except AdjustError as e:
        raise ProjectError(str(e)) from None


STREAM_FRAMES_FROM = 2 << 30          # bytes of the frames' colour cells (float64) from which _grey_views goes frame by frame


def _on_card():
    """Is the heavy work of a build done on the graphics card here: there is one (gpu.card), and the window's preview
    is not following these very calls back to the pictures (engine._Followed sets frames._local.followed)."""
    if getattr(frames._local, "followed", False):
        return False
    from . import gpu
    return gpu.card() is not None


def _grey_views(obj, place, specs, shifts, turned=None):
    """Views of a grey preset. Returns (views, linear?, masked strip in mm). turned: [(frames in the order of specs, the
    cells (ny, nx bool) that take them instead)], one pair per slide direction of the cells written for the disc turned
    in its own plane (_turned_frames; the cells of different pairs never overlap), or None."""
    sampling = obj.get("sampling", "cells")
    mask = bool(obj.get("mask_edges", False))
    layers = _layers(obj)
    if sampling == "source":
        if layers:
            raise ProjectError("调色只能用于按格子取样的对象。")
        views, border_mm = frames.views_at_source(specs, place.size, shifts, mask, obj.get("crop"))
        return views, False, border_mm
    if sampling != "cells":
        raise ProjectError(f"sampling {sampling!r}: \"cells\" or \"source\"")
    if _on_card():
        # on the graphics card: the same steps, frame by frame
        plan, border = frames.shift_plan(shifts, place.cell, mask)
        narrow = not Place(obj).free
        views = []
        for k, lum in enumerate(frames.luminance_on_card(specs, place.nx, place.ny, obj.get("crop"), layers, turned)):
            v = frames.shift_one(lum, None if plan is None else plan[k], border)
            views.append(v.astype(np.float32) if narrow else v)
            _report((k + 1) / len(specs))
        return views, True, border * place.cell

    def cells(some, start=0):
        """The frames' colour cells; with `turned`, those cells from the turned frames (engine._follow follows
        frames.merged_cells too)."""
        got = frames.cells_of(some, place.nx, place.ny, obj.get("crop"), layers)
        for tframes, where in (turned or ()):
            other = frames.cells_of(tframes[start:start + len(some)], place.nx, place.ny, obj.get("crop"), layers)
            got = [frames.merged_cells(a, b, where) for a, b in zip(got, other)]
        return got
    if len(specs) * place.nx * place.ny * 3 * 8 * (1 + len(turned or ())) <= STREAM_FRAMES_FROM:
        # the window's engine follows these very calls back to the pictures (engine._follow)
        rgb = cells(specs)
        views, border = frames.shift_on_cells([frames.channel_of(c, "luminance") for c in rgb], shifts, place.cell, mask)
        _report(1.0)
        return views, True, border * place.cell
    # many frames on many cells: one handful of frames at a time, each made into its view at once, so that the
    # colour cells of every frame are never held together (255 frames of 1920 x 1320 cells would take 15 GB). A view
    # that only goes on to Picture.build() is kept as float32, which is what build() makes of it first anyway
    # (multiview.resample): the levels are the same. A freely turned picture resamples its views in float64 first
    # (_freely_turned) and keeps them so.
    plan, border = frames.shift_plan(shifts, place.cell, mask)
    narrow = not Place(obj).free
    step = max(8, frames.THREADS)
    views = []
    for a in range(0, len(specs), step):
        for k, rgb in enumerate(cells(specs[a:a + step], a), start=a):
            v = frames.shift_one(frames.channel_of(rgb, "luminance"), None if plan is None else plan[k], border)
            views.append(v.astype(np.float32) if narrow else v)
        _report(min(1.0, (a + step) / len(specs)))
    return views, True, border * place.cell


def _design(place, u_cyclopean, eye_distance, u_views, **more):
    d = {"lamp_side": place.lamp_side, "eye_distance_mm": float(eye_distance), "u_cyclopean": float(u_cyclopean),
         "sweep": place.sweep, "u_views": [float(u) for u in u_views], **more}
    if place.lamp_mm != LAMP_DISTANCE_MM:                  # only when not the default: default designs stay unchanged
        d["lamp_distance_mm"] = float(place.lamp_mm)
    if place.reverse_turn:
        d["turn_reversed"] = True
    return d


def lamp_mm_of(design):
    """The design's lamp distance (absent: 1000 mm)."""
    return float(design.get("lamp_distance_mm", LAMP_DISTANCE_MM))


def _pose_of(place, design):
    return facing_pose(place.aim, design["u_cyclopean"], design["eye_distance_mm"], lamp_side=design["lamp_side"],
                       lamp_distance=lamp_mm_of(design))


def in_turn_order(place, items):
    """The frames (or views) of a picture in the order they go onto its carriers: reversed when the project turns the
    other way (Place.reverse_turn)."""
    items = list(items)
    return items[::-1] if place.reverse_turn else items


def _strings_for(place, periods, pose_of_view, shared=False, turn90=None):
    """Chirped string carriers: view k for the eye position and lamp that pose_of_view(k) returns. shared: the
    variants from the shared grid (variant_period). turn90 (turn90_cells): per cell the turn of the disc (degrees
    clockwise) its period is made for, 0: the design pose."""
    if _on_card():
        # on the graphics card; its memory too small: on the computer
        from . import gpu
        try:
            return _strings_on_card(place, periods, pose_of_view, shared, turn90)
        except Exception as e:
            if not gpu.out_of_memory(e):
                raise
            gpu.card().get_default_memory_pool().free_all_blocks()
    out = []
    if turn90 is not None:
        X, Y = cell_centres(place)
        ys, xs = np.nonzero(turn90)
        Xt, Yt, Dt = X[ys, xs], Y[ys, xs], turn90[ys, xs]
        del X, Y
    for k, p in enumerate(periods):
        eye, lamp = pose_of_view(k)
        s = stretch_map(place, eye, lamp)
        if turn90 is not None:
            s[ys, xs] = _stretch_spun(place, Xt, Yt, eye, lamp, Dt)
        out.append(chirped(p, s, shared))
        _report((k + 1) / len(periods))
    return tuple(out)


def _strings_on_card(place, periods, pose_of_view, shared, turn90):
    """_strings_for() with the stretch of every cell and its variant worked out on the graphics card."""
    import cupy as cp
    X, Y = (cp.asarray(a) for a in cell_centres(place))
    if turn90 is not None:
        ys, xs = (cp.asarray(a) for a in np.nonzero(turn90))
        Xt, Yt = X[ys, xs], Y[ys, xs]
        Dt = cp.asarray(turn90)[ys, xs]
    out = []
    try:
        for k, p in enumerate(periods):
            eye, lamp = pose_of_view(k)
            s = _stretch(place, X, Y, eye, lamp)
            if turn90 is not None:
                s[ys, xs] = _stretch_spun(place, Xt, Yt, eye, lamp, Dt)
            out.append(chirped(p, s, shared))
            del s
            _report((k + 1) / len(periods))
    finally:
        del X, Y
        cp.get_default_memory_pool().free_all_blocks()
    return tuple(out)


def _names(specs):
    names = frames.file_names(specs)
    return names[0] if len(names) == 1 else f"{names[0]} … {names[-1]}" if len(names) > 3 else "、".join(names)


def _edge_text(border_mm):
    return f"，左右两侧各遮黑 {border_mm:.2f} mm" if border_mm else ""


# ---------------------------------------------------------------- the presets
def _parts(views, carriers, gains, linear, interleave="tracks", turns=None, off=OFF_BYTE):
    """What a Picture is made from, as the makers below hand it to build_object()."""
    return {"views": views, "carriers": tuple(carriers), "gains": tuple(gains), "linear": linear,
            "interleave": interleave, "turns": turns, "off": off}


def _turn_carrier(c, k):
    if isinstance(c, strings.CarrierGroup) and c.variant is not None:
        return strings.CarrierGroup(c.strings, np.ascontiguousarray(np.rot90(c.variant, k)), c.nominal)
    return c


def _turned(parts, overlays, k):
    """The same object turned k quarter turns counter-clockwise about the hub: every per-cell array turns with it."""
    parts = dict(parts)
    parts["views"] = [np.ascontiguousarray(np.rot90(np.asarray(v), k)) for v in parts["views"]]
    parts["carriers"] = tuple(_turn_carrier(c, k) for c in parts["carriers"])
    overlays = [Overlay(ov.view, np.ascontiguousarray(np.rot90(ov.weight, k)), tuple(_turn_carrier(c, k) for c in ov.carriers),
                        np.ascontiguousarray(np.rot90(ov.levels, k, axes=(1, 2))), ov.counts) for ov in overlays]
    return parts, overlays


def _sample_grid(drawn, where):
    """Where the cells of the box around a freely turned picture fall in the picture as built upright.

    Returns (fj, fi, inside): fractional row and column in the upright picture's cells for every cell of the
    box (where.ny, where.nx), and which box cells have their centre inside the picture. The box is centred on
    the picture; a cell of the box at offset d from the centre shows the upright picture at d turned back by
    the picture's turn."""
    c = where.cell
    dx = (np.arange(where.nx) + 0.5 - where.nx / 2) * c
    dy = (where.ny / 2 - np.arange(where.ny) - 0.5) * c
    DX, DY = np.meshgrid(dx, dy)
    a = np.radians(where.turn_deg)
    u = DX * np.cos(a) + DY * np.sin(a)                      # turned back by the picture's turn
    v = -DX * np.sin(a) + DY * np.cos(a)
    fi = u / c + drawn.nx / 2 - 0.5
    fj = drawn.ny / 2 - 0.5 - v / c
    # the same edges as Picture.contains(): x0 <= X < x1, y0 < Y <= y1
    inside = (fi >= -0.5) & (fi < drawn.nx - 0.5) & (fj >= -0.5) & (fj < drawn.ny - 0.5)
    return fj, fi, inside


def _bilinear(img, fj, fi):
    """img (ny, nx; both at least 2) sampled at fractional (row, column) positions, edges extended."""
    ny, nx = img.shape
    fj, fi = np.clip(fj, 0, ny - 1), np.clip(fi, 0, nx - 1)
    j0 = np.minimum(np.floor(fj).astype(np.int64), ny - 2)
    i0 = np.minimum(np.floor(fi).astype(np.int64), nx - 2)
    tj, ti = fj - j0, fi - i0
    return ((img[j0, i0] * (1 - ti) + img[j0, i0 + 1] * ti) * (1 - tj)
            + (img[j0 + 1, i0] * (1 - ti) + img[j0 + 1, i0 + 1] * ti) * tj)


def _nearest(arr, fj, fi):
    """arr (..., ny, nx) at the nearest cell to fractional (row, column) positions."""
    ny, nx = arr.shape[-2:]
    j = np.clip(np.floor(fj + 0.5).astype(np.int64), 0, ny - 1)
    i = np.clip(np.floor(fi + 0.5).astype(np.int64), 0, nx - 1)
    return np.ascontiguousarray(arr[..., j, i])


def _freely_turned(parts, overlays, drawn, where):
    """The object built upright at `drawn` (where.as_drawn()), carried to `where`: every per-cell array is
    resampled onto the box around the turned picture. Views (grey levels) are interpolated, period variants and
    overlay arrays take the nearest cell. Returns (parts, overlays, mask)."""
    fj, fi, inside = _sample_grid(drawn, where)
    parts = dict(parts)
    views = []
    for v in parts["views"]:
        v = np.asarray(v, dtype=np.float64)
        if v.shape != (drawn.ny, drawn.nx):                # material sampled at its own resolution: to the cells first,
            v = resample(v, (drawn.ny, drawn.nx))          # the way Picture.build() does it
        views.append(np.where(inside, _bilinear(v, fj, fi), 0.0))
    parts["views"] = views

    def carrier(c):
        if isinstance(c, strings.CarrierGroup) and c.variant is not None:
            return strings.CarrierGroup(c.strings, _nearest(c.variant, fj, fi), c.nominal)
        return c

    parts["carriers"] = tuple(carrier(c) for c in parts["carriers"])
    overlays = [Overlay(ov.view, np.where(inside, _nearest(ov.weight, fj, fi), 0.0), tuple(carrier(c) for c in ov.carriers),
                        np.where(inside[None], _nearest(ov.levels, fj, fi), 0.0), ov.counts) for ov in overlays]
    return parts, overlays, inside


FIGURE_FROM = 0.4                 # a figure layer: a cell is the figure's where its cut-out is at least this
FIGURE_NAME = "{}·人物"            # the name of an object's figure layer
_FIGURE_KEEPS = ("slot", "center_mm", "size_mm", "radius_mm", "rotation", "drawn_for", "arrow_deg", "cell_mm",
                 "crop", "adjust", "adjust_all", "brightness", "design",
                 "track_stagger",          # 沿轨道错开 for the figure too
                 "viewing_all")            # the project's lamp distance and turning order


def figure_layer(obj):
    """The object's figure layer, {"image", "alpha", ...}, or None: 人物浮动 whose figure is written apart from its
    background. The object itself (the background moving: an 黑白动画, or a 彩色动画 of two frames) is written
    everywhere but on the figure's cells; on those, the figure lying on the disc, the same for both eyes: a 彩色动画 of
    one picture (the figure in its own colours), or with "kind": "bw" (the background in colour) a 黑白动画
    of the picture, the same in each of its "frames" frames."""
    layer = obj.get("figure_layer")
    return layer if isinstance(layer, dict) else None


def alpha_cover(obj, place):
    """Where an object covers a picture under it (pictures may overlap: the one above is written there):
    (ny, nx) bool on its cells as drawn (upright) where any of its pictures is opaque (alpha at least a half), or None
    when they have no transparent part (it covers its whole rectangle). Only pictures with an alpha channel have
    one (the first frame tells: the frames of one object come from one source); a 3D model covers all of it."""
    if "model" in obj or "views" in obj:
        return None
    try:
        named = _frames_of(obj, obj.get("preset"))
    except ProjectError:
        return None
    specs = []
    for s in named:
        if s not in specs:
            specs.append(s)
    crop = obj.get("crop")
    worst = None
    for k, s in enumerate(specs):
        try:
            a = frames.alpha_cells(s, place.nx, place.ny, crop)
        except (OSError, ValueError):
            a = None
        if a is None:
            if k == 0:
                return None
            continue
        worst = a if worst is None else np.maximum(worst, a)
    return None if worst is None else np.ascontiguousarray(worst >= 0.5)


def figure_cells(obj, place):
    """Which cells of the picture as drawn (upright, place = Place(obj).as_drawn()) are the figure's: (ny, nx) bool."""
    layer = figure_layer(obj)
    try:
        alpha = frames.mask_cells(layer["alpha"], place.nx, place.ny, "lanczos", obj.get("crop"))
        return np.ascontiguousarray(alpha >= float(layer.get("from", FIGURE_FROM)))
    except (KeyError, TypeError, ValueError):
        raise ProjectError("\"figure_layer\" takes \"image\" (the picture) and \"alpha\" (the figure's cut-out, white = figure)") from None


def figure_object(obj):
    """The object that writes the figure layer (a 彩色动画, or a 黑白动画 for "kind": "bw"): where the object is, its
    cells, crop and adjustments."""
    layer = figure_layer(obj)
    if "image" not in layer:
        raise ProjectError("\"figure_layer\" takes \"image\" (the picture) and \"alpha\" (the figure's cut-out, white = figure)")
    keep = {k: obj[k] for k in _FIGURE_KEEPS if k in obj}
    if layer.get("kind") == "bw":
        n = int(layer.get("frames", 8))
        return {**keep, "preset": "animation", "frames": [layer["image"]] * n, "mask_edges": False}
    return {**keep, "preset": "color", "frames": [layer["image"]], "mask_edges": False}


def layer_objects(obj, name):
    """The pictures an object is made of, as [(object, name, keep)] for build_object(): the object itself, or,
    with a figure layer, its two halves (the object without the figure's cells, then the figure layer on them)."""
    if figure_layer(obj) is None:
        return [(obj, name, None)]
    cells = figure_cells(obj, Place(obj).as_drawn())
    return [({k: v for k, v in obj.items() if k != "figure_layer"}, name, ~cells),
            (figure_object(obj), FIGURE_NAME.format(name), cells)]


def joined(obj, built):
    """[(Picture, note)] of layer_objects() made one: the first picture carries the second as .partner, its note
    the other's as note["partner"]. Returns (Picture, note)."""
    (pic, note), (fpic, fnote) = built
    share = float(fpic.mask.mean())
    part = {"figure_from": float(figure_layer(obj).get("from", FIGURE_FROM)), "figure_share": share}
    note["mask"] = {**part, "part": "background"}
    fnote["mask"] = {**part, "part": "figure"}
    grey = figure_layer(obj).get("kind") == "bw"
    note["source"] += f"；人物所在的 {100 * share:.0f}% 格子不写，由同一位置的“{fpic.name}”写成{'黑白' if grey else '彩色'}"
    fnote["source"] += f"；只写人物所在的格子，其余由同一位置的{'彩色动画' if grey else '黑白动画'}写"
    pic.partner = fpic                                     # multiview.with_partners() lays the two out together
    note["partner"] = {"name": fpic.name, **fnote}
    return pic, note


def with_turn90_of(o, first):
    """The figure layer's object `o` given the cells its background (the Picture `first`) writes for the disc turned 90
    degrees, so that both layers part along the same line."""
    t90 = getattr(first, "turn90_drawn", None)
    return o if t90 is None else {**o, "_turn90_cells": t90}


def _with_figure(obj, name):
    built = []
    for k, (o, n, keep) in enumerate(layer_objects(obj, name)):
        if k:
            o = with_turn90_of(o, built[0][0])
        try:
            with _span(0.0, 0.8) if not k else _span(0.8, 1.0):     # (the background is most of the work)
                built.append(build_object(o, n, keep=keep))
        except ProjectError as e:
            raise ProjectError(f"人物那一层：{e}" if k else str(e)) from None
    return joined(obj, built)


STAGGER_ONLY_PLAIN = "每帧错开节拍“stagger”只能用在按圈轮流、不带上色、人物和背景都是黑白的对象上。"


def stagger_of(obj):
    """An object's "stagger" (experimental): the threshold number of a view's turns is moved
    on by this much per view (multiview.Picture.stagger), so that the views an eye sees together are not lit and
    dark on the same turns. 0 or absent: off."""
    value = obj.get("stagger", 0)
    try:
        s = int(value)
    except (TypeError, ValueError):
        s = -1
    if isinstance(value, bool) or s != value or not 0 <= s < TURN_LEVELS:
        raise ProjectError(f"“stagger” 要是 0 到 {TURN_LEVELS - 1} 的整数，现在是 {value!r}。")
    return s


TRACK_STAGGER = (13, 0.1)        # threshold numbers moved per block along the track, block length in mm


def track_stagger_of(obj):
    """An object's "track_stagger" (experimental): (step, block_mm), (0, 0.1) when off. true is
    TRACK_STAGGER; {"step": 13, "block_mm": 0.1} says both."""
    value = obj.get("track_stagger", False)
    if value is False or value is None:
        return 0, TRACK_STAGGER[1]
    if value is True:
        return TRACK_STAGGER
    if isinstance(value, dict):
        try:
            step, block = int(value.get("step", TRACK_STAGGER[0])), float(value.get("block_mm", TRACK_STAGGER[1]))
        except (TypeError, ValueError):
            step, block = -1, 0.0
        if 0 < step < TURN_LEVELS and 0.01 <= block <= 5.0 and not isinstance(value.get("step"), bool):
            return step, block
    raise ProjectError(f"沿轨道错开“track_stagger”要是 true、false，或 {{\"step\": 1 到 {TURN_LEVELS - 1}, \"block_mm\": 0.01 到 5}}"
                       f"，现在是 {value!r}。")


def grid_variants_of(obj):
    """An object's "grid_variants" (experimental): true takes the period variants of an
    animation's carriers from the grid shared by all carriers (variant_period(shared=True); each variant at most
    0.25 % off), as an animation for another viewing distance does. Absent or false: off."""
    value = obj.get("grid_variants", False)
    if not isinstance(value, bool):
        raise ProjectError(f"“grid_variants” 要是 true 或 false，现在是 {value!r}。")
    return value


C_WRITE_MAX_VIEWS = 64            # holo.post.MAX_VIEWS: every channel bit sums all views
C_WRITE_PRESETS = ("stereo", "animation", "flip")  # flip and pictures looked at by tilting: holo.post, lamp above


def c_write_of(obj):
    """An object's "c_write": true writes its picture the C' way after the image
    is made (dvdgrating.holo): every stretch of track carries all views, no horizontal lines. Absent or false:
    off."""
    value = obj.get("c_write", False)
    if not isinstance(value, bool):
        raise ProjectError(f"无横纹写法“c_write”要是 true 或 false，现在是 {value!r}。")
    return value


def c_write_problem(obj):
    """None when the object can be written the C' way, else why not (in words)."""
    preset = obj.get("preset")
    if "views" in obj or preset not in C_WRITE_PRESETS:
        return "无横纹写法只用于立体、黑白动画、黑白两帧切换和都不勾彩色的人物浮动。"
    if figure_layer(obj) is not None:
        return "人物或背景勾了彩色的人物浮动不能用无横纹写法。"
    if obj.get("tint"):
        return "带一小块原色的图用不了无横纹写法。"
    if obj.get("interleave", "tracks") != "tracks":
        return "无横纹写法只用于按圈轮流写的对象。"
    # (left and right or up and down: both)
    if isinstance(obj.get("frames"), list) and len(obj["frames"]) > C_WRITE_MAX_VIEWS:
        return f"无横纹写法最多 {C_WRITE_MAX_VIEWS} 帧，现在是 {len(obj['frames'])} 帧。"
    return None


def _model_note(obj, where):
    """What the image writer needs of a 3D-model object (dvdgrating.model3d.onto_disc): the checked "model" with where
    the picture is in its design frame (upright rectangle) and which part of the frames it shows."""
    from .model3d.views import model_spec
    nm = model_spec(obj["model"])
    place = where.as_drawn()
    W, H = nm["framing"]["size_px"]
    nm["window_px"] = list(frames.crop_box((W, H), obj.get("crop"), place.nx / place.ny))
    nm["design_centre"] = [float(v) for v in place.centre]
    nm["own_size_mm"] = [float(place.nx * place.cell), float(place.ny * place.cell)]
    nm["reverse_turn"] = bool(where.reverse_turn)
    wc = obj.get("white_comp", False)                      # holo/white_comp.py; only written when on, so
    if not isinstance(wc, bool):                           # objects without it keep the same note
        raise ProjectError(f"白光补偿“white_comp”要是 true 或 false，现在是 {wc!r}。")
    if wc:
        nm["white_comp"] = True
    return nm


def build_object(obj, name, keep=None, export=False):
    """One object of a project -> (Picture, built; note for the layout file).

    keep: (ny, nx) bool on the cells of the picture as drawn (upright): the cells this picture writes, the others
    being left to another picture on the same place. An object with a figure layer (figure_layer()) is two such
    pictures: the one returned carries the other as .partner, and its note the other's as note["partner"]."""
    c_write = c_write_of(obj) or "model" in obj            # a 3D model is always the true hologram, written the C' way
    c_write_off = None
    if export and "model" in obj:
        # its views are only the preview: the image gets it from the model (holo.post); the picture written first is dark
        # (reading and halftoning big views would take minutes for nothing)
        obj = {**obj, "_model_dark": True}
    if c_write:
        why = c_write_problem(obj) or ("人物或背景勾了彩色的人物浮动不能用无横纹写法。" if keep is not None else None)
        if why:
            if "model" in obj:
                raise ProjectError(why)
            # "c_write" is the object's wish: where it cannot be had (looked at by tilting, more than 64 frames, a part
            # in colour) the object is written turn by turn, as without a graphics card, and gets it back when moved or
            # changed back
            c_write, c_write_off = False, why
    stagger = stagger_of(obj) if "stagger" in obj else (0 if keep is not None else auto_stagger(obj))
    if stagger and (keep is not None or figure_layer(obj) is not None):
        raise ProjectError(STAGGER_ONLY_PLAIN)
    if keep is None and figure_layer(obj) is not None:
        return _with_figure(obj, name)
    where = Place(obj)
    place = where.as_drawn()                               # everything below is made for the slot it is drawn for
    if "views" in obj:
        parts, note = _explicit(obj, place)
    else:
        preset = obj.get("preset")
        if preset not in _MAKERS:
            raise ProjectError(f"preset {preset!r}: one of {', '.join(PRESETS)}, or give \"views\"")
        with _span(0.0, 0.85):
            parts, note = _MAKERS[preset](obj, place)
    turn90 = parts.pop("turn90", None)                     # (as drawn; turned with the picture below)
    b = float(obj.get("brightness", 1.0))
    if b != 1.0:
        parts["gains"] = tuple(g * b for g in parts["gains"])
    overlays = []
    if obj.get("tint"):
        overlay, tint_note = _tint(obj, place, parts)
        overlays.append(overlay)
        note["source"] += tint_note.pop("text")
        note["iris"] = tint_note
    if isinstance(obj.get("design"), dict):                # a hand-picked pose for the previews
        note["design"].update(obj["design"])
    if not place.snapped:                                  # previews work the pose out for this point (as drawn)
        note["design"]["aim_mm"] = [float(v) for v in place.aim]
    mask = None
    # where it covers a picture under it (pictures may overlap: cover()): its opaque part, or (None) all of it
    opaque = alpha_cover(obj, place) if keep is None else None
    if where.free:
        if parts["interleave"] != "tracks":
            raise ProjectError("a picture turned by an angle that is not a multiple of 90 degrees needs its views to "
                               "alternate by track (not \"cells\")")
        parts, overlays, mask = _freely_turned(parts, overlays, place, where)
        if keep is not None or opaque is not None or turn90 is not None:
            fj, fi, _ = _sample_grid(place, where)
            if turn90 is not None:                         # (the turns of the cells: 0 outside the picture)
                turn90_here = np.where(mask, _nearest(turn90, fj, fi), 0).astype(np.float32)
            if keep is not None:
                mask = mask & _nearest(keep, fj, fi)
            if opaque is not None:
                opaque = mask & _nearest(opaque, fj, fi)
        note["design"]["turn_deg"] = where.turn_deg
        note["design"]["own_size_mm"] = [float(v) for v in place.size]
        note["arrow_deg"] = where.arrow
        note["source"] += f"；在盘面上逆时针转了 {where.turn_deg:.1f}° 放置，箭头 {where.arrow:.1f}°"
        place = where
    elif where.quarter:
        parts, overlays = _turned(parts, overlays, where.quarter)
        if turn90 is not None:
            turn90_here = np.ascontiguousarray(np.rot90(turn90, where.quarter))
        if keep is not None:
            mask = np.ascontiguousarray(np.rot90(keep, where.quarter))
        if opaque is not None:
            opaque = np.ascontiguousarray(np.rot90(opaque, where.quarter))
        note["design"]["quarter_turns"] = where.quarter
        if where.drawn_for is not None:
            note["drawn_for"] = where.drawn_for
            note["source"] += f"；按 {where.drawn_for} 点钟的位置设计，横躺着放在 {where.slot} 点钟"
        else:
            note["rotation"] = where.quarter * 90
            note["source"] += f"；在盘面上逆时针转了 {where.quarter * 90}° 放置"
        if where.arrow is not None:
            note["arrow_deg"] = where.arrow
        place = where
    elif keep is not None:
        mask = keep
    if stagger and (parts["interleave"] != "tracks" or overlays):
        raise ProjectError(STAGGER_ONLY_PLAIN)
    track, block = track_stagger_of(obj)
    if track and (parts["interleave"] != "tracks" or overlays):
        raise ProjectError("沿轨道错开只能用在按圈轮流、不带上色的对象上。")
    pic = Picture(name, place.centre, place.size, parts["views"], parts["carriers"], parts["gains"], place.cell,
                  parts["linear"], parts["off"], parts["interleave"], parts["turns"], overlays=overlays, mask=mask,
                  stagger=stagger, track_stagger=track, track_block_mm=block)
    pic.opaque = opaque
    # the cells written for the disc turned 90 degrees: as drawn (a figure layer takes them) and
    # on the picture's cells here (the stripe-free writing gives them the turned disc's eyes and lamp)
    pic.turn90_drawn = turn90
    pic.turn90 = None if turn90 is None else (turn90_here if (where.free or where.quarter) else turn90)
    if stagger:
        note["stagger"] = stagger
        note["source"] += f"；每帧错开节拍 {stagger}"
    if track:
        note["track_stagger"] = [track, block]
        note["source"] += f"；沿轨道每 {block:g} mm 错开 {track}"
    note["preset"] = "views" if "views" in obj else obj["preset"]
    note["slot"] = place.slot if place.snapped else None
    note["chirp"] = chirp_note(pic.all_carriers())
    if c_write_off:
        note["source"] += "；这里用不了无横纹写法，按一圈写一帧来写"
    if c_write:
        if not 2 <= pic.n_views <= C_WRITE_MAX_VIEWS:
            raise ProjectError(f"无横纹写法要 2 到 {C_WRITE_MAX_VIEWS} 帧，现在是 {pic.n_views} 帧。")
        note["c_write"] = True
        if "model" in obj:
            note["model"] = _model_note(obj, where)
            from .model3d import toon
            from .model3d.views import mosaic
            if mosaic(note["model"]):                      # model3d.toon: each view drawn on its own
                d = note["model"].get("drawing")
                note["source"] += (f"；3D 模型的光栅拼接（{toon.words(d) if d else '光照原样'}；生成 ISO 时用显卡从模型把每个视角"
                                   "各画一幅，无横纹写法搜字节）")
            elif note["model"].get("drawing"):             # the points take each view's drawing
                note["source"] += (f"；3D 模型，二值全息（{toon.words(note['model']['drawing'])}；生成 ISO 时用显卡从模型算，"
                                   "每个视角的画落到模型的点上，无横纹写法搜字节）")
            else:
                note["source"] += "；3D 模型，二值全息（生成 ISO 时用显卡从模型算，无横纹写法搜字节）"
        else:
            note["source"] += "；无横纹写法（每一小段轨道都写下全部视角，没有横纹；生成 ISO 时用显卡搜字节）"
            # white-light compensation (holo.white_comp), as 光栅拼接 always has it: on unless the object says false
            # (the other frames' ghost a third to two thirds weaker)
            wc = obj.get("white_comp", True)
            if not isinstance(wc, bool):
                raise ProjectError(f"白光补偿“white_comp”要是 true 或 false，现在是 {wc!r}。")
            if wc:
                note["white_comp"] = True
                note["source"] += "；白光补偿"
    _report(0.85)
    pic.build(release=True)                                # nothing after build() looks at the views; they are as big as the levels
    pic.views = [None] * pic.n_views
    _report(1.0)
    return pic, note


def _two_bytes(obj, place, views, linear, source, border_mm=0.0, interleave="tracks"):
    carriers = (0x92, 0xB9)
    u = [U_BYTE[c] for c in carriers]
    # side by side the two views go to the two eyes; one above the other, to both eyes at two tilts
    cyclopean = 0.5 * (u[0] + u[1]) if place.sideways else u[1]
    return (_parts(views, carriers, default_gains(carriers), linear, obj.get("interleave", interleave),
                   off=int(obj.get("off_byte", OFF_BYTE))),
            {"source": source, "edge_mask_mm": border_mm, "design": _design(place, cyclopean, 500.0, u)})


def stereo_eye_mm(obj, place):
    """The viewing distance a stereo pair is built for when it is not 50 cm ("eye_distance_mm": a pair has only two
    views, so it can be spaced for any distance an animation can); None for 50 cm, when it is built on the
    single-byte pair (also tilted: both eyes see one view, the distance spaces nothing)."""
    d = eye_distance_of(obj)
    if d is None or abs(d - EYE_DISTANCE_MM) < 1e-9 or not place.sideways:
        return None
    return d


def _two_strings(place, views, linear, source, border_mm, eye_mm):
    """A left / right pair for a viewing distance other than 50 cm: two string carriers whose u differ by 65 / eye_mm
    from 16T on, built as the animation preset builds two frames for that distance (its period compensation for that
    pose, its variants from the shared grid). The single-byte pair (_two_bytes) is fixed at 50 cm."""
    u_views = animation_u(2, eye_mm)
    periods = [period_for(u) for u in u_views]
    carriers = _strings_for(place, periods, lambda k: _cyclopean(place, u_views[k], eye_mm), shared=True)
    gains = tuple(min(periods) / p for p in periods)      # equal white: a carrier collects light in proportion to its period
    return (_parts(views, carriers, gains, linear),
            {"source": source + f"；按观看距离 {eye_mm / 10:g} cm 设计", "edge_mask_mm": border_mm,
             "design": _design(place, 0.5 * (u_views[0] + u_views[-1]), eye_mm, u_views)})


def _stereo(obj, place):
    specs = _frames_of(obj, "stereo")
    eye_mm = stereo_eye_mm(obj, place)
    if len(specs) == 1:                                   # one image and its depth map
        img = scenes.fit_to(frames.display_grey(frames.spec_path(obj["image"]), _layers(obj)), place.size[0] / place.size[1])
        dep = scenes.fit_to(scenes.load_grey(frames.spec_path(obj["depth"])), place.size[0] / place.size[1])
        if dep.shape != img.shape:
            dep = frames.resample(dep, img.shape)
        far, near = (float(v) for v in obj.get("depth_range_mm", (-5.0, 8.0)))
        views = in_turn_order(place, scenes.stereo_from_depth(img, far + (near - far) * dep, img.shape[1] / place.size[0],
                                                              65.0, 500.0 if eye_mm is None else eye_mm))
        text = f"立体：{_names([obj['image']])} 加深度图 {_names([obj['depth']])}（{far:g} 到 {near:g} mm）" + _reversed_text(place)
        if eye_mm is not None:
            return _two_strings(place, views, False, text, 0.0, eye_mm)
        return _two_bytes(obj, place, views, False, text)
    shifts = frames.spread_shifts(obj.get("converge"), 2)
    views, linear, border_mm = _grey_views(obj, place, in_turn_order(place, specs), shifts)
    text = f"立体：左眼 {_names(specs[:1])}，右眼 {_names(specs[1:])}"
    if shifts:
        text += f"（会聚平移 {shifts[1] - shifts[0]:g} mm）"
    text += _reversed_text(place)
    if eye_mm is not None:
        return _two_strings(place, views, linear, text + _edge_text(border_mm), border_mm, eye_mm)
    return _two_bytes(obj, place, views, linear, text + _edge_text(border_mm), border_mm)


def _flip(obj, place):
    specs = _frames_of(obj, "flip")
    views, linear, border_mm = _grey_views(obj, place, in_turn_order(place, specs), frames.spread_shifts(obj.get("converge"), 2))
    return _two_bytes(obj, place, views, linear, f"黑白两帧切换：{_names(specs[:1])} / {_names(specs[1:])}" + _edge_text(border_mm)
                      + _reversed_text(place), border_mm)


def _reversed_text(place):
    return "；转向反转（帧按相反的顺序放到载波上）" if place.reverse_turn else ""


def colorflip_plan():
    """The colour flip's carriers and the u at which each picture's trio is red, green and blue: the colour preset's
    six (16T to 8T in ratios of 2^(1/5)), the first picture on carriers 1-3, the second on 4-6."""
    return [16.0 / COLOR_Q ** k for k in range(6)], [COLOR_U_LEFT, COLOR_U_LEFT * COLOR_Q ** 3]


def _colorflip(obj, place):
    """彩色两帧切换 (eyes open and closed, say, in colour): the colour preset's six
    carriers looked at by tilting. Tilted, both eyes are at the same u, so each picture's trio shows it in colour at
    one tilt (the first picture at u 0.288, the second at 0.437: the two-frame flip's step) and the other trio
    sends ultraviolet or infrared there. Colours are right only near those two tilts; in between they turn and the
    pictures overlap."""
    specs = _frames_of(obj, "colorflip")
    if place.sideways:
        raise ProjectError(COLORFLIP_NEEDS_TILT)
    periods, u_trio = colorflip_plan()
    shifts = frames.spread_shifts(obj.get("converge"), 2)
    if shifts is not None:
        shifts = [shifts[k // 3] for k in range(6)]
    rgb = frames.cells_of(specs, place.nx, place.ny, obj.get("crop"), _layers(obj))
    channels = [frames.channel_of(rgb[k // 3], "RGB"[k % 3]) for k in range(6)]
    views, border = frames.shift_on_cells(channels, shifts, place.cell, bool(obj.get("mask_edges", False)))
    need = white_balance(periods, (((0, 1, 2), u_trio[0]), ((3, 4, 5), u_trio[1])))
    turns = tuple(int(c) for c in obj["turn_counts"]) if "turn_counts" in obj else whole_turns(need, COLOR_CYCLE)
    gains = need / (np.array(turns) / sum(turns))
    gains = tuple(float(g) for g in gains / gains.max())
    # each trio's period compensation for the single eye (both eyes) at the tilt where it is seen
    carriers = _strings_for(place, periods, lambda k: _cyclopean(place, u_trio[k // 3]))
    text = (f"彩色两帧切换：{_names(specs[:1])} / {_names(specs[1:])}，6 个载波各写一张图的一个颜色通道"
            + (f"，会聚平移 {shifts[3] - shifts[0]:g} mm" if shifts else "") + _edge_text(border * place.cell))
    return (_parts(views, carriers, gains, True, turns=turns),
            {"source": text, "edge_mask_mm": border * place.cell,
             "balance": {"needed_share": [float(x) for x in need], "turn_counts": list(turns), "gains": list(gains)},
             "design": _design(place, u_trio[1], 500.0, [0.55 / (p * T_UM) for p in periods],
                               u_trios=[float(u) for u in u_trio])})


def _single(obj, place):
    specs = _frames_of(obj, "single")
    views, linear, _ = _grey_views(obj, place, specs, None)
    if place.sideways:                                    # the same picture for both eyes: a stereo pair without depth
        return _two_bytes(obj, place, [views[0], views[0].copy()], linear, f"单张图（左右眼相同）：{_names(specs)}")
    return (_parts(views, (0x92,), (1.0,), linear, off=int(obj.get("off_byte", OFF_BYTE))),
            {"source": f"单张图：{_names(specs)}", "edge_mask_mm": 0.0,
             "design": _design(place, U_BYTE[0x92], 500.0, [U_BYTE[0x92]])})


def _chart(obj, place):
    left, right, chart_notes = scenes.chart_views(place.size, 40, 65.0, 500.0)
    parts, note = _two_bytes(obj, place, [left, right], True, "内置测试图", interleave="cells")
    return parts, {**note, **chart_notes}


def animation_u(n, eye_mm=None):
    """u of the n views of the animation preset: from 16T in steps that put the eyes ANIMATION_STEPS[n] frames
    apart. Where that would carry the last view past 8T (odd n: 7.97T), the steps are shortened by under 1 %
    so that it ends on 8T (PERIOD_MIN).

    eye_mm: the viewing distance the eyes are spaced for (the difference in u between the eyes is 65 / eye_mm);
    None is 500 mm. A distance too near for n frames shortens the steps further (see
    animation_fit)."""
    if n not in ANIMATION_STEPS:
        if not 2 <= n <= MAX_FRAMES:
            raise ProjectError(f"animation takes 2 to {MAX_FRAMES} frames, not {n}")
        return [u_for(p) for p in many_periods(n, eye_mm)]
    step = (EYE_STEP if eye_mm is None else EYE_SEP_MM / float(eye_mm)) / ANIMATION_STEPS[n]
    u_8t = u_for(PERIOD_MIN)
    if U_16T + (n - 1) * step > u_8t:
        step = (u_8t - U_16T) / (n - 1)
    return [U_16T + k * step for k in range(n)]


def animation_fit(n, eye_mm):
    """Does an animation of n frames, its eyes ANIMATION_STEPS[n] frames apart at eye_mm, fit between 16T and 8T
    (the periods the animation preset uses)? Returns {"fits", "frames_apart" (what the eyes
    get once the steps are shortened to fit), "designed_apart", "max_frames" (most frames that fit at this
    distance; None when not even 3 do), "min_distance_mm" (nearest distance for n frames)}. Steps shortened by
    under 1 % (odd n at 50 cm) count as fitting."""
    room = u_for(PERIOD_MIN) - U_16T
    du = EYE_SEP_MM / float(eye_mm)
    s = ANIMATION_STEPS[n]
    want = (n - 1) * du / s
    got = du / (room / (n - 1)) if want > room else float(s)
    fitting = [m for m in ANIMATION_STEPS if m >= 3 and (m - 1) * du / ANIMATION_STEPS[m] <= room * 1.01]
    return {"fits": bool(want <= room * 1.01), "frames_apart": float(got), "designed_apart": s,
            "max_frames": max(fitting) if fitting else None,
            "min_distance_mm": float((n - 1) * EYE_SEP_MM / (s * room * 1.01))}


def custom_periods(spec, n, spacings=("geometric", "equal_u")):
    """An object's own carrier periods at its centre, longest first: a list of n periods, or
    {"from": 20.4, "to": 7.5, "spacing": "geometric" | "equal_u"} (equal ratios, or equal steps of u)."""
    def period(v):
        p = parse_carrier(v)
        if isinstance(p, int):
            raise ProjectError("\"periods\" takes periods in channel bits (like 20.4 or \"20.4T\"), not byte values")
        return p

    if isinstance(spec, (list, tuple)):
        if len(spec) != n:
            raise ProjectError(f"\"periods\" lists {len(spec)} periods for {n} views")
        return [period(v) for v in spec]
    if not isinstance(spec, dict) or "from" not in spec or "to" not in spec:
        raise ProjectError("\"periods\": a list, or {\"from\": ..., \"to\": ..., \"spacing\": ...}")
    a, b = period(spec["from"]), period(spec["to"])
    spacing = spec.get("spacing", "geometric")
    if spacing not in spacings:
        raise ProjectError(f"\"periods\" spacing {spacing!r}: " + " or ".join(f'"{s}"' for s in spacings))
    if n < 2:
        return [a]
    if spacing == "geometric":
        return [float(a * (b / a) ** (k / (n - 1))) for k in range(n)]
    return [float(1.0 / (1.0 / a + (1.0 / b - 1.0 / a) * k / (n - 1))) for k in range(n)]


# 3D models' carriers: 20.4T..7.5T (with the model turning little, clearer than 16T..8.5T), in equal steps of u,
# whatever the viewing distance. "full" (experimental): as far as the synthesiser writes (PERIOD_WRITABLE).
MODEL_BANDS = {"default": {"from": 20.4, "to": 7.5, "spacing": "equal_u"},
               "full": {"from": PERIOD_WRITABLE[1], "to": PERIOD_WRITABLE[0], "spacing": "equal_u"}}


def model_band(obj):
    """"default" or "full": the carrier range of a 3D-model object (its "model": {"band": "full"}; absent: default)."""
    m = obj.get("model") if isinstance(obj.get("model"), dict) else {}
    band = m.get("band") or "default"
    if band not in MODEL_BANDS:
        raise ProjectError(f"3D 模型的载波范围 “band” 只有 {' / '.join(MODEL_BANDS)}，现在是 {band!r}。")
    return band


def animation_periods(obj, n, eye_mm=None):
    """Centre periods of an animation's views: its own "periods", or those of animation_u() (eye_mm: the viewing
    distance the steps are made for, None for 500 mm)."""
    if obj.get("periods") is not None:
        if n < 2:
            raise ProjectError("animation takes two frames or more")
        return custom_periods(obj["periods"], n)
    if n not in ANIMATION_STEPS:
        if not 2 <= n <= MAX_FRAMES:
            raise ProjectError(f"黑白动画要 2 到 {MAX_FRAMES} 帧，现在是 {n} 帧。")
        return many_periods(n, eye_mm)
    return [period_for(u) for u in animation_u(n, eye_mm)]


def many_periods(n, eye_mm=None):
    """Centre periods of an animation of more than 8 frames: the first and last period of the 8-frame animation
    for that distance, n of them in equal steps of u, each
    moved to the nearest period of the fine grid (at most 0.06 %), whose strings are made ahead of time
    (scripts/warm_strings.py): any number of frames is built without waiting for strings. When that would give two
    frames one period (very many frames designed for far away), the exact periods are kept."""
    u8 = animation_u(8, eye_mm)
    exact = custom_periods({"from": period_for(u8[0]), "to": period_for(u8[-1]), "spacing": "equal_u"}, n)
    fine = [on_fine_grid(p) for p in exact]
    return fine if len({strings._key(p) for p in fine}) == n else exact


FINE_PER_STEP = 4                 # the fine grid splits CHIRP_STEP in four (0.125 %); every fourth period is the shared grid's
FINE_RANGE = (7.99, 16.06)        # where many_periods() can land (16T .. 8T and a hair): its strings are made ahead of time


def fine_period(j):
    """Period j of the fine grid: grid_period(j / FINE_PER_STEP) for a whole quotient (the same number), else a
    fraction of CHIRP_STEP above the shared grid's period below it."""
    q, r = divmod(int(j), FINE_PER_STEP)
    return grid_period(q) * CHIRP_STEP ** (r / FINE_PER_STEP) if r else grid_period(q)


def on_fine_grid(period_bits):
    j = int(np.rint(np.log(float(period_bits) / PERIOD_WRITABLE[0]) / np.log(CHIRP_STEP) * FINE_PER_STEP))
    return fine_period(j)


def fine_grid_periods(lo=FINE_RANGE[0], hi=FINE_RANGE[1]):
    """Every period of the fine grid between lo and hi."""
    step = np.log(CHIRP_STEP) / FINE_PER_STEP
    a = int(np.ceil(np.log(lo / PERIOD_WRITABLE[0]) / step))
    b = int(np.floor(np.log(hi / PERIOD_WRITABLE[0]) / step))
    return [fine_period(j) for j in range(a, b + 1)]


BY_PLACE_POSES = np.linspace(0.12, 0.95, 24)   # u at the aim of the poses frames_by_place() reads u in the cells from


def frames_by_place_of(obj):
    """An object's "frames_by_place": true or false (absent: false)."""
    value = obj.get("frames_by_place", False)
    if not isinstance(value, bool):
        raise ProjectError(f"“frames_by_place” 要是 true 或 false，现在是 {value!r}。")
    return value


def frames_by_place(place, views, carriers, u_views, pose_mm=None, turn90=None):
    """Frames chosen by position: in every cell where a carrier's period stops at
    the writable limit (the stretch asks for more than 22T or less than 6.4T), the carrier writes the frame that
    belongs to the swing at which it is green there, not its own frame (which it would show at a wrong swing: a
    ghost), and nothing when that swing lies outside the motion. Carriers of one cell stopped at the same period
    show at the same swing, so they share that frame's light (each 1 / how many). Cells the stretch reaches are
    not touched. views: linear lit levels per frame (ny, nx), changed in place; carriers: their CarrierGroups;
    u_views: u at the aim where each frame is green, rising. turn90: per cell the turn of the disc (degrees, 0: none) it
    is written for (turn90_cells), whose stretch and swings are those of the turned disc. Returns {"cells": share of cell x carrier
    pairs stopped, "dark": share made dark}."""
    n = len(views)
    groups = [c for c in carriers if isinstance(c, strings.CarrierGroup) and c.variant is not None]
    if len(groups) != n or n < 2:
        return {"cells": 0.0, "dark": 0.0}
    u_views = np.asarray(u_views, dtype=np.float64)
    du = (u_views[-1] - u_views[0]) / (n - 1)
    step = np.log(CHIRP_STEP)
    X, Y = cell_centres(place)
    ny, nx = X.shape
    view_pose = [_cyclopean(place, float(u), pose_mm) for u in u_views]
    poses = BY_PLACE_POSES
    family = [_cyclopean(place, float(u), pose_mm) for u in poses]
    periods = [np.array([s.period_bits for s in c.strings]) for c in groups]
    # the variants chirped() can reach: a cell whose stretch asks for more than half a step beyond them is stopped
    reach = [(min(int(np.ceil(np.log(PERIOD_WRITABLE[0] / c.period_bits) / step - 1e-9)), 0) - 0.5,
              max(int(np.floor(np.log(PERIOD_WRITABLE[1] / c.period_bits) / step + 1e-9)), 0) + 0.5) for c in groups]
    rows = max(1, int(4_000_000 // max(1, n * nx)))      # a strip of rows at a time: some 4 million cell x carrier pairs
    total = dark = 0
    # |u| at many points: on the graphics card when there is one, the same numbers
    card = _on_card()
    if card:
        import cupy as cp

    def absu(Xa, Ya, eye, lamp):
        if card:
            return cp.asnumpy(cp.abs(tangential_u(cp.asarray(Xa), cp.asarray(Ya), eye, lamp)))
        return np.abs(tangential_u(Xa, Ya, eye, lamp))

    def stretch_spun(Xa, Ya, eye, lamp, deg):
        if card:
            return cp.asnumpy(_stretch_spun(place, cp.asarray(Xa), cp.asarray(Ya), eye, lamp, cp.asarray(deg)))
        return _stretch_spun(place, Xa, Ya, eye, lamp, deg)
    for r0 in range(0, ny, rows):
        r1 = min(ny, r0 + rows)
        Xs, Ys = X[r0:r1], Y[r0:r1]
        t90 = None if turn90 is None else turn90[r0:r1]
        if t90 is not None and not t90.any():
            t90 = None
        on90 = None if t90 is None else t90 != 0            # the cells written for the disc turned, by t90 degrees
        act = np.empty((n, r1 - r0, nx))
        stopped = np.empty((n, r1 - r0, nx), dtype=bool)
        for v, c in enumerate(groups):
            act[v] = periods[v][c.variant[r0:r1]]
            eye, lamp = view_pose[v]
            with np.errstate(divide="ignore", invalid="ignore"):
                s = abs(float(tangential_u(place.aim[0], place.aim[1], eye, lamp))) / absu(Xs, Ys, eye, lamp)
                w = np.log(np.where(np.isnan(s), np.inf, s)) / step
                if t90 is not None:
                    w[on90] = np.log(stretch_spun(Xs[on90], Ys[on90], eye, lamp, t90[on90])) / step
            stopped[v] = (w < reach[v][0]) | (w > reach[v][1])
        anywhere = stopped.any(axis=0)
        if not anywhere.any():
            continue
        yy, xx = np.nonzero(anywhere)
        where = np.full(anywhere.shape, -1, dtype=np.int64)
        where[yy, xx] = np.arange(yy.size)
        ux = np.empty((poses.size, yy.size))           # u in the stopped cells for each pose of the family
        sel = None if t90 is None else on90[yy, xx]     # (those written for the turned disc: u with the disc turned)
        if sel is not None and not sel.any():
            sel = None
        Xp, Yp = Xs[yy, xx], Ys[yy, xx]
        if sel is not None:
            Xq, Yq = spun_points(Xp[sel], Yp[sel], t90[yy, xx][sel])
        for j, (eye, lamp) in enumerate(family):
            ux[j] = absu(Xp, Yp, eye, lamp)
            if sel is not None:
                ux[j, sel] = absu(Xq, Yq, eye, lamp)
        # how many carriers of a cell stop at one period: they share its light
        key = np.where(stopped, np.rint(act * 1e6).astype(np.int64), -1)
        pile = {k: (key == k).sum(axis=0) for k in np.unique(key[key >= 0])}
        plan = []
        for v in range(n):
            if not stopped[v].any():
                continue
            cy, cx = np.nonzero(stopped[v])
            col = ux[:, where[cy, cx]]
            target = 0.55 / (act[v][cy, cx] * T_UM)    # u at which this carrier is green there
            i = np.clip((col < target).sum(axis=0), 1, poses.size - 1)
            a, b = col[i - 1, np.arange(i.size)], col[i, np.arange(i.size)]
            with np.errstate(divide="ignore", invalid="ignore"):
                u_aim = poses[i - 1] + (target - a) / (b - a) * (poses[i] - poses[i - 1])
            out = ~np.isfinite(u_aim) | (u_aim < u_views[0] - du / 2) | (u_aim > u_views[-1] + du / 2)
            k = np.rint(np.interp(np.where(out, u_views[0], u_aim), u_views, np.arange(n))).astype(np.int64)
            k = np.where(out, -1, k)
            share = np.ones(cy.size)
            keys = key[v][cy, cx]
            for kk in np.unique(keys):
                sel = keys == kk
                share[sel] = 1.0 / np.maximum(pile[kk][cy[sel], cx[sel]], 1)
            plan.append((v, cy + r0, cx, k, share))
            total += cy.size
            dark += int(out.sum())

        # every carrier takes its frame from the views as they were: one stopped at the long end takes a later
        # frame, at the short end an earlier one; the long ones go in rising order, then the short ones in falling
        # order, so that no view is read after it was changed. frames.taken_by_place makes the changes, step by step
        # (the window's preview kit follows it: engine._follow)
        changes = []

        def change(v, cy, cx, k, share, sel):
            if sel.any():
                changes.append((v, cy[sel], cx[sel], k[sel], share[sel]))
        for v, cy, cx, k, share in plan:
            change(v, cy, cx, k, share, (k > v) | (k < 0))
        for v, cy, cx, k, share in reversed(plan):
            change(v, cy, cx, k, share, (k <= v) & (k >= 0))
        frames.taken_by_place(views, changes)
        _report(r1 / ny)
    cells = n * ny * nx
    return {"cells": total / cells, "dark": dark / cells}


def frames_apart(n, eye_mm=None):
    """How many frames apart the two eyes are in an animation of n frames looked at left-right from eye_mm (None:
    500 mm): ANIMATION_STEPS[n] up to 8 frames, else the eyes' difference in u over the frame step."""
    if n in ANIMATION_STEPS:
        return ANIMATION_STEPS[n]
    u8 = animation_u(8, eye_mm)
    return (EYE_STEP if eye_mm is None else EYE_SEP_MM / float(eye_mm)) / ((u8[-1] - u8[0]) / (n - 1))


def many_frames(obj):
    """Is the object an animation of more than 8 frames without its own periods (the many-frames rule)?"""
    fr = obj.get("frames")
    return (obj.get("preset") == "animation" and obj.get("periods") is None and isinstance(fr, list)
            and len(fr) > max(ANIMATION_STEPS))


def auto_stagger(obj):
    """The stagger an object gets when it does not say: STAGGER_MANY for an animation of more than 8 frames that
    may be staggered (no tint, no figure in colour), else 0."""
    if not many_frames(obj) or obj.get("tint") or figure_layer(obj) is not None:
        return 0
    n = len(obj["frames"])
    return next(s for most, s in STAGGER_MANY if n <= most)


def animation_eye_mm(obj, place):
    """(steps, pose): the viewing distance an animation's frame steps are spaced for (only when its eyes get
    different frames, left-right viewing: tilted, both eyes see the same frame and the distance does not space
    them) and the one its period compensation and design pose are made for; None for 500 mm (also when the
    object says 500: then it is built exactly as without)."""
    d = eye_distance_of(obj)
    if d is not None and abs(d - EYE_DISTANCE_MM) < 1e-9:
        d = None
    return (d if place.sideways else None), d


def spin_text(turn90):
    """The words for the note of an object with cells written for the disc turned in its own plane."""
    on = turn90 != 0
    cw, ccw = float(max(turn90.max(), 0.0)), float(max(-turn90.min(), 0.0))
    most = "、".join(w for w in ((f"顺时针最多 {cw:g}°" if cw else ""), (f"逆时针最多 {ccw:g}°" if ccw else "")) if w)
    return f"；{on.mean():.0%} 的格子按转盘看（盘在盘面内转，离中线越远转得越多，{most}）"


def spin_design(design, turn90):
    """The design note's share of the cells written for a turned disc and the largest turns either way (clockwise
    positive), for the window's preview."""
    design["turn90_share"] = float((turn90 != 0).mean())
    design["spin_max_deg"] = float(max(turn90.max(), 0.0))
    design["spin_min_deg"] = float(min(turn90.min(), 0.0))


def _turned_frames(obj, place, specs, turn90):
    """For an animation with cells written for the disc turned in its own plane (turn90, degrees per cell): ([(the
    frames those cells take, in turn order; the cells (ny, nx bool))], one pair per slide direction (frame_spin), or
    None when they take the object's own frames; the words for the note). A 人物浮动's and a photograph's are made for
    it (turned.py): the background slides, the parallax runs, along the picture's direction that the turn makes the
    viewer's left-right. Cells turned less than half a step of FRAME_SPIN_STEP_DEG keep the own frames. Any other
    animation's frames are the same either way."""
    from . import turned
    text = spin_text(turn90)
    kind = turned.kind_of(specs)
    if kind is None:
        return None, text
    bins = frame_spin(turn90)
    out, missing = [], False
    for b in sorted({float(x) for x in np.unique(bins) if x != 0}):
        own = turned.frames_for(specs, obj, b)
        if own is None:
            missing = True
            continue
        out.append((in_turn_order(place, own), np.ascontiguousarray(bins == b)))
    if not out:
        return None, text + "（转过来那部分的帧做不出来：没找到做它的原图，用的是原来的帧）"
    return out, (text + ("（那里背景沿转过的方向滑）" if kind == "float" else "（那里沿转过的方向做视差）")
                 + ("（有一部分转过来的帧做不出来，用的是原来的帧）" if missing else ""))


def _animation(obj, place):
    specs = _frames_of(obj, "animation")
    n = len(specs)
    custom = obj.get("periods") is not None
    steps_mm, pose_mm = animation_eye_mm(obj, place)
    periods = animation_periods(obj, n, steps_mm)
    shifts = frames.spread_shifts(obj.get("converge"), n)
    dark = bool(obj.get("_model_dark"))
    u_views = [0.55 / (p * T_UM) for p in periods]        # where each view shows 550 nm

    def pose_of(k):
        # every view for the pose in which a single eye in the middle sees it green at the object's centre
        return _cyclopean(place, u_views[k], pose_mm)
    # what the design pose cannot light, written for the disc turned in its own plane; a figure layer
    # takes its background's cells (_with_figure), so that the two layers part along the same line. Not for a 3D model
    # (its views are drawn for one arc) nor for the two-frame pair (single-byte carriers have no period per cell).
    turn90, turned, turned_text = None, None, ""
    if (not dark and not (n == 2 and not custom) and obj.get("sampling", "cells") == "cells"
            and not isinstance(obj.get("model"), dict)):
        turn90 = obj.get("_turn90_cells")
        if turn90 is None:
            turn90 = turn90_cells(place, periods, pose_of, spin_ways_of(obj) == "both")
        if turn90 is not None:
            turned, turned_text = _turned_frames(obj, place, specs, turn90)
    _report(0.05)
    if dark:                                              # a 3D model being exported (build_object): dark views
        views, linear, border_mm = [np.zeros((place.ny, place.nx), dtype=np.float32) for _ in specs], True, 0.0
    else:
        with _span(0.05, 0.6):                            # (the shares of the work: the export's 准备 step)
            views, linear, border_mm = _grey_views(obj, place, in_turn_order(place, specs), shifts, turned)
    text = (f"黑白动画：{n} 帧（{_names(specs)}）" + (f"，会聚平移 {shifts[0]:+.2f} 到 {shifts[-1]:+.2f} mm" if shifts else "")
            + _edge_text(border_mm) + _reversed_text(place))
    if n == 2 and not custom:                             # two frames: the single-byte pair
        return _two_bytes(obj, place, views, linear, text, border_mm)
    if pose_mm is not None:
        text += f"；按观看距离 {pose_mm / 10:g} cm 设计"
    # every view for the pose in which a single eye in the middle sees it green at the object's centre
    # another viewing distance gives periods of their own: their variants come from the shared grid, whose strings
    # are synthesised already (each period of its own takes about 0.3 s, a wide object some 260 of them: 80 s, and
    # the preview would wait for it); only the 8 nominal periods are new. At 50 cm nothing changes.
    # "grid_variants": true (experimental) asks for the same at 50 cm: with many frames (32 frames,
    # some 500 strings of their own, 11 minutes the first time) only the nominal periods are new.
    many = many_frames(obj)
    # a 3D model's carriers only frame its picture (the image gets the model written the C' way): variants from the
    # shared grid, so that its periods of its own (20.4T..7.5T) need no synthesis beyond the nominal ones
    shared = steps_mm is not None or grid_variants_of(obj) or many or isinstance(obj.get("model"), dict)
    dark = bool(obj.get("_model_dark"))
    if dark:
        # a 3D model being exported: its picture is dark here and the stripe-free writing writes it over from the
        # model, so its carriers need no period map per cell (the nominal strings alone: the same gains) and there
        # are no frames to take by place (those two would take most of the layout time for nothing)
        flat = np.ones((place.ny, place.nx))
        carriers = tuple(chirped(p, flat, shared) for p in periods)
    else:
        with _span(0.6, 0.85):
            carriers = _strings_for(place, periods, pose_of, shared=shared, turn90=turn90)
    text += turned_text
    if frames_by_place_of(obj) and linear and not dark:
        with _span(0.85, 1.0):
            bp = frames_by_place(place, views, carriers, u_views, pose_mm, turn90)
        if bp["cells"]:
            text += f"；按位置取帧（{bp['cells']:.1%} 的格子 × 载波超出可写的周期）"
    if many:
        text += f"；周期 {periods[0]:.2f}T 到 {periods[-1]:.2f}T 等间隔"
    if shared and steps_mm is None:
        text += "；周期版本取自共用的字节串"
    if custom or many:
        # equal white: a carrier collects light in proportion to its period and to the power of its line, which
        # falls off beyond 16T
        light = [p * c.strings[c.nominal].amplitude ** 2 for p, c in zip(periods, carriers)]
        gains = tuple(min(light) / x for x in light)
        if custom:
            text += f"；自定周期 {periods[0]:.2f}T 到 {periods[-1]:.2f}T"
    else:
        gains = tuple(min(periods) / p for p in periods)  # equal white: a carrier collects light in proportion to its period
    parts = _parts(views, carriers, gains, linear)
    design = _design(place, 0.5 * (u_views[0] + u_views[-1]), 500.0 if pose_mm is None else pose_mm, u_views)
    if turn90 is not None:
        parts["turn90"] = turn90
        spin_design(design, turn90)
    return parts, {"source": text, "edge_mask_mm": border_mm, "design": design}


COLOR_CARRIERS = 6                # carriers of the standard colour preset (16T .. 8T)


def colour_carriers(obj, n_frames):
    """How many carriers a colour object writes. Standard: 6. With its own "periods": as many as a list has, else
    "carriers" when the object says (the window's wide range says 9), else as many as it has frames when that is
    6, 9, 12 ..., else the next of those above its frames. Its frames are spread evenly over them, a frame per
    carrier when they are as many (any number of frames, as for an animation)."""
    spec = obj.get("periods")
    if spec is None:
        return COLOR_CARRIERS
    if isinstance(spec, (list, tuple)):
        n = len(spec)
    elif obj.get("carriers") is not None:
        try:
            n = int(obj["carriers"])
        except (TypeError, ValueError):
            raise ProjectError(f"\"carriers\" {obj['carriers']!r}: 6, 9, 12 ...") from None
    elif n_frames >= 6 and n_frames % 3 == 0:
        n = n_frames
    else:
        n = max(6, -(-int(n_frames) // 3) * 3)
    if n < 6 or n % 3:
        raise ProjectError(f"colour with its own periods writes 6, 9, 12 ... carriers (three per colour frame), not {n}")
    return n


def color_plan(obj, n_frames):
    """Carriers of the colour preset and where the eyes go: (periods, u of each trio).

    The carriers stand in equal ratios; three neighbours are the red, green and blue of one colour frame, which
    an eye at that trio's u sees as such. Default: six carriers from 16T to 8T, two trios.
    With "periods" {"from": ..., "to": ...}: colour_carriers() carriers (3 m) between those two, m colour frames;
    an eye sees a trio's green carrier at "green_nm" (default COLOR_GREEN_NM), its red and blue one carrier
    ratio above and below that."""
    if obj.get("periods") is None:
        return [16.0 / COLOR_Q ** k for k in range(6)], [COLOR_U_LEFT, COLOR_U_LEFT * COLOR_Q ** 3]
    n = colour_carriers(obj, n_frames)
    periods = custom_periods(obj["periods"], n, spacings=("geometric",))
    green = float(obj.get("green_nm", COLOR_GREEN_NM))
    return periods, [green / 1000 / (periods[3 * t + 1] * T_UM) for t in range(n // 3)]


def _color(obj, place):
    named = _frames_of(obj, "color")
    specs = in_turn_order(place, named)                   # the trios take the frames the other way round when reversed
    custom = obj.get("periods") is not None
    most = colour_carriers(obj, len(specs))
    if not 1 <= len(specs) <= most:
        raise ProjectError(f"彩色动画要 1 到 {most} 帧，现在是 {len(specs)} 帧。")
    if not place.sideways:
        raise ProjectError(COLOR_NEEDS_TURN)
    periods, u_trio = color_plan(obj, len(specs))
    n, m = len(periods), len(u_trio)
    # the frames spread evenly over the carriers: 6 frames one per carrier, 2 colour pictures three carriers each,
    # any other number in between (carrier k writes channel RGB[k % 3] of its frame)
    per_view = [specs[k * len(specs) // n] for k in range(n)]
    shifts = frames.spread_shifts(obj.get("converge"), len(specs))
    if shifts is not None:
        shifts = [shifts[k * len(specs) // n] for k in range(n)]
    unique, seen = [], set()                              # the first spec of each key
    for s in per_view:
        if _key(s) not in seen:
            seen.add(_key(s))
            unique.append(s)
    rgb = {_key(s): c for s, c in zip(unique, frames.cells_of(unique, place.nx, place.ny, obj.get("crop"), _layers(obj)))}
    channels = [frames.channel_of(rgb[_key(s)], "RGB"[k % 3]) for k, s in enumerate(per_view)]
    views, border = frames.shift_on_cells(channels, shifts, place.cell, bool(obj.get("mask_edges", True)))
    # two neighbouring trios go to the two eyes; the pose of the previews is the one for the last two
    u_left, u_right = u_trio[m - 2], u_trio[m - 1]
    eye_mm = 65.0 / (u_right - u_left)
    need = white_balance(periods, tuple(((3 * t, 3 * t + 1, 3 * t + 2), u_trio[t]) for t in range(m)))
    turns = (tuple(int(c) for c in obj["turn_counts"]) if "turn_counts" in obj
             else whole_turns(need, COLOR_CYCLE * m // 2))
    gains = need / (np.array(turns) / sum(turns))
    gains = tuple(float(g) for g in gains / gains.max())  # what the whole-number turn counts leave to correct
    design = _design(place, 0.5 * (u_left + u_right), eye_mm, [0.55 / (p * T_UM) for p in periods], u_left=u_left, u_right=u_right)
    if m > 2:
        design["u_trios"] = [float(u) for u in u_trio]
        design["eye_distance_per_pair_mm"] = [float(65.0 / (u_trio[t + 1] - u_trio[t])) for t in range(m - 1)]
    # trio t is shaped for the left eye of the pair it makes with the next trio; the last one for the right eye
    # of the last pair. Each pair has its own eye distance: the steps of u grow with u, the eyes do not.
    eye_of = []
    for t in range(m):
        a = min(t, m - 2)
        q = facing_pose(place.aim, 0.5 * (u_trio[a] + u_trio[a + 1]), 65.0 / (u_trio[a + 1] - u_trio[a]), lamp_side=place.lamp_side,
                        lamp_distance=place.lamp_mm)
        eye_of.append((q.eye_left if t == a else q.eye_right, q.lamp))
    # a 人物浮动's figure in colour: the cells its background writes for the disc turned are made so here too
    turn90 = obj.get("_turn90_cells")
    _report(0.5)
    with _span(0.5, 1.0):
        carriers = _strings_for(place, periods, lambda k: eye_of[k // 3], turn90=turn90)
    if turn90 is not None:
        spin_design(design, turn90)
    text = (f"彩色动画：{len(specs)} 帧（{_names(named)}），{n} 个载波各写一帧的一个颜色通道"
            + (f"，自定周期 {periods[0]:.2f}T 到 {periods[-1]:.2f}T" if custom else "")
            + (f"，会聚平移共 {max(shifts) - min(shifts):.2f} mm" if shifts else "") + _edge_text(border * place.cell)
            + _reversed_text(place))
    parts = _parts(views, carriers, gains, True, turns=turns)
    if turn90 is not None:
        parts["turn90"] = turn90
        text += spin_text(turn90)
    return (parts,
            {"source": text, "edge_mask_mm": border * place.cell,
             "balance": {"needed_share": [float(x) for x in need], "turn_counts": list(turns), "gains": list(gains)},
             "design": design})


def _explicit(obj, place):
    """The advanced form: "views": [{"image": ..., "u": ..., "nm": ..., "carrier": ..., "channel": ...}, ...]."""
    from .carriers import PERIOD_BITS
    vs = obj["views"]
    if not vs:
        raise ProjectError("\"views\" is empty")
    carriers, u_views, images, rgb = [], [], [], {}
    for v in vs:
        if "carrier" in v:
            c = parse_carrier(v["carrier"])
        elif "u" in v:
            c = period_for(float(v["u"]), float(v.get("nm", 550.0)))
        else:
            raise ProjectError("a view needs \"carrier\" or \"u\"")
        carriers.append(c)
        u_views.append(float(v["u"]) if "u" in v else carrier_u(c))
        if _key(v["image"]) not in rgb:
            rgb[_key(v["image"])] = frames.linear_rgb_cells(v["image"], place.nx, place.ny, obj.get("crop"), _layers(obj))
        images.append(frames.channel_of(rgb[_key(v["image"])], v.get("channel", "luminance")))
    shifts = frames.spread_shifts(obj.get("converge"), len(vs))
    views, border = frames.shift_on_cells(images, shifts, place.cell, bool(obj.get("mask_edges", False)))
    periods = [c for c in carriers if not isinstance(c, int)]
    made = iter(_strings_for(place, periods, lambda k: _cyclopean(place, u_for(periods[k]))))
    carriers = tuple(c if isinstance(c, int) else next(made) for c in carriers)
    length = [PERIOD_BITS[c] if isinstance(c, int) else c.period_bits for c in carriers]
    gains = tuple(float(g) for g in obj["gains"]) if "gains" in obj else tuple(min(length) / p for p in length)
    turns = tuple(int(t) for t in obj["turn_counts"]) if "turn_counts" in obj else None
    return (_parts(views, carriers, gains, True, turns=turns),
            {"source": f"自定义视图：{len(vs)} 个（{_names([v['image'] for v in vs])}）" + _edge_text(border * place.cell),
             "edge_mask_mm": border * place.cell,
             "design": _design(place, 0.5 * (min(u_views) + max(u_views)), 500.0, u_views)})


def _key(spec):
    return spec if isinstance(spec, str) else spec["file"]


def _cyclopean(place, u, eye_mm=None):
    """(eye, lamp) of a single eye in the middle that sees a carrier green at the object's centre; the eyes
    eye_mm from the disc (None: 500 mm)."""
    q = facing_pose(place.aim, u, 500.0 if eye_mm is None else float(eye_mm), lamp_side=place.lamp_side,
                    lamp_distance=place.lamp_mm)
    return 0.5 * (q.eye_left + q.eye_right), q.lamp


_MAKERS = {"stereo": _stereo, "animation": _animation, "color": _color, "flip": _flip, "colorflip": _colorflip,
           "single": _single, "chart": _chart}


# ---------------------------------------------------------------- tint
def _tint(obj, place, parts):
    """The overlay of an object's "tint": {"view": 2, "mask": file, "color": "from_image" | {"nm": [...]} |
    {"carriers": [...]}, "mask_filter": "bilinear"}. The view is counted from 1."""
    t = obj["tint"]
    n_views = len(parts["carriers"])
    view = int(t.get("view", n_views)) - 1                # counted in the order the frames are named
    if not 0 <= view < n_views:
        raise ProjectError(f"tint.view {t.get('view')!r}: this object has views 1 to {n_views}")
    on = n_views - 1 - view if place.reverse_turn and "views" not in obj else view    # the carrier that frame went to
    own = parts["carriers"][on]
    if not isinstance(own, int):
        raise ProjectError("tint needs a view on a single-byte carrier (stereo, flip, single or two-frame animation)")
    if parts["interleave"] != "tracks":
        raise ProjectError("tint needs the views to alternate by track, not by cell")
    u = U_BYTE[own]
    if "views" in obj:
        spec = obj["views"][view]["image"]
    else:
        specs = _frames_of(obj, obj["preset"])
        spec = specs[min(view, len(specs) - 1)]
    own_colour = "mask" not in t           # no mask: the coloured part of the view's own picture (frames.local_colour)
    if own_colour:
        weight = frames.colour_mask_cells(spec, place.nx, place.ny, t.get("mask_filter", "bilinear"), obj.get("crop"))
    else:
        weight = frames.mask_cells(t["mask"], place.nx, place.ny, t.get("mask_filter", "bilinear"), obj.get("crop"))
    core = weight > 0.5
    if not core.any():
        raise ProjectError(TINT_NO_COLOUR.format(view=view + 1) if own_colour
                           else "tint.mask is empty: nothing in it is brighter than half")
    where = f"；第 {view + 1} 张图里有颜色的地方" if own_colour else "；蒙版内"
    rgb = frames.linear_rgb_cells(spec, place.nx, place.ny, obj.get("crop"), _layers(obj))
    color = t.get("color", "from_image")
    if color == "from_image":
        # the view's turns take turns between a red, a green (the view's own) and a blue carrier, lit in
        # proportion to the image's linear RGB
        carriers = (strings.group(period_for(u, TINT_NM[0])), own, strings.group(period_for(u, TINT_NM[2])))
        counts, scale, white = tint_balance(carriers, u)
        # same brightness scale as the grey part where the carriers can deliver it, the image's hue kept otherwise
        peak = float(np.percentile((rgb * scale)[core].max(axis=-1), 99.5))
        boost = min(1.0 / white, 1.0 / peak)
        levels = np.clip(rgb * scale * boost, 0.0, 1.0).transpose(2, 0, 1) * weight[None]
        note = {"turn_counts_rgb": list(counts), "scale_rgb": [float(x) for x in scale], "white_relative_to_grey": white,
                "boost": boost, "brightness_relative_to_artwork": boost * white, "area_share": float(core.mean()),
                "text": f"{where}按原图颜色分给 {carriers[0].period_bits:.2f}T（红）、0x{own:02X}（绿）、"
                        f"{carriers[2].period_bits:.2f}T（蓝），占圈 {counts[0]}:{counts[1]}:{counts[2]}"}
        return Overlay(on, weight, carriers, levels, counts), note
    if isinstance(color, dict) and ("carriers" in color or "nm" in color):
        periods = [parse_carrier(c) for c in color["carriers"]] if "carriers" in color else [period_for(u, float(nm)) for nm in color["nm"]]
        if any(isinstance(p, int) for p in periods) or len(periods) < 2:
            raise ProjectError("tint.color: two or more string carriers (periods), or wavelengths in nm")
        carriers = tuple(strings.group(p) for p in periods)
        lo = rgb @ frames.LUMA
        shade = 0.55 + 0.45 * np.sqrt(np.clip(lo, 0, 1) / max(float(lo[core].max()), 1e-6))    # keeps the image's own shading
        levels = np.stack([np.clip(shade, 0, 1) * weight] * len(carriers))
        _, _, white = tint_balance(carriers, u)
        note = {"white_relative_to_grey": white, "area_share": float(core.mean()),
                "text": f"{where}的圈平分给 " + "、".join(f"{c.period_bits:.2f}T（{u * c.period_bits * T_UM * 1000:.0f} nm）" for c in carriers)}
        return Overlay(on, weight, carriers, levels), note
    raise ProjectError(f"tint.color {color!r}: \"from_image\", {{\"nm\": [...]}} or {{\"carriers\": [...]}}")


# ---------------------------------------------------------------- how to look at it
def lamp_angle(place, design):
    """Angle between the lamp and the line of sight at the design pose, degrees."""
    q = _pose_of(place, design)
    c = 0.5 * (q.eye_left + q.eye_right)
    a, b = q.lamp / np.linalg.norm(q.lamp), c / np.linalg.norm(c)
    return float(np.degrees(np.arccos(np.clip(a @ b, -1, 1))))


def facing_report(obj):
    """How far the object's arrow is from the best one for the way it is looked at.

    The picture, turned upright, sits delta degrees from its clock line. Returns {"delta_deg", "sideways",
    "arrow_deg" (now), "best_arrow_deg" (the arrow that puts it on the line: to or away from the hub for 12 / 6,
    along the circle for 3 / 9), "eyes_share" (turn type: the difference in u between the eyes at the centre
    over that on the line), "eyes_du" (tilt type: the difference in u between the eyes), "centre_nm" (the
    colour a single-byte carrier shows at the centre where the line shows 550 nm)}; None for a picture centred
    on the hub."""
    where = Place(obj)
    place = where.as_drawn()
    cx, cy = place.centre
    if abs(cx) < 1e-9 and abs(cy) < 1e-9:
        return None
    off = (np.degrees(np.arctan2(cy, cx)) - SLOT_ANGLE[place.slot] + 180.0) % 360.0 - 180.0
    q = facing_pose(place.aim, 0.5 * (U_BYTE[0x92] + U_BYTE[0xB9]) if place.sideways else U_BYTE[0xB9], 500.0,
                    lamp_side=place.lamp_side, lamp_distance=place.lamp_mm)
    u_aim = [float(tangential_u(place.aim[0], place.aim[1], e, q.lamp)) for e in (q.eye_left, q.eye_right)]
    u_here = [float(tangential_u(cx, cy, e, q.lamp)) for e in (q.eye_left, q.eye_right)]
    arrow = (ARROW_UPRIGHT + where.turn_deg) % 360.0
    du_aim = abs(u_aim[1] - u_aim[0])
    return {"delta_deg": float(abs(off)), "sideways": bool(place.sideways), "aim_slot": int(place.slot),
            "arrow_deg": float(arrow), "best_arrow_deg": float((arrow + off) % 360.0),
            "eyes_share": float(abs(u_here[1] - u_here[0]) / du_aim) if place.sideways and du_aim > 1e-9 else None,
            "eyes_du": float(abs(u_here[1] - u_here[0])),
            "centre_nm": float(550.0 * np.mean(np.abs(u_here)) / np.mean(np.abs(u_aim)))}


def turn_words(turn_deg):
    """How to turn the disc in its own plane so that a picture turned turn_deg counter-clockwise is upright."""
    t = float(turn_deg) % 360.0
    if abs(t - 180.0) < 0.05:
        return "转 180°"
    return f"顺时针转 {t:.0f}°" if t < 180.0 else f"逆时针转 {360.0 - t:.0f}°"


# ---------------------------------------------------------------- which arrow an effect needs
EFFECT_WORDS = {"stereo": "立体", "animation": "黑白动画", "color": "彩色动画", "flip": "黑白两帧切换", "colorflip": "彩色两帧切换",
                "single": "单张图", "chart": "测试图"}
VIEW_WORDS = {"turn": "左右转", "tilt": "上下俯仰"}
_ARROW_TOL = 0.06                # degrees: arrows are kept to a tenth of a degree (server.placed)


def needed_view(preset):
    """How an effect has to be looked at: "turn" (left-right: the two eyes get different views; stereo, colour and
    the stereo test chart), "tilt" (both eyes the same view, tilting switches it: the two-frame flip) or None
    (animation and single picture work either way)."""
    return {"stereo": "turn", "color": "turn", "chart": "turn", "flip": "tilt", "colorflip": "tilt"}.get(preset)


def view_kind(c, arrow):
    """How a picture centred at c (mm) with this arrow is looked at: "turn" or "tilt". The engine's own rule
    (Place.sideways): it depends on the arrow against the radius through the picture, not on the clock position."""
    return "turn" if Place({"center_mm": [float(c[0]), float(c[1])], "arrow_deg": float(arrow) % 360.0}).sideways else "tilt"


def best_arrows(c):
    """The best directions for a picture at centre c: upright as the disc is held, to the hub and away from it
    (looked at by turning the disc once it is upright), along the circle (by tilting it). (studio.model has the
    same list.)"""
    out = [(ARROW_UPRIGHT, "正放")]
    if np.hypot(*c) < 0.5:
        return out
    phi = float(np.degrees(np.arctan2(c[1], c[0])))
    return out + [((phi + 180) % 360.0, "指向盘心"), (phi % 360.0, "背向盘心"), ((phi + 90) % 360.0, "沿圆周"),
                  ((phi - 90) % 360.0, "沿圆周")]


def _off(a, b):
    """|a - b| in degrees, the short way round."""
    return abs((float(a) - float(b) + 180.0) % 360.0 - 180.0)


def arrow_name(c, arrow, tol=_ARROW_TOL):
    """"正放", "指向盘心", "背向盘心", "沿圆周" when the arrow is one of best_arrows(c) (within tol degrees; a
    dragged arrow snaps within 3), else None."""
    return next((name for a, name in best_arrows(c) if _off(a, arrow) < tol), None)


def arrow_for(preset, c, old=ARROW_UPRIGHT, old_c=None):
    """The arrow a picture of this effect gets at centre c:
    - the effect works either way (animation, single picture), or the old arrow already gives the way of looking
      the effect needs: the old arrow stays;
    - else upright, if upright gives it here;
    - else the one of best_arrows(c) giving it that is nearest to the old arrow; on a tie the one with the same
      relation to the hub as the old arrow had at old_c (its place before a move; default c): the same side of the
      hub for left-right viewing, the same way round for tilting; away from the hub when that is a tie too;
    - within half a millimetre of the hub: upright."""
    c = (float(c[0]), float(c[1]))
    old = float(old) % 360.0
    need = needed_view(preset)
    if np.hypot(*c) < 0.5:
        return ARROW_UPRIGHT
    if need is None or view_kind(c, old) == need:
        return old
    if view_kind(c, ARROW_UPRIGHT) == need:
        return ARROW_UPRIGHT
    phi = float(np.degrees(np.arctan2(c[1], c[0])))
    r = c if old_c is None or np.hypot(*old_c) < 0.5 else (float(old_c[0]), float(old_c[1]))
    phi_r = float(np.degrees(np.arctan2(r[1], r[0])))
    if need == "turn":
        to_hub, away = (phi + 180.0) % 360.0, phi % 360.0
        if abs(_off(to_hub, old) - _off(away, old)) > 1e-6:
            return min((to_hub, away), key=lambda a: _off(a, old))
        return to_hub if _off(old, phi_r + 180.0) < _off(old, phi_r) - 1e-6 else away
    ccw, cw = (phi + 90.0) % 360.0, (phi - 90.0) % 360.0
    if abs(_off(ccw, old) - _off(cw, old)) > 1e-6:
        return min((ccw, cw), key=lambda a: _off(a, old))
    return ccw if _off(old, phi_r + 90.0) < _off(old, phi_r - 90.0) - 1e-6 else cw


def model_laid(obj):
    """0, or +1 / -1 when obj is a 3D model lying along the track with its head on the picture's right / left
    (model3d.arc.head_side: looked at by tilting the disc once it is turned so that the figure stands; the lamp is then
    above the head / below the feet). 0 for anything else, or for an arc that is wrong."""
    m = obj.get("model") if isinstance(obj, dict) else None
    if not isinstance(m, dict) or not isinstance(m.get("arc"), dict):
        return 0
    from .model3d import arc as arcs
    try:
        return arcs.head_side(arcs.checked(m["arc"]))
    except (ValueError, KeyError, TypeError):
        return 0


def laid_turn(turn_deg, side):
    """How far (clockwise, degrees) the disc is turned in its own plane to stand up a laid model (head_side `side`)
    whose picture is turned turn_deg counter-clockwise: a quarter less when its head is on the picture's right, a
    quarter more when it is on the left."""
    return (float(turn_deg) - 90.0 * (1 if side > 0 else -1)) % 360.0


LAID_FLIP_HINT = "要手电在头顶，就在“选弧线…”里点“横躺”。"
LAID_FLIP_HINT_EN = " To have the flashlight above the head, click \"Lay down\" in \"Choose arc…\"."


def _laid_note(arrow, side):
    """view_note of a laid 3D model: the lamp above the head (side +1) or below the feet."""
    net = laid_turn((float(arrow) - ARROW_UPRIGHT) % 360.0, side)
    stands = min(net, 360.0 - net) < _ARROW_TOL
    if lang.english():
        lamp = "above the figure's head" if side > 0 else "below the figure's feet"
        if stands:
            text = (f"The figure stands upright on the disc. Hold the flashlight {lamp} and "
                    "slowly tilt the disc up and down.")
        else:
            text = (f"The figure lies on its side on the disc. To view it, first rotate the disc {turn_words_en(net)} so "
                    f"the figure stands upright, hold the flashlight {lamp}, then slowly tilt the disc up and down.")
        return text if side > 0 else text + LAID_FLIP_HINT_EN
    lamp = "手电放在人物头顶上方" if side > 0 else "手电放在人物脚下方"
    if stands:
        text = f"人物在盘上是正立的：{lamp}，看的时候上下慢慢俯仰盘面。"
    else:
        text = f"人物横躺在盘上：看的时候先把盘{turn_words(net)}，让人物头朝上；{lamp}，再上下慢慢俯仰盘面。"
    return text if side > 0 else text + LAID_FLIP_HINT


def view_note(preset, c, arrow, laid=0, why=True):
    """One or two plain sentences: how a picture of this effect sits with this arrow and how it is looked at, e.g.
    "这幅图会斜着放，箭头背向盘心：看的时候先把盘顺时针转 57°，让箭头朝着自己，再左右慢慢转盘。". laid: a 3D model
    lying along the track (model_laid: +1 / -1, where its head is): stood up by turning the disc, looked at by
    tilting."""
    c = (float(c[0]), float(c[1]))
    arrow = float(arrow) % 360.0
    if laid:
        return _laid_note(arrow, laid)
    if lang.english():
        return _view_note_en(preset, c, arrow, why)
    kind = view_kind(c, arrow)
    move = "左右慢慢转盘" if kind == "turn" else "上下俯仰盘面"
    turn = (arrow - ARROW_UPRIGHT) % 360.0
    if _off(turn, 0.0) < _ARROW_TOL:
        text = f"正着放。看的时候{move}。"
    else:
        how = "倒着放" if _off(turn, 180.0) < _ARROW_TOL else "横着放" if min(_off(turn, 90.0), _off(turn, 270.0)) < _ARROW_TOL else "斜着放"
        name = arrow_name(c, arrow, 3.0)
        text = (f"这幅图会{how}" + (f"，箭头{name}" if name and name != "正放" else "")
                + f"：看的时候先把盘{turn_words(turn)}，让箭头朝着自己，再{move}。")
    need = needed_view(preset)
    # an effect this arrow cannot give: the hint row (彩色动画要左右转着看, 这样放没有立体感, ...) says so with its button
    # why=False: without the sentence on why it is not upright (hints: the row's own detail says it)
    if why and need is not None and need == kind and np.hypot(*c) >= 0.5 and view_kind(c, ARROW_UPRIGHT) != need:
        text += ("正着放在这里只能上下俯仰着看，" if need == "turn" else "正着放在这里是左右转着看，") + f"做不了{EFFECT_WORDS[preset]}。"
    return text


ARROW_NAMES_EN = {"指向盘心": "toward the center", "背向盘心": "away from the center", "沿圆周": "along the circle",
                  "正放": "upright"}


def turn_words_en(turn_deg):
    """turn_words in English (the window and its reports in English, HOLO_LANG=en)."""
    t = float(turn_deg) % 360.0
    if abs(t - 180.0) < 0.05:
        return "180°"
    return f"{t:.0f}° clockwise" if t < 180.0 else f"{360.0 - t:.0f}° counterclockwise"


def _view_note_en(preset, c, arrow, why=True):
    """view_note in English, written whole (desktop/DiscDiffractStudio/Model/Geometry.cs ViewNoteEn says the same)."""
    kind = view_kind(c, arrow)
    move = "slowly turn the disc left and right" if kind == "turn" else "tilt the disc up and down"
    turn = (arrow - ARROW_UPRIGHT) % 360.0
    effect = lang.t(EFFECT_WORDS.get(preset, preset or ""))
    if _off(turn, 0.0) < _ARROW_TOL:
        text = f"Upright. To view it, {move}."
    else:
        how = ("upside down" if _off(turn, 180.0) < _ARROW_TOL else
               "sideways" if min(_off(turn, 90.0), _off(turn, 270.0)) < _ARROW_TOL else "at an angle")
        name = arrow_name(c, arrow, 3.0)
        text = (f"This picture sits {how}" + (f" with the arrow {ARROW_NAMES_EN[name]}" if name and name != "正放" else "")
                + f". To view it, first rotate the disc {turn_words_en(turn)} so the arrow points at you, then {move}.")
    need = needed_view(preset)
    if why and need is not None and need == kind and np.hypot(*c) >= 0.5 and view_kind(c, ARROW_UPRIGHT) != need:
        text += (" Placed upright here, it could only be viewed by tilting the disc up and down," if need == "turn" else
                 " Placed upright here, it would be viewed by turning the disc left and right,") + f" so {effect} would not work."
    return text


def how_to_view(objects, notes):
    """Markdown lines for the layout file: what every object is and how to look at it."""
    clock = {12: "12 点钟", 3: "3 点钟", 6: "6 点钟", 9: "9 点钟"}
    lines = ["## 盘上有什么、怎么看\n", "数据面朝自己、12 点钟位置在上时各图都是正的。所有角度和亮度都是观看模型的数字，不是实盘。\n"]
    for obj, (name, note) in zip(objects, notes.items()):
        place = Place(obj)
        d = note["design"]
        where = clock[place.slot] if place.snapped else f"中心 x {place.centre[0]:g}、y {place.centre[1]:g} mm"
        angle = lamp_angle(place.as_drawn(), d)
        laid = model_laid(obj)
        if place.turned and not laid:
            where += "，横躺" if place.quarter else f"，箭头 {place.arrow:.0f}°"
            to = f"让它到 {clock[place.drawn_for]}、图是正的" if place.drawn_for else "让图是正的"
            note = {**note, "source": note["source"] + f"。看它之前先把盘在自己的平面内{turn_words(place.turn_deg)}，{to}"}
        if laid:                                           # a 3D model along the track: stood up, tilted
            net = laid_turn(place.turn_deg, laid)
            first = "" if min(net, 360.0 - net) < _ARROW_TOL else f"先把盘在自己的平面内{turn_words(net)}，让人物头朝上；"
            lamp = "视线正上方、人物头顶那边" if laid > 0 else "视线正下方、人物脚下那边"
            how = (f"人物沿轨道横躺。{first}灯在{lamp}约 {angle:.0f}°，眼睛离盘约 "
                   f"{d['eye_distance_mm'] / 10:.0f} cm；慢慢俯仰盘面")
        elif place.sideways:
            how = (f"灯、盘心、眼睛三者同高，灯在视线右侧约 {angle:.0f}°，眼睛离盘约 {d['eye_distance_mm'] / 10:.0f} cm；"
                   "慢慢左右转动盘面")
        else:
            how = f"灯在视线正上方约 {angle:.0f}°，眼睛离盘约 {d['eye_distance_mm'] / 10:.0f} cm；慢慢俯仰盘面"
        lines.append(f"- **{name}**，{where}：{note['source']}。{how}。")
    lines += ["- 其余全部是填充字节 0xA5。",
              "- 颜色从一边到另一边排成彩虹，说明灯的倒影没有落在该图对应的方向上：12 / 6 点钟的图要让倒影与盘心等高，"
              "3 / 9 点钟的图要让倒影在盘心正上方。\n"]
    return lines
