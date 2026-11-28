"""Picture adjustments, like a photo editor's: exposure and colour, a tone curve, hue / saturation / lightness per
colour.

An adjustment is a dict; every key is optional and 0 (or absent) does nothing:

  exposure      -4 .. 4 EV, in linear light
  contrast, highlights, shadows, whites, blacks       -100 .. 100, on the luminance (colour ratios kept)
  temperature, tint                                    -100 .. 100, white balance in linear light
  vibrance, saturation                                 -100 .. 100, chroma in OKLCh (lightness kept)
  curve         a point curve on every sRGB channel: [[x, y], ...] with 0 <= x, y <= 1, or "linear" | "medium" | "strong"
  hsl           {band: {"hue": .., "saturation": .., "luminance": ..}} for the bands red, orange, yellow, green, aqua,
                blue, purple, magenta (-100 .. 100; hue 100 turns that colour 30 degrees on in OKLCh)

Two layers are applied one after the other: the project's (every object) first, then the object's own.

The grey presets write luminance, so of the colour controls only what changes lightness shows on the disc (as in
a black-and-white mix: the luminance of a colour band); saturation and hue work at constant OKLab lightness and
leave the grey nearly as it was. Every tone step is a monotone look-up table, so light and dark never swap.
An object without adjustments never comes here: its bytes are the same as without this module.
"""
import numpy as np

from .multiview import linear_to_srgb, srgb_to_linear, xp_of

LUMA = np.array([0.2126, 0.7152, 0.0722])
TONE_KEYS = ("contrast", "highlights", "shadows", "whites", "blacks")
COLOUR_KEYS = ("temperature", "tint", "vibrance", "saturation")
BASIC_KEYS = ("exposure",) + TONE_KEYS + COLOUR_KEYS
BANDS = ("red", "orange", "yellow", "green", "aqua", "blue", "purple", "magenta")
BAND_NAMES = {"red": "红", "orange": "橙", "yellow": "黄", "green": "绿", "aqua": "青", "blue": "蓝", "purple": "紫", "magenta": "洋红"}
HSL_KEYS = ("hue", "saturation", "luminance")
CURVES = {"linear": [[0.0, 0.0], [1.0, 1.0]],
          "medium": [[0.0, 0.0], [0.25, 0.21], [0.75, 0.79], [1.0, 1.0]],
          "strong": [[0.0, 0.0], [0.25, 0.16], [0.75, 0.84], [1.0, 1.0]]}
GAMMA = 2.2                     # the tone controls work on luminance ** (1 / GAMMA), roughly how bright it looks
HUE_TURN_DEG = 30.0             # hue +100 in a band turns it this far
CHROMA_GATE = 0.06              # OKLCh chroma at which a pixel counts fully as having a colour (greys stay put)


class AdjustError(ValueError):
    """An adjustment that cannot be applied."""


# ---------------------------------------------------------------- checking
def _number(name, v, lo, hi):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise AdjustError(f"调色 {name}：{v!r} 不是数") from None
    if not np.isfinite(x) or not lo <= x <= hi:
        raise AdjustError(f"调色 {name}：{x:g} 不在 {lo:g} 到 {hi:g} 之间")
    return x


def normalise(adj):
    """A checked copy with the do-nothing entries left out; None when nothing is left."""
    if adj is None:
        return None
    if not isinstance(adj, dict):
        raise AdjustError("调色要写成 {\"exposure\": ..., ...}")
    out = {}
    for k, v in adj.items():
        if k == "exposure":
            x = _number(k, v, -4.0, 4.0)
        elif k in TONE_KEYS + COLOUR_KEYS:
            x = _number(k, v, -100.0, 100.0)
        elif k == "curve":
            pts = curve_points(v)
            if pts != CURVES["linear"]:
                out[k] = v if isinstance(v, str) else pts
            continue
        elif k == "hsl":
            if not isinstance(v, dict):
                raise AdjustError("调色 hsl 要写成 {\"red\": {\"hue\": .., ...}, ...}")
            bands = {}
            for band, d in v.items():
                if band not in BANDS or not isinstance(d, dict):
                    raise AdjustError(f"调色 hsl：不认识的颜色 {band!r}，能用的是 {'、'.join(BANDS)}")
                vals = {}
                for kk, vv in d.items():
                    if kk not in HSL_KEYS:
                        raise AdjustError(f"调色 hsl.{band}：不认识的 {kk!r}，能用的是 hue、saturation、luminance")
                    x = _number(f"hsl.{band}.{kk}", vv, -100.0, 100.0)
                    if x:
                        vals[kk] = x
                if vals:
                    bands[band] = vals
            if bands:
                out[k] = bands
            continue
        elif k == "auto":                                   # how the automatic numbers came about (for the page)
            if isinstance(v, dict):
                out[k] = v
            continue
        else:
            raise AdjustError(f"调色：不认识的 {k!r}")
        if x:
            out[k] = x
    return out if any(k != "auto" for k in out) else None


