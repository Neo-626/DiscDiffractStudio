"""Angle-multiplexed pictures: every view gets its own carrier byte and its own share of the surface.

Layout model. The disc is drawn the way you see it when you look at the data side: a canvas in mm
with the hub at the origin, X to the right and Y up. Data runs clockwise on that canvas (ECMA-267:
the disc turns counter-clockwise as seen by the optical head), so a byte at radius r and unwrapped
spiral angle theta sits at X = r sin(theta - theta_ref), Y = r cos(theta - theta_ref).

A Picture is an axis-aligned rectangle on the canvas, sampled on square cells. Where a view is lit
the track carries that view's carrier byte, elsewhere the OFF byte. Along-track gratings send light
into a direction that depends only on the grating period, so each carrier is visible from its own
range of directions: two views 0.13 apart in sin(theta) are a stereo pair at 50 cm, and to a single
eye they are two frames that swap when the disc is turned.

Two ways to share the surface between views:

  "tracks" (default)  turn n of the spiral belongs to view n mod N. Grey comes from how many of a
                      view's turns are lit in a cell: turn n is lit where the cell's level exceeds
                      the threshold of that turn (32 thresholds in bit-reversed order, plus a 4 x 4
                      ordered dither across cells for the steps in between). No grain, full cell
                      resolution for every view, and a lit turn stays lit across neighbouring cells,
                      so the byte stream switches far less often.
  "cells"             cell (i, j) belongs to view (i + j) mod N (a checkerboard for two views) and
                      each view is error-diffused on its own cells: lit cells are filled completely.

Carriers. A view's carrier is either a single byte (an int: 0x92, 0xB9, 0x66) or a strings.CarrierGroup,
a 91-byte string for an arbitrary period (tracks mode only). Internally every payload byte first gets a
"code": 0..255 is that byte itself, 256 + VARIANTS g + w means "string w of group g of this layout". Codes are
16 bits for up to 255 string carriers in a layout, 32 bits above (DiscLayout.code_dtype).
DiscLayout.finish_stream turns codes into bytes: a string starts again at every sync frame and wherever
a lit stretch begins, and it only begins where the modulator is known to be in state 1 (see strings.py).

In tracks mode the views need not get equal numbers of turns: turn_counts = (3, 3, 7, 4, 5, 10) hands
out 32 consecutive turns in those proportions, spread as evenly as possible.
"""
import json
import os
from dataclasses import dataclass, field

import numpy as np

from . import BITS_PER_SECTOR
from . import dvd_chain as dc
from .strings import FILLER, RUN_BYTES, VARIANTS, CarrierGroup

OFF_BYTE = 0xA5                       # 6.4T, the darkest single byte inside the two viewing bands
VIEW_BYTES = (0x92, 0xB9, 0x66)       # 16T, 10.67T, 8T: equally spaced in sin(theta)
_SKEW = {1: 0, 2: 1, 3: 1, 4: 2}      # cells mode: owner(i, j) = (i + skew * j) mod n_views

TURN_LEVELS = 32                      # thresholds per view in tracks mode
STRING_CODE = 256                     # codes from here on refer to carrier strings


def spread_cycle(counts):
    """Hand out sum(counts) consecutive turns to the views, view v getting counts[v] of them, evenly spread.

    Returns (cycle, rank): cycle[m] is the view of turn m of the cycle, rank[m] counts that view's turns
    within the cycle. Equal counts of 1 give the plain 0, 1, ..., n-1 order."""
    slots = sorted(((r + 0.5) / c, v, r) for v, c in enumerate(counts) for r in range(int(c)))
    return (np.array([v for _, v, _ in slots], dtype=np.int64), np.array([r for _, _, r in slots], dtype=np.int64))


def _bit_reverse(n_bits):
    k = np.arange(1 << n_bits)
    out = np.zeros_like(k)
    for b in range(n_bits):
        out |= ((k >> b) & 1) << (n_bits - 1 - b)
    return out


# turn k (of a view) is lit where level > TURN_THRESHOLD[k mod 32]; bit reversal spreads the lit turns evenly
TURN_THRESHOLD = (_bit_reverse(5) + 0.5) / TURN_LEVELS
_BAYER4 = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]])
# per-cell offset of less than half a threshold step: 16 neighbouring cells together render 1/512 steps
CELL_DITHER = ((_BAYER4 + 0.5) / 16 - 0.5) / TURN_LEVELS


def xp_of(v):
    """numpy, or cupy for an array on the graphics card (the same code works on either)."""
    if type(v).__module__.startswith("cupy"):
        import cupy
        return cupy
    return np


def srgb_to_linear(v):
    xp = xp_of(v)
    v = xp.clip(xp.asarray(v, dtype=xp.float64), 0.0, 1.0)
    return xp.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(v):
    xp = xp_of(v)
    v = xp.clip(xp.asarray(v, dtype=xp.float64), 0.0, 1.0)
    return xp.where(v <= 0.0031308, v * 12.92, 1.055 * v ** (1 / 2.4) - 0.055)


def resample(image, shape):
    """Resize an image (row 0 = top) to (ny, nx), averaging when it shrinks."""
    from PIL import Image
    image = np.asarray(image, dtype=np.float32)
    if image.shape == tuple(shape):
        return image.astype(np.float64)
    shrink = shape[0] < image.shape[0] or shape[1] < image.shape[1]
    im = Image.fromarray(image).resize((shape[1], shape[0]), Image.LANCZOS if shrink else Image.BICUBIC)
    return np.asarray(im, dtype=np.float64)


def owner_map(ny, nx, n_views):
    j, i = np.mgrid[0:ny, 0:nx]
    return ((i + _SKEW[n_views] * j) % n_views).astype(np.uint8)


def error_diffuse(target):
    """Floyd-Steinberg with serpentine scan. target in 0..1 -> bool array with the same local mean."""
    h, w = target.shape
    work = [row.tolist() for row in np.asarray(target, dtype=np.float64)]
    out = np.zeros((h, w), dtype=bool)
    for y in range(h):
        row = work[y]
        nxt = work[y + 1] if y + 1 < h else None
        forward = y % 2 == 0
        d = 1 if forward else -1
        for x in (range(w) if forward else range(w - 1, -1, -1)):
            old = row[x]
            lit = old >= 0.5
            if lit:
                out[y, x] = True
            err = old - (1.0 if lit else 0.0)
            xa, xb = x + d, x - d
            if 0 <= xa < w:
                row[xa] += err * 0.4375
            if nxt is not None:
                nxt[x] += err * 0.3125
                if 0 <= xb < w:
                    nxt[xb] += err * 0.1875
                if 0 <= xa < w:
                    nxt[xa] += err * 0.0625
    return out


