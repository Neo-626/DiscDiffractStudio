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
The numbers here are those that have been on burned discs.
"""
import numpy as np

from . import frames, scenes, strings
from . import lang
from .export import default_gains
from .multiview import OFF_BYTE, Overlay, Picture, resample
from .viewing import Response, facing_pose, tangential_u

T_UM = 0.1333                    # channel bit in um, as used when the carriers were designed
RADIUS = 43.0                    # mm from the hub to a slot's centre
SIZE = (24.0, 24.0)              # mm
CELL = 0.05                      # mm
SLOTS = (12, 3, 6, 9)
U_16T = 0.2579                   # where 0x92 (16T) shows 550 nm
EYE_STEP = 0.13                  # difference in u between the eyes: 65 mm at 50 cm
U_BYTE = {0x92: 0.258, 0xB9: 0.387, 0x66: 0.516}        # where the single-byte carriers show 550 nm
PERIOD_MIN, PERIOD_MAX = 8.0, 17.24                     # string carriers verified on a burned disc, in channel bits
# what the synthesiser can write at all (run lengths 3T..11T): clean from 6.4T to 16T, half the power and a ghost
# line at 22T, the filler's own line at 6.4T. Nothing outside PERIOD_MIN..PERIOD_MAX has been on a disc; an object
# has to ask for it with "untested_periods".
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
PRESETS = ("stereo", "animation", "color", "flip", "colorflip", "single", "chart")
# The viewing distance an animation may be designed for ("eye_distance_mm" on the object; without it 500 mm, and
# the object is built exactly as without the option). It sets the step of u between
# frames when the eyes get different frames (left-right viewing: the eyes are ANIMATION_STEPS[n] frames apart at that
# distance), and the pose the period compensation and the previews are made for. Stereo and colour keep their fixed
# single-byte carriers and colour trios, designed for 50 cm.
EYE_DISTANCE_MM = 500.0
EYE_SEP_MM = 65.0
EYE_DISTANCE_RANGE = (200.0, 1500.0)                    # mm that can be asked for
# what decides how a picture is looked at is its arrow against the radius through it, not its clock position:
# said so, in plain words
COLOR_NEEDS_TURN = ("彩色动画要左右转着看（左眼、右眼各看一组颜色），现在这个观看方向只能上下俯仰着看。"
                    "把箭头转到“指向盘心”或“背向盘心”。")
COLORFLIP_NEEDS_TILT = ("彩色两帧切换要上下俯仰着看（两只眼睛看同一组颜色），现在这个观看方向是左右转着看。"
                        "把箭头转到“沿圆周”。")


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
    if isinstance(value, bool) or not np.isfinite(d) or not EYE_DISTANCE_RANGE[0] <= d <= EYE_DISTANCE_RANGE[1]:
        raise ProjectError(f"观看距离要在 {EYE_DISTANCE_RANGE[0] / 10:g} 到 {EYE_DISTANCE_RANGE[1] / 10:g} 厘米之间（"
                           f"eye_distance_mm 现在是 {value!r}）。")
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
    """u at the place's aim over u at the points (X, Y); infinite where the tracks do not deflect at all."""
    with np.errstate(divide="ignore", invalid="ignore"):
        s = float(abs(tangential_u(place.aim[0], place.aim[1], eye, lamp))) / np.abs(tangential_u(X, Y, eye, lamp))
    return np.where(np.isnan(s), np.inf, s)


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
    with np.errstate(divide="ignore"):
        w = np.rint(np.clip(np.log(stretch) / step, w_lo, w_hi)).astype(int)
    lo, hi = min(int(w.min()), 0), max(int(w.max()), 0)
    variants = [strings.get(variant_period(period_bits, k, shared), save=False) for k in range(lo, hi + 1)]
    return strings.CarrierGroup(variants, (w - lo).astype(np.uint8), -lo)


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


def _grey_views(obj, place, specs, shifts):
    """Views of a grey preset. Returns (views, linear?, masked strip in mm)."""
    sampling = obj.get("sampling", "cells")
    mask = bool(obj.get("mask_edges", False))
    layers = _layers(obj)
    if sampling == "source":
        if layers:
            raise ProjectError("调色只能用于按格子取样（sampling: cells）的对象")
        views, border_mm = frames.views_at_source(specs, place.size, shifts, mask, obj.get("crop"))
        return views, False, border_mm
    if sampling != "cells":
        raise ProjectError(f"sampling {sampling!r}: \"cells\" or \"source\"")
    rgb = frames.cells_of(specs, place.nx, place.ny, obj.get("crop"), layers)
    views, border = frames.shift_on_cells([frames.channel_of(c, "luminance") for c in rgb], shifts, place.cell, mask)
    return views, True, border * place.cell


