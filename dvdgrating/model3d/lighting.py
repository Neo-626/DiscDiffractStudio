"""选光照: how a 3D model object is lit when its views are drawn.

An object's "model"."lighting", only there when it is not the default (no key: the three lights of render.RIG that
turn with each camera and RIG_ENV):

  {"mode": "camera" | "model",
   "lights": [{"az": degrees, "el": degrees, "power": brightness}, ...]      (0 to MAX_LIGHTS)
   "ambient": the even light everywhere (RIG_ENV = 0.30 by default),
   "shadow_side": None (the default: per material group the shadowed surface's own median, at most 0.8 of the lit
                  one) or a share 0..1 of the lit level (贴图原色两档明暗 and 白灰黑三档 only),
   "cast_shadows": bool (投影: a part between a light and a surface keeps that light off it)}

Every light is a directional one: no distance, its strength is its brightness. Its direction:
  mode "camera": turns with each view's camera, as the default rig does: az from straight at the camera towards its
                 right, el above; the camera's frame is render.Renderer.rig_for's (right, up = the picture's up,
                 towards the camera).
  mode "model":  fixed on the model, in the model's own axes (glTF: +Y up, the model faces +Z): az from +Z (its front)
                 towards +X, el above the horizontal. The views' lights then stay on the model from view to view.
The picture is exposed automatically after (render.Renderer.auto_exposure), so what counts is how bright the lights
are against each other and against the ambient light."""
import math

import numpy as np

MAX_LIGHTS = 4
MODES = ("camera", "model")
POWER_MAX = 20.0
AMBIENT_MAX = 3.0


def _rig_lights():
    from .render import RIG
    out = []
    for (x, y, z), e in RIG:
        v = np.array([x, y, z], dtype=np.float64)
        v /= np.linalg.norm(v)
        out.append({"az": round(math.degrees(math.atan2(v[0], v[2])), 2),
                    "el": round(math.degrees(math.asin(max(-1.0, min(1.0, v[1])))), 2), "power": float(e)})
    return out


def default():
    """The default lighting written out (the rig of render.RIG; what no "lighting" key means)."""
    from .render import RIG_ENV
    return {"mode": "camera", "lights": _rig_lights(), "ambient": float(RIG_ENV), "shadow_side": None,
            "cast_shadows": False}


def _number(v, what, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
        raise ValueError(f"光照的{what}要是数字，现在是 {v!r}。")
    v = float(v)
    if not lo <= v <= hi:
        raise ValueError(f"光照的{what}要在 {lo:g} 到 {hi:g} 之间，现在是 {v:g}。")
    return v


def checked(value):
    """An object's "lighting" checked and written out in full; None stays None (ValueError in words)."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("光照“lighting”要是一个对象：{\"mode\", \"lights\", \"ambient\", \"shadow_side\", \"cast_shadows\"}。")
    d = default()
    unknown = set(value) - set(d)
    if unknown:
        raise ValueError(f"光照里没有 {'、'.join(sorted(unknown))} 这一项。")
    mode = value.get("mode", d["mode"])
    if mode not in MODES:
        raise ValueError(f"光照的方式只有跟随镜头 camera 和固定在模型上 model，现在是 {mode!r}。")
    lights = value.get("lights", d["lights"])
    if not isinstance(lights, list) or len(lights) > MAX_LIGHTS:
        raise ValueError(f"光照的灯要是一个列表，最多 {MAX_LIGHTS} 盏。")
    out = []
    for i, L in enumerate(lights):
        if not isinstance(L, dict) or set(L) - {"az", "el", "power"}:
            raise ValueError(f"第 {i + 1} 盏灯要写成 {{\"az\", \"el\", \"power\"}}。")
        out.append({"az": _number(L.get("az", 0.0), f"第 {i + 1} 盏灯的水平角", -180.0, 180.0),
                    "el": _number(L.get("el", 0.0), f"第 {i + 1} 盏灯的仰角", -90.0, 90.0),
                    "power": _number(L.get("power", 1.0), f"第 {i + 1} 盏灯的亮度", 0.0, POWER_MAX)})
    ss = value.get("shadow_side", d["shadow_side"])
    cs = value.get("cast_shadows", d["cast_shadows"])
    if not isinstance(cs, bool):
        raise ValueError(f"光照的“投影”要是 true 或 false，现在是 {cs!r}。")
    return {"mode": mode, "lights": out, "ambient": _number(value.get("ambient", d["ambient"]), "环境光", 0.0, AMBIENT_MAX),
            "shadow_side": None if ss is None else _number(ss, "背光面亮度", 0.0, 1.0), "cast_shadows": cs}


def is_default(value):
    """True for None and for a lighting that is the default one (written as no key at all)."""
    if value is None:
        return True
    try:
        v = checked(value)
    except ValueError:
        return False
    d = default()
    if (v["mode"] != d["mode"] or v["cast_shadows"] or v["shadow_side"] is not None or abs(v["ambient"] - d["ambient"]) > 1e-9
            or len(v["lights"]) != len(d["lights"])):
        return False
    return all(abs(a["az"] - b["az"]) < 0.01 and abs(a["el"] - b["el"]) < 0.01 and abs(a["power"] - b["power"]) < 1e-6
               for a, b in zip(v["lights"], d["lights"]))


def unit(az_deg, el_deg):
    """(x, y, z) of a direction: x = sin(az) cos(el), y = sin(el), z = cos(az) cos(el)."""
    a, e = math.radians(az_deg), math.radians(el_deg)
    return np.array([math.sin(a) * math.cos(e), math.sin(e), math.cos(a) * math.cos(e)])


def angles(d):
    """(az, el) in degrees of a direction (any length)."""
    d = np.asarray(d, dtype=np.float64)
    d = d / max(float(np.linalg.norm(d)), 1e-12)
    return math.degrees(math.atan2(d[0], d[2])), math.degrees(math.asin(max(-1.0, min(1.0, float(d[1])))))


def camera_frame(cam, pivot, laid=0):
    """(right, up, back) of a camera at `cam` (design frame) as render.Renderer.rig_for takes it: back towards the
    camera from the pivot, level (in the plane the cameras sweep); up the picture's up (+Y). laid (arc.head_side:
    +1 / -1, the model lies along the track with its head towards +X / -X): up is the figure's up, square to back, so
    that the lights sit on the figure as they do on a standing one once the disc is turned for looking."""
    c = np.array([cam[0] - pivot[0], 0.0, cam[2] - pivot[2]], dtype=np.float64)
    c = c / max(float(np.linalg.norm(c)), 1e-12)
    if laid:
        up = np.array([float(np.sign(laid)), 0.0, 0.0])
        up = up - float(up @ c) * c
        up = up / max(float(np.linalg.norm(up)), 1e-12)
    else:
        up = np.array([0.0, 1.0, 0.0])
    return np.cross(up, c), up, c


def words(value):
    """The lighting in words, as the property panel says it."""
    if is_default(value):
        return "跟随镜头，默认三盏灯"                     # (ModelLighting.Words says the same)
    v = checked(value)
    on = sum(1 for L in v["lights"] if L["power"] > 0)
    out = ("跟随镜头" if v["mode"] == "camera" else "固定在模型上") + f"，{on} 盏灯"
    if v["cast_shadows"]:
        out += "，投影"
    if v["shadow_side"] is not None:
        out += f"，背光面 {v['shadow_side']:.2f}"
    return out
