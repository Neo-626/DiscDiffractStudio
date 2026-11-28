"""The 提示 rows of the desktop program: what the project check, the material health check and the place report say
about one object, as at most five short rows in plain words.

    hint_rows(issues, health, fit, obj) -> [{"key", "level", "colour", "text", "detail", "items"?, "action"?}, ...]

level: "red" (must be changed before export), "orange" (will visibly hurt the picture), "grey" (minor), "green" (all
fine). Red rows come first, then orange, then the green one (only when there is nothing red or orange), then grey.
"text" is one short sentence (at most 12 Chinese characters when the row has a button), "detail" what a click on the
row opens (may be empty when the title says it all); "items" splits the detail of a row that gathers several things
(the "more" row), each item may have its own action. No file paths, no T, arc minutes, u, nm and the like:
the engine's own texts (project.validate, health.check) keep them, the desktop program shows these words instead.

An action is what the row's button does, in the engine's protocol (dvdgrating/engine.py):
    {"label": "自动拉亮", "cmd": "auto_adjust"}                          the object's automatic brightening
    {"label": "缩小取帧范围", "cmd": "auto_span"}                        takes the frames again (slow)
    {"label": "自动会聚", "cmd": "update_object", "changes": {...}}     any change of the object
"slow": true when the object's frames are taken again (the window shows that it is waiting).
"""
import re

import numpy as np

from . import presets
from .presets import ProjectError

MAX_ROWS = 5
COLOURS = {"red": "#d93025", "orange": "#e8710a", "grey": "#9aa3ae", "green": "#1e8e3e"}
HEALTH_ROWS = ("dark", "shake", "uneven", "pan", "smear", "flat", "flicker", "black-area")   # rows about the material
GOOD_LIT = 0.33                  # adjust.AUTO_TARGET: what the automatic brightening aims at
SHAKE_LIMIT = "0.15"             # health.LIMIT_MM (0.145 mm, one arc minute at 50 cm), as shown in the rows


# ---------------------------------------------------------------- small helpers
def _tidy(text):
    """No ASCII spaces next to Chinese text (the rows are Chinese; a space there is only a place to break a line)."""
    return re.sub(r"(?<=[^\x00-\x7f]) +| +(?=[^\x00-\x7f])", "", str(text)).strip()


_PATH = re.compile(r"[A-Za-z]:[\\/]|\\\\|/[^/\s]+/|[\w.-]+\.(?:png|jpe?g|bmp|gif|tiff?|webp|mp4|mov|mkv|avi|npy|json)\b", re.I)
_JARGON = re.compile(r"\d\s*T(?![A-Za-z])|角分|(?<![A-Za-z])u(?![A-Za-z])|(?<![A-Za-z])nm(?![A-Za-z])|白场|线性光|每对中位"
                     r"|载波(?!范围)")


def plain_enough(text):
    """Can an engine text be shown as it is (no file path, no unit or technical word)?"""
    return not _PATH.search(str(text)) and not _JARGON.search(str(text))


def _row(key, level, text, detail="", action=None, items=None, fix=None):
    """One hint row. `fix`: what to do, said after the title ("…，往里挪或缩小一点") when there is no button doing it
    (a title such as "图的边上颜色偏蓝" alone does not say what to do)."""
    if fix and not action:
        text = f"{text}，{fix}"
    row = {"key": key, "level": level, "colour": COLOURS[level], "text": text, "detail": _tidy(detail)}
    if items:
        row["items"] = [{**it, "text": _tidy(it["text"])} for it in items]
    if action:
        row["action"] = action
    return row


def _number(text, pattern, default=None):
    m = re.search(pattern, str(text))
    return float(m.group(1)) if m else default