def halftone_on_own_cells(target, n_views, view):
    """Halftone `target` (ny, nx, linear 0..1) using only the cells owned by `view`."""
    ny, nx = target.shape
    skew = _SKEW[n_views]
    k = -(-nx // n_views)
    cols = (view - skew * np.arange(ny)[:, None]) % n_views + n_views * np.arange(k)[None, :]
    valid = cols < nx
    sub = np.where(valid, target[np.arange(ny)[:, None], np.minimum(cols, nx - 1)], 0.0)
    lit = error_diffuse(sub) & valid
    on = np.zeros((ny, nx), dtype=bool)
    jj, kk = np.nonzero(lit)
    on[jj, cols[jj, kk]] = True
    return on


@dataclass
class Overlay:
    """Part of one view's lit share handed to other carriers: a coloured iris inside a grey frame (tracks mode).

    The view's turns are dealt out to the sub-slots, one per carrier, in the proportions `counts` (default:
    equal), like a picture's turns to its views. In a cell with weight w > 0 the turns of sub-slot s carry
    carriers[s] with lit share levels[s], and the view's own carrier with (1 - w) times the view's level;
    levels[s] must not exceed w, so that the two together never exceed 1."""
    view: int
    weight: np.ndarray                # (ny, nx), 0..1
    carriers: tuple                   # byte values or strings.CarrierGroup
    levels: np.ndarray                # (n_sub, ny, nx) lit share of each sub-slot's turns, linear light
    counts: tuple = None              # turns of the view per cycle for each sub-slot

    def __post_init__(self):
        self.counts = tuple(int(c) for c in (self.counts or (1,) * len(self.carriers)))
        if len(self.counts) != len(self.carriers) or min(self.counts) < 1:
            raise ValueError("overlay counts: one positive whole number per carrier")
        self._cycle, self._rank = spread_cycle(self.counts)
        self._count = np.array(self.counts, dtype=np.int64)

    def slot_share(self):
        """Share of the view's turns that each sub-slot gets."""
        return self._count / self._cycle.size


def with_partners(pictures):
    """The pictures and, after each, the one that shares its place with it (.partner: the two write complementary
    cells of one rectangle, see presets.build_object)."""
    out = []
    for p in pictures:
        out.append(p)
        if getattr(p, "partner", None) is not None:
            out.append(p.partner)
    return out


@dataclass
class Picture:
    """One rectangle of the canvas carrying one or more views.

    views: display-referred grey images (0..1, row 0 = top), in carrier order; pass linear=True if the
    values are already linear light. gains scale the lit share per view (to balance brightness).
    carriers: one per view, a byte value or a strings.CarrierGroup (tracks mode only).
    turn_counts: tracks mode, how many turns of a cycle each view gets (default: one each).
    After build(): levels[v] is the lit share of view v's own turns in every cell (0..1, linear light)."""
    name: str
    center_mm: tuple
    size_mm: tuple
    views: list
    carriers: tuple = VIEW_BYTES[:2]
    gains: tuple = None
    cell_mm: float = 0.05
    linear: bool = False
    off_byte: int = OFF_BYTE
    interleave: str = "tracks"
    turn_counts: tuple = None
    rotate: int = 0                   # quarter turns (counter-clockwise on the canvas) applied to the views
    overlays: list = None             # Overlay objects, at most one per view
    tone: dict = None                 # interleave "tone": see tone_codes()
    # (ny, nx) bool: which cells of the rectangle are the picture's (a turned picture fills only part of the box
    # around it); the others are not written by it and are left to the pictures under it. None: all of them.
    mask: np.ndarray = field(default=None, repr=False)
    levels: np.ndarray = field(default=None, repr=False)     # (n_views, ny, nx) float32
    lit_cells: np.ndarray = field(default=None, repr=False)  # (n_views, ny, nx) bool, cells mode only
    # tracks mode, experimental: the threshold number of view v's turns is moved on by stagger * v. At 0 all views of
    # one cycle of turns have the same threshold number, so neighbouring views, which an eye sees together, are lit and
    # dark on the same cycles: lines, coarser the more views there are. Every view keeps its lit share in every cell;
    # only which of its turns are the lit ones changes.
    stagger: int = 0
    # tracks mode, experimental: the threshold number also moves on by track_stagger every track_block_mm along the
    # track, so that a lit turn is a dash of that length and the dashes of neighbouring blocks lie on other turns (a
    # lattice instead of lines). 0: off.
    track_stagger: int = 0
    track_block_mm: float = 0.1

    def __post_init__(self):
        n = len(self.views)
        if n < 1 or len(self.carriers) != n:
            raise ValueError("a picture takes at least one view, one carrier each")
        if self.interleave not in ("tracks", "cells", "tone"):
            raise ValueError("interleave is 'tracks', 'cells' or 'tone'")
        if isinstance(self.stagger, bool) or int(self.stagger) != self.stagger or not 0 <= int(self.stagger) < TURN_LEVELS:
            raise ValueError(f"stagger is a whole number from 0 to {TURN_LEVELS - 1}")
        self.stagger = int(self.stagger)
        if self.stagger and (self.interleave != "tracks" or self.overlays):
            raise ValueError("stagger needs tracks mode and a picture without overlays")
        if isinstance(self.track_stagger, bool) or int(self.track_stagger) != self.track_stagger \
                or not 0 <= int(self.track_stagger) < TURN_LEVELS:
            raise ValueError(f"track_stagger is a whole number from 0 to {TURN_LEVELS - 1}")
        self.track_stagger = int(self.track_stagger)
        self.track_block_mm = float(self.track_block_mm)
        if self.track_stagger and (self.interleave != "tracks" or self.overlays or not self.track_block_mm > 0):
            raise ValueError("track_stagger needs tracks mode, a picture without overlays and a block length above 0")
        strings = [isinstance(c, CarrierGroup) for c in self.carriers]
        if self.interleave == "tone":
            t = dict(self.tone or {})
            t["u"] = [tuple(float(x) for x in uv) for uv in t.get("u", [])]
            t["tile"] = tuple(int(k) for k in t.get("tile", (1, 1)))
            t["nm"], t["duty"] = float(t.get("nm", 550.0)), float(t.get("duty", 0.5))
            if any(strings) or self.overlays or len(t["u"]) != n or t["tile"][0] * t["tile"][1] != n or not 0 < t["duty"] < 1:
                raise ValueError("tone mode takes single-byte carriers, no overlays, and one direction u per view, "
                                 "the views tiled tile[0] x tile[1] over the cells")
            self.tone = t
            self._tone_u = np.array(t["u"], dtype=np.float64) / (t["nm"] * 1e-6)      # cycles per mm
        elif self.tone is not None:
            raise ValueError("\"tone\" goes with interleave 'tone'")
        if self.interleave == "cells" and (n not in _SKEW or any(strings) or self.turn_counts is not None):
            raise ValueError("cells mode takes up to four single-byte carriers with equal shares")
        if any(strings) and self.off_byte != FILLER:
            raise ValueError(f"string carriers need 0x{FILLER:02X} as the filler byte")
        self.nx = int(round(self.size_mm[0] / self.cell_mm))
        self.ny = int(round(self.size_mm[1] / self.cell_mm))
        self.size_mm = (self.nx * self.cell_mm, self.ny * self.cell_mm)
        if self.mask is not None:
            self.mask = np.ascontiguousarray(self.mask, dtype=bool)
            if self.mask.shape != (self.ny, self.nx):
                raise ValueError(f"picture {self.name}: the mask must have one entry per cell")
            if self.interleave != "tracks":
                raise ValueError(f"picture {self.name}: a mask needs tracks mode")
        if self.gains is None:
            self.gains = (1.0,) * n
        if self.turn_counts is None:
            self.turn_counts = (1,) * n
        if len(self.turn_counts) != n or min(self.turn_counts) < 1:
            raise ValueError("turn_counts: one positive whole number per view")
        self.turn_counts = tuple(int(c) for c in self.turn_counts)
        self._cycle, self._rank = spread_cycle(self.turn_counts)
        self._count = np.array(self.turn_counts, dtype=np.int64)
        # code written where view v is lit; string carriers get theirs from the DiscLayout they are put in
        self._code = np.array([-1 if s else int(c) for c, s in zip(self.carriers, strings)], dtype=np.int32)
        self.overlays = list(self.overlays or [])
        if self.overlays and (self.interleave != "tracks" or len({ov.view for ov in self.overlays}) != len(self.overlays)):
            raise ValueError("overlays need tracks mode, at most one per view")
        self._ov_code = [np.array([-1 if isinstance(c, CarrierGroup) else int(c) for c in ov.carriers], dtype=np.int32)
                         for ov in self.overlays]
        for ov in self.overlays:
            if ov.weight.shape != (self.ny, self.nx) or ov.levels.shape != (len(ov.carriers), self.ny, self.nx):
                raise ValueError(f"picture {self.name}: overlay arrays must have one entry per cell")
            if np.any(ov.levels > ov.weight[None] + 1e-6):
                raise ValueError(f"picture {self.name}: an overlay level exceeds its weight")
        for c in self.all_carriers():
            if isinstance(c, CarrierGroup):
                if self.off_byte != FILLER:
                    raise ValueError(f"string carriers need 0x{FILLER:02X} as the filler byte")
                if c.variant is not None and c.variant.shape != (self.ny, self.nx):
                    raise ValueError(f"picture {self.name}: a variant map must have one entry per cell")

    def all_carriers(self):
        """The views' carriers, then those of the overlays."""
        return list(self.carriers) + [c for ov in self.overlays for c in ov.carriers]

    @property
    def n_views(self):
        return len(self.carriers)

    @property
    def cycle_turns(self):
        """Turns in one cycle of the turn-by-turn interleave."""
        return int(self._cycle.size)

    def turn_share(self, view):
        """Share of the spiral turns that belongs to the view."""
        return self.turn_counts[view] / self.cycle_turns

    def carrier_label(self, view):
        c = self.carriers[view]
        return f"{c.period_bits:.2f}T" if isinstance(c, CarrierGroup) else f"0x{int(c):02X}"

    def build(self, release=False):
        """Turn the views into lit shares per cell (and, in cells mode, decide which cells are lit).
        release: let go of each view as soon as it is in the levels (the list self.views is emptied in place), so
        that views and levels are never both whole in memory."""
        # view by view into one float32 array (the same numbers as stacking the float64 views and narrowing them
        # all at once, without holding them all in float64)
        levels = None
        if release and not isinstance(self.views, list):
            self.views = list(self.views)
        for v in range(len(self.views)):
            img = self.views[v]
            if release:
                self.views[v] = None
            t = resample(np.rot90(img, self.rotate) if self.rotate % 4 else img, (self.ny, self.nx))
            t = np.clip(t, 0.0, 1.0) if self.linear else srgb_to_linear(t)
            t = np.clip(t * self.gains[v], 0.0, 1.0)
            if levels is None:
                levels = np.empty((len(self.views),) + t.shape, dtype=np.float32)
            levels[v] = t
        self.levels = levels
        if self.mask is not None:
            self.levels[:, ~self.mask] = 0.0
        if self.interleave == "cells":
            self.lit_cells = np.stack([halftone_on_own_cells(self.levels[v], self.n_views, v) for v in range(self.n_views)])
        return self

    # --- geometry -----------------------------------------------------------
    def bounds(self):
        cx, cy = self.center_mm
        w, h = self.size_mm
        return cx - w / 2, cx + w / 2, cy - h / 2, cy + h / 2

    def azimuth(self):
        """Clockwise angle of the picture centre from the top of the canvas, rad."""
        return float(np.arctan2(self.center_mm[0], self.center_mm[1]))

    def polar_span(self):
        """(r_min, r_max, centre azimuth, azimuth half-width)."""
        x0, x1, y0, y1 = self.bounds()
        if x0 < 0 < x1 and y0 < 0 < y1:                    # the hub is inside: every direction, from the hub outward
            return 0.0, float(np.hypot(max(-x0, x1), max(-y0, y1))), self.azimuth(), float(np.pi)
        xs = np.linspace(x0, x1, 65)
        ys = np.linspace(y0, y1, 65)
        edge = np.concatenate([np.stack([xs, np.full(65, y0)], 1), np.stack([xs, np.full(65, y1)], 1),
                               np.stack([np.full(65, x0), ys], 1), np.stack([np.full(65, x1), ys], 1)])
        r = np.hypot(edge[:, 0], edge[:, 1])
        dphi = (np.arctan2(edge[:, 0], edge[:, 1]) - self.azimuth() + np.pi) % (2 * np.pi) - np.pi
        return float(r.min()), float(r.max()), self.azimuth(), float(np.abs(dphi).max())

    def contains(self, X, Y):
        """Which canvas points lie inside the picture."""
        if self.mask is not None:
            return self.cell_index(X, Y)[2]
        x0, x1, y0, y1 = self.bounds()
        return (X >= x0) & (X < x1) & (Y > y0) & (Y <= y1)

    def cell_index(self, X, Y):
        """Cell (j, i) and inside-mask for canvas points (inside the rectangle and, with a mask, on a cell of it)."""
        x0, x1, y0, y1 = self.bounds()
        inside = (X >= x0) & (X < x1) & (Y > y0) & (Y <= y1)
        i = np.clip(np.floor((X - x0) / self.cell_mm).astype(np.int64), 0, self.nx - 1)
        j = np.clip(np.floor((y1 - Y) / self.cell_mm).astype(np.int64), 0, self.ny - 1)
        if self.mask is not None:
            inside = inside & self.mask[j, i]
        return j, i, inside

    def cell_centres(self):
        x0, x1, y0, y1 = self.bounds()
        xs = x0 + (np.arange(self.nx) + 0.5) * self.cell_mm
        ys = y1 - (np.arange(self.ny) + 0.5) * self.cell_mm
        return np.meshgrid(xs, ys)

    # --- what is written -------------------------------------------------------
    def turn_index(self, theta, theta_ref=0.0):
        """Number of the spiral turn, counted so that it changes on the far side of the disc from the picture."""
        return np.floor((np.asarray(theta) - theta_ref - self.azimuth()) / (2 * np.pi) + 0.5).astype(np.int64)

    def view_of_turn(self, turn):
        """(view, k): which view a spiral turn belongs to, and that it is the view's k-th turn (tracks mode)."""
        m = turn % self.cycle_turns
        v = self._cycle[m]
        return v, (turn // self.cycle_turns) * self._count[v] + self._rank[m]

    def track_block(self, r, theta, theta_ref=0.0):
        """Number of the track_block_mm block along the track a payload byte at (r, theta) lies in, counted from the
        direction of the picture's middle (where turn_index does not change), so that it runs on across the picture."""
        a = (np.asarray(theta, dtype=np.float64) - theta_ref - self.azimuth()) / (2 * np.pi)
        a = a - np.floor(a + 0.5)
        return np.floor(np.asarray(r, dtype=np.float64) * (2 * np.pi) * a / self.track_block_mm).astype(np.int64)

    def codes_for(self, j, i, turn, block=None):
        """Code (see the module text) for payload bytes lying in cell (j, i) on spiral turn `turn` (all 1-D); block:
        their track_block() (needed when track_stagger is on)."""
        n = self.n_views
        if self.interleave == "tracks":
            v, k = self.view_of_turn(turn)
            if self.stagger:
                k = k + self.stagger * v
            if self.track_stagger:
                k = k + self.track_stagger * block
            lit = self.levels[v, j, i] + CELL_DITHER[j % 4, i % 4] > TURN_THRESHOLD[k % TURN_LEVELS]
        else:
            v = (i + _SKEW[n] * j) % n
            lit = self.lit_cells[v, j, i]
        code = self._code[v]
        if (self._code < 0).any() or any((c < 0).any() for c in self._ov_code):
            raise ValueError(f"picture {self.name} has string carriers: put it in a DiscLayout first")
        for w, c in enumerate(self.carriers):
            if isinstance(c, CarrierGroup) and c.variant is not None:
                mine = v == w
                code = np.where(mine, code + c.variant[j, i], code)
        out = np.where(lit, code, self.off_byte)
        for ov, ov_code in zip(self.overlays, self._ov_code):
            m = (v == ov.view) & (ov.weight[j, i] > 0)
            if not m.any():
                continue
            jm, im, km = j[m], i[m], k[m]
            pos = km % ov._cycle.size
            s = ov._cycle[pos]
            # every sub-slot goes through all the thresholds: its own turns are numbered ks
            ks = (km // ov._cycle.size) * ov._count[s] + ov._rank[pos]
            t = TURN_THRESHOLD[ks % TURN_LEVELS] - CELL_DITHER[jm % 4, im % 4]
            o = ov.levels[s, jm, im]
            g = self.levels[ov.view, jm, im] * (1.0 - ov.weight[jm, im])
            c_ov = ov_code[s]
            for w, c in enumerate(ov.carriers):
                if isinstance(c, CarrierGroup) and c.variant is not None:
                    c_ov = np.where(s == w, c_ov + c.variant[jm, im], c_ov)
            out[m] = np.where(t < o, c_ov, np.where(t < o + g, code[m], self.off_byte))
        return out.astype(np.uint32)

    def tone_codes(self, X, Y, j, i):
        """Tone mode: the byte for payload bytes centred at canvas points (X, Y) (mm), lying in cells (j, i).

        A coarse grating written with two "tones": the view's carrier byte (long pits) where the fringe is on,
        the filler (short pits) elsewhere. The grating of view v is the plane wave with in-plane wave vector
        u_v / lambda: phase = (u_v . (X, Y)) / lambda, on where its fractional part is below `duty`. The tracks
        sample this plane wave; the pattern modulates the track-pitch grating and light of wavelength lambda
        goes where (l + e) in the disc plane equals u_v (and to the mirror directions). No pit/land polarity
        enters: only which byte is where.

        The views share the surface by cells: cell (j, i) belongs to view (i mod kx) + kx (j mod ky). Grey:
        whole fringes are left out, fringe number k being on where level > TURN_THRESHOLD[k mod 32]."""
        kx, ky = self.tone["tile"]
        v = (i % kx) + kx * (j % ky)
        q = self._tone_u[v]
        phase = q[:, 0] * X + q[:, 1] * Y
        k = np.floor(phase)
        on = (phase - k) < self.tone["duty"]
        lit = self.levels[v, j, i] + CELL_DITHER[j % 4, i % 4] > TURN_THRESHOLD[k.astype(np.int64) % TURN_LEVELS]
        return np.where(on & lit, self._code[v], self.off_byte).astype(np.uint16)

    def _quantised(self, x):
        """Share of the 32 thresholds below level x in every cell (x: (..., ny, nx))."""
        d = CELL_DITHER[np.arange(self.ny)[:, None] % 4, np.arange(self.nx)[None, :] % 4]
        return np.clip(np.floor((x + d) * TURN_LEVELS + 0.5), 0, TURN_LEVELS) / TURN_LEVELS

    def area_shares(self):
        """(n_views, ny, nx): share of each cell's area that carries each view's carrier. Read-only.

        Worked out once and kept for as long as the arrays it comes from are the same objects (an export asks for it
        once per view in several places; worked out afresh each time, the work would grow with the square of the number
        of views). Copies and pickles of the picture leave it behind (__getstate__)."""
        key = (self.levels, self.lit_cells, [(ov.levels, ov.weight) for ov in self.overlays])
        kept = self.__dict__.get("_shares_kept")
        if kept is not None and kept[0][0] is key[0] and kept[0][1] is key[1] and len(kept[0][2]) == len(key[2]) \
                and all(a is c and b is d for (a, b), (c, d) in zip(kept[0][2], key[2])):
            return kept[1]
        out = self._area_shares()
        out.flags.writeable = False
        self.__dict__["_shares_kept"] = (key, out)
        return out

    def __getstate__(self):
        state = dict(self.__dict__)
        state.pop("_shares_kept", None)
        return state

    def _area_shares(self):
        n = self.n_views
        if self.interleave == "tone":                      # a view has its own cells; there, `duty` of the lit fringes
            kx, ky = self.tone["tile"]
            j, i = np.mgrid[0:self.ny, 0:self.nx]
            own = (i % kx) + kx * (j % ky)
            q = self._quantised(self.levels) * self.tone["duty"]
            return np.stack([np.where(own == v, q[v], 0.0) for v in range(n)]).astype(np.float32)
        if self.interleave == "tracks" and not self.overlays:
            # view by view (the same numbers; the float64 intermediate of all views at once would be twice the
            # size of the levels)
            scale = self._count / self.cycle_turns
            out = np.empty(self.levels.shape, dtype=np.float32)
            for v in range(n):
                out[v] = self._quantised(self.levels[v]) * scale[v]
            return out
        if self.interleave == "tracks":
            q = self._quantised(self.levels)
            for ov in self.overlays:
                g = self.levels[ov.view] * (1.0 - ov.weight)
                own = ((self._quantised(ov.levels + g[None]) - self._quantised(ov.levels))
                       * ov.slot_share()[:, None, None]).sum(axis=0)
                q[ov.view] = np.where(ov.weight > 0, own, q[ov.view])
            return (q * (self._count / self.cycle_turns)[:, None, None]).astype(np.float32)
        own = owner_map(self.ny, self.nx, n)
        return np.stack([(self.lit_cells[v] & (own == v)).astype(np.float32) for v in range(n)])

    def overlay_shares(self, index):
        """(n_sub, ny, nx): share of each cell's area that carries each carrier of overlay `index`."""
        ov = self.overlays[index]
        q = self._quantised(ov.levels) * (ov.weight > 0)[None]
        return (q * (self.turn_share(ov.view) * ov.slot_share())[:, None, None]).astype(np.float32)

    def area_share(self, view):
        """area_shares()[view] alone: worked out for that view only where it can be (tracks, no overlay), so that
        going through the views one by one never holds all of them (the same numbers)."""
        kept = self.__dict__.get("_shares_kept")
        if kept is not None and kept[0][0] is self.levels:
            return self.area_shares()[view]
        if self.interleave == "tracks" and not self.overlays:
            out = np.empty(self.levels.shape[1:], dtype=np.float32)
            out[...] = self._quantised(self.levels[view]) * (self._count / self.cycle_turns)[view]
            return out
        return self.area_shares()[view]

    def lit_share(self, view):
        """Mean lit share of the view (1 = every cell fully lit for that view), over the picture's own cells."""
        if self.interleave == "tracks":
            share = self.area_share(view)
            share = share[self.mask] if self.mask is not None else share
            return float(share.mean() / self.turn_share(view))
        if self.interleave == "tone":
            return float(self.area_share(view).mean() * self.n_views / self.tone["duty"])
        return float(self.area_share(view).mean() * self.n_views)


def _prev_is_payload():
    """For payload byte p of a sector: is the code word just before it payload byte p - 1?
    (Not at the start of a sync frame, where a SYNC code comes first, nor right after the sector header.)"""
    col = (12 + np.arange(dc.PAYLOAD_BYTES)) % dc.DATA_COLUMNS
    ok = (col != 0) & (col != 91)
    ok[0] = False
    return ok


_PREV_IS_PAYLOAD = _prev_is_payload()
_COL = (12 + np.arange(dc.PAYLOAD_BYTES)) % dc.DATA_COLUMNS
_FRAME_START = (_COL == 0) | (_COL == 91)     # payload byte that directly follows a SYNC code
_SECTOR_START = np.arange(dc.PAYLOAD_BYTES) == 0   # payload byte that follows the sector header


@dataclass
class DiscLayout:
    """pictures on a background of off_byte. bridges (filled in automatically) lists the byte switches
    that would leave the recorder a choice, each with the byte written instead of the first byte of the
    new run; see carriers.find_bridges.

    String carriers of all pictures are numbered here: groups[g] is a strings.CarrierGroup, and
    string_views[g] = (picture index, view index) says whose it is."""
    pictures: list
    off_byte: int = OFF_BYTE
    theta_ref: float = 0.0            # spiral angle that points to the top of the canvas
    bridges: list = None

    def __post_init__(self):
        if self.bridges is None:
            from .carriers import find_bridges
            self.bridges = find_bridges(self.bytes_used())
        self.groups, self.string_views = [], []          # string_views[g] = (picture, view, overlay or -1, sub-slot or -1)
        for n, p in enumerate(self.pictures):
            slots = [(p._code, v, c, (n, v, -1, -1)) for v, c in enumerate(p.carriers)]
            for o, ov in enumerate(p.overlays):
                slots += [(p._ov_code[o], s, c, (n, ov.view, o, s)) for s, c in enumerate(ov.carriers)]
            for codes, index, c, owner in slots:
                if isinstance(c, CarrierGroup):
                    if len(c.strings) > VARIANTS:
                        raise ValueError(f"a carrier takes at most {VARIANTS} variants")
                    codes[index] = STRING_CODE + VARIANTS * len(self.groups)
                    self.groups.append(c)
                    self.string_views.append(owner)
        # codes fit 16 bits up to 255 string carriers; a layout with more works with 32-bit codes (the codes are never
        # written anywhere: the bytes are the same either way)
        self.code_dtype = np.uint16 if STRING_CODE + VARIANTS * len(self.groups) <= 1 << 16 else np.uint32
        if STRING_CODE + VARIANTS * len(self.groups) > 1 << 31:
            raise ValueError(f"a layout takes at most {((1 << 31) - STRING_CODE) // VARIANTS} string carriers")
        if self.groups:
            if self.off_byte != FILLER:
                raise ValueError(f"string carriers need 0x{FILLER:02X} as the background byte")
            self._tab = np.full((len(self.groups) * VARIANTS, RUN_BYTES), FILLER, dtype=np.uint8)
            self._trim = np.zeros((len(self.groups) * VARIANTS, RUN_BYTES + 1), dtype=np.int16)
            for g, c in enumerate(self.groups):
                for w, s in enumerate(c.strings):
                    self._tab[g * VARIANTS + w] = s.data
                    self._trim[g * VARIANTS + w] = s.trim_table()

    def bytes_used(self):
        """Single-byte carriers and fillers (the bytes of carrier strings are not listed)."""
        return sorted({int(c) for p in self.pictures for c in p.all_carriers() if not isinstance(c, CarrierGroup)}
                      | {int(p.off_byte) for p in self.pictures} | {int(self.off_byte)})

    def carriers_used(self):
        """Everything the viewing model needs a response for: the single bytes, then the string carriers."""
        return self.bytes_used() + list(self.groups)

    def finish_stream(self, q):
        """Codes in recording order (last axis = the 2048 payload bytes of a sector) -> bytes (uint8).

        Carrier strings are written out (see resolve_strings); then the bridges are applied."""
        from_string = None
        if q.dtype != np.uint8:
            if self.groups and (q >= STRING_CODE).any():
                q, from_string = self.resolve_strings(q)
            else:
                q = q.astype(np.uint8)
        if self.bridges:
            prev = np.roll(q, 1, axis=-1)
            ok = _PREV_IS_PAYLOAD if from_string is None else _PREV_IS_PAYLOAD & ~from_string & ~np.roll(from_string, 1, axis=-1)
            for a, b, c in self.bridges:
                if c is not None:
                    q[(q == b) & (prev == a) & ok] = c
        return q

    def resolve_strings(self, code):
        """Write out the carrier strings. code: (..., 2048) codes of whole sectors in recording order.

        A lit stretch ("run") is a maximal piece of one sync frame's payload with the same carrier. It gets
        the first bytes of its string. Three rules keep the pits exactly as designed:
          * a run begins at the start of a sync frame, or behind two filler bytes (one is enough when the
            filler itself began at the start of the frame); otherwise its first one or two bytes become
            filler. The same holds where a string meets another carrier without filler in between;
          * the variant (period) of a carrier is taken where the run begins and kept to its end;
          * a run followed by filler inside the frame is shortened where its length is in bad_lengths.
        Returns (bytes, mask of the bytes that come from a string).

        Every sector is worked out on its own (a run never crosses a sector header), and a sector without
        string codes comes out as its codes; so only the sectors that hold string codes are worked on."""
        shape = code.shape
        rows = code.reshape(-1, dc.PAYLOAD_BYTES)
        has = (rows >= STRING_CODE).any(axis=1)
        if not has.all():
            out, lit = rows.astype(np.uint8), np.zeros(rows.shape, dtype=bool)
            if has.any():
                out[has], lit[has] = self._resolve_sectors(rows[has])
            return out.reshape(shape), lit.reshape(shape)
        return self._resolve_sectors(code)

    def _resolve_sectors(self, code):
        """resolve_strings() for whole sectors that all hold string codes: (..., 2048) -> (bytes, mask)."""
        shape = code.shape
        c = code.reshape(-1).astype(np.int64)
        n = c.size
        sectors = n // dc.PAYLOAD_BYTES
        fs, ss = np.tile(_FRAME_START, sectors), np.tile(_SECTOR_START, sectors)
        is_str = c >= STRING_CODE
        grp = np.where(is_str, STRING_CODE + (c - STRING_CODE) // VARIANTS * VARIANTS, c)   # variants share a run
        idx = np.arange(n)
        brk = fs | ss
        brk[1:] |= grp[1:] != grp[:-1]
        brk[0] = True
        start = np.maximum.accumulate(np.where(brk, idx, 0))                # first byte of the piece each byte is in
        nxt = np.minimum.accumulate(np.where(brk, idx, n)[::-1])[::-1]      # first break at or after each byte
        end = np.append(nxt[1:], n)                                         # first byte after the piece
        fill = grp == self.off_byte
        # filler needed in front of a piece, worked out at its first byte s
        s_prev = np.maximum(idx - 1, 0)
        prev_fill = fill[s_prev] & ~fs & ~ss & (idx > 0)
        fill_len = idx - start[s_prev]
        behind_filler = np.where(fs[start[s_prev]], 0, np.clip(2 - fill_len, 0, 2))
        touching = (is_str | is_str[s_prev]) & (idx > 0)                    # no filler between two carriers
        need = np.where(fs, 0, np.where(ss, 2, np.where(prev_fill, behind_filler, np.where(touching, 2, 0))))
        need = np.where(is_str | (~fill & touching & ~prev_fill & ~fs & ~ss), need, 0)
        forced = need[start]
        offs = idx - start - forced
        first = np.minimum(start + forced, n - 1)                           # where the string really begins
        length = end - start - forced
        sid = np.where(is_str & (length > 0), c[first] - STRING_CODE, 0)
        end_c = np.minimum(end, n - 1)
        followed = (end < n) & ~fs[end_c] & ~ss[end_c]                      # payload goes on inside the frame
        trim = np.where(followed & is_str & (length > 0), self._trim[sid, np.clip(length, 0, RUN_BYTES)], 0)
        lit = is_str & (offs >= 0) & (offs < length - trim)
        out = np.where(is_str, FILLER, np.where(offs < 0, self.off_byte, c))
        out[lit] = self._tab[sid[lit], offs[lit]]
        return out.astype(np.uint8).reshape(shape), lit.reshape(shape)

    def canvas_xy(self, r, theta):
        phi = np.asarray(theta) - self.theta_ref
        return r * np.sin(phi), r * np.cos(phi)

    def codes_at(self, r, theta):
        """Code (code_dtype, see the module text) for payload bytes centred at radius r and unwrapped spiral angle theta."""
        r, theta = np.broadcast_arrays(np.asarray(r, dtype=np.float64), np.asarray(theta, dtype=np.float64))
        X, Y = self.canvas_xy(r, theta)
        q = np.full(r.shape, self.off_byte, dtype=self.code_dtype)
        for p in self.pictures:
            inside = p.contains(X, Y)
            if inside.any():                               # cells are worked out for the points inside only
                j, i, _ = p.cell_index(X[inside], Y[inside])
                if p.interleave == "tone":
                    q[inside] = p.tone_codes(X[inside], Y[inside], j, i)
                else:
                    block = p.track_block(r[inside], theta[inside], self.theta_ref) if p.track_stagger else None
                    q[inside] = p.codes_for(j, i, p.turn_index(theta[inside], self.theta_ref), block)
        return q

    def bytes_at(self, r, theta):
        """Scrambled-domain byte for payload bytes centred at radius r and unwrapped spiral angle theta.
        Only for layouts without string carriers, where a byte does not depend on its neighbours."""
        if self.groups:
            raise ValueError("this layout has string carriers: use codes_at() and finish_stream() on whole sectors")
        return self.codes_at(r, theta).astype(np.uint8)

    def picture_at_xy(self, X, Y):
        """Index of the picture containing each canvas point, -1 outside."""
        k = np.full(np.shape(X), -1, dtype=np.int8)
        for n, p in enumerate(self.pictures):
            k[p.cell_index(X, Y)[2]] = n
        return k

    def outer_radius(self):
        return max(p.polar_span()[1] for p in self.pictures)

    def to_json(self):
        def carrier(c):
            return c.to_json() if isinstance(c, CarrierGroup) else int(c)

        return {"off_byte": int(self.off_byte), "theta_ref": float(self.theta_ref),
                "turn_levels": TURN_LEVELS, "bridges": [[a, b, c] for a, b, c in self.bridges],
                "pictures": [{"name": p.name, "center_mm": list(map(float, p.center_mm)),
                              "size_mm": list(map(float, p.size_mm)), "cell_mm": float(p.cell_mm),
                              "cells": [p.nx, p.ny], "carriers": [carrier(c) for c in p.carriers],
                              "gains": [float(g) for g in p.gains], "off_byte": int(p.off_byte),
                              "interleave": p.interleave, "turn_counts": list(p.turn_counts), "rotate": int(p.rotate),
                              **({"stagger": int(p.stagger)} if p.stagger else {}),
                              **({"track_stagger": int(p.track_stagger), "track_block_mm": float(p.track_block_mm)}
                                 if p.track_stagger else {}),
                              **({"masked_share": float(p.mask.mean())} if p.mask is not None else {}),
                              **({"tone": {"u": [list(u) for u in p.tone["u"]], "tile": list(p.tone["tile"]),
                                           "nm": p.tone["nm"], "duty": p.tone["duty"]}} if p.interleave == "tone" else {}),
                              "overlays": [{"view": int(ov.view), "carriers": [carrier(c) for c in ov.carriers],
                                            "counts": list(ov.counts)} for ov in p.overlays],
                              "lit_share": [p.lit_share(v) for v in range(p.n_views)]} for p in self.pictures]}

    def save_cells(self, path):
        arrays = {f"levels_{n}": p.levels for n, p in enumerate(self.pictures)}
        arrays.update({f"lit_{n}": p.lit_cells for n, p in enumerate(self.pictures) if p.lit_cells is not None})
        arrays.update({f"mask_{n}": p.mask for n, p in enumerate(self.pictures) if p.mask is not None})
        for n, p in enumerate(self.pictures):
            for v, c in enumerate(p.carriers):
                if isinstance(c, CarrierGroup) and c.variant is not None:
                    arrays[f"variant_{n}_{v}"] = c.variant.astype(np.uint8)
            for o, ov in enumerate(p.overlays):
                arrays[f"ov_weight_{n}_{o}"] = ov.weight.astype(np.float32)
                arrays[f"ov_levels_{n}_{o}"] = ov.levels.astype(np.float32)
                for s, c in enumerate(ov.carriers):
                    if isinstance(c, CarrierGroup) and c.variant is not None:
                        arrays[f"ov_variant_{n}_{o}_{s}"] = c.variant.astype(np.uint8)
        # what np.savez_compressed writes, with zlib's fastest level (np.load reads either)
        import zipfile
        from numpy.lib import format as npformat
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1, allowZip64=True) as zf:
            for name, a in arrays.items():
                with zf.open(name + ".npy", "w", force_zip64=True) as f:
                    npformat.write_array(f, np.asanyarray(a), allow_pickle=False)


def sibling(json_path, suffix):
    """Path of another file written next to `<base>_layout.json`, e.g. sibling(p, "_cells.npz")."""
    tail = "_layout.json"
    stem = json_path[:-len(tail)] if json_path.endswith(tail) else os.path.splitext(json_path)[0]
    return stem + suffix


def load_layout(json_path):
    """Rebuild a DiscLayout from the files written next to an ISO. Returns (layout, metadata)."""
    with open(json_path, encoding="utf-8") as f:
        meta = json.load(f)
    cells = np.load(sibling(json_path, "_cells.npz"))
    pictures = []
    def carrier(c, key):
        return CarrierGroup.from_json(c, cells[key] if c["has_variant_map"] else None) if isinstance(c, dict) else c

    for n, d in enumerate(meta["layout"]["pictures"]):
        carr = tuple(carrier(c, f"variant_{n}_{v}") for v, c in enumerate(d["carriers"]))
        overlays = [Overlay(od["view"], cells[f"ov_weight_{n}_{o}"],
                            tuple(carrier(c, f"ov_variant_{n}_{o}_{s}") for s, c in enumerate(od["carriers"])),
                            cells[f"ov_levels_{n}_{o}"], od.get("counts")) for o, od in enumerate(d.get("overlays", []))]
        # cells mode takes no turn counts (the layout file still lists one turn per view for it)
        turns = d.get("turn_counts") if d["interleave"] == "tracks" else None
        p = Picture(d["name"], tuple(d["center_mm"]), tuple(d["size_mm"]), [None] * len(carr),
                    carr, tuple(d["gains"]), d["cell_mm"], True, d["off_byte"], d["interleave"],
                    turns, overlays=overlays, tone=d.get("tone"), mask=cells[f"mask_{n}"] if f"mask_{n}" in cells else None,
                    stagger=int(d.get("stagger", 0)), track_stagger=int(d.get("track_stagger", 0)),
                    track_block_mm=float(d.get("track_block_mm", 0.1)))
        p.levels = cells[f"levels_{n}"]
        p.lit_cells = cells[f"lit_{n}"] if f"lit_{n}" in cells else None
        pictures.append(p)
    lay = meta["layout"]
    return DiscLayout(pictures, lay["off_byte"], lay["theta_ref"], [tuple(b) for b in lay.get("bridges", [])]), meta


# ---------------------------------------------------------------- ISO writer
def block_payload_centres():
    """Channel-bit index of every payload byte of an ECC block, relative to the block start: (16, 2048)."""
    return dc.payload_channel_center(np.arange(16)[:, None], np.arange(dc.PAYLOAD_BYTES)[None, :])


class BlockMapper:
    """Finds the stretches of an ECC block's payload that can lie inside a picture.

    A block covers 82 mm of track, a picture only a sector of the disc, so most bytes of most blocks
    are plain background; only the stretches returned by slices() need their position worked out."""

    def __init__(self, layout, spiral, margin_mm=0.1):
        self.layout, self.spiral = layout, spiral
        self.rel = block_payload_centres().reshape(-1)             # increasing along the track
        self.bit_mm = spiral.preset.channel_bit_nm * 1e-6
        self.block_mm = 16 * BITS_PER_SECTOR * self.bit_mm
        self.sectors = []
        for p in layout.pictures:
            r_min, r_max, phi_c, half = p.polar_span()
            # (a picture that reaches the hub has no innermost radius to take the margin's angle at: any does)
            self.sectors.append((layout.theta_ref + phi_c, min(np.pi, half + margin_mm / max(r_min, 1.0)),
                                 r_min - margin_mm, r_max + margin_mm))

    def slices(self, lba0):
        """[(start, stop), ...] into the 32768 payload bytes of the block at lba0, in track order."""
        s0 = int(lba0) * BITS_PER_SECTOR * self.bit_mm
        (r0, r1), (t0, t1) = self.spiral.locate(np.array([s0, s0 + self.block_mm]))
        out = []
        for centre, half, r_min, r_max in self.sectors:
            if r1 < r_min or r0 > r_max:
                continue
            lo = centre - half + 2 * np.pi * np.ceil((t0 - centre - half) / (2 * np.pi))   # first copy not behind t0
            while lo <= t1:                                # a wide sector can come round again within one block
                sa, sb = np.interp([lo, lo + 2 * half], self.spiral.theta_grid, self.spiral.L_grid)
                ia = int(np.searchsorted(self.rel, (sa - s0) / self.bit_mm - 64))
                ib = int(np.searchsorted(self.rel, (sb - s0) / self.bit_mm + 64))
                if ib > ia:
                    out.append((ia, ib))
                lo += 2 * np.pi
        # sectors of neighbouring pictures can overlap: give every byte once (the read-back counts per stretch)
        merged = []
        for ia, ib in sorted(out):
            if merged and ia <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], ib))
            else:
                merged.append((ia, ib))
        return merged

    def arcs(self, lba0, ia, ib):
        """Arc length (mm) of payload bytes ia..ib of the block at lba0."""
        return (np.int64(lba0) * BITS_PER_SECTOR + self.rel[ia:ib]) * self.bit_mm

    def block_bytes(self, lba0):
        """Scrambled-domain bytes (16, 2048) of the ECC block at lba0, or None if it is all background."""
        q = self.block_codes(lba0)
        return None if q is None else self.layout.finish_stream(q)

    def block_codes(self, lba0):
        """Codes (16, 2048) of the ECC block at lba0 before the strings are written out, or None."""
        sl = self.slices(lba0)
        if not sl:
            return None
        q = np.full(self.rel.size, self.layout.off_byte, dtype=self.layout.code_dtype if self.layout.groups else np.uint8)
        for ia, ib in sl:
            q[ia:ib] = self.layout.codes_at(*self.spiral.locate(self.arcs(lba0, ia, ib)))
        return q.reshape(16, dc.PAYLOAD_BYTES)


