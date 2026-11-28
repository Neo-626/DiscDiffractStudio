"""投影 (cast shadows) of a 3D model's directional lights, on the graphics card.

For each light a shadow map: the model's triangles (the parts shown, alpha-tested with their material's texture as the
renderer's raster is) seen along the light's direction, orthographic, the depth of the nearest surface to the light in
each texel. A point is lit by that light by the share of the 3 x 3 texels round it (percentage closer filtering) whose
nearest surface is not in front of it by more than a small bias; the point is first moved off its surface along its
normal (towards the light) by a texel and a half, so that a surface does not shadow itself.

The maps cover the whole model (the triangles' extent across the light) in MAP_PX texels a side; a few are kept
(cameras that turn the lights with them make a map per light per view)."""
import numpy as np

from . import render as er

MAP_PX = 2048
KEEP = 12
NORMAL_BIAS_TEXELS = 1.5
DEPTH_BIAS_TEXELS = 2.0

_SRC = r'''
extern "C" __global__ void sm_raster(const float* P, const float* UV, const int* M, int T, const int* mat_base,
                                     const float* mat_alpha, const float* mat_cut, const unsigned char* atlas,
                                     const long long* off, const int* tw, const int* th,
                                     float ax, float ay, float az, float bx, float by, float bz, float dx, float dy, float dz,
                                     float u0, float v0, float texel, float dmin, int N, unsigned int* zbuf) {
    int t = blockIdx.x * blockDim.x + threadIdx.x;
    if (t >= T) return;
    int m = M[t];
    float ma = mat_alpha[m], cut = mat_cut[m];
    if (cut >= 0.f && ma < cut) return;
    float sx[3], sy[3], dep[3];
    for (int k = 0; k < 3; k++) {
        float px = P[9 * t + 3 * k], py = P[9 * t + 3 * k + 1], pz = P[9 * t + 3 * k + 2];
        sx[k] = (px * ax + py * ay + pz * az - u0) / texel - 0.5f;
        sy[k] = (px * bx + py * by + pz * bz - v0) / texel - 0.5f;
        dep[k] = -(px * dx + py * dy + pz * dz) - dmin + 1.f;          // > 0, smaller nearer the light
    }
    float area = (sx[1] - sx[0]) * (sy[2] - sy[0]) - (sx[2] - sx[0]) * (sy[1] - sy[0]);
    if (fabsf(area) < 1e-12f) return;
    int bid = mat_base[m];
    int xa = max(0, (int)ceilf(fminf(sx[0], fminf(sx[1], sx[2])))), xb = min(N - 1, (int)floorf(fmaxf(sx[0], fmaxf(sx[1], sx[2]))));
    int ya = max(0, (int)ceilf(fminf(sy[0], fminf(sy[1], sy[2])))), yb = min(N - 1, (int)floorf(fmaxf(sy[0], fmaxf(sy[1], sy[2]))));
    for (int y = ya; y <= yb; y++) {
        for (int x = xa; x <= xb; x++) {
            float l0 = ((sx[1] - x) * (sy[2] - y) - (sx[2] - x) * (sy[1] - y)) / area;
            float l1 = ((sx[2] - x) * (sy[0] - y) - (sx[0] - x) * (sy[2] - y)) / area;
            float l2 = 1.f - l0 - l1;
            if (l0 < -1e-6f || l1 < -1e-6f || l2 < -1e-6f) continue;
            if (bid >= 0 && cut >= 0.f) {
                float u = l0 * UV[6 * t] + l1 * UV[6 * t + 2] + l2 * UV[6 * t + 4];
                float v = l0 * UV[6 * t + 1] + l1 * UV[6 * t + 3] + l2 * UV[6 * t + 5];
                if (sample(atlas, off, tw, th, bid, u, v).w * ma < cut) continue;
            }
            float d = l0 * dep[0] + l1 * dep[1] + l2 * dep[2];
            atomicMin(&zbuf[(long long)y * N + x], __float_as_uint(fmaxf(d, 0.f)));
        }
    }
}

extern "C" __global__ void sm_test(const float* p, const float* nrm, int n, float ax, float ay, float az, float bx, float by,
                                   float bz, float dx, float dy, float dz, float u0, float v0, float texel, float dmin, int N,
                                   const unsigned int* zbuf, float nbias, float dbias, float* vis, int stride, int col) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    float nx = nrm[3 * i], ny = nrm[3 * i + 1], nz = nrm[3 * i + 2];
    float nn = rsqrtf(nx * nx + ny * ny + nz * nz + 1e-20f);
    nx *= nn; ny *= nn; nz *= nn;
    if (nx * dx + ny * dy + nz * dz < 0.f) { nx = -nx; ny = -ny; nz = -nz; }        // off the surface towards the light
    float px = p[3 * i] + nx * nbias, py = p[3 * i + 1] + ny * nbias, pz = p[3 * i + 2] + nz * nbias;
    float sx = (px * ax + py * ay + pz * az - u0) / texel - 0.5f;
    float sy = (px * bx + py * by + pz * bz - v0) / texel - 0.5f;
    float d = -(px * dx + py * dy + pz * dz) - dmin + 1.f;
    int cx = (int)rintf(sx), cy = (int)rintf(sy);
    float lit = 0.f;
    for (int yy = -1; yy <= 1; yy++)
        for (int xx = -1; xx <= 1; xx++) {
            int x = cx + xx, y = cy + yy;
            if (x < 0 || y < 0 || x >= N || y >= N) { lit += 1.f; continue; }
            unsigned int z = zbuf[(long long)y * N + x];
            if (z == 0xFFFFFFFFu || __uint_as_float(z) >= d - dbias) lit += 1.f;
        }
    vis[(long long)i * stride + col] = lit / 9.f;
}
'''
_MOD = None


