"""What an eye sees: which wavelength every cell sends toward it, and how bright.

Model (scalar, thin grating). A stretch of track with along-track period P sends wavelength lambda
from the lamp to the eye when (l + e) . t = lambda / P, with l and e the unit vectors from that spot
to the lamp and to the eye and t the track direction. Across tracks the pattern phase is as good as
random (a turn is not a whole number of periods long and grows by 34.79 channel bits per turn), so
the light fans out in the radial direction and only the along-track component matters.

u = (l + e) . t is the single number that decides what a cell looks like. For a small lamp and an
eye both far away compared with the disc,

    u = (R_s / D_eff) * sin(psi),      1 / D_eff = 1 / D_eye + 1 / D_lamp

where R_s is the distance from the hub to the lamp's mirror image in the disc and psi the angle at
the hub between the cell and that image. So u is constant along a radius, and flattest where psi is
90 degrees: a picture at 12 o'clock is most uniform when the mirror image sits level with the hub.

Brightness of a line of amplitude a and period P under a lamp with spectrum S: a^2 * P * S(P u)
(the factor P is the bandwidth collected per unit of angular acceptance). Bytes we do not control
(sector header, EDC, PI/PO parity, SYNC: 15 % of the channel) are treated as random data and add a
broadband haze; `random_data_psd` gets its spectrum from the channel model.
"""
from dataclasses import dataclass

import numpy as np

from . import CHANNEL_BIT_NM
from . import dvd_chain as dc
from .carriers import line_spectrum

T_UM = CHANNEL_BIT_NM * 1e-3
PAYLOAD_SHARE = 2048 / 2418          # user bytes per sector over code-word slots per sector (26 x 93)
LAMBDA_NM = np.arange(380.0, 781.0, 2.0)
_trapz = getattr(np, "trapezoid", None) or np.trapz


# ---------------------------------------------------------------- colour
def cmf_xyz(lam_nm):
    """CIE 1931 2-degree colour matching functions, multi-lobe fit of Wyman, Sloan & Shirley (2013)."""
    lam = np.asarray(lam_nm, dtype=np.float64)

    def lobe(mu, s1, s2):
        t = (lam - mu) / np.where(lam < mu, s1, s2)
        return np.exp(-0.5 * t * t)

    x = 1.056 * lobe(599.8, 37.9, 31.0) + 0.362 * lobe(442.0, 16.0, 26.7) - 0.065 * lobe(501.1, 20.4, 26.2)
    y = 0.821 * lobe(568.8, 46.9, 40.5) + 0.286 * lobe(530.9, 16.3, 31.1)
    z = 1.217 * lobe(437.0, 11.8, 36.0) + 0.681 * lobe(459.0, 26.0, 13.8)
    return np.stack([x, y, z], axis=-1)


def lamp_spectrum(kind, lam_nm=LAMBDA_NM):
    """Relative spectral power. 'led': white LED (blue pump + phosphor); 'flat'; 'halogen': 2900 K."""
    lam = np.asarray(lam_nm, dtype=np.float64)
    if kind == "flat":
        return np.ones_like(lam)
    if kind == "led":
        blue = np.exp(-0.5 * ((lam - 452.0) / 9.5) ** 2)
        phosphor = np.exp(-0.5 * ((lam - 560.0) / np.where(lam < 560.0, 42.0, 68.0)) ** 2)
        return 0.75 * blue + phosphor
    if kind == "halogen":
        x = 1.4388e7 / (lam * 2900.0)
        b = lam ** -5.0 / np.expm1(x)
        return b / b[np.argmin(np.abs(lam - 560.0))]
    raise ValueError(f"unknown lamp {kind!r}")


_XYZ_TO_RGB = np.array([[3.2406, -1.5372, -0.4986], [-0.9689, 1.8758, 0.0415], [0.0557, -0.2040, 1.0570]])


