"""The health check of an object's material.

What decides whether material works is how far the parts of the picture move between the neighbouring frames that
are actually written, in mm on the disc, and how much light the picture puts on the disc. This measures the frames
an object uses, cropped and shaped the way it builds them (the method was checked against made-up moves):

  every pair of neighbouring frames is brought to a grid GRID_W wide, cut into blocks, and each block's shift is
  found by phase correlation (the peak smoothed to a Gaussian so that a three-point fit does not lock onto whole
  pixels). dy = vertical + roll * x + zoom * y is fitted to the vertical shifts only; the horizontal shifts, once
  roll and zoom are taken out, spread between near and far (the stereo signal of an orbit) or the subject moving.

Checks per pair (thresholds: half / one arc minute at 50 cm for what nobody wants):
  vertical, roll and zoom at the picture's edge, uneven pan (what an even convergence cannot take out), the pan
  itself when there is no convergence, near and far apart (a range that depends on the effect), light changing;
  and from the built picture: the mean lit share per view and how much of the picture is nearly dark.

Nothing here stops an export: it only says what it finds. Hand-held shake is not repaired: the advice is to shoot
again.
"""
import collections
import threading

import numpy as np

from . import frames as frames_mod
from .multiview import srgb_to_linear

# The desktop program keeps what the frame comparison found (enable_measure_cache): it depends only on the frame
# files, the crop and the picture's shape, so moving, turning, recolouring or resizing an object in proportion does
# not compare its frames again. Off unless enabled; the numbers are the same either way.
_pairs_kept = None
_pairs_lock = threading.Lock()


def enable_measure_cache(most=64):
    global _pairs_kept
    _pairs_kept = (collections.OrderedDict(), int(most))

GRID_W = 240                     # grid width in pixels (0.1 mm per pixel for a picture 24 mm wide)
ARCMIN_MM = 500 * np.tan(np.radians(1 / 60))     # 0.145 mm: one arc minute at 50 cm
GOOD_MM, LIMIT_MM = 0.07, 0.145                    # half and one arc minute at 50 cm
LIGHT_PCT = (3.0, 10.0)                            # light change between neighbouring frames: good, limit (a judgement)
DARK_LEVEL = 0.02                                  # a cell this dark is lost in the filler's own glow
# brightness of the subject: the mean lit share per view over the cells that are lit at all (more than DARK_LEVEL),
# so that a figure on black is judged by the figure. On burned discs, heads that looked bright are 0.375-0.38, an
# orbit that looked much darker 0.16-0.17. Good from, limit:
LIT = (0.25, 0.18)
SIGMA = 1.5                                        # px: width of the smoothed correlation peak

# near and far apart per pair, mm: (flat below, good from, good to, smeared above) for each kind of effect
SPREAD = {# animation where the eyes get different frames (12 / 6 o'clock). On real discs: 0.37 mm looked good (a
          # little smeared), 0.59 mm showed almost no ghosting
          "turn": (0.06, 0.1, 0.3, 0.6),
          "stereo": (0.15, 0.3, 1.1, 1.5),        # the two pictures of a stereo pair (disparity; to be checked on a disc)
          "tilt": (None, 0.0, 0.3, 0.6),          # animation played by tilting (3 / 9 o'clock): the motion per step
                                                  # (on a real disc 0.31 and 0.37 mm both looked very good)
          # six colour frames: one eye gets the red, green and blue of frames 1-3, the other of 4-6, so neighbouring
          # frames apart show as colour fringes. On a real disc 0.23 mm per pair looked very good: the turn
          # animation's range
          "color": (None, 0.0, 0.3, 0.45)}
KIND_NAMES = {"turn": "左右转盘换帧的黑白动画", "stereo": "立体对", "tilt": "俯仰换帧的黑白动画", "color": "彩色动画",
              "flip": "黑白两帧切换", "single": "单张图"}


