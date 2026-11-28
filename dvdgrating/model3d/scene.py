"""One model file, posed: triangles, materials, textures, parts; the warnings about the usual export mistakes; the mesh
file the window draws (DDMESH1, see Model.write_mesh).

Usual glTF export mistakes: the frame-0 pose instead of the current one; hidden MMD rigid bodies included; shape keys
next to applied modifiers leaving the unposed positions; MMD materials not converted, so no textures. Here a file with
animations can be posed at any frame (skins and morph weights applied, normals and tangents made again from the posed
mesh), parts can be left out, and the rigid bodies (unlit, untextured) start hidden."""
import os
import struct
import threading
import time

import numpy as np

from . import arc as arcs
from .gltf import GLB

MAX_TEXTURE_PX = 1024              # the window's copy of a texture: long side at most this
COMMON_FPS = (24, 25, 30, 50, 60)
_cache, _lock = {}, threading.Lock()
KEEP = 2


class ModelError(ValueError):
    """A file that cannot be used; the message is shown in the window."""


def open_model(path, frame=None):
    """The posed model of a file at a frame (None: as stored), kept for the next call (the newest KEEP)."""
    path = os.path.abspath(path)
    try:
        st = os.stat(path)
    except OSError as e:
        raise ModelError(f"打不开模型文件：{e.strerror or e}") from None
    key = (os.path.normcase(path), st.st_mtime_ns, st.st_size, None if frame is None else int(frame))
    with _lock:
        if key in _cache:
            m = _cache.pop(key)
            _cache[key] = m
            return m
    m = Model(path, frame)
    with _lock:
        _cache[key] = m
        while len(_cache) > KEEP:
            _cache.pop(next(iter(_cache)))
    return m


def _smooth_normals(pos, vid):
    """Area-weighted vertex normals of a triangle soup whose corners share original vertices by vid."""
    n = np.cross(pos[:, 1] - pos[:, 0], pos[:, 2] - pos[:, 0]).astype(np.float64)       # length = twice the area
    uniq, inv = np.unique(vid.reshape(-1), return_inverse=True)
    acc = np.zeros((uniq.size, 3))
    np.add.at(acc, inv, np.repeat(n, 3, axis=0))
    nv = acc[inv].reshape(-1, 3, 3)
    ln = np.linalg.norm(nv, axis=-1, keepdims=True)
    face = n[:, None, :] / np.maximum(np.linalg.norm(n, axis=-1, keepdims=True)[:, None, :], 1e-30)
    return np.where(ln > 1e-30, nv / np.maximum(ln, 1e-30), face).astype(np.float32)


def _tangents(pos, nrm, uv_up, vid):
    """Per-corner tangents (xyz, sign) from the UVs (v up, Blender's way, so the sign means what Blender's means)."""
    e1, e2 = (pos[:, 1] - pos[:, 0]).astype(np.float64), (pos[:, 2] - pos[:, 0]).astype(np.float64)
    d1, d2 = (uv_up[:, 1] - uv_up[:, 0]).astype(np.float64), (uv_up[:, 2] - uv_up[:, 0]).astype(np.float64)
    det = d1[:, 0] * d2[:, 1] - d2[:, 0] * d1[:, 1]
    r = np.where(np.abs(det) > 1e-20, 1.0 / np.where(det == 0, 1.0, det), 0.0)[:, None]
    T = (e1 * d2[:, 1:2] - e2 * d1[:, 1:2]) * r
    B = (e2 * d1[:, 0:1] - e1 * d2[:, 0:1]) * r
    uniq, inv = np.unique(vid.reshape(-1), return_inverse=True)
    at, ab = np.zeros((uniq.size, 3)), np.zeros((uniq.size, 3))
    np.add.at(at, inv, np.repeat(T, 3, axis=0))
    np.add.at(ab, inv, np.repeat(B, 3, axis=0))
    t, b = at[inv].reshape(-1, 3, 3), ab[inv].reshape(-1, 3, 3)
    n = nrm.astype(np.float64)
    t = t - (t * n).sum(-1, keepdims=True) * n
    ln = np.linalg.norm(t, axis=-1, keepdims=True)
    fallback = np.cross(n, np.array([0.0, 0.0, 1.0]))
    fallback = np.where(np.linalg.norm(fallback, axis=-1, keepdims=True) < 1e-6, np.cross(n, np.array([1.0, 0.0, 0.0])), fallback)
    t = np.where(ln > 1e-12, t / np.maximum(ln, 1e-30), fallback / np.maximum(np.linalg.norm(fallback, axis=-1, keepdims=True), 1e-30))
    sign = np.where((np.cross(n, t) * b).sum(-1) < 0, -1.0, 1.0)
    return np.concatenate([t, sign[..., None]], axis=-1).astype(np.float32)


