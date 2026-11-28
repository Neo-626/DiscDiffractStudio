"""Minimal stand-alone glTF 2.0 reader (.glb, and .gltf with embedded / side-by-side buffers). numpy + PIL only.

    m = GLB(path)                      # parses the file; nothing is decoded until asked
    s = m.scene(zup=True)              # world-space triangle soup, posed (skins, morph weights, node transforms)
    s["pos"]  (T,3,3) float32          # corner positions, metres; zup=True gives Blender axes (x, -z_gltf, y_gltf)
    s["nrm"]  (T,3,3) or None          # corner normals (unit)
    s["tan"]  (T,3,4) or None          # tangent xyz + bitangent sign (as stored in the file)
    s["uv"]   (T,3,2) or None          # TEXCOORD_0; flip_v=True gives Blender's convention (v up)
    s["col"]  (T,3,4) or None          # COLOR_0 (linear, RGBA)
    s["mat"]  (T,) int32               # material index, -1 = none
    m.materials                        # normalised list of dicts (see _material)
    m.image(i)                         # decoded RGBA uint8, row 0 = top of the picture
    m.lights(zup=True), m.cameras(zup=True)
    m.scene(anim=[0, 1], time=t)       # pose from animations sampled at time t (seconds); Blender: t = frame / fps

Handles: GLB chunks, external / data-URI buffers, interleaved (byteStride) and sparse accessors, normalized integers,
matrix column padding, node hierarchy (matrix or TRS), skins (linear blend, any number of JOINTS_n/WEIGHTS_n sets),
morph targets (POSITION/NORMAL/TANGENT deltas, node or mesh weights), triangle strips/fans, negative-scale winding,
EXT_mesh_gpu_instancing, animations (STEP / LINEAR / CUBICSPLINE, incl. weights), KHR_lights_punctual, cameras,
KHR_texture_transform (kept raw), materials incl. every KHR extension (kept raw).
Not handled (raises NotImplementedError naming it): KHR_draco_mesh_compression, EXT_meshopt_compression,
KHR_texture_basisu images (KTX2) are listed but not decoded.
"""
import base64
import io
import json
import os
import struct
import time

import numpy as np

CTYPE = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
NCOMP = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}
UNSUPPORTED = ("KHR_draco_mesh_compression", "EXT_meshopt_compression", "KHR_meshopt_compression")


def _normalize(a):
    t = a.dtype
    if t == np.int8:
        return np.maximum(a.astype(np.float32) / 127.0, -1.0)
    if t == np.uint8:
        return a.astype(np.float32) / 255.0
    if t == np.int16:
        return np.maximum(a.astype(np.float32) / 32767.0, -1.0)
    if t == np.uint16:
        return a.astype(np.float32) / 65535.0
    if t == np.uint32:
        return (a.astype(np.float64) / 4294967295.0).astype(np.float32)
    return a.astype(np.float32)


def quat_to_mat(q):
    """q (...,4) as x,y,z,w -> (...,3,3)."""
    q = np.asarray(q, np.float64)
    q = q / np.maximum(np.linalg.norm(q, axis=-1, keepdims=True), 1e-300)
    x, y, z, w = q[..., 0], q[..., 1], q[..., 2], q[..., 3]
    R = np.empty(q.shape[:-1] + (3, 3))
    R[..., 0, 0] = 1 - 2 * (y * y + z * z); R[..., 0, 1] = 2 * (x * y - z * w); R[..., 0, 2] = 2 * (x * z + y * w)
    R[..., 1, 0] = 2 * (x * y + z * w); R[..., 1, 1] = 1 - 2 * (x * x + z * z); R[..., 1, 2] = 2 * (y * z - x * w)
    R[..., 2, 0] = 2 * (x * z - y * w); R[..., 2, 1] = 2 * (y * z + x * w); R[..., 2, 2] = 1 - 2 * (x * x + y * y)
    return R


def trs_matrix(t=None, r=None, s=None):
    M = np.eye(4)
    R = quat_to_mat(r if r is not None else (0, 0, 0, 1))
    S = np.asarray(s if s is not None else (1, 1, 1), np.float64)
    M[:3, :3] = R * S[None, :]
    if t is not None:
        M[:3, 3] = t
    return M