def _design(place, u_cyclopean, eye_distance, u_views, **more):
    return {"lamp_side": place.lamp_side, "eye_distance_mm": float(eye_distance), "u_cyclopean": float(u_cyclopean),
            "sweep": place.sweep, "u_views": [float(u) for u in u_views], **more}


def _pose_of(place, design):
    return facing_pose(place.aim, design["u_cyclopean"], design["eye_distance_mm"], lamp_side=design["lamp_side"])


def _strings_for(place, periods, pose_of_view, shared=False):
    """Chirped string carriers: view k for the eye position and lamp that pose_of_view(k) returns. shared: the
    variants from the shared grid (variant_period)."""
    out = []
    for k, p in enumerate(periods):
        eye, lamp = pose_of_view(k)
        out.append(chirped(p, stretch_map(place, eye, lamp), shared))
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


def build_object(obj, name):
    """One object of a project -> (Picture, built; note for the layout file)."""
    where = Place(obj)
    place = where.as_drawn()                               # everything below is made for the slot it is drawn for
    if "views" in obj:
        parts, note = _explicit(obj, place)
    else:
        preset = obj.get("preset")
        if preset not in _MAKERS:
            raise ProjectError(f"preset {preset!r}: one of {', '.join(PRESETS)}, or give \"views\"")
        parts, note = _MAKERS[preset](obj, place)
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
    if where.free:
        if parts["interleave"] != "tracks":
            raise ProjectError("a picture turned by an angle that is not a multiple of 90 degrees needs its views to "
                               "alternate by track (not \"cells\")")
        parts, overlays, mask = _freely_turned(parts, overlays, place, where)
        note["design"]["turn_deg"] = where.turn_deg
        note["design"]["own_size_mm"] = [float(v) for v in place.size]
        note["arrow_deg"] = where.arrow
        note["source"] += f"；在盘面上逆时针转了 {where.turn_deg:.1f}° 放置（箭头 {where.arrow:.1f}°）"
        place = where
    elif where.quarter:
        parts, overlays = _turned(parts, overlays, where.quarter)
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
    pic = Picture(name, place.centre, place.size, parts["views"], parts["carriers"], parts["gains"], place.cell,
                  parts["linear"], parts["off"], parts["interleave"], parts["turns"], overlays=overlays, mask=mask)
    note["preset"] = "views" if "views" in obj else obj["preset"]
    note["slot"] = place.slot if place.snapped else None
    note["chirp"] = chirp_note(pic.all_carriers())
    return pic.build(), note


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
        views = list(scenes.stereo_from_depth(img, far + (near - far) * dep, img.shape[1] / place.size[0], 65.0,
                                              500.0 if eye_mm is None else eye_mm))
        text = f"立体：{_names([obj['image']])} 加深度图 {_names([obj['depth']])}（{far:g} 到 {near:g} mm）"
        if eye_mm is not None:
            return _two_strings(place, views, False, text, 0.0, eye_mm)
        return _two_bytes(obj, place, views, False, text)
    shifts = frames.spread_shifts(obj.get("converge"), 2)
    views, linear, border_mm = _grey_views(obj, place, specs, shifts)
    text = f"立体：左眼 {_names(specs[:1])}，右眼 {_names(specs[1:])}"
    if shifts:
        text += f"（会聚平移 {shifts[1] - shifts[0]:g} mm）"
    if eye_mm is not None:
        return _two_strings(place, views, linear, text + _edge_text(border_mm), border_mm, eye_mm)
    return _two_bytes(obj, place, views, linear, text + _edge_text(border_mm), border_mm)


def _flip(obj, place):
    specs = _frames_of(obj, "flip")
    views, linear, border_mm = _grey_views(obj, place, specs, frames.spread_shifts(obj.get("converge"), 2))
    return _two_bytes(obj, place, views, linear, f"黑白两帧切换：{_names(specs[:1])} / {_names(specs[1:])}" + _edge_text(border_mm),
                      border_mm)