def _place_with_arrow(obj, arrow):
    """The object's place (as studio.model.Frame.place writes it) with another arrow, or None."""
    try:
        p = presets.Place(obj)
    except (ProjectError, KeyError, TypeError, ValueError):
        return None
    return {"center_mm": [round(p.centre[0], 2), round(p.centre[1], 2)],
            "size_mm": [round(p.own_size[0], 1), round(p.own_size[1], 1)], "arrow_deg": round(float(arrow) % 360.0, 1)}


def _arrow_now(obj):
    try:
        p = presets.Place(obj)
    except (ProjectError, KeyError, TypeError, ValueError):
        return None, None
    return p.centre, (presets.ARROW_UPRIGHT + p.turn_deg) % 360.0


def _arrow_action(obj, arrow, label=None):
    place = _place_with_arrow(obj, arrow)
    if place is None:
        return None
    c, _ = _arrow_now(obj)
    name = presets.arrow_name(c, arrow) if c is not None else None
    return {"label": label or ("改成" + name if name and name != "正放" else "改成正放" if name else "转箭头"),
            "cmd": "update_object", "changes": {"place": place}}


def _effect_fix(obj, preset):
    """(action, words after the change) that turn the arrow to the way of looking the effect needs."""
    c, now = _arrow_now(obj)
    if c is None:
        return None, ""
    arrow = presets.arrow_for(preset, c, now)
    if abs((arrow - now + 180.0) % 360.0 - 180.0) < 0.05:
        return None, ""
    # (without the note's "正着放在这里只能……" sentence: the row's own detail says how it is looked at now)
    return _arrow_action(obj, arrow), "改好以后：" + presets.view_note(preset, c, arrow, why=False)


def _span_action(obj, health, source_frames, label):
    """缩小 / 放宽取帧范围 (server.Editor.auto_span), when the object has more source frames than it uses."""
    src = obj.get("source") if isinstance(obj.get("source"), dict) else None
    used = len(obj["frames"]) if isinstance(obj.get("frames"), list) else 2
    kind = (health or {}).get("kind")
    if not src or not source_frames or source_frames <= used or kind not in ("turn", "stereo", "tilt", "color"):
        return None
    return {"label": label, "cmd": "auto_span", "slow": True}