def _slerp(a, b, u):
    a = np.asarray(a, np.float64); b = np.asarray(b, np.float64)
    d = float(np.dot(a, b))
    if d < 0:
        b, d = -b, -d
    if d > 0.9995:
        q = a + u * (b - a)
    else:
        th = np.arccos(d)
        q = (np.sin((1 - u) * th) * a + np.sin(u * th) * b) / np.sin(th)
    return q / np.linalg.norm(q)


# Blender's glTF exporter maps Blender (x, y, z) -> glTF (x, z, -y); this is the inverse.
_ZUP = np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]], np.float64)


class GLB:
    def __init__(self, path_or_bytes, base_dir=None):
        t0 = time.perf_counter()
        if isinstance(path_or_bytes, (bytes, bytearray, memoryview)):
            data, self.path = bytes(path_or_bytes), None
        else:
            self.path = os.path.abspath(path_or_bytes)
            with open(self.path, "rb") as f:
                data = f.read()
        self.base_dir = base_dir or (os.path.dirname(self.path) if self.path else ".")
        self.bin = None
        if data[:4] == b"glTF":
            magic, version, length = struct.unpack_from("<4sII", data, 0)
            if version != 2:
                raise ValueError(f"glTF version {version} (only 2 is supported)")
            off, js = 12, None
            while off < min(length, len(data)):
                clen, ctype = struct.unpack_from("<II", data, off)
                chunk = memoryview(data)[off + 8:off + 8 + clen]
                if ctype == 0x4E4F534A:          # JSON
                    js = json.loads(bytes(chunk).decode("utf-8"))
                elif ctype == 0x004E4942 and self.bin is None:   # BIN
                    self.bin = chunk
                off += 8 + clen
            if js is None:
                raise ValueError("GLB without a JSON chunk")
            self.gltf = js
        else:                                    # plain .gltf (JSON text)
            self.gltf = json.loads(data.decode("utf-8-sig"))
        g = self.gltf
        used = set(g.get("extensionsUsed", []))
        self.extensions_used = sorted(used)
        self.extensions_required = sorted(g.get("extensionsRequired", []))
        bad = [e for e in UNSUPPORTED if e in used]
        if bad:
            raise NotImplementedError("compressed geometry needs a decoder: " + ", ".join(bad))
        self._buffers = {}
        self._acc_cache = {}
        self._img_cache = {}
        self.materials = [self._material(i, m) for i, m in enumerate(g.get("materials", []))]
        self.parse_seconds = time.perf_counter() - t0

    # ---------------------------------------------------------------- raw data
    def _buffer(self, i):
        if i in self._buffers:
            return self._buffers[i]
        b = self.gltf["buffers"][i]
        uri = b.get("uri")
        if uri is None:
            if self.bin is None:
                raise ValueError(f"buffer {i} has no uri and there is no BIN chunk")
            data = self.bin
        elif uri.startswith("data:"):
            data = memoryview(base64.b64decode(uri.split(",", 1)[1]))
        else:
            from urllib.parse import unquote
            with open(os.path.join(self.base_dir, unquote(uri)), "rb") as f:
                data = memoryview(f.read())
        self._buffers[i] = data
        return data

    def _view_bytes(self, i):
        bv = self.gltf["bufferViews"][i]
        buf = self._buffer(bv["buffer"])
        o = bv.get("byteOffset", 0)
        return buf[o:o + bv["byteLength"]]

    def _read(self, view, byte_offset, count, dtype, typ):
        """count elements of accessor type typ from a buffer view (honours byteStride and matrix column padding)."""
        bv = self.gltf["bufferViews"][view]
        buf = self._buffer(bv["buffer"])
        dt = np.dtype(dtype).newbyteorder("<")
        isz = dt.itemsize
        n = NCOMP[typ]
        rows = {"MAT2": 2, "MAT3": 3}.get(typ)
        col_bytes = rows * isz if rows else None
        padded = ((col_bytes + 3) // 4) * 4 if rows else None
        elem = (padded * rows) if rows and padded != col_bytes else n * isz
        stride = bv.get("byteStride") or elem
        start = bv.get("byteOffset", 0) + byte_offset
        if count == 0:
            return np.zeros((0, n), dt)
        need = start + (count - 1) * stride + elem
        if need > len(buf):
            raise ValueError(f"accessor runs past its buffer ({need} > {len(buf)})")
        if rows and padded != col_bytes:        # MAT2/MAT3 of 1- or 2-byte components: columns padded to 4 bytes
            raw = np.ndarray((count, elem), np.uint8, buf, start, (stride, 1)).copy()
            cols = [raw[:, c * padded:c * padded + col_bytes].copy().view(dt) for c in range(rows)]
            return np.concatenate(cols, axis=1)
        if stride == elem:
            return np.frombuffer(buf, dt, count * n, start).reshape(count, n)
        return np.ndarray((count, n), dt, buf, start, (stride, isz)).copy()

    def accessor(self, i, normalize=None):
        """Accessor i as a numpy array: (count,) for SCALAR, (count,n) for VECn, (count,k,k) row-major for MATk.
        Normalized integer accessors come back as float32 in [0,1] / [-1,1] (normalize=False keeps the integers)."""
        key = (i, normalize)
        if key in self._acc_cache:
            return self._acc_cache[key]
        a = self.gltf["accessors"][i]
        dt = CTYPE[a["componentType"]]
        typ, count = a["type"], a["count"]
        n = NCOMP[typ]
        if "bufferView" in a:
            arr = self._read(a["bufferView"], a.get("byteOffset", 0), count, dt, typ)
        else:
            arr = np.zeros((count, n), dt)
        sp = a.get("sparse")
        if sp:
            k = sp["count"]
            idx = self._read(sp["indices"]["bufferView"], sp["indices"].get("byteOffset", 0), k,
                             CTYPE[sp["indices"]["componentType"]], "SCALAR").ravel().astype(np.int64)
            val = self._read(sp["values"]["bufferView"], sp["values"].get("byteOffset", 0), k, dt, typ)
            arr = np.array(arr, copy=True)
            arr[idx] = val
        norm = a.get("normalized", False) if normalize is None else normalize
        if norm and dt != np.float32:
            arr = _normalize(arr)
        if typ == "SCALAR":
            arr = arr.reshape(count)
        elif typ.startswith("MAT"):
            k = int(round(n ** 0.5))
            arr = arr.reshape(count, k, k).transpose(0, 2, 1)     # stored column-major
        self._acc_cache[key] = arr
        return arr

    # ---------------------------------------------------------------- nodes
    def _local(self, node, over=None):
        if over is None and "matrix" in node:
            return np.array(node["matrix"], np.float64).reshape(4, 4).T
        o = over or {}
        return trs_matrix(o.get("translation", node.get("translation")), o.get("rotation", node.get("rotation")),
                          o.get("scale", node.get("scale")))

    def roots(self):
        g = self.gltf
        scenes = g.get("scenes")
        if scenes:
            return list(scenes[g.get("scene", 0)].get("nodes", []))
        child = {c for n in g.get("nodes", []) for c in n.get("children", [])}
        return [i for i in range(len(g.get("nodes", []))) if i not in child]

    def world_matrices(self, overrides=None):
        """{node index: 4x4 world matrix} for every node reachable from the active scene."""
        nodes = self.gltf.get("nodes", [])
        overrides = overrides or {}
        W = {}
        stack = [(r, np.eye(4)) for r in reversed(self.roots())]
        while stack:                              # depth-first, in document order
            i, P = stack.pop()
            M = P @ self._local(nodes[i], overrides.get(i))
            W[i] = M
            for c in reversed(nodes[i].get("children", [])):
                stack.append((c, M))
        return W

    # ---------------------------------------------------------------- animation
    def animations(self):
        return [{"name": a.get("name"), "channels": len(a["channels"]),
                 "duration": float(max(self.accessor(s["input"]).max() for s in a["samplers"])) if a["samplers"] else 0.0}
                for a in self.gltf.get("animations", [])]

    def sample_animation(self, anim, t):
        """{node: {'translation'|'rotation'|'scale'|'weights': value}} at time t (seconds)."""
        a = self.gltf["animations"][anim]
        out = {}
        for ch in a["channels"]:
            tg = ch["target"]
            if "node" not in tg:
                continue
            s = a["samplers"][ch["sampler"]]
            times = self.accessor(s["input"]).astype(np.float64)
            vals = self.accessor(s["output"]).astype(np.float64)
            path = tg["path"]
            interp = s.get("interpolation", "LINEAR")
            cubic = interp == "CUBICSPLINE"
            K = len(times)
            vals = vals.reshape(K * (3 if cubic else 1), -1)
            if cubic:
                vals = vals.reshape(K, 3, -1)
            if t <= times[0] or K == 1:
                v = vals[0, 1] if cubic else vals[0]
            elif t >= times[-1]:
                v = vals[-1, 1] if cubic else vals[-1]
            else:
                k = int(np.searchsorted(times, t, side="right") - 1)
                t0, t1 = times[k], times[k + 1]
                dt = t1 - t0
                u = (t - t0) / dt if dt > 0 else 0.0
                if interp == "STEP":
                    v = vals[k]
                elif cubic:
                    u2, u3 = u * u, u * u * u
                    v = ((2 * u3 - 3 * u2 + 1) * vals[k, 1] + (u3 - 2 * u2 + u) * dt * vals[k, 2]
                         + (-2 * u3 + 3 * u2) * vals[k + 1, 1] + (u3 - u2) * dt * vals[k + 1, 0])
                elif path == "rotation":
                    v = _slerp(vals[k], vals[k + 1], u)
                else:
                    v = (1 - u) * vals[k] + u * vals[k + 1]
            if path == "rotation":
                v = v / np.linalg.norm(v)
            out.setdefault(tg["node"], {})[path] = np.asarray(v, np.float64)
        return out

    # ---------------------------------------------------------------- geometry
    @staticmethod
    def _tri_indices(mode, idx):
        if mode == 4:
            return idx[: len(idx) // 3 * 3].reshape(-1, 3)
        if mode == 5:     # strip
            n = len(idx) - 2
            if n <= 0:
                return np.zeros((0, 3), np.int64)
            k = np.arange(n)
            even = (k % 2) == 0
            a = np.where(even, idx[k], idx[k + 1]); b = np.where(even, idx[k + 1], idx[k])
            return np.stack([a, b, idx[k + 2]], 1)
        if mode == 6:     # fan
            n = len(idx) - 2
            if n <= 0:
                return np.zeros((0, 3), np.int64)
            k = np.arange(n)
            return np.stack([np.full(n, idx[0]), idx[k + 1], idx[k + 2]], 1)
        return None       # points / lines: not surfaces

    def _primitive(self, prim, weights):
        A = prim["attributes"]
        if "extensions" in prim and any(e in prim["extensions"] for e in UNSUPPORTED):
            raise NotImplementedError("compressed primitive: " + ", ".join(prim["extensions"]))
        P = self.accessor(A["POSITION"]).astype(np.float64)
        N = self.accessor(A["NORMAL"]).astype(np.float64) if "NORMAL" in A else None
        T = self.accessor(A["TANGENT"]).astype(np.float64) if "TANGENT" in A else None
        UV = self.accessor(A["TEXCOORD_0"], normalize=True).astype(np.float32) if "TEXCOORD_0" in A else None
        C = None
        if "COLOR_0" in A:
            C = self.accessor(A["COLOR_0"], normalize=True).astype(np.float32)
            if C.shape[1] == 3:
                C = np.concatenate([C, np.ones((len(C), 1), np.float32)], 1)
        targets = prim.get("targets", [])
        if targets and weights is not None:
            P = P.copy(); N = None if N is None else N.copy(); T = None if T is None else T.copy()
            for w, tg in zip(weights, targets):
                if w == 0:
                    continue
                if "POSITION" in tg:
                    P += w * self.accessor(tg["POSITION"])
                if N is not None and "NORMAL" in tg:
                    N += w * self.accessor(tg["NORMAL"])
                if T is not None and "TANGENT" in tg:
                    T[:, :3] += w * self.accessor(tg["TANGENT"])
        if "indices" in prim:
            idx = self.accessor(prim["indices"]).astype(np.int64)
        else:
            idx = np.arange(len(P), dtype=np.int64)
        tri = self._tri_indices(prim.get("mode", 4), idx)
        joints = []
        k = 0
        while f"JOINTS_{k}" in A and f"WEIGHTS_{k}" in A:
            joints.append((self.accessor(A[f"JOINTS_{k}"], normalize=False).astype(np.int64),
                           self.accessor(A[f"WEIGHTS_{k}"], normalize=True).astype(np.float64)))
            k += 1
        return P, N, T, UV, C, tri, joints

    @staticmethod
    def _apply_linear(M3, v):
        """per-vertex (n,3,3) or shared (3,3) matrix times (n,3)."""
        if M3.ndim == 2:
            return v @ M3.T
        return np.einsum("nij,nj->ni", M3, v)

    def scene(self, zup=True, flip_v=True, anim=None, time=None, weights_override=None):
        """World-space triangle soup of every mesh instance in the active scene, posed."""
        t0 = __import__("time").perf_counter()
        g = self.gltf
        nodes = g.get("nodes", [])
        over = {}
        for a in ([] if anim is None else [anim] if isinstance(anim, int) else list(anim)):
            for ni, d in self.sample_animation(a, time).items():      # several animations (e.g. bones + face) combine
                over.setdefault(ni, {}).update(d)
        W = self.world_matrices(over)
        out = {k: [] for k in ("pos", "nrm", "tan", "uv", "col", "mat", "node", "part", "vid", "deformed")}
        has = {"nrm": True, "tan": True, "uv": True, "col": False}
        stats = {"skinned_nodes": 0, "morphed_nodes": 0, "instanced_nodes": 0, "weight_sum_fixed": 0}
        parts, n_vert = [], 0
        for ni, M in W.items():
            node = nodes[ni]
            if "mesh" not in node:
                continue
            mesh = g["meshes"][node["mesh"]]
            w = None
            if weights_override and ni in weights_override:
                w = weights_override[ni]
            elif ni in over and "weights" in over[ni]:
                w = over[ni]["weights"]
            else:
                w = node.get("weights", mesh.get("weights"))
            if w is not None and any(x != 0 for x in w):
                stats["morphed_nodes"] += 1
            inst = [np.eye(4)]
            gi = node.get("extensions", {}).get("EXT_mesh_gpu_instancing")
            if gi:
                at = gi["attributes"]
                cnt = self.gltf["accessors"][next(iter(at.values()))]["count"]
                tr = self.accessor(at["TRANSLATION"]) if "TRANSLATION" in at else np.zeros((cnt, 3))
                ro = self.accessor(at["ROTATION"]) if "ROTATION" in at else np.tile([0, 0, 0, 1.0], (cnt, 1))
                sc = self.accessor(at["SCALE"]) if "SCALE" in at else np.ones((cnt, 3))
                inst = [trs_matrix(tr[j], ro[j], sc[j]) for j in range(cnt)]
                stats["instanced_nodes"] += 1
            skin = g["skins"][node["skin"]] if "skin" in node else None
            morphed = bool(w is not None and any(x != 0 for x in w))
            for pi_, prim in enumerate(mesh["primitives"]):
                P, N, T, UV, C, tri, joints = self._primitive(prim, w)
                if tri is None or len(tri) == 0:
                    continue
                for IM in inst:
                    mi = prim.get("material", -1)
                    mname = g.get("materials", [{}] * (mi + 1))[mi].get("name") if mi >= 0 else None
                    parts.append({"name": " / ".join(x for x in (node.get("name") or mesh.get("name") or f"mesh {node['mesh']}",
                                                                 mname or (f"#{pi_}" if len(mesh["primitives"]) > 1 else None)) if x),
                                  "node": ni, "material": mi, "triangles": int(len(tri))})
                    deformed = morphed or (skin is not None and bool(joints))
                    if skin is not None and joints:
                        stats["skinned_nodes"] += 1
                        J = np.array([W[j] for j in skin["joints"]])
                        if "inverseBindMatrices" in skin:
                            J = J @ self.accessor(skin["inverseBindMatrices"]).astype(np.float64)
                        # spec: the skinned mesh node's own transform is ignored; joints give world space
                        B = np.zeros((len(P), 4, 4))
                        wsum = np.zeros(len(P))
                        for jj, ww in joints:
                            for c in range(jj.shape[1]):
                                B += ww[:, c, None, None] * J[jj[:, c]]
                                wsum += ww[:, c]
                        bad = (np.abs(wsum - 1) > 1e-3) & (wsum > 0)
                        if bad.any():
                            B[bad] /= wsum[bad, None, None]
                            stats["weight_sum_fixed"] += int(bad.sum())
                        zero = wsum == 0
                        if zero.any():      # unweighted vertices follow the mesh node
                            B[zero] = M
                        B = B @ IM if gi else B
                        L = B[:, :3, :3]
                        Pw = self._apply_linear(L, P) + B[:, :3, 3]
                        Nm = np.linalg.inv(L).transpose(0, 2, 1) if N is not None else None
                        flip = None
                    else:
                        MM = M @ IM
                        L = MM[:3, :3]
                        Pw = P @ L.T + MM[:3, 3]
                        Nm = np.linalg.inv(L).T if N is not None else None
                        flip = np.linalg.det(L) < 0
                    tri_ = tri[:, ::-1] if flip else tri
                    out["pos"].append(Pw[tri_].astype(np.float32))
                    if N is not None:
                        Nw = self._apply_linear(Nm, N)
                        Nw /= np.maximum(np.linalg.norm(Nw, axis=1, keepdims=True), 1e-12)
                        out["nrm"].append(Nw[tri_].astype(np.float32))
                    else:
                        has["nrm"] = False
                    if T is not None:
                        Tw = self._apply_linear(L, T[:, :3])
                        Tw /= np.maximum(np.linalg.norm(Tw, axis=1, keepdims=True), 1e-12)
                        out["tan"].append(np.concatenate([Tw, T[:, 3:4]], 1)[tri_].astype(np.float32))
                    else:
                        has["tan"] = False
                    if UV is not None:
                        uv = UV.copy()
                        if flip_v:
                            uv[:, 1] = 1.0 - uv[:, 1]
                        out["uv"].append(uv[tri_])
                    else:
                        has["uv"] = False
                        out["uv"].append(np.zeros((len(tri_), 3, 2), np.float32))
                    if C is not None:
                        has["col"] = True
                    out["col"].append((C if C is not None else np.ones((len(P), 4), np.float32))[tri_])
                    out["mat"].append(np.full(len(tri_), prim.get("material", -1), np.int32))
                    out["node"].append(np.full(len(tri_), ni, np.int32))
                    out["part"].append(np.full(len(tri_), len(parts) - 1, np.int32))
                    out["vid"].append((tri_ + n_vert).astype(np.int64))
                    out["deformed"].append(np.full(len(tri_), deformed, bool))
                    n_vert += len(P)
        res = {}
        for k, v in out.items():
            if k in has and not has[k]:
                res[k] = None
            else:
                res[k] = np.concatenate(v) if v else None
        if zup and res["pos"] is not None:
            R = _ZUP.astype(np.float32)
            res["pos"] = res["pos"] @ R.T
            if res["nrm"] is not None:
                res["nrm"] = res["nrm"] @ R.T
            if res["tan"] is not None:
                res["tan"][..., :3] = res["tan"][..., :3] @ R.T
        res["stats"] = stats
        res["parts"] = parts
        res["seconds"] = __import__("time").perf_counter() - t0
        return res

    # ---------------------------------------------------------------- materials & images
    def _texref(self, t):
        if not t:
            return None
        tex = self.gltf["textures"][t["index"]]
        ext = tex.get("extensions", {})
        src = tex.get("source")
        for e in ("EXT_texture_webp", "KHR_texture_basisu", "MSFT_texture_dds", "EXT_texture_avif"):
            if e in ext:
                src = ext[e]["source"] if src is None or e != "KHR_texture_basisu" else src
        r = {"image": src, "texcoord": t.get("texCoord", 0), "sampler": self.gltf.get("samplers", [{}])[tex["sampler"]]
             if "sampler" in tex else {}, "texture": t["index"]}
        if "scale" in t:
            r["scale"] = t["scale"]
        if "strength" in t:
            r["strength"] = t["strength"]
        if "extensions" in t:
            r["extensions"] = t["extensions"]      # e.g. KHR_texture_transform
        return r

    def _material(self, i, m):
        pbr = m.get("pbrMetallicRoughness", {})
        return {"index": i, "name": m.get("name"),
                "base_color": pbr.get("baseColorFactor", [1, 1, 1, 1]), "base_tex": self._texref(pbr.get("baseColorTexture")),
                "metallic": pbr.get("metallicFactor", 1.0), "roughness": pbr.get("roughnessFactor", 1.0),
                "mr_tex": self._texref(pbr.get("metallicRoughnessTexture")),
                "normal_tex": self._texref(m.get("normalTexture")), "occlusion_tex": self._texref(m.get("occlusionTexture")),
                "emissive": m.get("emissiveFactor", [0, 0, 0]), "emissive_tex": self._texref(m.get("emissiveTexture")),
                "alpha_mode": m.get("alphaMode", "OPAQUE"), "alpha_cutoff": m.get("alphaCutoff", 0.5),
                "double_sided": m.get("doubleSided", False), "extensions": m.get("extensions", {}), "extras": m.get("extras")}

    def image_info(self, i):
        im = self.gltf["images"][i]
        return {"name": im.get("name"), "mime": im.get("mimeType"), "uri": None if im.get("uri", "").startswith("data:") else im.get("uri"),
                "bytes": self.gltf["bufferViews"][im["bufferView"]]["byteLength"] if "bufferView" in im else None}

    def image_bytes(self, i):
        im = self.gltf["images"][i]
        if "bufferView" in im:
            return bytes(self._view_bytes(im["bufferView"]))
        uri = im["uri"]
        if uri.startswith("data:"):
            return base64.b64decode(uri.split(",", 1)[1])
        from urllib.parse import unquote
        with open(os.path.join(self.base_dir, unquote(uri)), "rb") as f:
            return f.read()

    def image(self, i):
        """Decoded RGBA uint8 (H,W,4), row 0 = top. glTF texcoord v=0 is the top row."""
        if i in self._img_cache:
            return self._img_cache[i]
        from PIL import Image
        with Image.open(io.BytesIO(self.image_bytes(i))) as im:
            a = np.asarray(im.convert("RGBA"))
        self._img_cache[i] = a
        return a

    # ---------------------------------------------------------------- lights & cameras
    def lights(self, zup=True):
        defs = self.gltf.get("extensions", {}).get("KHR_lights_punctual", {}).get("lights", [])
        W = self.world_matrices()
        R = _ZUP if zup else np.eye(3)
        res = []
        for ni, M in W.items():
            e = self.gltf["nodes"][ni].get("extensions", {}).get("KHR_lights_punctual")
            if not e:
                continue
            L = dict(defs[e["light"]])
            d = -M[:3, 2]
            L.update(node=self.gltf["nodes"][ni].get("name"), pos=(R @ M[:3, 3]).tolist(),
                     dir=(R @ (d / np.linalg.norm(d))).tolist())
            res.append(L)
        return res

    def cameras(self, zup=True):
        W = self.world_matrices()
        R = _ZUP if zup else np.eye(3)
        res = []
        for ni, M in W.items():
            n = self.gltf["nodes"][ni]
            if "camera" not in n:
                continue
            c = dict(self.gltf["cameras"][n["camera"]])
            d = -M[:3, 2]; up = M[:3, 1]
            c.update(node=n.get("name"), pos=(R @ M[:3, 3]).tolist(), dir=(R @ (d / np.linalg.norm(d))).tolist(),
                     up=(R @ (up / np.linalg.norm(up))).tolist())
            res.append(c)
        return res

    def summary(self):
        g = self.gltf
        return {"generator": g.get("asset", {}).get("generator"), "extensionsUsed": self.extensions_used,
                "extensionsRequired": self.extensions_required, "nodes": len(g.get("nodes", [])),
                "meshes": len(g.get("meshes", [])), "primitives": sum(len(m["primitives"]) for m in g.get("meshes", [])),
                "skins": len(g.get("skins", [])), "materials": len(g.get("materials", [])),
                "textures": len(g.get("textures", [])), "images": len(g.get("images", [])),
                "animations": len(g.get("animations", [])), "cameras": len(g.get("cameras", [])),
                "lights": len(g.get("extensions", {}).get("KHR_lights_punctual", {}).get("lights", [])),
                "morph_targets": max([len(p.get("targets", [])) for m in g.get("meshes", []) for p in m["primitives"]] or [0])}