def _guess_fps(glb):
    """Frames per second of the file's animations (glTF keeps seconds; Blender writes frame / fps): the common rate
    whose frame step the key times fit best, 30 if nothing fits."""
    steps = []
    for a in glb.gltf.get("animations", []):
        for s in a["samplers"]:
            t = np.unique(glb.accessor(s["input"]).astype(np.float64))
            if t.size > 1:
                steps.append(float(np.diff(t).min()))
    if not steps:
        return 30
    dt = min(steps)
    best = min(COMMON_FPS, key=lambda f: abs(dt * f - round(dt * f)) + 0.01 * abs(1 / f - dt))
    return int(best) if abs(dt * best - round(dt * best)) < 0.02 else 30


class Model:
    def __init__(self, path, frame=None):
        t0 = time.perf_counter()
        self.path, self.frame = path, None if frame is None else int(frame)
        try:
            self.glb = g = GLB(path)
        except NotImplementedError as e:
            raise ModelError(f"这个文件的网格用 Draco 压缩过，读不了：在 Blender 导出时不要勾“压缩”。{e}") from None
        except (ValueError, KeyError, IndexError, struct.error, UnicodeDecodeError) as e:
            raise ModelError(f"读不了这个模型文件，它不是有效的 glTF / GLB：{e}") from None
        self.fps = _guess_fps(g)
        anims = g.animations()
        self.animations = [{"name": a["name"] or f"动画 {k + 1}", "seconds": round(a["duration"], 4),
                            "frames": int(round(a["duration"] * self.fps)) + 1} for k, a in enumerate(anims)]
        use = None
        if self.frame is not None:
            if not anims:
                raise ModelError("这个文件没有动画，不能选帧")
            use = list(range(len(anims)))
        try:
            s = g.scene(zup=False, flip_v=False, anim=use, time=None if use is None else self.frame / self.fps)
        except (ValueError, KeyError, IndexError) as e:
            raise ModelError(f"读不了这个模型文件的网格：{e}") from None
        if s["pos"] is None or len(s["pos"]) == 0:
            raise ModelError("这个文件里没有三角形网格")
        self.pos = s["pos"].astype(np.float32)                        # (T, 3, 3) metres, glTF axes
        self.vid = s["vid"]
        self.mat = s["mat"].astype(np.int32)
        self.part = s["part"].astype(np.int32)
        self.parts = s["parts"]
        self._name_parts()
        deformed = s["deformed"]
        nrm = s["nrm"]
        if nrm is None:
            nrm = _smooth_normals(self.pos, self.vid)
            nrm[np.linalg.norm(nrm, axis=-1) < 0.5] = (0.0, 0.0, 1.0)  # a corner of nothing but degenerate triangles
        elif deformed.any():                                        # posed by bones or morphs: made again from the shape
            nrm = nrm.copy()
            made = _smooth_normals(self.pos[deformed], self.vid[deformed])
            ok = np.linalg.norm(made, axis=-1, keepdims=True) > 0.5   # else (only degenerate triangles there) the file's own
            nrm[deformed] = np.where(ok, made, nrm[deformed])
        self.nrm = nrm.astype(np.float32)
        uv = s["uv"] if s["uv"] is not None else np.zeros(self.pos.shape[:2] + (2,), np.float32)
        self.uv = uv.astype(np.float32)                              # glTF: (0, 0) at the top left of the image
        uv_up = self.uv.copy()
        uv_up[..., 1] = 1.0 - uv_up[..., 1]
        tan = s["tan"]
        if tan is None or deformed.any():
            made = _tangents(self.pos, self.nrm, uv_up, self.vid)
            tan = made if tan is None else np.where(deformed[:, None, None], made, tan)
        self.tan = tan.astype(np.float32)
        self.skinned = int(s["stats"]["skinned_nodes"])
        self.materials = g.materials
        self.lo = self.pos.reshape(-1, 3).min(axis=0)
        self.hi = self.pos.reshape(-1, 3).max(axis=0)
        self.warnings = self._warnings(s)
        for k, p in enumerate(self.parts):
            p["hidden"] = self._helper(p)
        self.seconds = time.perf_counter() - t0

    def _name_parts(self):
        """Short distinct names (the list shows them; hidden parts are kept by name): the material's
        name, with its object's where two parts share a material, numbered where that is not enough either."""
        nodes = self.glb.gltf.get("nodes", [])
        mats = self.glb.gltf.get("materials", [])

        def mat_name(p):
            mi = p.get("material", -1)
            return (mats[mi].get("name") if 0 <= mi < len(mats) else None) or None

        def node_name(p):
            n = nodes[p["node"]]
            return n.get("name") or f"mesh {n.get('mesh')}"
        base = [mat_name(p) or node_name(p) for p in self.parts]
        names = [b if base.count(b) == 1 else f"{b} · {node_name(p)}" if mat_name(p) else b for b, p in zip(base, self.parts)]
        seen = {}
        for k, n in enumerate(names):
            if names.count(n) > 1:
                seen[n] = seen.get(n, 0) + 1
                names[k] = f"{n} #{seen[n]}"
        for p, n in zip(self.parts, names):
            p["name"] = n

    # ---------------------------------------------------------------- warnings
    def _textured(self, m):
        return m.get("base_tex") is not None

    def _unlit(self, mi):
        if mi < 0:
            return False
        return "KHR_materials_unlit" in (self.materials[mi].get("extensions") or {})

    def _helper(self, part):
        """A part that is no part of the figure (MMD rigid bodies and joints come along when hidden objects are
        exported): unlit and untextured, or named so."""
        name = (part.get("name") or "").lower()
        if any(w in name for w in ("rigid", "剛体", "刚体", "joint", "ジョイント")):
            return True
        mi = part.get("material", -1)
        return self._unlit(mi) and not (mi >= 0 and self._textured(self.materials[mi]))

    def _warnings(self, s):
        out = []
        g = self.glb.gltf
        mats = self.materials
        if mats and not any(self._textured(m) for m in mats):
            white = all(all(abs(c - 1.0) < 1e-6 for c in m["base_color"][:3]) for m in mats)
            out.append("所有材质都没有贴图" + ("、都是白色" if white else "") + "：MMD 模型导出前要先选中它的全部网格，"
                       "点 MMD 面板 › 模型设定 › 材质 里的“转换给Blender”，英文界面叫 Convert to Blender；不然贴图不会进文件")
        if self.animations and self.frame is None:
            out.append("文件里带动画，现在用的是文件里存的姿势，Blender 默认导出的是第 0 帧：可以在这里选帧，"
                       "或在 Blender 导出时勾“使用当前帧作为物体静置状态的变换”")
        morph = any(p.get("targets") for m in g.get("meshes", []) for p in m["primitives"])
        if morph and not self.skinned and not self.animations:
            out.append("文件带形态键：Blender 同时开着“应用修改器”和“形态键”导出时，网格是没摆姿势的原样；关掉形态键再导出")
        helpers = [p for p in self.parts if self._helper(p)]
        if helpers:
            out.append(f"有 {len(helpers)} 个部件看起来不是人物本身，像 MMD 的刚体，先隐藏了；导出时勾“可见物体”就不会带上")
        return out

    # ---------------------------------------------------------------- for the window
    def info(self, hidden=None):
        return {"triangles": int(len(self.pos)), "bounds": [self.lo.tolist(), self.hi.tolist()],
                "parts": [{"name": p["name"], "triangles": p["triangles"], "hidden": bool(p["hidden"])} for p in self.parts],
                "animations": self.animations, "fps": self.fps, "frame": self.frame,
                "default_arc": arcs.default(self.bounds(hidden)), "warnings": list(self.warnings),
                "seconds": round(self.seconds, 3)}

    def shown(self, hidden=None):
        """Bool (T,) of the triangles drawn: every part but the hidden ones (names; None: the default hidden ones)."""
        if hidden is None:
            off = [k for k, p in enumerate(self.parts) if p["hidden"]]
        else:
            names = set(hidden)
            off = [k for k, p in enumerate(self.parts) if p["name"] in names]
        return ~np.isin(self.part, np.asarray(off, dtype=np.int32))

    def bounds(self, hidden=None):
        sel = self.shown(hidden)
        if not sel.any():
            return self.lo, self.hi
        p = self.pos[sel].reshape(-1, 3)
        return p.min(axis=0), p.max(axis=0)

    def texture(self, i, max_px=None):
        """RGBA uint8 (h, w, 4) of image i, row 0 at the top; shrunk to max_px on its long side when asked."""
        im = self.glb.image(i)
        if max_px and max(im.shape[:2]) > max_px:
            from PIL import Image
            h, w = im.shape[:2]
            f = max_px / max(h, w)
            im = np.asarray(Image.fromarray(im, "RGBA").resize((max(1, int(round(w * f))), max(1, int(round(h * f)))),
                                                                  Image.LANCZOS))
        return im

    def write_mesh(self, out_path):
        """The DDMESH1 file the window draws (every part; hidden ones flagged)."""
        order = np.argsort(self.part, kind="stable")
        tri_vid = self.vid[order]
        uniq, first, inv = np.unique(tri_vid.reshape(-1), return_index=True, return_inverse=True)
        pos = self.pos[order].reshape(-1, 3)[first]
        nrm = self.nrm[order].reshape(-1, 3)[first]
        uv = self.uv[order].reshape(-1, 2)[first]
        idx = inv.astype(np.uint32)
        part_of = self.part[order]
        images, tex_of = [], {}
        for m in self.materials:
            t = m.get("base_tex")
            if t is not None and t.get("image") is not None and t["image"] not in tex_of:
                tex_of[t["image"]] = len(images)
                images.append(t["image"])
        tmp = out_path + ".part"
        with open(tmp, "wb") as f:
            f.write(b"DDMESH1\0")
            f.write(struct.pack("<5i", 1, pos.shape[0], idx.size, len(self.parts), len(images)))
            f.write(np.asarray(self.lo, "<f4").tobytes() + np.asarray(self.hi, "<f4").tobytes())
            for i in images:
                im = np.ascontiguousarray(self.texture(i, MAX_TEXTURE_PX), dtype=np.uint8)
                f.write(struct.pack("<2i", im.shape[1], im.shape[0]))
                f.write(im.tobytes())
            starts = np.searchsorted(part_of, np.arange(len(self.parts) + 1))
            for k, p in enumerate(self.parts):
                name = (p["name"] or "").encode("utf-8")
                mi = p.get("material", -1)
                m = self.materials[mi] if mi >= 0 else {}
                t = m.get("base_tex")
                tid = tex_of.get(t["image"], -1) if t else -1
                mode = {"OPAQUE": 0, "MASK": 1, "BLEND": 2}.get(m.get("alpha_mode", "OPAQUE"), 0)
                f.write(struct.pack("<i", len(name)) + name)
                f.write(struct.pack("<3i", int(starts[k]) * 3, int(starts[k + 1] - starts[k]) * 3, tid))
                f.write(struct.pack("<4f", *[float(c) for c in (m.get("base_color") or [1, 1, 1, 1])[:4]]))
                f.write(struct.pack("<ifii", mode, float(m.get("alpha_cutoff", 0.5)), int(bool(m.get("double_sided"))),
                                    int(bool(p["hidden"]))))
            f.write(pos.astype("<f4").tobytes())
            f.write(nrm.astype("<f4").tobytes())
            f.write(uv.astype("<f4").tobytes())
            f.write(idx.astype("<u4").tobytes())
        os.replace(tmp, out_path)
        return out_path