def xyz_to_srgb8(xyz, white_y):
    """Linear XYZ -> 8-bit sRGB. Out-of-gamut colours (pure spectral light) are pulled toward grey of the
    same luminance instead of being clipped channel by channel."""
    rgb = (np.asarray(xyz, dtype=np.float64) / white_y) @ _XYZ_TO_RGB.T
    lum = (np.asarray(xyz)[..., 1] / white_y)[..., None]
    low = rgb.min(axis=-1, keepdims=True)
    t = np.where(low < 0, lum / np.maximum(lum - low, 1e-12), 1.0)
    rgb = np.clip(lum + (rgb - lum) * t, 0.0, None)
    high = rgb.max(axis=-1, keepdims=True)
    rgb = np.where(high > 1.0, rgb / np.maximum(high, 1e-12), rgb)
    rgb = np.where(rgb <= 0.0031308, rgb * 12.92, 1.055 * np.clip(rgb, 0, None) ** (1 / 2.4) - 0.055)
    return (np.clip(rgb, 0, 1) * 255 + 0.5).astype(np.uint8)


# ---------------------------------------------------------------- spectra of what is on the disc
_PSD_CACHE = {}
# The desktop program keeps random_data_psd in a file (PSD_FILE): it is 0.3-0.7 s of pure Python that holds up the
# window at the first preview of every run. The numbers are fixed (fixed seed); PSD_VERSION goes up if the channel
# code that makes them ever changes.
PSD_FILE = None
PSD_VERSION = 1