# ---------------------------------------------------------------- the rows
def _error_row(issue, obj, preset):
    code, msg = issue.get("code"), str(issue.get("message", ""))
    if code == "overlap":                                # only a test chart under another picture
        m = re.search(r"被对象\s*(.+?)\s*盖住", msg)
        other = m.group(1) if m else "别的图"
        return _row("overlap", "red", f"测试图被{other}盖住了", "测试图不能被盖住，拖开哪一幅都行。", fix="拖开一点")
    if code == "material":
        if msg.startswith("找不到素材"):
            return _row("material", "red", "找不到素材文件",
                        "素材文件被移走、改了名或者删了。也可以删掉这幅图重新放。", fix="把文件放回原处")
        return _row("material", "red", "素材读不出来", "", fix="删掉重新放")
    if code == "place":
        action, after = _effect_fix(obj, "color")
        return _row("colour-place", "red", "彩色动画要左右转着看",
                    "左眼、右眼各看一组颜色，现在这个观看方向只能上下俯仰着看。" + after, action,
                    fix="把箭头转到指向或背向盘心")
    if code == "colorflip-place":
        action, after = _effect_fix(obj, "colorflip")
        return _row("colorflip-place", "red", "彩色两帧切换要俯仰着看",
                    "两只眼睛看同一组颜色，现在这个观看方向是左右转着看。" + after, action,
                    fix="把箭头转到沿圆周")
    if code == "frames":
        n = _number(msg, r"现在是\s*(\d+)")
        now = f"现在是{n:.0f}帧。" if n is not None else ""
        if preset == "animation":
            detail = f"黑白动画要2到{presets.MAX_FRAMES}帧，{now}"
        elif preset == "color":
            detail = f"彩色动画最多6帧，载波范围选“加宽”时最多9帧。{now}也可以自己选帧。"
        else:
            detail = msg
        return _row("frames", "red", "帧数不对", detail, fix="在“取帧”里改帧数")
    if code == "area":
        return _row("area", "red", "整幅图在可刻录范围外", "", fix="往盘心挪")
    if code == "name":
        return _row("name", "red", "名字重复了", _tidy(msg), fix="改个名字")
    if code == "distance":
        return _row("distance", "red", "观看距离不对", msg, fix="改观看距离")
    if code == "period":
        if isinstance(obj.get("model"), dict):             # a 3D model: back to its default band
            action = {"label": "改回默认", "cmd": "update_object", "changes": {"period_range": "default"}, "slow": True}
            return _row("period", "red", "这幅图的设置有错", "有几帧的周期超出了能写出来的范围。把“载波范围”改回默认。", action)
        action = ({"label": "改回标准", "cmd": "update_object", "changes": {"period_range": "standard"}, "slow": True}
                  if preset in ("animation", "color") and obj.get("periods") is not None else None)
        return _row("period", "red", "这幅图的设置有错", "有几帧的周期超出了能写出来的范围。"
                    + ("把“载波范围”改回标准。" if action else ""), action)
    if code == "size":
        return _row("size", "red", "图太小了", "宽和高都要至少8个小格。", fix="放大一点")
    if code == "adjust":
        return _row("adjust", "red", "调色的数值有错", "只有手改工程文件才会这样。", fix="点“重置”")
    # errors that come from using the window, each with a row of its own (not the hand-edited file's catch-all)
    if code == "hub":                                     # 无横纹写法 or a 3D model dragged across the line through the hub
        return _row("hub", "red", "伸过了盘心那条线", "无横纹写法和 3D 模型要整幅图在盘心的一侧。", fix="往外挪或缩小一点")
    if code == "figure-place":                            # 人物浮动 with a part in colour, looked at by tilting
        action, after = _effect_fix(obj, "color")
        return _row("figure-place", "red", "人物浮动要左右转着看",
                    "人物或背景勾了彩色，现在这个观看方向只能上下俯仰着看。" + after, action,
                    fix="把箭头转到指向或背向盘心")
    if code == "c-write":
        return _row("c-write", "red", "这幅图不能用无横纹写法", msg if plain_enough(msg) else "")
    detail = "工程文件里这幅图的设置写错了。"
    if plain_enough(msg):
        detail += "原文：" + msg
    return _row(code or "error", "red", "这幅图的设置有错", detail)


