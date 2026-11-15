"""Picture sources: image loading, stereo pairs from an image plus depth map, and two built-in pictures
(a diagnostic chart and a small 3-D demo scene) so a disc can be made without any outside material.

Conventions: images are 2-D float arrays in 0..1 with row 0 at the top. Depth is in mm, positive
toward the viewer, zero on the disc surface. A point at depth z is drawn z * eye_sep / (2 (D - z))
to the right for the left eye and the same amount to the left for the right eye.
"""
import os

import numpy as np


def load_grey(spec):
    """Load an image as grey 0..1. `spec` is a path; for .npy stacks append [index], e.g. head.npy[45]."""
    index = None
    if spec.endswith("]") and "[" in spec:
        spec, tail = spec.rsplit("[", 1)
        index = int(tail[:-1])
    if spec.lower().endswith(".npy"):
        a = np.load(spec, mmap_mode="r")
        a = np.asarray(a[index] if index is not None else a, dtype=np.float64)
        if a.ndim != 2:
            raise ValueError(f"{spec}: expected a 2-D array, got shape {a.shape}; pick a frame with [index]")
        lo, hi = float(a.min()), float(a.max())
        return a if 0.0 <= lo and hi <= 1.0 else (a - lo) / max(hi - lo, 1e-12)
    from PIL import Image
    im = Image.open(spec)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (0, 0, 0, 255))
        im = Image.alpha_composite(bg, im)
    if im.mode in ("I;16", "I"):
        return np.asarray(im, dtype=np.float64) / 65535.0
    return np.asarray(im.convert("L"), dtype=np.float64) / 255.0


def fit_to(image, aspect, fill=0.0):
    """Pad an image symmetrically to the given width/height ratio (no cropping, no stretching)."""
    h, w = image.shape
    if w / h < aspect:
        new_w = int(round(h * aspect))
        pad = (new_w - w) // 2
        return np.pad(image, ((0, 0), (pad, new_w - w - pad)), constant_values=fill)
    new_h = int(round(w / aspect))
    pad = (new_h - h) // 2
    return np.pad(image, ((pad, new_h - h - pad), (0, 0)), constant_values=fill)


# ---------------------------------------------------------------- depth-image based rendering
def _warp_rows(image, depth, travel_px, oversample):
    """Move every pixel sideways by travel_px (signed, in pixels). The nearest surface wins; holes
    opened next to a near object are filled from the farther of their two neighbours."""
    h, w = image.shape
    s = oversample
    ws = w * s
    img = np.repeat(image, s, axis=1)
    dep = np.repeat(depth, s, axis=1)
    trv = np.repeat(travel_px, s, axis=1) * s
    out = np.empty((h, ws))
    cols = np.arange(ws)
    for y in range(h):
        order = np.argsort(dep[y], kind="stable")                  # far first: later writes are nearer
        tgt = np.rint(cols[order] + trv[y][order]).astype(np.int64)
        ok = (tgt >= 0) & (tgt < ws)
        val = np.full(ws, np.nan)
        zb = np.full(ws, -np.inf)
        val[tgt[ok]] = img[y][order][ok]
        zb[tgt[ok]] = dep[y][order][ok]
        hole = np.isnan(val)
        if hole.any():
            left = np.maximum.accumulate(np.where(hole, -1, cols))             # nearest filled column to the left
            right = np.minimum.accumulate(np.where(hole, ws, cols)[::-1])[::-1]
            zl = np.where(left >= 0, zb[np.clip(left, 0, ws - 1)], np.inf)
            zr = np.where(right < ws, zb[np.clip(right, 0, ws - 1)], np.inf)
            src = np.clip(np.where(zl <= zr, left, right), 0, ws - 1)
            val = np.nan_to_num(np.where(hole, val[src], val), nan=0.0)
        out[y] = val
    return out.reshape(h, w, s).mean(axis=2)


def stereo_from_depth(image, depth_mm, px_per_mm, eye_sep=65.0, distance=500.0, oversample=4):
    """Left and right views of `image` with a depth map (mm, positive toward the viewer)."""
    image = np.asarray(image, dtype=np.float64)
    depth_mm = np.asarray(depth_mm, dtype=np.float64)
    # sideways travel per eye; (D - z) instead of D keeps it exact for points well off the surface
    travel = depth_mm * (eye_sep / 2) / (distance - depth_mm) * px_per_mm
    return _warp_rows(image, depth_mm, travel, oversample), _warp_rows(image, depth_mm, -travel, oversample)


