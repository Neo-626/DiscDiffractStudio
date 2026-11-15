"""Spiral geometry: sector/byte index <-> radius and angle on the disc.

The pitch is not taken from the standard; as in DiscImageStudio it is *derived* from the
preset's inner/outer radius and total sector count so that the whole spiral has exactly
total_sectors x 38688 x channel_bit of length. An optional cubic pitch shape
p(r) = p0 (1 + c1 x + c2 x^2 + c3 x^3), x = (r - ri)/(ro - ri), is supported.
"""
from dataclasses import dataclass

import numpy as np

from . import BITS_PER_SECTOR, CHANNEL_BIT_NM


@dataclass
class DiscPreset:
    id: str
    inner_mm: float
    outer_mm: float
    total_sectors: int
    channel_bit_nm: float = CHANNEL_BIT_NM
    pitch_linear: float = 0.0
    pitch_quadratic: float = 0.0
    pitch_cubic: float = 0.0
    psn_offset: int = 0x30000


PRESETS = {
    # ISO/IEC 16448 nominal single layer 12 cm disc (use when the media is unknown)
    "dvd-5-120mm": DiscPreset("dvd-5-120mm", 24.0, 58.0, 2_295_104),
    # A disc calibrated with DiscImageStudio (coarse/boundary/fine stages, preset named "2" in
    # %LOCALAPPDATA%\DiscImageStudio\disc-presets.json; same radii as Verbatim AZO 43533).
    # DiscImageStudio maps images with startAngleDegrees=0, clockwise=true on this preset.
    "dis-user-2": DiscPreset("dis-user-2", 23.99146239523856, 57.96489831568041, 2_297_888,
                             pitch_linear=-1.8080560875009688e-05, pitch_quadratic=2.0710286908832233e-05,
                             pitch_cubic=-1.4729269409594913e-05),
    # A later calibration (DiscImageStudio user preset "标定2", id user-dvd-20261109-063246-597c).
    # Its inner radius is only 69 nm larger than dis-user-2's, but that
    # changes the length of every turn: by radius 43 mm the two disagree by 14.5 mm along the track, so a
    # picture laid out with the wrong one comes out rotated and sheared. Use the calibration that belongs to
    # the discs actually being burned; "auto" (see resolve_preset) takes the newest one DiscImageStudio has.
    "dis-user-biaoding2": DiscPreset("dis-user-biaoding2", 23.991531619344556, 57.96498503049657, 2_297_888,
                                     pitch_linear=-3.5014145371817896e-05, pitch_quadratic=4.087772214354072e-05,
                                     pitch_cubic=-1.5829613261263454e-05),
    "dis-user-jing1": DiscPreset("dis-user-jing1", 23.991458331980937, 57.964896972786704, 2_297_888,
                                 pitch_linear=-2.9828650215000958e-05, pitch_quadratic=4.587595413198826e-05,
                                 pitch_cubic=-3.058039705176336e-05),
    # Verbatim DVD-R AZO (MID 43533), measured by the DiscImageStudio project
    "verbatim-dvd-r-azo-43533": DiscPreset("verbatim-dvd-r-azo-43533", 23.991460627731737, 57.964893657925366,
                                           2_297_888, pitch_linear=-3.9256854319227684e-05,
                                           pitch_quadratic=6.964795915429256e-05, pitch_cubic=-4.670918950137523e-05),
    "verbatim-dvd-plus-r-azo-43498": DiscPreset("verbatim-dvd-plus-r-azo-43498", 23.954070288547207,
                                                57.981456053451275, 2_295_104, pitch_linear=-1.1055153059816393e-05,
                                                pitch_quadratic=-1.7233535436312236e-06, pitch_cubic=5.55123860136712e-06),
    "ritek-dvd-r-e-series": DiscPreset("ritek-dvd-r-e-series", 24.063109184084034, 58.23373375457525, 2_298_496,
                                       pitch_linear=-3.2229430281730407e-06, pitch_quadratic=1.0507210681810583e-05,
                                       pitch_cubic=-8.562064227346657e-06),
}