def colorflip_plan():
    """The colour flip's carriers and the u at which each picture's trio is red, green and blue: the colour preset's
    six (16T to 8T in ratios of 2^(1/5)), the first picture on carriers 1-3, the second on 4-6."""
    return [16.0 / COLOR_Q ** k for k in range(6)], [COLOR_U_LEFT, COLOR_U_LEFT * COLOR_Q ** 3]


def _colorflip(obj, place):
    """彩色两帧切换 (eyes open and closed, say, in colour): the colour preset's six
    carriers looked at by tilting. Tilted, both eyes are at the same u, so each picture's trio shows it in colour at
    one tilt (the first picture at u 0.288, the second at 0.437: the two-frame flip's step) and the other trio
    sends ultraviolet or infrared there. Colours are right only near those two tilts; in between they turn and the
    pictures overlap. Simulated only; never on a disc."""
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
    text = (f"彩色两帧切换（实验性）：{_names(specs[:1])} / {_names(specs[1:])}，6 个载波各写一张图的一个颜色通道"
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
    so that it ends on 8T, the shortest period that has been on a disc.

    eye_mm: the viewing distance the eyes are spaced for (the difference in u between the eyes is 65 / eye_mm);
    None is 500 mm. A distance too near for n frames shortens the steps further (see
    animation_fit)."""
    if n not in ANIMATION_STEPS:
        raise ProjectError(f"animation takes 2 to {max(ANIMATION_STEPS)} frames, not {n}")
    step = (EYE_STEP if eye_mm is None else EYE_SEP_MM / float(eye_mm)) / ANIMATION_STEPS[n]
    u_8t = u_for(PERIOD_MIN)
    if U_16T + (n - 1) * step > u_8t:
        step = (u_8t - U_16T) / (n - 1)
    return [U_16T + k * step for k in range(n)]


def animation_fit(n, eye_mm):
    """Does an animation of n frames, its eyes ANIMATION_STEPS[n] frames apart at eye_mm, fit between 16T and 8T
    (the periods the animation preset uses, all on real discs)? Returns {"fits", "frames_apart" (what the eyes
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


def animation_periods(obj, n, eye_mm=None):
    """Centre periods of an animation's views: its own "periods", or those of animation_u() (eye_mm: the viewing
    distance the steps are made for, None for 500 mm)."""
    if obj.get("periods") is not None:
        if n < 2:
            raise ProjectError("animation takes two frames or more")
        return custom_periods(obj["periods"], n)
    return [period_for(u) for u in animation_u(n, eye_mm)]


def animation_eye_mm(obj, place):
    """(steps, pose): the viewing distance an animation's frame steps are spaced for (only when its eyes get
    different frames, left-right viewing: tilted, both eyes see the same frame and the distance does not space
    them) and the one its period compensation and design pose are made for; None for 500 mm (also when the
    object says 500: then it is built exactly as without)."""
    d = eye_distance_of(obj)
    if d is not None and abs(d - EYE_DISTANCE_MM) < 1e-9:
        d = None
    return (d if place.sideways else None), d


def _animation(obj, place):
    specs = _frames_of(obj, "animation")
    n = len(specs)
    custom = obj.get("periods") is not None
    steps_mm, pose_mm = animation_eye_mm(obj, place)
    periods = animation_periods(obj, n, steps_mm)
    shifts = frames.spread_shifts(obj.get("converge"), n)
    views, linear, border_mm = _grey_views(obj, place, specs, shifts)
    text = f"黑白动画：{n} 帧（{_names(specs)}）" + (f"，会聚平移 {shifts[0]:+.2f} 到 {shifts[-1]:+.2f} mm" if shifts else "") + _edge_text(border_mm)
    if n == 2 and not custom:                             # two frames: the single-byte pair
        return _two_bytes(obj, place, views, linear, text, border_mm)
    if pose_mm is not None:
        text += f"；按观看距离 {pose_mm / 10:g} cm 设计"
    u_views = [0.55 / (p * T_UM) for p in periods]        # where each view shows 550 nm
    # every view for the pose in which a single eye in the middle sees it green at the object's centre
    # another viewing distance gives periods of their own: their variants come from the shared grid, whose strings
    # are synthesised already (each period of its own takes about 0.3 s, a wide object some 260 of them: 80 s, and
    # the preview would wait for it); only the 8 nominal periods are new. At 50 cm nothing changes.
    carriers = _strings_for(place, periods, lambda k: _cyclopean(place, u_views[k], pose_mm), shared=steps_mm is not None)
    if custom:
        # equal white: a carrier collects light in proportion to its period and to the power of its line, which
        # falls off beyond 16T
        light = [p * c.strings[c.nominal].amplitude ** 2 for p, c in zip(periods, carriers)]
        gains = tuple(min(light) / x for x in light)
        text += f"；自定周期 {periods[0]:.2f}T 到 {periods[-1]:.2f}T"
    else:
        gains = tuple(min(periods) / p for p in periods)  # equal white: a carrier collects light in proportion to its period
    return (_parts(views, carriers, gains, linear),
            {"source": text, "edge_mask_mm": border_mm,
             "design": _design(place, 0.5 * (u_views[0] + u_views[-1]), 500.0 if pose_mm is None else pose_mm, u_views)})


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
    specs = _frames_of(obj, "color")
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
        q = facing_pose(place.aim, 0.5 * (u_trio[a] + u_trio[a + 1]), 65.0 / (u_trio[a + 1] - u_trio[a]), lamp_side=place.lamp_side)
        eye_of.append((q.eye_left if t == a else q.eye_right, q.lamp))
    carriers = _strings_for(place, periods, lambda k: eye_of[k // 3])
    text = (f"彩色动画：{len(specs)} 帧（{_names(specs)}），{n} 个载波各写一帧的一个颜色通道"
            + (f"，自定周期 {periods[0]:.2f}T 到 {periods[-1]:.2f}T" if custom else "")
            + (f"，会聚平移共 {max(shifts) - min(shifts):.2f} mm" if shifts else "") + _edge_text(border * place.cell))
    return (_parts(views, carriers, gains, True, turns=turns),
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
    q = facing_pose(place.aim, u, 500.0 if eye_mm is None else float(eye_mm), lamp_side=place.lamp_side)
    return 0.5 * (q.eye_left + q.eye_right), q.lamp


_MAKERS = {"stereo": _stereo, "animation": _animation, "color": _color, "flip": _flip, "colorflip": _colorflip,
           "single": _single, "chart": _chart}


# ---------------------------------------------------------------- tint
def _tint(obj, place, parts):
    """The overlay of an object's "tint": {"view": 2, "mask": file, "color": "from_image" | {"nm": [...]} |
    {"carriers": [...]}, "mask_filter": "bilinear"}. The view is counted from 1."""
    t = obj["tint"]
    n_views = len(parts["carriers"])
    view = int(t.get("view", n_views)) - 1
    if not 0 <= view < n_views:
        raise ProjectError(f"tint.view {t.get('view')!r}: this object has views 1 to {n_views}")
    own = parts["carriers"][view]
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
        return Overlay(view, weight, carriers, levels, counts), note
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
        return Overlay(view, weight, carriers, levels), note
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
                    lamp_side=place.lamp_side)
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


def view_note(preset, c, arrow):
    """One or two plain sentences: how a picture of this effect sits with this arrow and how it is looked at, e.g.
    "这幅图会斜着放（箭头背向盘心）：看的时候先把盘顺时针转 57°，让箭头朝着自己，再左右慢慢转盘。"."""
    c = (float(c[0]), float(c[1]))
    arrow = float(arrow) % 360.0
    if lang.english():
        return _view_note_en(preset, c, arrow)
    kind = view_kind(c, arrow)
    move = "左右慢慢转盘" if kind == "turn" else "上下俯仰盘面"
    turn = (arrow - ARROW_UPRIGHT) % 360.0
    if _off(turn, 0.0) < _ARROW_TOL:
        text = f"正着放。看的时候{move}。"
    else:
        how = "倒着放" if _off(turn, 180.0) < _ARROW_TOL else "横着放" if min(_off(turn, 90.0), _off(turn, 270.0)) < _ARROW_TOL else "斜着放"
        name = arrow_name(c, arrow, 3.0)
        text = (f"这幅图会{how}" + (f"（箭头{name}）" if name and name != "正放" else "")
                + f"：看的时候先把盘{turn_words(turn)}，让箭头朝着自己，再{move}。")
    need = needed_view(preset)
    if need is not None and need != kind:
        if need == "turn":
            text += f"{EFFECT_WORDS[preset]}要左右转着看，这个观看方向做不了：把箭头转到“指向盘心”或“背向盘心”。"
        else:
            text += f"{EFFECT_WORDS[preset]}要上下俯仰着看，这个观看方向做不了：把箭头转到“沿圆周”。"
    elif need is not None and np.hypot(*c) >= 0.5 and view_kind(c, ARROW_UPRIGHT) != need:
        text += ("正着放在这里只能上下俯仰着看，" if need == "turn" else "正着放在这里是左右转着看，") + f"做不了{EFFECT_WORDS[preset]}。"
    return text


ARROW_NAMES_EN = {"指向盘心": "toward center", "背向盘心": "away from center", "沿圆周": "along the circle", "正放": "upright"}


def turn_words_en(turn_deg):
    """turn_words in English (the window and its reports in English, HOLO_LANG=en)."""
    t = float(turn_deg) % 360.0
    if abs(t - 180.0) < 0.05:
        return "180°"
    return f"{t:.0f}° clockwise" if t < 180.0 else f"{360.0 - t:.0f}° counterclockwise"


def _view_note_en(preset, c, arrow):
    """view_note in English, written whole (desktop/DiscDiffractStudio/Model/Geometry.cs ViewNoteEn says the same)."""
    kind = view_kind(c, arrow)
    move = "slowly turn the disc left and right" if kind == "turn" else "tilt the disc up and down"
    turn = (arrow - ARROW_UPRIGHT) % 360.0
    effect = lang.t(EFFECT_WORDS.get(preset, preset or ""))
    if _off(turn, 0.0) < _ARROW_TOL:
        text = f"Upright. When viewing, {move}."
    else:
        how = ("upside down" if _off(turn, 180.0) < _ARROW_TOL else
               "sideways" if min(_off(turn, 90.0), _off(turn, 270.0)) < _ARROW_TOL else "at an angle")
        name = arrow_name(c, arrow, 3.0)
        text = (f"This picture will sit {how}" + (f" (arrow {ARROW_NAMES_EN[name]})" if name and name != "正放" else "")
                + f": when viewing, first turn the disc {turn_words_en(turn)} so that the arrow points at you, then {move}.")
    need = needed_view(preset)
    if need is not None and need != kind:
        text += (f" {effect} is viewed by turning the disc left and right, which this viewing direction cannot give: "
                 "turn the arrow to \"Toward center\" or \"Away from center\"." if need == "turn" else
                 f" {effect} is viewed by tilting the disc up and down, which this viewing direction cannot give: "
                 "turn the arrow to \"Along the circle\".")
    elif need is not None and np.hypot(*c) >= 0.5 and view_kind(c, ARROW_UPRIGHT) != need:
        text += (" Upright here, it could only be viewed by tilting the disc up and down," if need == "turn" else
                 " Upright here, it would be viewed by turning the disc left and right,") + f" so it cannot show {effect}."
    return text


def how_to_view(objects, notes):
    """Markdown lines for the layout file: what every object is and how to look at it."""
    clock = {12: "12 点钟", 3: "3 点钟", 6: "6 点钟", 9: "9 点钟"}
    lines = ["## 盘上有什么、怎么看\n", "数据面朝自己、12 点钟位置在上时各图都是正的。所有角度和亮度都是观看模型的数字，不是实盘。\n"]
    for obj, (name, note) in zip(objects, notes.items()):
        place = Place(obj)
        d = note["design"]
        where = clock[place.slot] if place.snapped else f"中心 ({place.centre[0]:g}, {place.centre[1]:g}) mm"
        angle = lamp_angle(place.as_drawn(), d)
        if place.turned:
            where += "，横躺" if place.quarter else f"，箭头 {place.arrow:.0f}°"
            to = f"让它到 {clock[place.drawn_for]}、图是正的" if place.drawn_for else "让图是正的"
            note = {**note, "source": note["source"] + f"。看它之前先把盘在自己的平面内{turn_words(place.turn_deg)}，{to}"}
        if place.sideways:
            how = (f"灯、盘心、眼睛三者同高，灯在视线右侧约 {angle:.0f}°，眼睛离盘约 {d['eye_distance_mm'] / 10:.0f} cm；"
                   "慢慢左右转动盘面")
        else:
            how = f"灯在视线正上方约 {angle:.0f}°，眼睛离盘约 {d['eye_distance_mm'] / 10:.0f} cm；慢慢俯仰盘面"
        lines.append(f"- **{name}（{where}）**：{note['source']}。{how}。")
    lines += ["- 其余全部是填充字节 0xA5。",
              "- 颜色从一边到另一边排成彩虹，说明灯的倒影没有落在该图对应的方向上：12 / 6 点钟的图要让倒影与盘心等高，"
              "3 / 9 点钟的图要让倒影在盘心正上方。\n"]
    return lines