# ---------------------------------------------------------------- measuring
def _grid(spec, crop, aspect):
    """One frame as the object crops it, on the grid: (grey 0..255, mean linear luminance, mean sRGB colour)."""
    from PIL import Image
    im = frames_mod.open_image(spec)
    fmt = getattr(im, "format", None)
    if fmt in ("JPEG", "MPO"):                             # big camera pictures: let the decoder shrink them first
        im.draft("RGB", (GRID_W * 4, GRID_W * 4))          # (Sony cameras write MPO: the picture plus a small preview)
    single = fmt == "MPO" or getattr(im, "n_frames", 1) == 1
    im = frames_mod.open_rgb(spec) if im.mode not in ("RGB", "L") or not single else im.convert("RGB")
    box = frames_mod.crop_box(im.size, crop, aspect)
    im = im.crop(box).resize((GRID_W, max(8, int(round(GRID_W / aspect)))), Image.LANCZOS)
    a = np.asarray(im, dtype=np.float64)
    lin = srgb_to_linear(a / 255.0) @ frames_mod.LUMA
    return a @ np.array([0.299, 0.587, 0.114]), float(lin.mean()), a.reshape(-1, 3).mean(0)


def _peak(c):
    j, i = np.unravel_index(np.argmax(c), c.shape)
    h, w = c.shape

    def sub(m, p0, p1):
        if min(m, p0, p1) > 0:
            m, p0, p1 = np.log(m), np.log(p0), np.log(p1)
        d = m - 2 * p0 + p1
        return 0.0 if d == 0 else float(np.clip(0.5 * (m - p1) / d, -0.5, 0.5))

    dx = sub(c[j, (i - 1) % w], c[j, i], c[j, (i + 1) % w])
    dy = sub(c[(j - 1) % h, i], c[j, i], c[(j + 1) % h, i])
    return (i + dx if i <= w // 2 else i + dx - w), (j + dy if j <= h // 2 else j + dy - h), float(c[j, i])


def shift(a, b):
    """(dx, dy, confidence) of b against a: b(x) = a(x - d)."""
    h, w = a.shape
    win = np.outer(np.hanning(h), np.hanning(w))
    fa, fb = np.fft.fft2((a - a.mean()) * win), np.fft.fft2((b - b.mean()) * win)
    r = fb * np.conj(fa)
    fy, fx = np.fft.fftfreq(h)[:, None], np.fft.fftfreq(w)[None, :]
    g = np.exp(-2 * (np.pi * SIGMA) ** 2 * (fx ** 2 + fy ** 2))
    return _peak(np.fft.ifft2(r / np.maximum(np.abs(r), 1e-9) * g).real / g.mean())


def _blocks(a, b, size=48, step=24):
    h, w = a.shape
    out = []
    for y0 in range(0, h - size + 1, step):
        for x0 in range(0, w - size + 1, step):
            pa = a[y0:y0 + size, x0:x0 + size]
            if pa.std() < 4:
                continue
            dx, dy, conf = shift(pa, b[y0:y0 + size, x0:x0 + size])
            if conf < 0.08 or max(abs(dx), abs(dy)) > size / 3:
                continue
            out.append((x0 + size / 2 - w / 2, y0 + size / 2 - h / 2, dx, dy))
    return np.array(out).reshape(-1, 4)


def fit_pair(a, b):
    """{ty, roll (rad), zoom, pan, spread} in grid pixels for one pair, or None (too little texture)."""
    gx, gy, _ = shift(a, b)
    b0 = np.roll(np.roll(b, -int(round(gy)), 0), -int(round(gx)), 1)
    bl = _blocks(a, b0)
    if len(bl) < 6:
        return None
    x, y, dx, dy = bl.T
    dx, dy = dx + int(round(gx)), dy + int(round(gy))
    keep = np.ones(len(bl), bool)
    for _ in range(4):
        A = np.c_[np.ones(keep.sum()), x[keep], y[keep]]
        p, *_ = np.linalg.lstsq(A, dy[keep], rcond=None)
        res = dy - (p[0] + p[1] * x + p[2] * y)
        keep = np.abs(res) < 3 * 1.4826 * (np.median(np.abs(res[keep])) + 0.05)
        if keep.sum() < 6:
            return None
    ty, roll, zoom = p
    hx = dx + roll * y - zoom * x
    return {"ty": float(ty), "roll": float(roll), "zoom": float(zoom), "pan": float(np.median(dx)),
            "spread": float(np.percentile(hx, 90) - np.percentile(hx, 10))}


def _compare(specs, crop, aspect):
    """Per pair of neighbouring frames: (light change in %, fit_pair on the grid or None); and each frame's mean
    linear luminance. Depends on the files, the crop and the shape only (kept when enable_measure_cache was called)."""
    key = None
    if _pairs_kept is not None:
        try:
            key = (tuple(frames_mod._file_key(s) for s in specs), None if crop is None else tuple(float(v) for v in crop),
                   float(aspect))
        except OSError:
            key = None
        if key is not None:
            with _pairs_lock:
                hit = _pairs_kept[0].get(key)
                if hit is not None:
                    _pairs_kept[0].move_to_end(key)
                    return [(light, None if f is None else dict(f)) for light, f in hit[0]], list(hit[1])
    grids = [_grid(s, crop, aspect) for s in specs]
    pairs = []
    for k in range(len(specs) - 1):
        (a, _, rgb_a), (b, _, rgb_b) = grids[k], grids[k + 1]
        bright = max(1.0, float(rgb_a @ np.array([0.299, 0.587, 0.114])))
        # root mean square over the three channels: a grey change of 20 % reads 20 % (the length of the change
        # would read it as 35 %)
        pairs.append((float(np.linalg.norm(rgb_b - rgb_a) / np.sqrt(3) / bright * 100), fit_pair(a, b)))
    lums = [g[1] for g in grids]
    if key is not None:
        with _pairs_lock:
            store, most = _pairs_kept
            store[key] = ([(light, None if f is None else dict(f)) for light, f in pairs], list(lums))
            while len(store) > most:
                store.popitem(last=False)
    return pairs, lums


def measure(specs, crop, size_mm, shifts_mm=None):
    """Per pair of neighbouring frames (as written: shifts_mm is the object's convergence) and over all of them."""
    w_mm, h_mm = size_mm
    aspect = w_mm / h_mm
    pairs, lums = _compare(specs, crop, aspect)
    mm = w_mm / GRID_W
    edge = GRID_W / 2
    rows = []
    for k, (light, f) in enumerate(pairs):
        row = {"pair": [k + 1, k + 2], "light_pct": light}
        if f is not None:
            conv = (shifts_mm[k + 1] - shifts_mm[k]) if shifts_mm else 0.0
            row.update({"vertical_mm": f["ty"] * mm, "roll_deg": float(np.degrees(f["roll"])), "zoom_pct": f["zoom"] * 100,
                        "roll_edge_mm": abs(f["roll"]) * edge * mm, "zoom_edge_mm": abs(f["zoom"]) * edge * mm,
                        "pan_mm": f["pan"] * mm, "pan_written_mm": f["pan"] * mm + conv, "spread_mm": f["spread"] * mm})
        rows.append(row)
    return rows, lums


def _median(rows, key):
    v = [abs(r[key]) for r in rows if key in r]
    return (float(np.median(v)), float(np.max(v))) if v else (None, None)


def _uneven(pans):
    """The largest gap between the summed pan and a straight line from the first to the last frame."""
    cum = np.r_[0.0, np.cumsum(pans)]
    return float(np.max(np.abs(cum - np.linspace(0.0, cum[-1], len(cum)))))


# ---------------------------------------------------------------- judging
def subject_brightness(levels, own=None):
    """(subject, whole): the mean lit share over each view's own cells lit more than DARK_LEVEL, averaged over the
    views (the way adjust.auto_brighten counts it), and the plain mean over all cells."""
    lv = np.asarray(levels, dtype=np.float64)
    own = np.ones(lv.shape[1:], bool) if own is None else np.asarray(own, bool)
    whole = float(np.mean([lv[v][own].mean() for v in range(lv.shape[0])]))
    per_view = [lv[v][own & (lv[v] > DARK_LEVEL)] for v in range(lv.shape[0])]
    per_view = [float(x.mean()) for x in per_view if x.size]
    return (float(np.mean(per_view)) if per_view else 0.0), whole


def kind_of(obj, place):
    """Which effect the object's frames serve (decides what near and far moving apart should be)."""
    preset = obj.get("preset")
    sideways = place.as_drawn().sideways
    if preset == "color" and isinstance(obj.get("frames"), list) and len(obj["frames"]) == 2:
        return "stereo"                                    # a left and a right colour picture: a stereo pair
    if preset == "animation":
        return "turn" if sideways else "tilt"
    if preset == "stereo":
        return "stereo" if sideways else "flip"
    if preset == "colorflip":                             # two pictures meant to differ, as a flip
        return "flip"
    return preset if preset in ("color", "flip", "single") else None


def _level(v, good, limit):
    return "good" if v <= good else "ok" if v <= limit else "bad"


def check(obj, place, levels=None, mask=None):
    """The health report of a resolved object. levels: the built picture's per-view lit shares (n_views, ny, nx),
    for the brightness; mask: its cells (a turned picture). Returns {"kind", "frames", "checks": [...], "advice":
    [...], "pairs": [...]}: every check {"key", "name", "value", "level": good | ok | bad | info, "text"}."""
    from .presets import _frames_of, ProjectError
    preset = obj.get("preset")
    kind = kind_of(obj, place)
    try:
        specs = [] if "views" in obj else _frames_of(obj, preset)
    except ProjectError:
        specs = []
    if preset == "stereo" and "depth" in obj:
        specs = []                                         # one picture and a depth map: nothing moves between frames
    size = place.as_drawn().size
    out = {"kind": kind, "kind_name": KIND_NAMES.get(kind, preset or "自定义视图"), "frames": len(specs), "checks": [],
           "advice": [], "pairs": []}
    checks, advice = out["checks"], out["advice"]

    def add(key, name, value, level, text):
        checks.append({"key": key, "name": name, "value": value, "level": level, "text": text})

    # --- brightness, from what is written
    if levels is not None:
        lv = np.asarray(levels, dtype=np.float64)
        own = np.ones(lv.shape[1:], bool) if mask is None else np.asarray(mask, bool)
        lit, whole = subject_brightness(lv, own)
        level = "good" if lit >= LIT[0] else "ok" if lit >= LIT[1] else "bad"
        add("brightness", "主体亮度（背景以外每个视角平均点亮）", lit, level,
            f"{lit:.2f}，整幅平均 {whole:.2f}（够亮的主体约 0.38，偏暗的约 0.16）")
        dark = float((lv.mean(axis=0)[own] < DARK_LEVEL).mean())
        if dark > 0.2:
            add("dark_area", "几乎不亮的面积", dark, "info",
                f"{100 * dark:.0f}% 的画面点亮不到 {DARK_LEVEL:g}：像暗背景这样的地方在盘上会被底光淹没，看不见")
        if level != "good":
            advice.append("画面偏暗：素材本身暗，盘上写的又是线性光，暗部会更暗。第 3 步的自动拉亮会处理；现在可以先换亮一些的素材。")
    if len(specs) < 2 or kind in (None, "single"):
        if not specs or kind == "single":
            out["note"] = "只有一张图，不涉及帧和帧之间的错开。"
        return out

    try:
        shifts = frames_mod.spread_shifts(obj.get("converge"), len(specs))
    except (ValueError, TypeError):
        shifts = None
    rows, _ = measure(specs, obj.get("crop"), size, shifts)
    out["pairs"] = rows
    good = [r for r in rows if "vertical_mm" in r]
    if not good:
        add("texture", "能不能量", None, "info", "画面纹理太少，量不出帧和帧之间的错开。")
        return out

    # --- the camera: what nobody wants
    shaky = []
    for key, name in (("vertical_mm", "上下错开"), ("roll_edge_mm", "转动（画面边上）"), ("zoom_edge_mm", "缩放（画面边上）")):
        med, top = _median(good, key)
        level = _level(med, GOOD_MM, LIMIT_MM)
        add(key, name, med, level, f"每对中位 {med:.3f} mm，最大 {top:.3f} mm（1 角分 = {ARCMIN_MM:.3f} mm）")
        if level == "bad":
            shaky.append(name)
    if shaky:
        advice.append("、".join(shaky) + "超过 1 角分：像是手持拍摄或镜头在晃。软件不做稳像，建议用转台、手机固定平视重拍，或者用录屏。")

    if kind in ("turn", "tilt", "color"):
        pans = [r["pan_written_mm"] for r in good]
        if kind != "tilt":                                 # played by tilting, what moves is the subject's own action
            uneven = _uneven([r["pan_mm"] for r in good])
            level = _level(uneven, GOOD_MM, LIMIT_MM)
            add("pan_uneven", "左右平移不匀", uneven, level, f"自动会聚扣不掉的左右来回最多 {uneven:.3f} mm")
            if level == "bad":
                advice.append("镜头左右走得忽快忽慢（或来回走）：会聚只能扣掉均匀的平移，剩下的会变成重影。")
        if not obj.get("converge"):
            med = float(np.median(np.abs(pans)))
            level = _level(med, GOOD_MM, LIMIT_MM)
            add("pan", "整幅左右平移（没开会聚）", med, level, f"每对中位 {med:.3f} mm")
            if level == "bad":
                advice.append("整幅画面每帧都往一边挪，又没开会聚：在会聚里选"
                              "“自动”，让主体贴在盘面上。")

    # --- near and far apart, against the effect
    if kind in SPREAD:
        flat, lo, hi, smear = SPREAD[kind]
        med, top = _median(good, "spread_mm")
        if med > smear:
            level = "bad"
        elif med > hi:
            level = "ok"
        elif flat is not None and med < flat:
            level = "info"
        else:
            level = "good"
        what = {"turn": "远近错开（立体感的来源，也是涂抹的来源）", "stereo": "两张之间的视差", "tilt": "每步的动作量",
                "color": "相邻帧错开（同一只眼里三原色之间的彩边）"}[kind]
        add("spread", what, med, level, f"每对中位 {med:.3f} mm，最大 {top:.3f} mm；{KIND_NAMES[kind]}宜在 {lo:g} 到 {hi:g} mm")
        if level == "bad" and kind == "turn":
            factor = (lo + hi) / 2 / med
            src = obj.get("source") if isinstance(obj.get("source"), dict) else {}
            span = abs((src.get("last") or 0) - (src.get("first") or 0)) if src else 0
            tip = f"，例如素材第 {src.get('first', 0)} 到 {src.get('last')} 帧缩到约 {max(len(specs) - 1, round(span * factor))} 帧的跨度" if span else ""
            advice.append(f"相邻帧远近错开太多，会糊：把取帧跨度缩到现在的约 {factor:.0%}{tip}（“取帧”下的滑杆往“更清晰”拉）。")
        elif level == "info" and kind in ("turn", "stereo"):
            advice.append("远近几乎不错开：看上去是平的。要立体感，取帧跨度放宽，或者换镜头绕着物体转的素材。")
        elif level == "bad" and kind == "color":
            advice.append("彩色动画的一只眼睛看到的是相邻三帧各出一个原色：这份素材相邻帧差得太多，会出明显的彩边。取帧跨度缩小，或者用镜头慢慢转的素材。")
        elif level == "bad" and kind == "tilt":
            advice.append("每步的动作太大：俯仰时会跳。取帧跨度缩小一些。")

    # --- light (the two frames of a flip are meant to differ)
    if kind == "flip":
        return out
    med = float(np.median([r["light_pct"] for r in rows]))
    top = float(np.max([r["light_pct"] for r in rows]))
    level = "good" if med <= LIGHT_PCT[0] else "ok" if med <= LIGHT_PCT[1] else "bad"
    add("light", "光线变化", med, level, f"相邻两帧中位 {med:.1f}%，最大 {top:.1f}%")
    if level == "bad":
        advice.append("帧和帧之间光线在变（灯在闪、自动曝光）：会忽明忽暗。拍的时候固定曝光、用不变的光源。")
    return out


def worst(report):
    """bad > ok > good, over the checks that judge (info does not)."""
    order = {"good": 0, "ok": 1, "bad": 2}
    levels = [c["level"] for c in report["checks"] if c["level"] in order]
    return max(levels, key=order.get) if levels else None