def curve_points(curve):
    """[[x, y], ...] of a curve given as a preset name or as points, sorted, with the ends at x = 0 and 1."""
    if curve is None:
        return CURVES["linear"]
    if isinstance(curve, str):
        if curve not in CURVES:
            raise AdjustError(f"调色 curve：{curve!r} 不是预设，预设有 {'、'.join(CURVES)}")
        return CURVES[curve]
    try:
        pts = sorted((float(x), float(y)) for x, y in curve)
    except (TypeError, ValueError):
        raise AdjustError("调色 curve 要写成 [[x, y], ...]") from None
    if len(pts) < 2 or any(not (0 <= x <= 1 and 0 <= y <= 1) for x, y in pts) or len({x for x, _ in pts}) != len(pts):
        raise AdjustError("调色 curve：至少两个点，x、y 都在 0 到 1 之间，x 不能重复")
    if pts[0][0] > 0:
        pts.insert(0, (0.0, pts[0][1]))
    if pts[-1][0] < 1:
        pts.append((1.0, pts[-1][1]))
    return [[x, y] for x, y in pts]


def chain(*layers):
    """The layers that do something, checked, in order."""
    out = []
    for a in layers:
        n = normalise(a)
        if n:
            out.append(n)
    return out


# ---------------------------------------------------------------- the tone curve of the basic controls
def tone_lut(adj, n=1025):
    """Look-up table on x = luminance ** (1/GAMMA) in 0..1: shadows, highlights, whites, blacks, contrast."""
    x = np.linspace(0.0, 1.0, n)
    g = x.copy()
    a = adj.get("shadows", 0.0) / 100
    if a:
        g = g + (2.5 * a if a > 0 else 0.9 * a) * g * (1 - g) ** 2
    a = adj.get("highlights", 0.0) / 100
    if a:
        g = g + (0.9 * a if a > 0 else 2.5 * a) * g ** 2 * (1 - g)
    a = adj.get("whites", 0.0) / 100
    if a:
        g = g + 0.3 * a * g ** 3
    a = adj.get("blacks", 0.0) / 100
    if a:
        g = g + 0.3 * a * (1 - g) ** 3
    a = adj.get("contrast", 0.0) / 100
    if a:
        c = np.clip(g, 0, 1)
        g = c + 0.5 * a * (c - 0.5) * (1 - (2 * c - 1) ** 2)
    return np.clip(np.maximum.accumulate(np.clip(g, 0.0, 1.0)), 0.0, 1.0)


def _curve(points, xp=np):
    if xp is np:
        from scipy.interpolate import PchipInterpolator
    else:                                                  # (the same curve on the graphics card)
        from cupyx.scipy.interpolate import PchipInterpolator
    p = xp.asarray(np.array(points, dtype=np.float64))
    return PchipInterpolator(p[:, 0], p[:, 1])


# ---------------------------------------------------------------- OKLab
def lin_to_oklab(lin):
    xp = xp_of(lin)
    M1 = xp.asarray(np.array([[0.4122214708, 0.5363325363, 0.0514459929], [0.2119034982, 0.6806995451, 0.1073969566],
                              [0.0883024619, 0.2817188376, 0.6299787005]]))
    M2 = xp.asarray(np.array([[0.2104542553, 0.7936177850, -0.0040720468], [1.9779984951, -2.4285922050, 0.4505937099],
                              [0.0259040371, 0.7827717662, -0.8086757660]]))
    return xp.cbrt(lin @ M1.T) @ M2.T


def oklab_to_lin(lab):
    xp = xp_of(lab)
    M2i = xp.asarray(np.array([[1.0, 0.3963377774, 0.2158037573], [1.0, -0.1055613458, -0.0638541728],
                               [1.0, -0.0894841775, -1.2914855480]]))
    M1i = xp.asarray(np.array([[4.0767416621, -3.3077115913, 0.2309699292], [-1.2684380046, 2.6097574011, -0.3413193965],
                               [-0.0041960863, -0.7034186147, 1.7076147010]]))
    return ((lab @ M2i.T) ** 3) @ M1i.T


def _band_centres():
    rgb = np.array([[1, 0, 0], [1, 0.5, 0], [1, 1, 0], [0, 1, 0], [0, 1, 1], [0, 0, 1], [0.5, 0, 1], [1, 0, 1]], dtype=np.float64)
    lab = lin_to_oklab(srgb_to_linear(rgb))
    return np.degrees(np.arctan2(lab[:, 2], lab[:, 1])) % 360