def random_data_psd(blocks=2, seg=4096, seed=20261109):
    """Two-sided power density of the channel waveform for random user data: (cycles per bit, density).

    Density is per cycle/bit, levels are +-1, so the integral over 0..0.5 is close to 0.5."""
    key = (blocks, seg, seed)
    if key not in _PSD_CACHE:
        stamp = np.array([PSD_VERSION, blocks, seg, seed], dtype=np.int64)
        if PSD_FILE:
            try:                                           # any damage to the file only means working it out again
                with np.load(PSD_FILE) as z:
                    f, psd = z["f"].copy(), z["psd"].copy()
                    if np.array_equal(z["key"], stamp) and f.shape == psd.shape == (seg // 2 + 1,) \
                            and np.all(np.isfinite(psd)):
                        _PSD_CACHE[key] = (f, psd)
                        return _PSD_CACHE[key]
            except Exception:
                pass
        from .efmplus import encode_recording_frames
        rng = np.random.default_rng(seed)
        win = np.hanning(seg)
        acc, n = np.zeros(seg // 2 + 1), 0
        for b in range(blocks):
            lba0 = 480_000 + 16 * b
            frames = dc.build_recording_frames(rng.integers(0, 256, size=(16, 2048), dtype=np.uint8),
                                               lba0 + dc.DEFAULT_PSN_OFFSET)
            x = encode_recording_frames(frames)[0].astype(np.float64) * 2 - 1
            for s in range(0, x.size - seg + 1, seg // 2):
                acc += np.abs(np.fft.rfft(x[s:s + seg] * win)) ** 2
                n += 1
        _PSD_CACHE[key] = (np.fft.rfftfreq(seg), acc / n / np.sum(win ** 2))
        if PSD_FILE:
            import os
            tmp = f"{PSD_FILE}.{os.getpid()}.tmp.npz"
            try:
                np.savez(tmp, key=stamp, f=_PSD_CACHE[key][0], psd=_PSD_CACHE[key][1])
                os.replace(tmp, PSD_FILE)
            except OSError:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
    return _PSD_CACHE[key]


def carrier_key(carrier):
    """Key of a carrier in Response's tables: the byte value, or the nominal period of a string carrier."""
    return f"{carrier.period_bits:.6f}T" if hasattr(carrier, "strings") else int(carrier)


def stretched(carrier, u, j=None, i=None):
    """u as the carrier sees it in cells (j, i): a variant whose period is longer by a factor s shows at u
    what the nominal period shows at s * u. Single bytes and carriers without a variant map: u itself."""
    s = carrier.stretch() if hasattr(carrier, "strings") else None
    return u if s is None else u * s[j, i]


class Response:
    """XYZ per unit area as a function of u for every carrier in use.

    carriers: byte values (exact line spectrum of the repeated byte) and strings.CarrierGroup objects (the
    lines of the nominal 91-byte string). delta: total angular acceptance (lamp radius / lamp distance +
    pupil radius / eye distance); the tables are averaged over u +- delta."""

    def __init__(self, carriers, lamp="led", delta=0.01, coverage=PAYLOAD_SHARE, u_max=1.4, n=2801):
        self.u = np.linspace(0.0, u_max, n)
        self.lamp, self.delta, self.coverage = lamp, delta, coverage
        spec = lamp_spectrum(lamp)
        weight = spec[:, None] * cmf_xyz(LAMBDA_NM)                      # (n_lambda, 3)
        self.white = _trapz(weight, LAMBDA_NM * 1e-3, axis=0)             # the lamp itself, for reference
        f, psd = random_data_psd()
        lam_um = LAMBDA_NM * 1e-3
        s2 = np.interp(self.u[:, None] * T_UM / lam_um[None, :], f, psd, right=0.0) * T_UM
        self.haze = _trapz(s2[:, :, None] * weight[None] / lam_um[None, :, None], lam_um, axis=1)
        self.lines, self.table = {}, {}
        todo = {carrier_key(c): c for c in carriers}
        for key in sorted(todo, key=str):
            ln = todo[key].lines if hasattr(todo[key], "strings") else line_spectrum([key])
            self.lines[key] = ln
            xyz = np.zeros((n, 3))
            for period_bits, amp in ln:
                P = period_bits * T_UM
                lam = P * self.u * 1e3
                for c in range(3):
                    xyz[:, c] += amp * amp * P * np.interp(lam, LAMBDA_NM, weight[:, c], left=0.0, right=0.0)
            self.table[key] = self._smooth(coverage * xyz + (1 - coverage) * self.haze)
        self.haze_only = self._smooth(self.haze)

    def _smooth(self, t):
        k = int(round(self.delta / (self.u[1] - self.u[0])))
        if k < 1:
            return t
        kern = np.ones(2 * k + 1) / (2 * k + 1)
        pad = np.pad(t, ((k, k), (0, 0)), mode="edge")
        return np.stack([np.convolve(pad[:, c], kern, mode="valid") for c in range(3)], axis=1)

    def xyz(self, carrier, u):
        t = self.table[carrier_key(carrier)]
        a = np.abs(np.asarray(u, dtype=np.float64))
        return np.stack([np.interp(a, self.u, t[:, c]) for c in range(3)], axis=-1)

    def luminance(self, carrier, u):
        return np.interp(np.abs(np.asarray(u, dtype=np.float64)), self.u, self.table[carrier_key(carrier)][:, 1])

    def signal_xyz(self, carrier, u):
        """XYZ of the carrier's own lines alone at u (the haze of the uncontrolled bytes taken out)."""
        return self.xyz(carrier, u) - (1 - self.coverage) * np.stack(
            [np.interp(np.abs(np.asarray(u, dtype=np.float64)), self.u, self.haze_only[:, c]) for c in range(3)], axis=-1)

    def peak_luminance(self, carrier):
        return float(self.table[carrier_key(carrier)][:, 1].max())

    def best_u(self, carrier):
        return float(self.u[int(np.argmax(self.table[carrier_key(carrier)][:, 1]))])


# ---------------------------------------------------------------- geometry
def tangential_u(X, Y, eye, lamp):
    """u = (l + e) . t at canvas points, for an eye and a point lamp given as (x, y, z) in mm, z > 0 above the disc.
    X, Y numpy, or cupy (the same steps on the graphics card)."""
    if type(X).__module__.startswith("cupy"):
        import cupy as xp
    else:
        xp = np
    X = xp.asarray(X, dtype=xp.float64)
    Y = xp.asarray(Y, dtype=xp.float64)
    r = xp.hypot(X, Y)
    g = xp.zeros(X.shape + (2,))
    for q in (eye, lamp):
        qx, qy, dz = (q[0], q[1], q[2]) if xp is np else (float(q[0]), float(q[1]), float(q[2]))
        dx, dy = qx - X, qy - Y
        n = xp.sqrt(dx * dx + dy * dy + dz * dz)
        g[..., 0] += dx / n
        g[..., 1] += dy / n
    return (g[..., 0] * Y - g[..., 1] * X) / r


@dataclass
class Pose:
    """Where the eyes and the lamp are, in canvas coordinates (mm, hub at the origin, z toward the viewer)."""
    eye_left: np.ndarray
    eye_right: np.ndarray
    lamp: np.ndarray

    def turned(self, turn_deg=0.0, tilt_deg=0.0):
        """The same viewer and lamp after the disc is turned about its vertical axis (positive: right edge
        toward the viewer) and tilted about its horizontal axis (positive: top edge away from the viewer)."""
        a, t = np.radians(turn_deg), np.radians(tilt_deg)
        ry = np.array([[np.cos(a), 0, np.sin(a)], [0, 1, 0], [-np.sin(a), 0, np.cos(a)]])
        rx = np.array([[1, 0, 0], [0, np.cos(t), -np.sin(t)], [0, np.sin(t), np.cos(t)]])
        m = rx @ ry
        return Pose(m @ self.eye_left, m @ self.eye_right, m @ self.lamp)

    def shifted(self, dx_mm=0.0, dy_mm=0.0, dz_mm=0.0):
        """Head moved (lamp stays)."""
        d = np.array([dx_mm, dy_mm, dz_mm])
        return Pose(self.eye_left + d, self.eye_right + d, self.lamp)

    def eyes(self):
        return {"L": self.eye_left, "R": self.eye_right}

    def mirror_point(self, eye="C"):
        """Where this eye sees the lamp's mirror image on the disc plane."""
        e = {"L": self.eye_left, "R": self.eye_right, "C": (self.eye_left + self.eye_right) / 2}[eye]
        s = self.lamp
        k = e[2] / (e[2] + s[2])
        return e[:2] + (s[:2] - e[:2]) * k


def quarter_turned(pose, k):
    """The pose in canvas coordinates after the disc is turned k quarter turns clockwise in its own plane:
    seen from the disc, the viewer and the lamp go k quarter turns counter-clockwise about the hub."""
    def turn(v):
        x, y, z = v
        for _ in range(k % 4):
            x, y = -y, x
        return np.array([x, y, z])

    return pose if k % 4 == 0 else Pose(turn(pose.eye_left), turn(pose.eye_right), turn(pose.lamp))


def plane_turned(pose, deg):
    """quarter_turned() for any angle: the disc turned deg clockwise in its own plane, so that seen from the
    disc the viewer and the lamp go deg counter-clockwise about the hub. Quarter turns go through
    quarter_turned(), exactly."""
    q = deg / 90.0
    if abs(q - round(q)) < 1e-9:
        return quarter_turned(pose, int(round(q)))
    a = np.radians(deg)
    m = np.array([[np.cos(a), -np.sin(a), 0.0], [np.sin(a), np.cos(a), 0.0], [0.0, 0.0, 1.0]])
    return Pose(m @ pose.eye_left, m @ pose.eye_right, m @ pose.lamp)


def facing_pose(target_xy, u_cyclopean, eye_distance=500.0, eye_sep=65.0, lamp_distance=1000.0, lamp_side="right"):
    """Viewer squarely in front of the hub, lamp off to one side, placed so that the mean of the two eyes'
    |u| at `target_xy` equals `u_cyclopean`.

    lamp_side "right": lamp at hub height to the right of the line of sight, for pictures at 12 and 6 o'clock
    (tracks run left-right there: the eyes get different u, turning the disc about its vertical axis changes u).
    lamp_side "top": lamp straight above the line of sight, for pictures at 3 and 9 o'clock (tracks run up-down:
    both eyes get the same u, tilting the disc about its horizontal axis changes u)."""
    c = np.array([0.0, 0.0, eye_distance])
    half = np.array([eye_sep / 2, 0.0, 0.0])

    def lamp_at(a):
        if lamp_side == "right":
            return lamp_distance * np.array([np.sin(a), 0.0, np.cos(a)])
        if lamp_side == "top":
            return lamp_distance * np.array([0.0, np.sin(a), np.cos(a)])
        raise ValueError("lamp_side is 'right' or 'top'")

    def miss(a):
        lamp = lamp_at(a)
        u = 0.5 * (tangential_u(target_xy[0], target_xy[1], c - half, lamp)
                   + tangential_u(target_xy[0], target_xy[1], c + half, lamp))
        return abs(float(u)) - u_cyclopean

    lo, hi = 0.0, np.radians(85.0)
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if miss(mid) < 0 else (lo, mid)
    return Pose(c - half, c + half, lamp_at(0.5 * (lo + hi)))


# ---------------------------------------------------------------- rendering and figures of merit
def render_eye(layout, response, eye, lamp, region, step_mm=0.05, blur_mm=0.06):
    """Linear XYZ image (row 0 = top) of the canvas rectangle region = (x0, x1, y0, y1) as one eye sees it.

    blur_mm: Gaussian sigma on the disc; 0.06 mm is 1 arc minute FWHM at 50 cm."""
    x0, x1, y0, y1 = region
    nx, ny = int(round((x1 - x0) / step_mm)), int(round((y1 - y0) / step_mm))
    X, Y = np.meshgrid(x0 + (np.arange(nx) + 0.5) * step_mm, y1 - (np.arange(ny) + 0.5) * step_mm)
    return render_grid(layout, response, eye, lamp, X, Y, step_mm, blur_mm)


def render_grid(layout, response, eye, lamp, X, Y, step_mm, blur_mm=0.06):
    """render_eye() on any square grid of canvas points X, Y (2-D, neighbours step_mm apart), e.g. one turned
    with a picture so that the image comes out upright."""
    from scipy.ndimage import gaussian_filter
    u = tangential_u(X, Y, eye, lamp)
    xyz = response.xyz(layout.off_byte, u)
    for p in layout.pictures:
        j, i, inside = p.cell_index(X, Y)
        if not inside.any():
            continue
        jj, ii = j[inside], i[inside]
        shares = p.area_shares()                           # worked out once per picture, not once per view
        parts = [(shares[v, jj, ii], p.carriers[v]) for v in range(p.n_views)]
        for o, ov in enumerate(getattr(p, "overlays", [])):
            sh = p.overlay_shares(o)
            parts += [(sh[s, jj, ii], c) for s, c in enumerate(ov.carriers)]
        acc = (1.0 - sum(sh for sh, _ in parts))[:, None] * response.xyz(p.off_byte, u[inside])
        for sh, c in parts:
            acc += sh[:, None] * response.xyz(c, stretched(c, u[inside], jj, ii))
        xyz[inside] = acc
    if blur_mm > 0:
        for c in range(3):
            xyz[..., c] = gaussian_filter(xyz[..., c], blur_mm / step_mm, mode="nearest")
    return xyz


def picture_metrics(picture, response, pose):
    """Per eye: how bright the eye's own view is over the picture, and how much of the other view and of
    the OFF filler it sees. Independent of the picture content.

    own:   luminance of a lit own-view cell relative to that carrier's peak (min / median over the picture)
    ghost: (other view lit - OFF) / (own view lit - OFF), the value of largest size over the picture: how
           much of the wrong picture shows. Negative means it shows as a negative (lit cells darker than OFF)
    black: luminance of an all-OFF area relative to an area with every own-view cell lit, worst point"""
    X, Y = picture.cell_centres()
    X, Y = X[::8, ::8], Y[::8, ::8]
    n = picture.n_views
    out = {}
    for v, (name, eye) in enumerate(pose.eyes().items()):
        if v >= n:
            break
        u = tangential_u(X, Y, eye, pose.lamp)
        own = response.luminance(picture.carriers[v], u)
        off = response.luminance(picture.off_byte, u)
        others = [response.luminance(picture.carriers[w], u) for w in range(n) if w != v]
        other = np.max(others, axis=0) if others else off
        signal = np.maximum(own - off, 1e-12)
        white = (own + (n - 1) * off) / n
        peak = response.peak_luminance(picture.carriers[v])
        lam = response.lines[carrier_key(picture.carriers[v])][0][0] * T_UM * np.abs(u) * 1e3
        ghost = (other - off) / signal
        out[name] = {"own_min": float(own.min() / peak), "own_median": float(np.median(own) / peak),
                     "ghost_max": float(ghost.flat[np.argmax(np.abs(ghost))]) if others else 0.0,
                     "black_max": float(np.max(off / white)),
                     "colour_nm": [float(lam.min()), float(lam.max())],
                     "u_centre": float(u[u.shape[0] // 2, u.shape[1] // 2])}
    return out


def is_good(metrics, own_min=0.25, ghost_max=0.10, black_max=0.20):
    return all(m["own_min"] >= own_min and abs(m["ghost_max"]) <= ghost_max and m["black_max"] <= black_max
               for m in metrics.values())