def _hint_rows(issues, obj, preset, fit, kind_now):
    """Rows from the project check's hints: (orange rows about the effect itself, other orange rows, grey rows)."""
    effect, orange, grey = [], [], []
    face = (fit or {}).get("facing") if isinstance(fit, dict) else None
    for i in issues:
        if i.get("level") != "hint":
            continue
        code, msg = i.get("code"), str(i.get("message", ""))
        if code == "place":                                   # stereo (or the test chart) looked at by tilting
            action, after = _effect_fix(obj, preset)
            effect.append(_row("no-depth", "orange", "这样放没有立体感",
                               "现在这个观看方向只能上下俯仰着看，两只眼睛看到的一样。" + after, action,
                               fix="把箭头转到指向或背向盘心"))
        elif code == "flip-place":                            # a two-frame flip looked at by turning
            action, after = _effect_fix(obj, "flip")
            effect.append(_row("no-flip", "orange", "这样放不会切换",
                               "现在这个观看方向是左右转着看，两幅图会分给左右眼。" + after, action,
                               fix="把箭头转到沿圆周"))
        elif code == "distance":
            effect.append(_distance_row(obj))
        elif code == "area":
            inside = (fit or {}).get("inside_share")
            pct = max(1, round(100 * (1 - inside))) if inside is not None else int(_number(msg, r"有\s*(\d+)%", 1))
            orange_level = pct >= 10
            row = _row("area", "orange" if orange_level else "grey", "有一块超出可刻录范围" if orange_level else "有一小块超出可刻录范围",
                       f"约{pct}%的画面落在能刻的圈外，那一块刻不上。", fix="往里挪或缩小一点")
            (orange if orange_level else grey).append(row)
        elif code == "reach":                                 # single-byte carriers, no compensation
            a = (fit or {}).get("half_angle_deg")
            a = _number(msg, r"最远\s*(\d+)", 0.0) if a is None else a
            detail = f"图的边上离它的中线最远{a:.0f}°。这种效果的颜色不随位置补偿，离中线越远越偏蓝，约45°以外就看不到了。"
            if a > 45:
                orange.append(_row("reach", "orange", "图的边上有一块看不到", detail, fix="缩小或往钟点方向挪"))
            else:
                grey.append(_row("reach", "grey", "图的边上颜色偏蓝", detail, fix="缩小或往钟点方向挪"))
        elif code == "facing":
            need = presets.needed_view(preset)
            if need is not None and need != kind_now:          # the effect's own row says what to do
                continue
            if not face:
                continue
            share, nm = face.get("eyes_share"), face.get("centre_nm")
            if not ((share is not None and share < 0.95) or (nm is not None and abs(nm - 550.0) > 20.0)):
                continue                                       # off by a little: hardly anything lost
            best = face.get("best_arrow_deg")
            c, _ = _arrow_now(obj)
            name = presets.arrow_name(c, best) if c is not None and best is not None else None
            lost = (f"两只眼看到的差别只剩约{100 * share:.0f}%，" if share is not None else "两只眼不是同时换帧，")
            grey.append(_row("facing", "grey", f"观看方向偏了{face['delta_deg']:.0f}°",
                             f"{lost}中间的颜色也会偏。点“对准”把箭头转到{name or '最合适的方向'}。",
                             _arrow_action(obj, best, "对准") if best is not None else None))
        elif code == "reverse":                                # a picture with its own colours keeps its order
            grey.append(_row("reverse", "grey", "这幅图不跟着“转向反转”", msg))
        elif code == "turn90":                                 # part of it is looked at with the disc turned in its plane
            share = (fit or {}).get("turn90_share")
            share = _number(msg, r"约\s*(\d+)%", 0.0) / 100 if share is None else share
            short = (fit or {}).get("short_share", 0.0) or 0.0
            most = (fit or {}).get("spin_max_deg", 90.0) or 90.0
            cw = (fit or {}).get("spin_ways") == "clockwise"
            grey.append(_row("turn90", "grey", "两边要转盘看",
                             f"能刻上的画面里约{100 * share:.0f}%（图的左右两边）要转盘看：盘面正对自己，像拧方向盘那样在盘面内转，"
                             f"离中线越远转得越多，最多约{most:.0f}°，" + ("都往右转" if cw else "有的地方往右转、有的往左转")
                             + "；转到那里再左右转着看。预览下面拖“转盘”可以看，下面“大图”里可以换转法。"))
            if short >= 0.10:
                orange.append(_row("short", "orange", "边上有一块看不全",
                                   f"能刻上的画面里约{100 * short:.0f}%怎么转都写不全，那里只在一部分角度亮。", fix="缩小或往钟点方向挪"))
        elif code in ("brightness", "colour", "filler-line", "viewing", "stripes"):
            continue                                           # model values, or said elsewhere (the frames note)
        elif plain_enough(msg):
            grey.append(_row(code or "hint", "grey", "还有一条小提示", msg))
    return effect, orange, grey


