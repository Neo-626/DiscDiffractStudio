"""Write a disc out: the ISO, the layout files next to it and the preview pictures.

Used by dvdgrating/project.py (a project file). Files written next to <name>.iso: <name>_layout.json, <name>_cells.npz,
<name>_design.png (what every view should show) and <name>_disc.png (where things are); <name>_layout.md only when
asked for (layout_md).
"""
import hashlib
import json
import os
import threading
import time

import numpy as np

from . import CHANNEL_BIT_NM, carriers
from . import lang
from .geometry import latest_dis_user_preset, load_dis_user_presets, preset_to_meta
from .multiview import OFF_BYTE, DiscLayout, last_sector, linear_to_srgb, write_iso
from .parallel import resolve_jobs

T_UM = CHANNEL_BIT_NM * 1e-3


def describe_calibration(preset, requested=""):
    """Where a calibration comes from, for the console and the layout file."""
    if requested.lower().endswith(".discproj"):
        path = os.path.abspath(requested)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(os.path.getmtime(path)))
        with open(path, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest().upper()
        return f"DiscImageStudio 工程文件 {path}，修改于 {stamp}"
    user = load_dis_user_presets()
    names = [k for k, v in user.items() if v.id == preset.id and k != preset.id]
    if preset.id in user:
        # when that calibration was made (its id says), not when DiscImageStudio last saved its presets file
        made = [t for n, t, p in dis_calibrations() if p.id == preset.id]
        if made:
            return f"DiscImageStudio 里的标定“{names[0] if names else preset.id}”，{made[0]} 做的"
        path = os.path.join(os.environ.get("LOCALAPPDATA", ""), "DiscImageStudio", "disc-presets.json")
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(path)))
        return f"DiscImageStudio 用户预设“{names[0] if names else preset.id}”，修改于 {stamp}"
    return f"内置预设 {preset.id}"


def calibration_is_stale(preset):
    """True when DiscImageStudio's user presets hold a calibration different from this one."""
    newest = latest_dis_user_preset()
    return newest is not None and preset_to_meta(newest) != {**preset_to_meta(preset), "id": newest.id}


def _numbers(preset):
    m = preset_to_meta(preset)
    m.pop("id", None)
    return m


def calibration_id(preset):
    """A short fingerprint of the six numbers: the same for a project's calibration and for an image made with it."""
    numbers = [float(preset.inner_mm), float(preset.outer_mm), int(preset.total_sectors), float(preset.pitch_linear),
               float(preset.pitch_quadratic), float(preset.pitch_cubic)]
    return hashlib.sha256(repr(numbers).encode()).hexdigest().upper()[:16]


def dis_calibrations():
    """[(name, "YYYY-MM-DD HH:MM", DiscPreset)] of the calibrations made in DiscImageStudio (its user presets with ids
    like user-dvd-YYYYMMDD-HHMMSS-xxxx), oldest first."""
    import json
    import re
    path = os.path.join(os.environ.get("LOCALAPPDATA", ""), "DiscImageStudio", "disc-presets.json")
    try:
        with open(path, encoding="utf-8-sig") as f:
            entries = json.load(f).get("dvdPresets", [])
    except (OSError, ValueError):
        return []
    user = load_dis_user_presets()
    out = []
    for p in entries:
        m = re.fullmatch(r"user-dvd-(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)-\w+", str(p.get("id", "")))
        if m and p["id"] in user:
            y, mo, d, h, mi, _ = m.groups()
            out.append((str(p.get("displayName") or p["id"]), f"{y}-{mo}-{d} {h}:{mi}", user[p["id"]]))
    return sorted(out, key=lambda t: t[1])


def calibration_notes(preset):
    """What the six numbers of a calibration are, said plainly (a file's name need not match its numbers): which
    calibration made in DiscImageStudio they are, and whether DiscImageStudio has a newer one that differs.
    Returns (lines, stale)."""
    cals = dis_calibrations()
    if not cals:
        return [], False
    mine = _numbers(preset)
    same = [(n, t) for n, t, p in cals if _numbers(p) == mine]
    name, when, newest = cals[-1]
    stale = _numbers(newest) != mine
    lines = []
    if same:
        n, t = same[-1]
        lines.append(f"  这组数就是 DiscImageStudio 里的“{n}”（{t}）")
    else:
        lines.append("  这组数和 DiscImageStudio 里做过的任何一次标定都不一样")
    if stale:
        lines.append(f"  注意：DiscImageStudio 里最新的标定是“{name}”（{when}），和这组数不一样。"
                     f"要刻的盘如果是按“{name}”标定的那种，用这组数刻，画面会被旋转并斜切。")
    return lines, stale