def _kernels():
    global _MOD
    if _MOD is None:
        head = er._SRC.split("// project a disc point")[0]
        _MOD = er.cp.RawModule(code=head + _SRC, options=("--use_fast_math",))
    return _MOD.get_function("sm_raster"), _MOD.get_function("sm_test")


def _frame(d):
    """(a, b, d): an orthonormal frame with d (towards the light) as its third axis."""
    d = np.asarray(d, dtype=np.float64)
    d = d / max(float(np.linalg.norm(d)), 1e-12)
    h = np.array([0.0, 1.0, 0.0]) if abs(d[1]) < 0.9 else np.array([1.0, 0.0, 0.0])
    a = np.cross(h, d)
    a /= np.linalg.norm(a)
    return a, np.cross(d, a), d


class ShadowMaps:
    """The shadow maps of one renderer's model (render.Renderer), made when first asked for, a few kept."""

    def __init__(self, R, size=MAP_PX):
        self.R, self.N = R, int(size)
        self.maps = {}                                    # key: the direction rounded -> (frame, u0, v0, texel, dmin, zbuf)
        self.order = []
        self.made = 0

    def _map(self, d):
        cp = er.cp
        key = tuple(np.round(np.asarray(d, dtype=np.float64), 6))
        if key in self.maps:
            return self.maps[key]
        R = self.R
        a, b, dd = _frame(d)
        F = cp.asarray(np.stack([a, b, dd]).astype(np.float32))
        q = R.P.reshape(-1, 3) @ F.T                       # every corner across (a, b) and along d
        lo, hi = cp.asnumpy(q.min(axis=0)), cp.asnumpy(q.max(axis=0))
        ext = max(float(hi[0] - lo[0]), float(hi[1] - lo[1]), 1e-6)
        texel = ext * 1.02 / self.N
        u0, v0 = float(lo[0]) - 0.01 * ext, float(lo[1]) - 0.01 * ext
        dmin = float(-hi[2])
        z = cp.full(self.N * self.N, 0xFFFFFFFF, dtype=cp.uint32)
        raster, _ = _kernels()
        f32 = np.float32
        raster(((R.T + 127) // 128,), (128,),
               (R.P, R.UV, R.M, np.int32(R.T), R.t_base, R.m_alpha, R.m_cut, R.atlas, R.off, R.tw, R.th,
                f32(a[0]), f32(a[1]), f32(a[2]), f32(b[0]), f32(b[1]), f32(b[2]), f32(dd[0]), f32(dd[1]), f32(dd[2]),
                f32(u0), f32(v0), f32(texel), f32(dmin), np.int32(self.N), z))
        m = ((a, b, dd), u0, v0, texel, dmin, z)
        self.maps[key] = m
        self.order.append(key)
        self.made += 1
        while len(self.order) > KEEP:
            self.maps.pop(self.order.pop(0), None)
        return m

    def vis(self, p, nrm, dirs):
        """(n, len(dirs)) float32 on the card: how much of each light (towards-the-light directions `dirs`) reaches
        each point p (n, 3) with normal nrm (n, 3), 0..1."""
        cp = er.cp
        p = cp.ascontiguousarray(p, dtype=cp.float32)
        nrm = cp.ascontiguousarray(nrm, dtype=cp.float32)
        n, k = int(p.shape[0]), len(dirs)
        out = cp.ones((max(n, 1), max(k, 1)), dtype=cp.float32)
        if n == 0 or k == 0:
            return out[:n, :k]
        _, test = _kernels()
        f32 = np.float32
        for j, d in enumerate(dirs):
            (a, b, dd), u0, v0, texel, dmin, z = self._map(d)
            test(((n + 255) // 256,), (256,),
                 (p, nrm, np.int32(n), f32(a[0]), f32(a[1]), f32(a[2]), f32(b[0]), f32(b[1]), f32(b[2]),
                  f32(dd[0]), f32(dd[1]), f32(dd[2]), f32(u0), f32(v0), f32(texel), f32(dmin), np.int32(self.N), z,
                  f32(NORMAL_BIAS_TEXELS * texel), f32(DEPTH_BIAS_TEXELS * texel), out, np.int32(k), np.int32(j)))
        return out

    def close(self):
        self.maps.clear()
        self.order.clear()