def _distance_row(obj):
    """An animation designed for a viewing distance too near for its number of frames, or a stereo pair for one
    too near for its two views."""
    stereo = obj.get("preset") == "stereo"
    n = 2 if stereo else len(obj["frames"]) if isinstance(obj.get("frames"), list) else 0
    try:
        eye = presets.eye_distance_of(obj)
        fit = presets.animation_fit(n, eye)
    except (ProjectError, KeyError, TypeError, ValueError):
        return _row("distance", "orange", "这么近看帧太多了", "按这个观看距离，帧排不下。")
    need_cm = int(np.ceil(fit["min_distance_mm"] / 10))
    if stereo:
        return _row("distance", "orange", "这么近看立体排不下",
                    f"按 {eye / 10:g} cm 看，两只眼不能同时看到各自那一张。",
                    {"label": f"按 {need_cm} cm 设计", "cmd": "update_object", "changes": {"eye_distance_mm": float(need_cm * 10)}})
    most = f"可以减到{fit['max_frames']}帧，或者" if fit["max_frames"] else "可以"
    return _row("distance", "orange", "这么近看帧太多了",
                f"按 {eye / 10:g} cm 看 {n} 帧，两只眼都看得到画面的角度变小，转到头时跳得更厉害。{most}按 {need_cm} cm 以上设计。",
                {"label": f"按 {need_cm} cm 设计", "cmd": "update_object", "changes": {"eye_distance_mm": float(need_cm * 10)}})