# ---------------------------------------------------------------- built-in pictures
def _font(size_px, bold=True):
    from PIL import ImageFont
    for name in (("arialbd.ttf", "msyhbd.ttc", "DejaVuSans-Bold.ttf") if bold else ("arial.ttf", "msyh.ttc", "DejaVuSans.ttf")):
        try:
            return ImageFont.truetype(name, size_px)
        except OSError:
            continue
    return ImageFont.load_default()


def chart_views(size_mm=(24.0, 24.0), px_per_mm=40, eye_sep=65.0, distance=500.0, seed=7):
    """Diagnostic stereo chart, values in linear light. Returns (left, right, notes).

    Top: an L that only the left view carries and an R that only the right view carries.
    Middle left: random-dot stereogram, a square that floats in front only if each eye gets its own view.
    Middle right: three numbered discs, 1 behind the surface, 2 on it, 3 in front.
    Bottom: grey steps (linear 0, 0.05, 0.1, 0.2, 0.4, 0.7, 1) and line pairs of 0.6 / 0.4 / 0.2 mm pitch."""
    from PIL import Image, ImageDraw
    k = px_per_mm
    w, h = int(round(size_mm[0] * k)), int(round(size_mm[1] * k))
    sx, sy = size_mm[0] / 24.0, size_mm[1] / 24.0                   # the chart is laid out on a 24 x 24 mm grid
    imgs = {"L": Image.new("F", (w, h), 0.0), "R": Image.new("F", (w, h), 0.0)}
    draw = {e: ImageDraw.Draw(im) for e, im in imgs.items()}

    def px(x, y):
        return x * sx * k, y * sy * k

    def both(fn, disparity_mm=0.0):
        """Run fn(draw, dx_px) for each eye; positive disparity = in front of the surface."""
        for e, sign in (("L", +1), ("R", -1)):
            fn(draw[e], sign * disparity_mm / 2 * k)

    def depth_of(disparity_mm):
        return distance * disparity_mm / (eye_sep + disparity_mm)

    # frame and centre mark, on the surface: something to lock the eyes on
    both(lambda d, dx: d.rectangle([*px(0.35, 0.35), *px(23.65, 23.65)], outline=0.55, width=max(1, int(0.2 * k))))
    both(lambda d, dx: (d.line([*px(12, 2.2), *px(12, 5.2)], fill=0.8, width=max(1, int(0.25 * k))),
                        d.line([*px(10.5, 3.7), *px(13.5, 3.7)], fill=0.8, width=max(1, int(0.25 * k)))))
    # eye markers
    f_big = _font(int(5.0 * sy * k))
    draw["L"].text(px(2.0, 1.0), "L", fill=1.0, font=f_big)
    draw["R"].text(px(18.3, 1.0), "R", fill=1.0, font=f_big)

    # random-dot stereogram
    rng = np.random.default_rng(seed)
    dot, n = 0.25, 40                                               # 40 x 40 dots of 0.25 mm = 10 x 10 mm
    disp_dots = 2                                                   # crossed disparity 0.5 mm
    base = rng.random((n, n)) < 0.5
    inner = rng.random((n, n)) < 0.5
    lo, hi = 10, 30                                                 # the hidden 5 x 5 mm square
    fields = {}
    for e, shift in (("L", +disp_dots // 2), ("R", -disp_dots // 2)):
        fld = base.copy()
        fld[lo:hi, lo + shift:hi + shift] = inner[lo:hi, lo:hi]
        fields[e] = fld
    x0, y0 = 1.5, 7.5
    for e in ("L", "R"):
        tile = Image.fromarray((fields[e] * 0.9).astype(np.float32)).resize(
            (int(round(n * dot * sx * k)), int(round(n * dot * sy * k))), Image.NEAREST)
        imgs[e].paste(tile, tuple(int(round(v)) for v in px(x0, y0)))

    # three discs at different depths
    f_num = _font(int(1.9 * sy * k))
    discs = ((15.2, 9.6, -0.6, "1", 0.45), (18.0, 12.5, 0.0, "2", 0.7), (20.8, 15.4, +0.6, "3", 1.0))
    for cx, cy, disp, label, level in discs:
        def one(d, dx, cx=cx, cy=cy, label=label, level=level):
            x, y = px(cx, cy)
            r = 1.75 * min(sx, sy) * k
            d.ellipse([x + dx - r, y - r, x + dx + r, y + r], fill=level * 0.55, outline=level, width=max(1, int(0.2 * k)))
            d.text((x + dx, y), label, fill=level, font=f_num, anchor="mm")
        both(one, disp)

    # grey steps, in linear light
    steps = (0.0, 0.05, 0.1, 0.2, 0.4, 0.7, 1.0)
    for n_, v in enumerate(steps):
        both(lambda d, dx, n_=n_, v=v: d.rectangle([*px(1.5 + 2.0 * n_, 19.2), *px(3.5 + 2.0 * n_, 22.4)], fill=v))
    # line pairs
    xs = 16.4
    for pitch in (0.6, 0.4, 0.2):
        x = xs
        while x + pitch / 2 <= xs + 1.9:
            both(lambda d, dx, x=x, pitch=pitch: d.rectangle([*px(x, 19.2), px(x + pitch / 2, 0)[0] - 1, px(0, 22.4)[1]], fill=1.0))
            x += pitch
        xs += 2.2

    left = np.clip(np.asarray(imgs["L"], dtype=np.float64), 0.0, 1.0)
    right = np.clip(np.asarray(imgs["R"], dtype=np.float64), 0.0, 1.0)
    notes = {"rds_disparity_mm": disp_dots * dot, "rds_depth_mm": depth_of(disp_dots * dot),
             "disc_depths_mm": [depth_of(d[2]) for d in discs], "grey_steps_linear": list(steps),
             "line_pair_pitch_mm": [0.6, 0.4, 0.2]}
    return left, right, notes


def demo_scene(size_mm=(24.0, 24.0), px_per_mm=40, eye_sep=65.0, distance=500.0):
    """A shaded ball with a latitude/longitude grid in front of a tiled floor behind the surface, plus a
    small floating bar. Returns (left, right) in linear light."""
    k = px_per_mm
    w, h = int(round(size_mm[0] * k)), int(round(size_mm[1] * k))
    x = (np.arange(w) + 0.5) / k - size_mm[0] / 2
    y = size_mm[1] / 2 - (np.arange(h) + 0.5) / k
    X, Y = np.meshgrid(x, y)
    s = min(size_mm) / 24.0

    depth = np.full((h, w), -5.0 * s)                                  # back wall 5 mm behind the surface
    tile = ((np.floor((X + 100) / (3.0 * s)) + np.floor((Y + 100) / (3.0 * s))) % 2)
    image = 0.10 + 0.14 * tile

    R = 8.0 * s
    rho2 = X ** 2 + (Y + 1.0 * s) ** 2
    ball = rho2 < R ** 2
    z = np.sqrt(np.clip(R ** 2 - rho2, 0, None))
    nx_, ny_, nz_ = X / R, (Y + 1.0 * s) / R, z / R
    light = np.array([-0.45, 0.55, 0.70])
    light = light / np.linalg.norm(light)
    lambert = np.clip(nx_ * light[0] + ny_ * light[1] + nz_ * light[2], 0, None)
    lon = np.degrees(np.arctan2(nx_, nz_))
    lat = np.degrees(np.arcsin(np.clip(ny_, -1, 1)))
    grid = (np.abs((lon + 7.5) % 15 - 7.5) < 1.1) | (np.abs((lat + 7.5) % 15 - 7.5) < 1.1)
    shade = 0.06 + 0.94 * lambert ** 1.2
    image = np.where(ball, np.where(grid, 0.15 * shade, shade), image)
    depth = np.where(ball, z - 2.0 * s, depth)                           # ball centre 2 mm behind the surface

    bar = (np.abs(X - 7.5 * s) < 1.1 * s) & (np.abs(Y - 7.0 * s) < 3.2 * s)
    image = np.where(bar, 0.85, image)
    depth = np.where(bar, 8.0 * s, depth)                                # bar 8 mm in front
    return stereo_from_depth(np.clip(image, 0, 1), depth, k, eye_sep, distance)


def save_png(path, image, linear=False):
    """Write a grey image; linear=True encodes linear light with the sRGB curve first."""
    from PIL import Image
    from .multiview import linear_to_srgb
    v = linear_to_srgb(image) if linear else np.clip(image, 0, 1)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    Image.fromarray((v * 255 + 0.5).astype(np.uint8)).save(path)
