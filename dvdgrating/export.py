"""Write a disc out: the ISO, the layout files next to it and the preview pictures.

Used by dvdgrating/project.py (a project file). Files written next to <name>.iso: <name>_layout.json, <name>_layout.md,
<name>_cells.npz, <name>_design.png (what every view should show) and <name>_disc.png (where things are).
"""
import hashlib
import json
import os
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
        return f"DiscImageStudio 工程文件 {path}（修改于 {stamp}，SHA-256 {digest[:16]}…）"
    user = load_dis_user_presets()
    names = [k for k, v in user.items() if v.id == preset.id and k != preset.id]
    if preset.id in user:
        path = os.path.join(os.environ.get("LOCALAPPDATA", ""), "DiscImageStudio", "disc-presets.json")
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(path)))
        return f"DiscImageStudio 用户预设“{names[0] if names else preset.id}”（id {preset.id}，预设文件修改于 {stamp}）"
    return f"内置预设 {preset.id}"


def calibration_is_stale(preset):
    """True when DiscImageStudio's user presets hold a calibration different from this one."""
    newest = latest_dis_user_preset()
    return newest is not None and preset_to_meta(newest) != {**preset_to_meta(preset), "id": newest.id}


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
                  eye_sep=65.0, how_to_view=None, extra=None, progress=None, say=None, hash_iso=False):
    """Lay the built pictures out, write the layout files and previews and, unless dry_run, the ISO.

    how_to_view: Markdown lines for the layout file's last part (default: the text for a two-view disc).
    extra: more entries for <name>_layout.json. progress(done_blocks, all_blocks): called while
    the ISO is written (default: a line every 20 s). say(text): where the progress lines go (default: print).
    hash_iso: also work out the ISO's SHA-256 and put it into the layout file as "iso_sha256".
    Returns the layout file's contents (a dict), with "layout_object" holding the DiscLayout itself and
    "layout_path" the path of <name>_layout.json."""
    t0 = time.time() if t0 is None else t0
    if say is None:
        def say(text):
            print(text, flush=True)
    layout = DiscLayout(pictures, background)
    used = layout.bytes_used()
    problems = [f"0x{a:02X} -> 0x{b:02X}: no clean bridge byte, the recorder decides how the new run starts"
                for a, b, c in layout.bridges if c is None]
    for a, b, c in layout.bridges:
        say(f"switch 0x{a:02X} -> 0x{b:02X} " + ("has NO clean bridge (warning)" if c is None else f"goes through one 0x{c:02X}"))
    total = last_sector(layout, spiral) if stop_after_pictures else preset.total_sectors // 16 * 16
    r_out = float(spiral.radius_at_lba(total))
    if layout.outer_radius() > preset.outer_mm - 0.5:        # allowed: what lies outside is not written
        say(f"a picture reaches {layout.outer_radius():.2f} mm; the recordable area ends at {preset.outer_mm:.2f} mm, the rest of it is left out")
    say(f"halftoned {len(pictures)} picture(s) in {time.time() - t0:.1f}s; {total} sectors "
        f"({total * 2048 / 2**30:.2f} GiB), recorded out to {r_out:.2f} mm")
    for p in pictures:
        say(f"  {p.name}: {p.size_mm[0]:g} x {p.size_mm[1]:g} mm at {p.center_mm}, {p.nx} x {p.ny} cells, "
            f"{p.interleave} interleave, lit " + ", ".join(f"{p.carrier_label(v)} {p.lit_share(v):.0%}" for v in range(p.n_views)))

    # ---- files ---------------------------------------------------------------
    out_dir = os.path.dirname(os.path.abspath(out))
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.join(out_dir, os.path.splitext(os.path.basename(out))[0])
    layout.save_cells(base + "_cells.npz")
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
            "cells_sha256": hashlib.sha256(b"".join(p.levels.tobytes() for p in pictures)).hexdigest()}
    if extra:
        meta.update(extra)
    write_previews(base, layout, preset, r_out)
    write_layout_md(base + "_layout.md", meta, layout, notes, how_to_view)

    if not dry_run:
        t1 = time.time()
        last = [t1]

        def every_20s(done, n):
            if time.time() - last[0] > 20:
                last[0] = time.time()
                say(f"  {done / n:.0%} ({time.time() - t1:.0f}s)")

        jobs = resolve_jobs(jobs)
        meta["stats"] = write_iso(out, layout, spiral, total, progress or every_20s, jobs)
        say(f"wrote {out} ({os.path.getsize(out) / 2**30:.2f} GiB) in {time.time() - t1:.0f}s "
            f"with {jobs} process{'es' if jobs > 1 else ''}")
        if hash_iso:
            meta["iso_sha256"] = file_sha256(out)
            say(f"SHA-256 {meta['iso_sha256']}")
    with open(base + "_layout.json", "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    say(f"wrote {base}_layout.json")
    return {**meta, "layout_object": layout, "layout_path": base + "_layout.json"}


def write_previews(base, layout, preset, r_out):
    from PIL import Image
    from scipy.ndimage import gaussian_filter
    # what is written for every view: lit share per cell, smoothed to what an eye resolves at 50 cm.
    # One row per picture (pictures with more than four views wrap); overlay carriers follow their picture's views.
    rows = []
    for p in layout.pictures:
        if p.interleave == "tracks":
            shares = [p.area_shares()[v] / p.turn_share(v) for v in range(p.n_views)]
        else:
            shares = list(p.area_shares() * p.n_views)
        for o, ov in enumerate(p.overlays):
            scale = p.turn_share(ov.view) * ov.slot_share()
            shares += [p.overlay_shares(o)[s] / scale[s] for s in range(len(ov.carriers))]
        tiles = [np.pad(linear_to_srgb(np.clip(gaussian_filter(s.astype(np.float64), 0.06 / p.cell_mm), 0, 1)),
                        ((4, 4), (4, 4)), constant_values=0.25) for s in shares]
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
        mean = np.mean([p.levels[v] / max(p.gains[v], 1e-9) for v in range(p.n_views)], axis=0)
        g = (linear_to_srgb(np.clip(mean, 0, 1))[j[inside], i[inside]] * 215 + 40).astype(np.uint8)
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