BAND_HUE = _band_centres()                # OKLCh hue of each band's colour, in BANDS order (rising)


def band_weights(h):
    """(..., 8) share of each band at OKLCh hue h (degrees): a triangle between neighbouring centres, summing to 1."""
    xp = xp_of(h)
    order_np = np.argsort(BAND_HUE)
    cs = BAND_HUE[order_np]
    n = len(cs)
    ext = xp.asarray(np.r_[cs, cs[0] + 360.0])
    order = xp.asarray(order_np)
    p = xp.asarray(h, dtype=xp.float64) % 360.0
    p = xp.where(p < cs[0], p + 360.0, p)                  # every hue between two neighbouring centres
    i = xp.clip(xp.searchsorted(ext, p, side="right") - 1, 0, n - 1)
    t = (p - ext[i]) / (ext[i + 1] - ext[i])
    w = xp.zeros(p.shape + (n,))
    xp.put_along_axis(w, order[i][..., None], (1 - t)[..., None], axis=-1)
    w2 = xp.zeros_like(w)
    xp.put_along_axis(w2, order[(i + 1) % n][..., None], t[..., None], axis=-1)
    return w + w2


# ---------------------------------------------------------------- applying
def apply_one(srgb, adj):
    """One layer on sRGB values 0..1 (..., 3), numpy or cupy (the same steps on the graphics card). Returns sRGB 0..1."""
    xp = xp_of(srgb)
    luma = xp.asarray(LUMA)
    lin = srgb_to_linear(srgb)
    t, ti = adj.get("temperature", 0.0) / 100, adj.get("tint", 0.0) / 100
    if t or ti:
        wb = np.array([2 ** (0.35 * t), 2 ** (-0.25 * ti), 2 ** (-0.35 * t)])
        lin = lin * xp.asarray(wb / (wb @ LUMA))           # white keeps its luminance
    ev = adj.get("exposure", 0.0)
    if ev:
        lin = lin * 2.0 ** ev
    if any(adj.get(k) for k in TONE_KEYS):
        y = xp.clip(lin @ luma, 0.0, None)
        x = xp.clip(y, 0.0, 1.0) ** (1 / GAMMA)
        lut = tone_lut(adj)
        y2 = xp.interp(x, xp.asarray(np.linspace(0, 1, len(lut))), xp.asarray(lut)) ** GAMMA
        k = xp.where(y > 1e-6, y2 / xp.maximum(y, 1e-6), 0.0)
        lin = xp.where((y > 1e-6)[..., None], lin * k[..., None], y2[..., None])
    lin = xp.clip(lin, 0.0, 1.0)
    if "curve" in adj:
        f = _curve(curve_points(adj["curve"]), xp)
        lin = srgb_to_linear(xp.clip(f(linear_to_srgb(lin)), 0.0, 1.0))
    vib, sat, hsl = adj.get("vibrance", 0.0) / 100, adj.get("saturation", 0.0) / 100, adj.get("hsl")
    if vib or sat or hsl:
        # hue and chroma are changed in OKLCh; then every pixel gets its luminance back, times what the colour
        # bands' luminance sliders ask: so saturation and hue never change the grey a grey preset writes
        y0 = lin @ luma
        lab = lin_to_oklab(lin)
        L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
        C = xp.hypot(a, b)
        h = xp.degrees(xp.arctan2(b, a))
        factor = xp.ones_like(C)
        y_target = y0
        if hsl:
            w = band_weights(h)
            gate = xp.clip(C / CHROMA_GATE, 0.0, 1.0)
            vals = {k: xp.asarray(np.array([hsl.get(band, {}).get(k, 0.0) / 100 for band in BANDS])) for k in HSL_KEYS}
            h = h + gate * (w @ vals["hue"]) * HUE_TURN_DEG
            factor = factor * (1 + gate * (w @ vals["saturation"]))
            y_target = y0 * (1 + 0.5 * gate * (w @ vals["luminance"])) ** GAMMA
        if sat:
            factor = factor * (1 + sat)
        if vib:
            factor = factor * (1 + vib * (1 - xp.clip(C / 0.25, 0, 1)))
        C = C * xp.clip(factor, 0.0, None)
        r = xp.radians(h)
        lin = xp.clip(oklab_to_lin(xp.stack([L, C * xp.cos(r), C * xp.sin(r)], axis=-1)), 0.0, 1.0)
        y1 = lin @ luma
        k = xp.where(y1 > 1e-9, y_target / xp.maximum(y1, 1e-9), 1.0)
        lin = lin * k[..., None]
        # out of gamut (a channel above 1): toward the grey of the same luminance, as far as needed. Luminance is
        # linear in the channels, so this keeps it exactly; what gives is a little of the saturation
        yt = xp.clip(y_target, 0.0, 1.0)[..., None]
        top = lin.max(axis=-1, keepdims=True)
        t = xp.where(top > 1.0, (1.0 - yt) / xp.maximum(top - yt, 1e-9), 1.0)
        lin = xp.clip(yt + xp.clip(t, 0.0, 1.0) * (lin - yt), 0.0, 1.0)
    return linear_to_srgb(lin)