def default_gains(carrier_bytes):
    """Equal white for every view: a carrier collects lamp light in proportion to its period."""
    periods = [carriers.line_spectrum([c])[0][0] for c in carrier_bytes]
    return tuple(min(periods) / p for p in periods)


def file_sha256(path, chunk=1 << 24):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            data = f.read(chunk)
            if not data:
                break
            h.update(data)
    return h.hexdigest().upper()


def export_layout(out, pictures, notes, preset, spiral, calibration, stale, t0=None, *, disc=None,
                  background=OFF_BYTE, stop_after_pictures=False, dry_run=False, jobs=0, eye_distance=500.0,
                  eye_sep=65.0, how_to_view=None, extra=None, progress=None, say=None, hash_iso=False, writing=None,
                  log=None, views_cache=None, stage=None, layout_md=True, steps_before=None):
    """Lay the built pictures out, write the layout files and previews and, unless dry_run, the ISO.

    layout_md: also write <name>_layout.md, the layout described for a developer.
    how_to_view: Markdown lines for the layout file's last part (default: the text for a two-view disc).
    extra: more entries for <name>_layout.json. progress(done_blocks, all_blocks): called while
    the ISO is written (default: a line every 20 s). say(text): where the progress lines go (default: print): short
    user-facing lines (the window shows the last two). log(text): the developer's lines (each picture's size,
    cells and lit shares, the byte bridges, sectors, file names, the fingerprint; default: say), which the window
    sends to the engine's log only.
    hash_iso: also work out the ISO's SHA-256 and put it into the layout file as "iso_sha256".
    writing: the project's {"steer_po", "dark_bg"} (presets.writing_of; absent or off: not done). Pictures whose notes
    say "c_write" (无横纹写法) are searched again; all of these are done after the image is written (dvdgrating.holo).
    views_cache: a folder where 3D models' drawn views are kept, so that the next export with the same settings does
    not draw them again (holo.post.rewrite; None: drawn every time).
    stage(text, fraction): what the window shows while the image is made: the step at work ("第 2/3 步：图1：光栅拼接")
    and how far it is, 0..1. steps_before: the names of the steps the caller has done before (each object prepared,
    then "排版", which is the layout and its files here): the steps here are counted on from them.
    Returns the layout file's contents (a dict), with "layout_object" holding the DiscLayout itself and
    "layout_path" the path of <name>_layout.json."""
    t0 = time.time() if t0 is None else t0
    if say is None:
        def say(text):
            print(text, flush=True)
    if log is None:
        log = say
    # 无横纹写法 needs a graphics card (dvdgrating.holo). Without one (a project must not fail on another computer) such
    # a picture is written turn by turn and its note says so; a 3D model has no other way to be written
    if not dry_run and isinstance(notes, dict) and any(isinstance(v, dict) and v.get("c_write") for v in notes.values()):
        from . import gpu
        if gpu.card() is None:
            from .presets import ProjectError
            for name, note in notes.items():
                if not (isinstance(note, dict) and note.get("c_write")):
                    continue
                if note.get("model"):
                    # gpu.check() says what is missing in words (gpu.why is CuPy's own English)
                    said = (gpu.check().get("why") or "没找到能用的 NVIDIA 显卡。").rstrip("。")
                    raise ProjectError(f"对象“{name}”是 3D 模型，生成 ISO 要用 NVIDIA 显卡，这台电脑用不了：{said}。")
                note["c_write"] = False
                note["c_write_skipped"] = gpu.why or "no CUDA graphics card"
                note["source"] = note.get("source", "") + "；这台电脑用不了 NVIDIA 显卡，没用无横纹写法，按一圈写一帧来写，有横纹"
                say(f"对象“{name}”：这台电脑用不了 NVIDIA 显卡，没用无横纹写法，按一圈写一帧来写，会有横纹。")
    layout = DiscLayout(pictures, background)
    # the steps the window shows (the step at work and its progress; the lines said below go to the log only):
    # the caller's (steps_before, the last of them the layout made here), then 写 ISO,
    # the pictures written stripe-free, the whole disc
    before = list(steps_before or [])
    own = [] if dry_run else _own_steps(layout, notes, writing)
    steps = before + own

    def step(i, fraction):                                 # i: one of `own`
        if stage is not None and steps:
            k = len(before) + i
            stage(f"第 {k + 1}/{len(steps)} 步：{steps[k]}" if len(steps) > 1 else steps[k], max(0.0, min(1.0, float(fraction))))

    def arranging(fraction):                               # the layout's files: the last of `before`
        if stage is not None and before:
            stage(f"第 {len(before)}/{len(steps)} 步：{before[-1]}", max(0.0, min(1.0, float(fraction))))
    arranging(0.1)
    used = layout.bytes_used()
    problems = [f"0x{a:02X} -> 0x{b:02X}: no clean bridge byte, the recorder decides how the new run starts"
                for a, b, c in layout.bridges if c is None]
    for a, b, c in layout.bridges:                         # (the layout file's 字节切换 line keeps them too)
        log(f"switch 0x{a:02X} -> 0x{b:02X} " + ("has NO clean bridge (warning)" if c is None else f"goes through one 0x{c:02X}"))
    total = last_sector(layout, spiral) if stop_after_pictures else preset.total_sectors // 16 * 16
    r_out = float(spiral.radius_at_lba(total))
    if layout.outer_radius() > preset.outer_mm - 0.5:        # allowed: what lies outside is not written
        log(f"a picture reaches {layout.outer_radius():.2f} mm; the recordable area ends at {preset.outer_mm:.2f} mm, the rest of it is left out")
    log(f"halftoned {len(pictures)} picture(s) in {time.time() - t0:.1f}s; {total} sectors "
        f"({total * 2048 / 2**30:.2f} GiB), recorded out to {r_out:.2f} mm")
    for p in pictures:
        log(f"  {p.name}: {p.size_mm[0]:g} x {p.size_mm[1]:g} mm at {p.center_mm}, {p.nx} x {p.ny} cells, "
            f"{p.interleave} interleave, lit " + ", ".join(f"{p.carrier_label(v)} {p.lit_share(v):.0%}" for v in range(p.n_views)))
    if log is not say:
        say(f"排好了 {len(pictures)} 幅图。")
        wr = [w for w, on in (("管住纠错字节", (writing or {}).get("steer_po")), ("暗背景", (writing or {}).get("dark_bg"))) if on]
        if wr and not dry_run:                             # said at the start
            say("整张盘：" + "、".join(wr) + "，底稿写好后整盘再走一遍。")

    # ---- files ---------------------------------------------------------------
    out_dir = os.path.dirname(os.path.abspath(out))
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.join(out_dir, os.path.splitext(os.path.basename(out))[0])
    # the cells' file is compressed on a thread of its own while the rest goes on (zlib lets go of the
    # interpreter); waited for before the layout file
    saving = {}

    def save_cells():
        try:
            layout.save_cells(base + "_cells.npz")
        except BaseException as e:                         # (raised again where it is waited for)
            saving["error"] = e
    saver = threading.Thread(target=save_cells, name="save_cells", daemon=True)
    saver.start()
    arranging(0.5)
    u_green = {f"0x{c:02X}": 0.55 / (carriers.line_spectrum([c])[0][0] * T_UM) for c in used}
    string_rows = []
    for g, (n, v, o, s) in zip(layout.groups, layout.string_views):
        amp = [x.amplitude for x in g.strings]
        string_rows.append({"picture": pictures[n].name, "view": v + 1, "overlay_slot": None if o < 0 else s + 1,
                            "period_bits": g.period_bits, "period_um": g.period_bits * T_UM,
                            "u_for_550nm": 0.55 / (g.period_bits * T_UM), "variants": len(g.strings),
                            "period_factor": [min(x.period_bits for x in g.strings) / g.period_bits,
                                              max(x.period_bits for x in g.strings) / g.period_bits],
                            "amplitude_of_ideal": [min(amp), max(amp)],
                            "bad_prefix_lengths": max(len(x.bad_lengths) for x in g.strings)})
    meta = {"iso": os.path.basename(out), "disc": disc, "preset": preset.id, "calibration": calibration,
            "geometry": preset_to_meta(preset), "calibration_differs_from_newest": bool(stale),
            "channel_bit_nm": preset.channel_bit_nm,
            "pitch_um": spiral.p0_mm * 1e3, "psn_offset": preset.psn_offset, "total_sectors": int(total),
            "full_capacity": bool(total == preset.total_sectors), "recorded_to_mm": r_out, "eye_distance_mm": eye_distance, "eye_sep_mm": eye_sep,
            "carriers": {f"0x{c:02X}": carriers.describe(c) for c in used}, "u_for_550nm": u_green,
            "string_carriers": string_rows, "dry_run": bool(dry_run),
            "switch_warnings": problems, "notes": notes, "layout": layout.to_json(),
            "cells_sha256": _levels_sha256(pictures), "image_rules": IMAGE_RULES}
    if extra:
        meta.update(extra)
    arranging(0.6)
    write_previews(base, layout, preset, r_out)
    arranging(1.0)
    if layout_md:
        write_layout_md(base + "_layout.md", meta, layout, notes, how_to_view)

    if not dry_run:
        # what the stripe-free pass will refuse (a picture reaching past the hub's line) is said before the image takes
        # minutes to write
        for item in _holo_plan(layout, notes):
            from .holo.post import box_turned_back, hub_problem, quarter_of
            pic = item["picture"]
            if box_turned_back(pic.bounds(), quarter_of(pic))[2] <= 0:
                why = hub_problem(pic.bounds(), pic.center_mm, preset.inner_mm, pic.name)
                if why:
                    from .presets import ProjectError
                    raise ProjectError(why)
        t1 = time.time()
        last = [t1]

        def every_20s(done, n):
            if time.time() - last[0] > 20:
                last[0] = time.time()
                log(f"  {done / n:.0%} ({time.time() - t1:.0f}s)")

        def writing_progress(done, n):
            step(0, done / max(n, 1))
            (progress or every_20s)(done, n)

        step(0, 0.0)

        for p in layout.pictures:                          # the lit shares kept for the files above are not needed now
            p.__dict__.pop("_shares_kept", None)
        from . import gpu
        jobs = resolve_jobs(jobs)
        # the graphics card whenever there is one and the layout's arrays fit on it; the processes only without it
        card = None
        cp = gpu.card()
        if cp is not None and gpu.supported(layout) is None:
            _release_models()
            # only when its arrays and a batch fit into the card's free memory (what does not fit, Windows serves
            # from the computer's memory, and the card crawls)
            room = gpu.card_room(cp)
            left = room - gpu.GpuLayout.resident_bytes(layout)
            if left >= gpu.MIN_BATCH_BLOCKS * gpu.BYTES_PER_BLOCK:
                card = gpu.GpuLayout(layout, spiral, cp)
                card.batch_blocks = int(min(gpu.BATCH_BLOCKS, left // gpu.BYTES_PER_BLOCK))
            else:
                log(f"the graphics card has {room / 2**30:.1f} GB free, too little for the pictures' arrays: "
                    f"the image is written with {jobs} processes")
        if card is not None:
            try:
                with gpu.Budget(card.cp):
                    meta["stats"] = write_iso(out, layout, spiral, total, writing_progress, jobs, gpu=card)
            except Exception as e:
                if not gpu.out_of_memory(e):
                    raise
                log(f"the graphics card ran out of memory writing the image ({e}); written again with {jobs} processes")
                card = None
                cp_ = gpu.card()
                cp_.get_default_memory_pool().free_all_blocks()
                cp_.get_default_pinned_memory_pool().free_all_blocks()
        if card is None:
            meta["stats"] = write_iso(out, layout, spiral, total, writing_progress, jobs, gpu=None)
        how = "on the graphics card" if card is not None else f"with {jobs} process{'es' if jobs > 1 else ''}"
        if card is not None:                               # its arrays freed (the stripe-free pass needs the room)
            del card
            cp_ = gpu.card()
            cp_.get_default_memory_pool().free_all_blocks()
            cp_.get_default_pinned_memory_pool().free_all_blocks()
        else:
            del card
        log(f"wrote {out} ({os.path.getsize(out) / 2**30:.2f} GiB) in {time.time() - t1:.0f}s {how}")
        holo = _holo_plan(layout, notes)
        steer, dark = bool((writing or {}).get("steer_po")), bool((writing or {}).get("dark_bg"))
        if log is not say:
            # what is written now is a draft when pictures written stripe-free or the whole disc's writing follow
            if holo or steer or dark:
                say(f"底稿写好了，用了 {time.time() - t1:.0f} 秒。")
            else:
                say(f"ISO 写好了，用了 {time.time() - t1:.0f} 秒。")
        if holo or steer or dark:                          # dvdgrating.holo: after the image is written
            from .holo import post
            side, c_po = {}, None
            meta["holo"] = {"file": os.path.basename(base + post.SIDECAR), "pictures": []}
            if holo:                                       # pictures written stripe-free: their frames again
                _release_models()
                step(1, 0.0)
                meta["holo"]["pictures"], arrays, c_po = post.rewrite(out, layout, spiral, holo, total, say, po=steer, dark=dark,
                                                                      views_cache=views_cache,
                                                                      progress=lambda k, f: step(1 + k, f))
                side.update(arrays)
            if steer or dark:                              # the PO rows and the background, over the whole image
                if c_po is None:
                    c_po = (np.zeros(0, dtype=np.int64), np.zeros((0, 91), dtype=np.uint8))
                step(len(own) - 1, 0.0)
                meta["holo"]["writing"], arrays = post.finish(out, layout, spiral, total, c_po, steer, dark, say,
                                                              progress=lambda f: step(len(own) - 1, f))
                side.update(arrays)
            np.savez_compressed(base + post.SIDECAR, **side)
        if hash_iso:
            meta["iso_sha256"] = file_sha256(out)
            log(f"SHA-256 {meta['iso_sha256']}")
    saver.join()
    if saving.get("error") is not None:
        raise saving["error"]
    with open(base + "_layout.json", "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    log(f"wrote {base}_layout.json")
    return {**meta, "layout_object": layout, "layout_path": base + "_layout.json"}


def _release_models():
    """The cut-out and depth models (onnxruntime, several GB of the graphics card while they are open) let go before
    an export uses the card; they open again when next needed."""
    import sys
    pkg = __name__.rsplit(".", 1)[0]
    for name, call in (("cutout", lambda m: m.release(force=True)), ("depth3d", lambda m: m.release())):
        m = sys.modules.get(f"{pkg}.{name}")
        if m is not None:
            try:
                call(m)
            except Exception:                              # letting go is a courtesy, never a reason to fail
                pass
    import gc
    gc.collect()


def _holo_plan(layout, notes):
    """holo.post.plan() for the pictures whose notes say "c_write" (none: [] without importing it)."""
    if not isinstance(notes, dict) or not any(isinstance(v, dict) and v.get("c_write") for v in notes.values()):
        return []
    from .holo import post
    return post.plan(layout.pictures, notes)


def _own_steps(layout, notes, writing):
    """The steps export_layout shows after the layout: 写 ISO, each picture written stripe-free (光栅拼接 / 二值全息 for a
    3D model), the whole disc (管住纠错字节, 暗背景)."""
    from .model3d.views import mosaic
    steer_on, dark_on = bool((writing or {}).get("steer_po")), bool((writing or {}).get("dark_bg"))
    steps = ["写 ISO"] + [f"{it['picture'].name}（" + ("光栅拼接" if it.get("model") and mosaic(it["model"]) else
                                                       "二值全息" if it.get("model") else "无横纹写法") + "）"
                          for it in _holo_plan(layout, notes)]
    if steer_on or dark_on:
        steps.append("整张盘（" + "、".join(w for w, on in (("管住纠错字节", steer_on), ("暗背景", dark_on)) if on) + "）")
    return steps


def _levels_sha256(pictures):
    """SHA-256 of every picture's levels one after another (the same as hashing their bytes joined, without
    joining them: with many views they are gigabytes)."""
    h = hashlib.sha256()
    for p in pictures:
        h.update(memoryview(np.ascontiguousarray(p.levels)).cast("B"))
    return h.hexdigest()


# What the image of a project is made by: raised whenever the same project comes out as another image (an image made
# by an older program is then not offered to be burned as it is: engine.cmd_iso_status). 13: the part
# written for the disc turned 90 degrees (presets.turn90_cells); layout files from before have none. 14: that part
# turned by as much as each cell needs (5-degree steps, up to 90) instead of 90 everywhere. 15: the way of turning
# recommended by the picture's span about the hub (clockwise beyond 180 degrees) when not chosen.
IMAGE_RULES = 15
PREVIEW_VIEWS = 12                    # a picture with more views shows 8 of them, evenly spread, in _design.png
PREVIEW_MOST_PX = 1600                # a picture's tile in _design.png is at most about this many pixels across


def write_previews(base, layout, preset, r_out):
    from PIL import Image
    from scipy.ndimage import gaussian_filter
    # what is written for every view: lit share per cell, smoothed to what an eye resolves at 50 cm.
    # One row per picture (pictures with more than four views wrap); overlay carriers follow their picture's views.
    rows = []
    for p in layout.pictures:
        shown = (range(p.n_views) if p.n_views <= PREVIEW_VIEWS
                 else sorted({int(round(x)) for x in np.linspace(0, p.n_views - 1, 8)}))
        # a large picture is shown on coarser cells (each the mean of f x f of its own, PREVIEW_MOST_PX across at most):
        # the eye's 0.06 mm blur is then less than a pixel
        f = max(1, int(np.ceil(max(p.nx, p.ny) / PREVIEW_MOST_PX)))

        def tile(s):
            s = np.asarray(s, dtype=np.float64)
            if f > 1:
                h, w = (s.shape[0] // f) * f, (s.shape[1] // f) * f
                s = s[:h, :w].reshape(h // f, f, w // f, f).mean(axis=(1, 3))
                s = gaussian_filter(s, 0.06 / (p.cell_mm * f)) if 0.06 / (p.cell_mm * f) >= 0.5 else s
            else:
                s = gaussian_filter(s, 0.06 / p.cell_mm)
            return np.pad(linear_to_srgb(np.clip(s, 0, 1)), ((4, 4), (4, 4)), constant_values=0.25)
        tiles = []
        for v in shown:
            tiles.append(tile(p.area_share(v) / p.turn_share(v) if p.interleave == "tracks" else p.area_share(v) * p.n_views))
        for o, ov in enumerate(p.overlays):
            scale = p.turn_share(ov.view) * ov.slot_share()
            tiles += [tile(p.overlay_shares(o)[s] / scale[s]) for s in range(len(ov.carriers))]
        per_row = len(tiles) if len(tiles) <= 5 else (3 if len(tiles) % 3 == 0 and len(tiles) % 4 else 4)
        for a in range(0, len(tiles), per_row):
            rows.append(np.concatenate(tiles[a:a + per_row], axis=1))
    w = max(r.shape[1] for r in rows)
    sheet = np.concatenate([np.pad(r, ((0, 0), (0, w - r.shape[1])), constant_values=0.25) for r in rows], axis=0)
    Image.fromarray((sheet * 255 + 0.5).astype(np.uint8)).save(base + "_design.png")

    # where things are on the disc (data side up, picture A on top)
    k = 8                                                        # px per mm
    n = 124 * k
    xs = (np.arange(n) + 0.5) / k - 62
    X, Y = np.meshgrid(xs, -xs)
    r = np.hypot(X, Y)
    img = np.full((n, n, 3), 255, np.uint8)
    img[r <= 60] = (205, 205, 215)
    img[(r >= preset.inner_mm) & (r <= r_out)] = (40, 40, 60)       # recorded, OFF byte
    img[(r > r_out) & (r <= preset.outer_mm)] = (150, 150, 175)     # blank dye
    img[r < 7.5] = (255, 255, 255)
    for p in layout.pictures:
        j, i, inside = p.cell_index(X, Y)
        inside &= (r >= preset.inner_mm) & (r <= r_out)             # a picture is written only where there is track
        # the mean of the views at the cells this picture shows only (the same numbers as the mean of the whole
        # views taken there)
        jj, ii = j[inside], i[inside]
        if p.n_views <= PREVIEW_VIEWS:
            mean = np.mean([p.levels[v][jj, ii] / max(p.gains[v], 1e-9) for v in range(p.n_views)], axis=0)
        else:                                                    # without a copy of every view at once
            mean = np.zeros(jj.shape)
            for v in range(p.n_views):
                mean += p.levels[v][jj, ii] / max(p.gains[v], 1e-9)
            mean /= p.n_views
        g = (linear_to_srgb(np.clip(mean, 0, 1)) * 215 + 40).astype(np.uint8)
        img[inside] = np.stack([g, g, g], axis=-1)
    Image.fromarray(img).save(base + "_disc.png")


def write_layout_md(path, meta, layout, notes, how_to_view=None):
    lines = [f"# 多视角图片盘布局：{meta['iso']}\n",
             f"- 几何标定：{meta['calibration']}。内径 {meta['geometry']['inner_mm']!r} mm，外径 {meta['geometry']['outer_mm']!r} mm，"
             f"{meta['geometry']['total_sectors']} 扇区，轨距系数 {meta['geometry']['pitch_linear']!r}、"
             f"{meta['geometry']['pitch_quadratic']!r}、{meta['geometry']['pitch_cubic']!r}；推导轨距 {meta['pitch_um']:.4f} µm。"
             + ("**注意：DiscImageStudio 里有一份与此不同的更新标定。**" if meta["calibration_differs_from_newest"] else ""),
             "- 标定必须属于要刻的这批盘：内径差几十纳米，画面就会被旋转并斜切几毫米。",
             f"- ISO 共 {meta['total_sectors']} 个扇区（{meta['total_sectors'] * 2048 / 2**30:.2f} GiB），"
             f"记录到半径 {meta['recorded_to_mm']:.2f} mm"
             + ("，写满标定容量。" if meta["full_capacity"] else "，更外侧保持空白。"),
             "- 坐标：从数据面看，图 A 在正上方；X 向右、Y 向上，单位 mm，原点是盘心。数据沿顺时针方向向外。",
             f"- 图片以外的区域全部写 0x{layout.off_byte:02X}；图片内不点亮的地方写 "
             + "、".join(sorted({f"0x{p.off_byte:02X}" for p in layout.pictures})) + "。",
             "- 字节切换："
             + ("所有切换都是确定的。" if not layout.bridges else "；".join(
                 f"0x{a:02X} 后面接 0x{b:02X} 时刻录机有两种写法可选，所以新一段的第一个字节改写成 0x{c:02X}" if c is not None
                 else f"0x{a:02X} → 0x{b:02X} 没有可用的过渡字节" for a, b, c in layout.bridges) + "。") + "\n",
             "## 图片\n", "| 图 | 中心 (mm) | 尺寸 (mm) | 小格 | 视角的分配 | 视角 → 载波 | 平均点亮比例 | 内容 |",
             "|---|---|---|---|---|---|---|---|"]
    if meta.get("dry_run"):
        lines.insert(1, "**这是 `--dry-run` 的结果：只有布局和预览，没有写 ISO。**\n")
    mode = {"tracks": "按轨道交替", "cells": "按小格交错", "tone": "色调光栅（各方向按小格分配）"}
    for p in layout.pictures:
        split = mode[p.interleave]
        if len(set(p.turn_counts)) > 1:
            split += f"，每 {p.cycle_turns} 圈各占 " + ":".join(str(c) for c in p.turn_counts)
        lines.append(f"| {p.name} | ({p.center_mm[0]:g}, {p.center_mm[1]:g}) | {p.size_mm[0]:g} × {p.size_mm[1]:g} | "
                     f"{p.cell_mm * 1000:g} µm，{p.nx} × {p.ny} | {split} | "
                     + "，".join(f"{v + 1} → {p.carrier_label(v)}" for v in range(p.n_views)) + " | "
                     + "，".join(f"{p.lit_share(v):.0%}" for v in range(p.n_views)) + f" | {notes[p.name]['source']} |")
    lines += ["\n## 载波\n", "| 字节 | 最强谱线 | 幅度（理想方波是 0.637） | 较弱的谱线（周期 µm : 幅度） | 把 550 nm 绿光送进眼睛所需的 u |",
              "|---|---|---|---|---|"]
    for key in meta["carriers"]:
        ln = carriers.line_spectrum([int(key, 16)])
        weak = "，".join(f"{p * T_UM:.3f} : {a:.3f}" for p, a in ln[1:4])
        lines.append(f"| {key} | {ln[0][0]:.2f}T = {ln[0][0] * T_UM:.3f} µm | {ln[0][1]:.3f} | {weak} | {meta['u_for_550nm'][key]:.3f} |")
    lines += ["\nu = sin(灯的方向) + sin(眼睛的方向)，两个角都从盘面法线量起、只算沿轨道切线方向的分量。"
              f"两眼相距 {meta['eye_sep_mm']:g} mm、离盘 {meta['eye_distance_mm']:g} mm 时，两眼的 u 相差 "
              f"{meta['eye_sep_mm'] / meta['eye_distance_mm']:.3f}。\n"]
    if meta.get("string_carriers"):
        lines += ["## 字节串载波\n",
                  "任意周期的载波是一条 91 字节的字节串，点亮的一段写它的前若干字节，每个同步帧重新起头（见 `dvdgrating/strings.py`）。"
                  "“周期版本”是同一载波周期相差 0.5% 的若干条字节串，按位置选用，让整幅画面在设计位置显示同一种颜色。\n",
                  "| 图 | 视角 | 标称周期 | 把 550 nm 送进眼睛所需的 u | 周期版本数 | 周期相对标称值 | 幅度（相对理想方波） | 有歧义的前缀长度（最多） |",
                  "|---|---|---|---|---|---|---|---|"]
        for r in meta["string_carriers"]:
            view = f"{r['view']}" + ("" if r["overlay_slot"] is None else f"（虹膜第 {r['overlay_slot']} 个载波）")
            lines.append(f"| {r['picture']} | {view} | {r['period_bits']:.2f}T = {r['period_um']:.3f} µm | {r['u_for_550nm']:.3f} | "
                         f"{r['variants']} | {r['period_factor'][0]:.3f} – {r['period_factor'][1]:.3f} | "
                         f"{r['amplitude_of_ideal'][0]:.2f} – {r['amplitude_of_ideal'][1]:.2f} | {r['bad_prefix_lengths']} |")
        lines.append("")
    if meta["switch_warnings"]:
        lines += ["## 字节切换警告\n"] + [f"- {w}" for w in meta["switch_warnings"]] + [""]
    if meta.get("disc") == "v3":
        try:
            from . import v3          # optional: not in every tree
        except ImportError:
            v3 = None
        if v3 is not None:
            lines += v3.how_to_view(notes)
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(lang.lines(lines)) + "\n")
            return
    if how_to_view is not None:
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lang.lines(lines + list(how_to_view))) + "\n")
        return
    if "B" in notes:
        b = notes["B"]
        lines += ["## 图 B（测试图）里有什么\n",
                  "- 左上角的 L 只写在第 1 视角（左眼），右上角的 R 只写在第 2 视角（右眼）。闭上一只眼应当只看到自己那个字母。",
                  f"- 中左是随机点立体图：只有两眼各看到自己的视角时，中间才会浮出一个 5 mm 见方的方块，"
                  f"高出盘面约 {b['rds_depth_mm']:.1f} mm；左右眼互换时它会陷下去。",
                  "- 中右三个圆：1 在盘面后 " + f"{-b['disc_depths_mm'][0]:.1f} mm，2 在盘面上，3 在盘面前 {b['disc_depths_mm'][2]:.1f} mm。",
                  "- 下方左侧是 7 级灰阶（线性亮度 0、0.05、0.1、0.2、0.4、0.7、1），右侧是 0.6 / 0.4 / 0.2 mm 周期的线对。\n"]
    lines += ["## 怎么看\n",
              "灯、盘心、眼睛三者同高，数据面朝自己、图 A 在上，离眼睛约 50 cm；灯在视线右侧约 20°"
              "（或者灯贴着脸，把盘的右边缘朝自己转约 10°）。慢慢左右转动盘面，停在黄绿色。"
              "颜色从左到右排成彩虹时，俯仰盘面直到整幅变成同一种颜色。\n"]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lang.lines(lines)) + "\n")