def load_dis_user_presets(path=None):
    """Read DiscImageStudio's user preset file and return {id: DiscPreset, displayName: DiscPreset}.

    Default path: %LOCALAPPDATA%\\DiscImageStudio\\disc-presets.json. Only DVD presets are used.
    """
    import json
    import os
    if path is None:
        base = os.environ.get("LOCALAPPDATA")
        if not base:
            return {}
        path = os.path.join(base, "DiscImageStudio", "disc-presets.json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    out = {}
    for p in data.get("dvdPresets", []):
        preset = DiscPreset(p["id"], float(p["innerRadiusMm"]), float(p["outerRadiusMm"]), int(p["totalSectors"]),
                            float(p.get("channelBitLengthNm", CHANNEL_BIT_NM)),
                            float(p.get("pitchLinear", 0.0)), float(p.get("pitchQuadratic", 0.0)),
                            float(p.get("pitchCubic", 0.0)))
        out[p["id"]] = preset
        if p.get("displayName"):
            out.setdefault(p["displayName"], preset)
    return out


def load_discproj(path):
    """The calibration stored in a DiscImageStudio project file (*.discproj, JSON with a "geometry" object)."""
    import json
    import os
    with open(path, encoding="utf-8-sig") as f:
        d = json.load(f)
    if d.get("discFamily", "dvd") != "dvd":
        raise ValueError(f"{path}: not a DVD project (discFamily = {d.get('discFamily')!r})")
    g = d["geometry"]
    name = d.get("name") or os.path.splitext(os.path.basename(path))[0]
    return DiscPreset("discproj:" + name, float(g["innerRadiusMm"]), float(g["outerRadiusMm"]), int(g["sectors"]),
                      float(g.get("channelBitLengthNm", CHANNEL_BIT_NM)), float(g.get("pitchLinear", 0.0)),
                      float(g.get("pitchQuadratic", 0.0)), float(g.get("pitchCubic", 0.0)))


def latest_dis_user_preset(path=None):
    """The newest calibration in DiscImageStudio's user presets, or None.

    Calibrations made in DiscImageStudio get ids like user-dvd-20261109-063246-597c; the generic
    "user-custom-dvd" entry (nominal 24 / 58 mm) is not a calibration and is ignored."""
    import re
    best = None
    for preset in load_dis_user_presets(path).values():
        m = re.fullmatch(r"user-dvd-(\d{8})-(\d{6})-\w+", preset.id)
        if m and (best is None or m.groups() > best[0]):
            best = (m.groups(), preset)
    return None if best is None else best[1]


def resolve_preset(name):
    """A DiscImageStudio project file (*.discproj), a built-in preset id, an id / display name from
    DiscImageStudio's user presets, or "auto".

    "auto" is the newest calibration in DiscImageStudio's user presets. It never falls back to a built-in
    preset: a stale calibration does not fail, it silently shears the picture."""
    if name.lower().endswith(".discproj"):
        return load_discproj(name)
    if name == "auto":
        preset = latest_dis_user_preset()
        if preset is None:
            raise KeyError("no calibration found in DiscImageStudio's user presets; name a preset explicitly "
                           f"(built-in: {sorted(PRESETS)})")
        return preset
    if name in PRESETS:
        return PRESETS[name]
    user = load_dis_user_presets()
    if name in user:
        return user[name]
    raise KeyError(f"unknown preset {name!r}; built-in: {sorted(PRESETS)}; DIS user presets: {sorted(user)}")


def preset_to_meta(preset):
    """Everything needed to rebuild the spiral, for layout files."""
    return {"id": preset.id, "inner_mm": preset.inner_mm, "outer_mm": preset.outer_mm,
            "total_sectors": preset.total_sectors, "channel_bit_nm": preset.channel_bit_nm,
            "pitch_linear": preset.pitch_linear, "pitch_quadratic": preset.pitch_quadratic,
            "pitch_cubic": preset.pitch_cubic, "psn_offset": preset.psn_offset}


def preset_from_meta(meta):
    """The calibration a layout was made with: from the numbers stored in the layout file when present
    (so that later changes to preset files cannot alter it), otherwise by name."""
    g = meta.get("geometry")
    if g:
        return DiscPreset(g["id"], g["inner_mm"], g["outer_mm"], g["total_sectors"], g["channel_bit_nm"],
                          g["pitch_linear"], g["pitch_quadratic"], g["pitch_cubic"], g["psn_offset"])
    return resolve_preset(meta["preset"])


class Spiral:
    def __init__(self, preset: DiscPreset, grid=20001):
        self.preset = preset
        self.sector_mm = BITS_PER_SECTOR * preset.channel_bit_nm * 1e-6
        self.track_mm = preset.total_sectors * self.sector_mm
        ri, ro = preset.inner_mm, preset.outer_mm
        self.r_grid = np.linspace(ri, ro, grid)
        x = (self.r_grid - ri) / (ro - ri)
        shape = 1 + x * (preset.pitch_linear + x * (preset.pitch_quadratic + x * preset.pitch_cubic))
        # thin-spiral length integral: L = ∫ 2π r / p(r) dr ; solve p0 so that L = track_mm
        thin = np.concatenate([[0.0], np.cumsum(0.5 * (self.r_grid[1:] / shape[1:] + self.r_grid[:-1] / shape[:-1])
                                                * np.diff(self.r_grid))])
        p0 = 2 * np.pi * thin[-1] / self.track_mm
        for _ in range(3):   # include the sqrt(1 + (p/2πr)^2) correction, negligible but cheap
            integrand = (2 * np.pi * self.r_grid / (p0 * shape)) * np.sqrt(1 + (p0 * shape / (2 * np.pi * self.r_grid)) ** 2)
            L = np.concatenate([[0.0], np.cumsum(0.5 * (integrand[1:] + integrand[:-1]) * np.diff(self.r_grid))])
            p0 *= L[-1] / self.track_mm
        self.p0_mm = p0
        self.pitch_mm = p0 * shape                      # local pitch along the grid
        self.L_grid = L * (self.track_mm / L[-1])
        ang = 2 * np.pi / self.pitch_mm                 # dθ/dr
        self.theta_grid = np.concatenate([[0.0], np.cumsum(0.5 * (ang[1:] + ang[:-1]) * np.diff(self.r_grid))])

    # arc length helpers ------------------------------------------------------
    def radius_at_arc(self, L_mm):
        return np.interp(L_mm, self.L_grid, self.r_grid)

    def arc_at_radius(self, r_mm):
        return np.interp(r_mm, self.r_grid, self.L_grid)

    def angle_at_arc(self, L_mm):
        """Unwrapped spiral angle in radians (0 at the inner radius)."""
        return np.interp(L_mm, self.L_grid, self.theta_grid)

    def locate(self, arc_mm):
        """Radius (mm) and unwrapped spiral angle (rad) at an arc length, good to a few nm.

        radius_at_arc / angle_at_arc interpolate linearly in arc length. With the default grid one
        interval covers more than two turns, which puts the angle off by up to ~3 um along the track:
        harmless for rings, too coarse for cells of a few tens of um. Here every interval is treated
        as a constant-pitch spiral, for which r^2 is linear in arc length and the angle is linear in
        r, so the only error left is the pitch change inside one interval (below 1e-8 relative).
        """
        L = np.asarray(arc_mm, dtype=np.float64)
        i = np.clip(np.searchsorted(self.L_grid, L, side="right") - 1, 0, self.r_grid.size - 2)
        r0, r1 = self.r_grid[i], self.r_grid[i + 1]
        L0 = self.L_grid[i]
        frac = (L - L0) / (self.L_grid[i + 1] - L0)
        r = np.sqrt(r0 * r0 + frac * (r1 * r1 - r0 * r0))
        t0 = self.theta_grid[i]
        theta = t0 + (self.theta_grid[i + 1] - t0) * (r - r0) / (r1 - r0)
        return r, theta

    def pitch_at_radius(self, r_mm):
        return np.interp(r_mm, self.r_grid, self.pitch_mm)

    # sector helpers ----------------------------------------------------------
    def lba_at_radius(self, r_mm):
        return self.arc_at_radius(r_mm) / self.sector_mm

    def radius_at_lba(self, lba):
        return self.radius_at_arc(np.asarray(lba, dtype=float) * self.sector_mm)

    def arc_at_channel_bit(self, bit_index):
        return np.asarray(bit_index, dtype=float) * self.preset.channel_bit_nm * 1e-6

    def turns_per_sector_at_radius(self, r_mm):
        return self.sector_mm / (2 * np.pi * r_mm)