def _health_rows(health, obj, source_frames):
    """Rows from the material health check: (orange rows, grey rows, clauses for the details of other rows)."""
    orange, grey, clauses = [], [], []
    checks = {c["key"]: c for c in health.get("checks", [])}
    kind = health.get("kind")
    src = obj.get("source")
    if isinstance(src, dict) and (isinstance(src.get("float"), dict) or isinstance(src.get("model"), dict)):
        # (a 3D model's views likewise: cameras on its arc, made here)
        # 人物浮动: its frames are made here, the background sliding by a set step on purpose. What the checks say
        # of a camera that pans, shakes, moves too little or changes its exposure is not about this object (and
        # "自动会聚" would undo the sliding).
        for key in ("vertical_mm", "roll_edge_mm", "zoom_edge_mm", "pan_uneven", "pan", "spread", "light"):
            checks.pop(key, None)

    def level(key):
        return checks[key]["level"] if key in checks else None

    dark = checks.get("dark_area")
    dark_text = f"{100 * dark['value']:.0f}%的画面几乎全黑，黑的地方刻上去看不见。" if dark and dark.get("value") is not None else ""
    b = checks.get("brightness")
    if b and b["level"] == "bad":
        orange.append(_row("dark", "orange", "画面偏暗，会看不清",
                           f"画面主体的亮度只有理想的{100 * b['value'] / GOOD_LIT:.0f}%左右。{dark_text}"
                           "点“自动拉亮”，或者把黑边裁掉、换亮一点的素材。", {"label": "自动拉亮", "cmd": "auto_adjust"}))
    elif b and b["level"] == "ok":
        clauses.append("画面稍微有点暗，不严重。" + dark_text)
    elif dark and dark_text:
        grey.append(_row("black-area", "grey", "画面有大片黑底",
                         dark_text + "盘上那里会被底光盖住。", fix="裁掉黑边"))

    shake = [k for k in ("vertical_mm", "roll_edge_mm", "zoom_edge_mm") if level(k) == "bad"]
    if shake:
        words = {"vertical_mm": "上下错开", "roll_edge_mm": "边上转动", "zoom_edge_mm": "边上缩放"}
        parts = "、".join(f"{words[k]}约 {checks[k]['value']:.2f} mm" for k in shake)
        orange.append(_row("shake", "orange", "画面在晃",
                           f"前后两帧{parts}，超过 {SHAKE_LIMIT} mm 就看得出来，会有重影。"
                           "软件不修，缩小取帧范围常能减轻。", fix="用三脚架或转台重拍"))
    elif any(level(k) == "ok" for k in ("vertical_mm", "roll_edge_mm", "zoom_edge_mm")):
        clauses.append("画面还有一点晃，不严重。")

    pu = checks.get("pan_uneven")
    if pu and pu["level"] == "bad":
        orange.append(_row("uneven", "orange", "镜头走得忽快忽慢",
                           f"对齐以后还剩约 {pu['value']:.2f} mm 的来回晃，超过 {SHAKE_LIMIT} mm 就看得出来，会有重影。"
                           "缩小取帧范围通常能减轻；不行就换一段镜头匀速转的素材。",
                           _span_action(obj, health, source_frames, "缩小取帧范围"), fix="换一段镜头匀速转的素材"))
    elif pu and pu["level"] == "ok":
        clauses.append("镜头走得稍微不匀，不严重。")

    pan = checks.get("pan")
    if pan and pan["level"] == "bad":
        orange.append(_row("pan", "orange", "画面每帧往一边跑",
                           f"每一帧整幅往一边挪约 {pan['value']:.2f} mm，又没开会聚，会糊。点“自动会聚”让主体贴在盘面上。",
                           {"label": "自动会聚", "cmd": "update_object", "changes": {"converge": "auto"}, "slow": True}))

    sp = checks.get("spread")
    if sp and sp.get("value") is not None:
        med = sp["value"]
        from .health import SPREAD
        lo, hi = (SPREAD[kind][1], SPREAD[kind][2]) if kind in SPREAD else (0.0, 0.3)
        smaller = _span_action(obj, health, source_frames, "缩小取帧范围")
        wider = _span_action(obj, health, source_frames, "放宽取帧范围")
        if sp["level"] == "bad":
            if kind == "turn":
                orange.append(_row("smear", "orange", "前后帧差太多，会糊",
                                   f"现在相邻两帧远近错开约 {med:.2f} mm，清楚又有立体感要在 {lo:g} 到 {hi:g} mm。"
                                   "点“缩小取帧范围”自动算好、重新取帧，可以撤销。", smaller, fix="缩小取帧范围"))
            elif kind == "stereo":
                orange.append(_row("smear", "orange", "两张图差太多，看着累",
                                   f"两张图之间的视差约 {med:.2f} mm，舒服的是 {lo:g} 到 {hi:g} mm，太大看着会累、会糊。", smaller, fix="缩小取帧范围"))
            elif kind == "tilt":
                orange.append(_row("smear", "orange", "每步动作太大会跳",
                                   f"每一步的动作约 {med:.2f} mm，超过 {hi:g} mm 俯仰时会跳。", smaller, fix="缩小取帧范围"))
            elif kind == "color":
                orange.append(_row("smear", "orange", "前后帧差太多，出彩边",
                                   f"相邻帧错开约 {med:.2f} mm，彩色动画要在 {hi:g} mm 以内，不然三种颜色对不齐，出彩边。", smaller, fix="缩小取帧范围"))
        elif sp["level"] == "info" and kind == "turn":
            orange.append(_row("flat", "orange", "几乎没有立体感",
                               f"相邻两帧远近只错开约 {med:.2f} mm，看上去是平的。也可以换镜头绕着物体转的素材。",
                               wider, fix="放宽取帧范围"))
        elif sp["level"] == "info" and kind == "stereo":
            grey.append(_row("flat", "grey", "两张图几乎一样",
                             "看不出立体感。换一对差别大一点的图，或者放宽取帧范围。", wider, fix="换差别大一点的图"))
        elif sp["level"] == "ok":
            clauses.append({"turn": "前后帧差得稍多，有一点糊。", "stereo": "两张图差得稍多。", "tilt": "每一步动作稍大。",
                            "color": "有一点彩边。"}.get(kind, ""))

    li = checks.get("light")
    if li and li["level"] == "bad":
        orange.append(_row("flicker", "orange", "画面忽明忽暗",
                           f"相邻两帧亮度变化约{li['value']:.0f}%，超过10%就看得出来。光源也要保持不变。", fix="拍摄时固定曝光"))
    elif li and li["level"] == "ok":
        clauses.append("亮度有一点变化，不严重。")
    if "texture" in checks:
        clauses.append("画面纹理太少，有几项没法检查。")
    return orange, grey, [c for c in clauses if c]