def block_codes(layout, spiral, lba0):
    """Codes (16, 2048) of the ECC block starting at lba0, every byte located individually."""
    arc = spiral.arc_at_channel_bit(np.int64(lba0) * BITS_PER_SECTOR + block_payload_centres())
    q = layout.codes_at(*spiral.locate(arc))
    return q if layout.groups else q.astype(np.uint8)


def block_bytes(layout, spiral, lba0):
    """Scrambled-domain bytes (16, 2048) of the ECC block starting at lba0, every byte located individually."""
    return layout.finish_stream(block_codes(layout, spiral, lba0))


def last_sector(layout, spiral, margin_mm=0.3):
    """First LBA after the recorded area: pictures plus a margin of background, on an ECC-block boundary."""
    lba = int(np.ceil(spiral.lba_at_radius(min(layout.outer_radius() + margin_mm, spiral.preset.outer_mm))))
    return min((lba + 15) // 16 * 16, spiral.preset.total_sectors // 16 * 16)


ISO_BATCH_BLOCKS = 64                 # ECC blocks per task of a worker process: 2 MiB of image


def per_cell_bytes(layout):
    """Bytes of the per-cell arrays a worker process gets with the layout (levels, variant maps, overlays)."""
    total = 0
    for p in layout.pictures:
        total += p.levels.nbytes if p.levels is not None else 0
        total += p.lit_cells.nbytes if p.lit_cells is not None else 0
        for c in p.all_carriers():
            if isinstance(c, CarrierGroup) and c.variant is not None:
                total += c.variant.nbytes
        for ov in p.overlays:
            total += ov.levels.nbytes + ov.weight.nbytes
    return total


def for_workers(layout):
    """The layout as worker processes need it: without the source images, which only build() looks at."""
    import copy
    slim = copy.copy(layout)
    slim.pictures = []
    for p in layout.pictures:
        q = copy.copy(p)
        q.views = [None] * p.n_views
        slim.pictures.append(q)
    return slim


def _plain_blocks(layout):
    """ISO bytes of an all-background ECC block, for each of the 16 scrambler masks."""
    return [np.tile(np.uint8(layout.off_byte) ^ dc.SCRAMBLER_MASKS[k], 16).tobytes() for k in range(16)]


def iso_batch(mapper, plain, first, stop):
    """ISO bytes of the ECC blocks first..stop-1 in one piece, their byte counts (256,) and how many of them
    go through a picture. The same steps as the loop in write_iso()."""
    layout, psn_offset = mapper.layout, mapper.spiral.preset.psn_offset
    counts = np.zeros(256, dtype=np.int64)
    busy = 0
    parts = []
    for b in range(first, stop):
        lba0 = b * 16
        k = ((lba0 + psn_offset) >> 4) & 0xF
        q = mapper.block_bytes(lba0)
        if q is None:
            parts.append(plain[k])
            counts[layout.off_byte] += 16 * dc.PAYLOAD_BYTES
        else:
            busy += 1
            counts += np.bincount(q.ravel(), minlength=256)
            parts.append((q ^ dc.SCRAMBLER_MASKS[k][None, :]).tobytes())
    return b"".join(parts), counts, busy


_WORKER = {}                          # in a worker process: the mapper and the background blocks


def _iso_worker_init(layout, spiral):
    _WORKER["mapper"] = BlockMapper(layout, spiral)
    _WORKER["plain"] = _plain_blocks(layout)


def _iso_worker_batch(span):
    return iso_batch(_WORKER["mapper"], _WORKER["plain"], *span)


def write_iso(path, layout, spiral, total_sectors=None, progress=None, jobs=1, gpu=None):
    """Write the image: user bytes = wanted byte XOR scrambler mask, ECC block by ECC block.

    jobs: 1 = this process alone; more = that many worker processes work out batches of blocks and this
    process writes them in order (0 = automatic, see parallel.py), and no more than fit into memory with a copy
    of the layout each. gpu: a gpu.GpuLayout of this layout (see gpu.py): this process alone, the codes of the
    bytes worked out on the graphics card. The file and the statistics are the same either way.
    Returns statistics {"sectors", "blocks", "blocks_with_picture", "byte_counts"} (and "gpu": true)."""
    from . import parallel
    preset = spiral.preset
    total = last_sector(layout, spiral) if total_sectors is None else total_sectors
    n_blocks = total // 16
    counts = np.zeros(256, dtype=np.int64)
    busy = 0
    if gpu is not None:
        plain = _plain_blocks(layout)
        with open(path, "wb") as f:
            for first, stop, blocks in gpu.batches(spiral, 0, n_blocks):
                for b in range(first, stop):
                    lba0 = b * 16
                    k = ((lba0 + preset.psn_offset) >> 4) & 0xF
                    q = blocks.get(b)
                    if q is None:
                        f.write(plain[k])
                        counts[layout.off_byte] += 16 * dc.PAYLOAD_BYTES
                    else:
                        busy += 1
                        counts += np.bincount(q.ravel(), minlength=256)
                        f.write((q ^ dc.SCRAMBLER_MASKS[k][None, :]).tobytes())
                if progress is not None:
                    progress(stop, n_blocks)
        return {"sectors": int(total), "blocks": int(n_blocks), "blocks_with_picture": int(busy),
                "byte_counts": {f"0x{v:02X}": int(c) for v, c in enumerate(counts) if c}, "gpu": True}
    jobs = parallel.resolve_jobs(jobs)
    if jobs > 1:
        jobs = parallel.jobs_for_memory(jobs, per_cell_bytes(layout))
    if jobs > 1:
        tasks = parallel.batches(n_blocks, ISO_BATCH_BLOCKS)
        with open(path, "wb") as f, parallel.worker_pool(jobs, _iso_worker_init, (for_workers(layout), spiral)) as pool:
            for (first, stop), (data, c, n) in zip(tasks, parallel.in_order(pool, _iso_worker_batch, tasks)):
                f.write(data)
                counts += c
                busy += n
                if progress is not None:
                    progress(stop, n_blocks)
    else:
        mapper = BlockMapper(layout, spiral)
        plain = _plain_blocks(layout)
        with open(path, "wb") as f:
            for b in range(n_blocks):
                lba0 = b * 16
                k = ((lba0 + preset.psn_offset) >> 4) & 0xF
                q = mapper.block_bytes(lba0)
                if q is None:
                    f.write(plain[k])
                    counts[layout.off_byte] += 16 * dc.PAYLOAD_BYTES
                else:
                    busy += 1
                    counts += np.bincount(q.ravel(), minlength=256)
                    f.write((q ^ dc.SCRAMBLER_MASKS[k][None, :]).tobytes())
                if progress is not None and b % 512 == 0:
                    progress(b, n_blocks)
    return {"sectors": int(total), "blocks": int(n_blocks), "blocks_with_picture": int(busy),
            "byte_counts": {f"0x{v:02X}": int(c) for v, c in enumerate(counts) if c}}


def read_block_bytes(iso_file, lba0, psn_offset=dc.DEFAULT_PSN_OFFSET):
    """Read one ECC block back from an open ISO: (user bytes as written, scrambled-domain bytes), both (16, 2048)."""
    iso_file.seek(int(lba0) * dc.PAYLOAD_BYTES)
    raw = np.frombuffer(iso_file.read(16 * dc.PAYLOAD_BYTES), dtype=np.uint8).reshape(16, dc.PAYLOAD_BYTES)
    return raw, raw ^ dc.scrambler_mask(int(lba0) + psn_offset)[None, :]