def apply(srgb, layers):
    """Every layer of `layers` (as chain() gives them) in turn on sRGB 0..1 (..., 3), numpy or cupy."""
    xp = xp_of(srgb)
    out = xp.asarray(srgb, dtype=xp.float64)
    for adj in layers:
        out = apply_one(out, adj)
    return out


# ---------------------------------------------------------------- automatic brightening
AUTO_TARGET = 0.33        # the subject's mean lit share per view the automatic brightening aims at: the cells lit at
                          # all (health.DARK_LEVEL), so a figure on black is brightened as a figure (a share of the
                          # whole picture is dragged down by a black background). Kept moderate: every step up
                          # flattens dark material more
DARK_LEVEL = 0.02
AUTO_TOP = 0.92           # the brightest 0.5 % of the picture is brought no higher than this (highlights kept)
AUTO_MAX_EV = 3.0


def small_frames(specs, crop, aspect, width=160):
    """The object's frames as it crops them, small: sRGB 0..1 arrays, for working out the automatic values."""
    from PIL import Image

    from . import frames
    out = []
    for s in specs:
        im = frames.open_rgb(s)
        im = im.crop(frames.crop_box(im.size, crop, aspect)).resize((width, max(4, int(round(width / aspect)))), Image.LANCZOS)
        out.append(np.asarray(im, dtype=np.float64) / 255.0)
    return out


def auto_brighten(pictures, gain, before=(), own=None, target=AUTO_TARGET):
    """Exposure and shadows for the object's own layer that bring the mean lit share per view of its subject
    (the pixels lit more than DARK_LEVEL before brightening; a black background stays out) to `target`.

    pictures: small_frames(); gain: the mean gain of the object's views (lit share = linear level x gain);
    before: the layers applied first (the project's); own: the object's own layer, whose other settings stay.
    Exposure goes up first, but only as far as the brightest 0.5 % reaches AUTO_TOP; what is still missing
    comes from the shadows. Nothing is darkened: a picture bright enough gets 0 and 0.
    Returns ({"exposure", "shadows"}, report)."""
    own = {k: v for k, v in (own or {}).items() if k not in ("exposure", "shadows", "auto")}
    stack = np.concatenate([p.reshape(-1, 3) for p in pictures])
    want = target / max(gain, 1e-6)
    base = (srgb_to_linear(apply(stack, list(before) + ([own] if own else []))) @ LUMA)
    subject = base * gain > DARK_LEVEL
    if not subject.any():
        subject = np.ones_like(base, dtype=bool)
    stack = stack[subject]

    def mean(ev, sh):
        layer = {**own, "exposure": ev, "shadows": sh}
        return float((srgb_to_linear(apply(stack, list(before) + [layer])) @ LUMA).mean())

    base = base[subject]
    now = float(base.mean())
    report = {"target": target, "gain": round(float(gain), 4), "lit_before": round(now * gain, 4),
              "subject_share": round(float(subject.mean()), 3)}
    if now >= want:
        return {"exposure": 0.0, "shadows": 0.0}, {**report, "lit_after": report["lit_before"], "reached": True}
    top = float(np.percentile(base, 99.5))
    ev_max = float(np.clip(np.log2(AUTO_TOP / top), 0.0, AUTO_MAX_EV)) if top > 1e-6 else AUTO_MAX_EV

    def solve(f, lo, hi):
        for _ in range(30):
            mid = 0.5 * (lo + hi)
            lo, hi = (mid, hi) if f(mid) < want else (lo, mid)
        return 0.5 * (lo + hi)

    if mean(ev_max, 0.0) >= want:
        ev, sh = solve(lambda e: mean(e, 0.0), 0.0, ev_max), 0.0
    else:
        ev = ev_max
        sh = 100.0 if mean(ev, 100.0) < want else solve(lambda s: mean(ev, s), 0.0, 100.0)
    ev, sh = round(ev, 2), float(round(sh))
    after = mean(ev, sh) * gain
    return {"exposure": ev, "shadows": sh}, {**report, "lit_after": round(after, 4), "reached": after >= target * 0.98}