def _rainbow_rows(issues, fit):
    """An orange row when the reach makes a tenth or more of the picture drift. The other experimental issues are no
    hints (the window marks experimental choices where they are made)."""
    for i in issues:
        if i.get("level") != "experimental" or i.get("code") != "reach":
            continue
        msg = str(i.get("message", ""))
        clamped = (fit or {}).get("clamped_longest")
        clamped = (_number(msg, r"约\s*(\d+)%", 0.0) / 100) if clamped is None else clamped
        a = (fit or {}).get("half_angle_deg")
        a = _number(msg, r"最远\s*(\d+)", 0.0) if a is None else a
        if clamped >= 0.10:
            return [_row("rainbow", "orange", "边上会出彩虹",
                         f"图的边上偏出去最远{a:.0f}°，约{100 * clamped:.0f}%的面积太偏，那里的颜色和画面会往边上漂，"
                         "像一道彩虹。", fix="缩小或往钟点方向挪")]
        return []
    return []


def hint_rows(issues, health, fit, obj, name=None, source_frames=None):
    """The 提示 rows of one object (at most MAX_ROWS).

    issues: project.validate's issues (only those of this object are used: give `name`, or only its own);
    health: health.check's report as the program keeps it ({"available": True, ...}), {"available": False, ...}
    when it could not be made, or None while it is being made; fit: presets.fit_report with "facing"
    (presets.facing_report), or None; obj: the object (as in the project file, or resolved); source_frames: how
    many frames its source has (to offer 缩小取帧范围, which takes the frames again from it)."""
    obj = obj if isinstance(obj, dict) else {}
    preset = obj.get("preset")
    if name is not None:
        issues = [i for i in issues if i.get("object") == name]
    try:
        kind_now = "turn" if presets.Place(obj).sideways else "tilt"
    except (ProjectError, KeyError, TypeError, ValueError):
        kind_now = None
    red = [_error_row(i, obj, preset) for i in issues if i.get("level") == "error"]
    if any(r["key"] == "colour-place" for r in red):          # (a 人物浮动 with its background in colour: said once)
        red = [r for r in red if r["key"] != "figure-place"]
    effect, orange, grey = _hint_rows(issues, obj, preset, fit, kind_now)
    orange += _rainbow_rows(issues, fit)
    clauses = []
    chart = preset == "chart"
    if not chart:
        if health is None:
            grey.append(_row("pending", "grey", "正在检查素材……"))
        elif not health.get("available"):
            if not red:
                grey.append(_row("unchecked", "grey", "这幅图没法检查",
                                 "素材读不出来，或者这幅图的设置有错。", fix="先按别的提示改"))
        else:
            h_orange, h_grey, clauses = _health_rows(health, obj, source_frames)
            orange = h_orange + orange
            grey = h_grey + grey
    orange = effect + orange
    # experimental issues are not hints; the window marks the experimental choices where they are made
    green = []
    if not red and not orange and (chart or (health is not None and health.get("available"))):
        green = [_row("ok", "green", "没有要改的" if chart else "素材检查都通过了", "".join(clauses))]
        clauses = []
    rows = red + orange + green + grey
    if clauses:                                                # "ok" findings of the material: a clause in the detail
        target = next((r for r in rows if r["key"] in HEALTH_ROWS), None)     # of a row about the material, if any
        if target is not None:
            target["detail"] = _tidy(target["detail"] + "".join(clauses))
    if len(rows) > MAX_ROWS:
        rest = rows[MAX_ROWS - 1:]
        rows = rows[:MAX_ROWS - 1] + [_row("more", "grey", f"还有{len(rest)}条", "\n".join(r["text"] for r in rest),
                                           items=[{"text": r["text"] + ("：" + r["detail"] if r["detail"] else ""),
                                                   **({"action": r["action"]} if r.get("action") else {})} for r in rest])]
    return rows
