"""The model on the graphics card: what each eye's camera sees of it (MMD, game and glTF materials, and lights that
turn with the camera).

Everything here is in the design frame of one picture (canvas millimetres of the disc held so that the picture is
looked at square-on: X along the track, Y outwards, Z towards the person; the eyes at (x, 0, D)). The model is put
there by a mapping (model metres -> mm, arc.basis): X = Xp + k (p - pivot).ex, Y = Yp + k (p - pivot).ey,
Z = k (p - pivot).ez.

1. A CUDA rasteriser: pinhole at an eye, the picture box on the disc plane as the image (an off-axis view: points on
   the disc plane stay put from camera to camera), one pixel per `cell`; alpha-tested with the material's texture;
   nearest surface by a 64-bit atomicMin of (view depth, triangle).
2. Points (C's point cloud): the middle eye's pixels put back on their triangles, plus what the outermost cameras see
   and the middle one does not.
3. For every point and camera: hidden or not (depth test, 3 x 3 pixels, TAU_MM), and how bright it looks:
     kind 0, 1 MMD and game materials;
     kind 2 glTF metallic-roughness: base colour (texture x factor), roughness G and metallic B of their texture x
       factors, occlusion R (strength), the normal map (scale), emission; GGX highlight plus Lambert;
     kind 3 glTF unlit: the base colour as it is;
   lights: area lights (one-sided Lambertian emitters at their centres) and directional lights; a model
   from a file gets three directional lights that turn with each camera (key upper left in front, fill right, rim
   behind and above) and a grey surround, so every view is lit alike;
   then AgX-like tone mapping with an exposure, display values made linear again and taken as luminance (as the
   engine reads a frame).
4. Cameras for a turning angle s: the camera of view v is the eye carried round the vertical line through the pivot
   by (s - 1) times the eye's angle from the middle eye's; the points' depths are stretched s times along the middle
   eye's lines of sight (`about_middle`)."""
import math
import time

import numpy as np

try:
    import cupy as cp
except ImportError:                                       # pragma: no cover - no CUDA here: the caller refuses first
    cp = None

TAU_MM = 0.08
CELL_MM = 0.025
RIG = (((-0.45, 0.55, 0.70), 3.0), ((0.75, 0.10, 0.65), 1.2), ((0.0, 0.60, -0.80), 1.5))   # (right, up, towards camera), irradiance
RIG_ENV = 0.30
TARGET_LUMA = 0.75                # auto exposure: the brightest 1 % of the figure (middle view) at this linear luminance

_SRC = r'''
#define PI_F 3.14159265f
struct Tex { long long off; int w, h; };

__device__ __forceinline__ float4 texel(const unsigned char* atlas, const long long* off, const int* tw, const int* th,
                                        int id, int x, int y) {
    int w = tw[id], h = th[id];
    x %= w; if (x < 0) x += w;
    y %= h; if (y < 0) y += h;
    const unsigned char* p = atlas + off[id] + 4LL * ((long long)y * w + x);
    return make_float4(p[0] / 255.f, p[1] / 255.f, p[2] / 255.f, p[3] / 255.f);
}
__device__ float4 sample(const unsigned char* atlas, const long long* off, const int* tw, const int* th, int id, float u, float v) {
    if (id < 0) return make_float4(1.f, 1.f, 1.f, 1.f);
    float x = u * tw[id] - 0.5f, y = (1.f - v) * th[id] - 0.5f;   // Blender UV: origin at the bottom; rows: top first
    int x0 = (int)floorf(x), y0 = (int)floorf(y);
    float fx = x - x0, fy = y - y0;
    float4 a = texel(atlas, off, tw, th, id, x0, y0), b = texel(atlas, off, tw, th, id, x0 + 1, y0);
    float4 c = texel(atlas, off, tw, th, id, x0, y0 + 1), d = texel(atlas, off, tw, th, id, x0 + 1, y0 + 1);
    float4 r;
    r.x = (a.x * (1 - fx) + b.x * fx) * (1 - fy) + (c.x * (1 - fx) + d.x * fx) * fy;
    r.y = (a.y * (1 - fx) + b.y * fx) * (1 - fy) + (c.y * (1 - fx) + d.y * fx) * fy;
    r.z = (a.z * (1 - fx) + b.z * fx) * (1 - fy) + (c.z * (1 - fx) + d.z * fx) * fy;
    r.w = (a.w * (1 - fx) + b.w * fx) * (1 - fy) + (c.w * (1 - fx) + d.w * fx) * fy;
    return r;
}
__device__ __forceinline__ float s2l(float c) { return c <= 0.04045f ? c / 12.92f : powf((c + 0.055f) / 1.055f, 2.4f); }

// project a disc point through an eye onto the disc plane: pixel coordinates (centres at .0) and view depth
__device__ __forceinline__ void proj(float px, float py, float pz, float ex, float ey, float ez, float x0, float y1, float cell,
                                     float& sx, float& sy, float& w) {
    w = ez - pz;
    float t = ez / w;
    float X = ex + (px - ex) * t, Y = ey + (py - ey) * t;
    sx = (X - x0) / cell - 0.5f;
    sy = (y1 - Y) / cell - 0.5f;
}

extern "C" __global__ void raster(const float* P, const float* UV, const int* M, int T, const int* mat_base, const float* mat_alpha,
                                  const float* mat_cut, const unsigned char* atlas, const long long* off, const int* tw, const int* th,
                                  float ex, float ey, float ez, float x0, float y1, float cell, int W, int H,
                                  unsigned long long* zbuf) {
    int t = blockIdx.x * blockDim.x + threadIdx.x;
    if (t >= T) return;
    float sx[3], sy[3], w[3];
    for (int k = 0; k < 3; k++) proj(P[9 * t + 3 * k], P[9 * t + 3 * k + 1], P[9 * t + 3 * k + 2], ex, ey, ez, x0, y1, cell, sx[k], sy[k], w[k]);
    float area = (sx[1] - sx[0]) * (sy[2] - sy[0]) - (sx[2] - sx[0]) * (sy[1] - sy[0]);
    if (fabsf(area) < 1e-12f) return;
    int m = M[t];
    float ma = mat_alpha[m], cut = mat_cut[m];          // cut < 0: opaque
    if (cut >= 0.f && ma < cut) return;
    int bid = mat_base[m];
    int xa = max(0, (int)ceilf(fminf(sx[0], fminf(sx[1], sx[2])))), xb = min(W - 1, (int)floorf(fmaxf(sx[0], fmaxf(sx[1], sx[2]))));
    int ya = max(0, (int)ceilf(fminf(sy[0], fminf(sy[1], sy[2])))), yb = min(H - 1, (int)floorf(fmaxf(sy[0], fmaxf(sy[1], sy[2]))));
    for (int y = ya; y <= yb; y++) {
        for (int x = xa; x <= xb; x++) {
            float l0 = ((sx[1] - x) * (sy[2] - y) - (sx[2] - x) * (sy[1] - y)) / area;
            float l1 = ((sx[2] - x) * (sy[0] - y) - (sx[0] - x) * (sy[2] - y)) / area;
            float l2 = 1.f - l0 - l1;
            if (l0 < -1e-6f || l1 < -1e-6f || l2 < -1e-6f) continue;
            float b0 = l0 / w[0], b1 = l1 / w[1], b2 = l2 / w[2], s = b0 + b1 + b2;
            b0 /= s; b1 /= s; b2 /= s;
            if (bid >= 0 && cut >= 0.f) {
                float u = b0 * UV[6 * t] + b1 * UV[6 * t + 2] + b2 * UV[6 * t + 4];
                float v = b0 * UV[6 * t + 1] + b1 * UV[6 * t + 3] + b2 * UV[6 * t + 5];
                if (sample(atlas, off, tw, th, bid, u, v).w * ma < cut) continue;
            }
            float depth = 1.f / s;
            unsigned long long key = ((unsigned long long)__float_as_uint(depth) << 32) | (unsigned int)t;
            atomicMin(&zbuf[(long long)y * W + x], key);
        }
    }
}

// one point per covered pixel: position, uv, smooth normal, tangent (+ sign), material
extern "C" __global__ void surface(const unsigned long long* zbuf, int W, int H, const float* P, const float* UV, const float* N,
                                   const float* TG, const int* M, float ex, float ey, float ez, float x0, float y1, float cell,
                                   float* out_p, float* out_uv, float* out_n, float* out_t, int* out_m, int* out_ok) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= W * H) return;
    unsigned long long key = zbuf[i];
    out_ok[i] = 0;
    if (key == 0xFFFFFFFFFFFFFFFFull) return;
    int t = (int)(key & 0xFFFFFFFFull);
    int x = i % W, y = i / W;
    float sx[3], sy[3], w[3];
    for (int k = 0; k < 3; k++) proj(P[9 * t + 3 * k], P[9 * t + 3 * k + 1], P[9 * t + 3 * k + 2], ex, ey, ez, x0, y1, cell, sx[k], sy[k], w[k]);
    float area = (sx[1] - sx[0]) * (sy[2] - sy[0]) - (sx[2] - sx[0]) * (sy[1] - sy[0]);
    float l0 = ((sx[1] - x) * (sy[2] - y) - (sx[2] - x) * (sy[1] - y)) / area;
    float l1 = ((sx[2] - x) * (sy[0] - y) - (sx[0] - x) * (sy[2] - y)) / area;
    float l2 = 1.f - l0 - l1;
    float b0 = l0 / w[0], b1 = l1 / w[1], b2 = l2 / w[2], s = b0 + b1 + b2;
    b0 /= s; b1 /= s; b2 /= s;
    for (int c = 0; c < 3; c++) {
        out_p[3 * i + c] = b0 * P[9 * t + c] + b1 * P[9 * t + 3 + c] + b2 * P[9 * t + 6 + c];
        float n = b0 * N[9 * t + c] + b1 * N[9 * t + 3 + c] + b2 * N[9 * t + 6 + c];
        out_n[3 * i + c] = n;
        out_t[4 * i + c] = b0 * TG[12 * t + c] + b1 * TG[12 * t + 4 + c] + b2 * TG[12 * t + 8 + c];
    }
    out_t[4 * i + 3] = TG[12 * t + 3];
    for (int c = 0; c < 2; c++) out_uv[2 * i + c] = b0 * UV[6 * t + c] + b1 * UV[6 * t + 2 + c] + b2 * UV[6 * t + 4 + c];
    out_m[i] = M[t];
    out_ok[i] = 1;
}

// is a point the front surface in a view: 3 x 3 pixels of that view's raster within tau of its view depth
extern "C" __global__ void visible(const float* p, int n, const unsigned long long* zbuf, int W, int H, float ex, float ey, float ez,
                                   float x0, float y1, float cell, float tau, unsigned char* out) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    float sx, sy, w;
    proj(p[3 * i], p[3 * i + 1], p[3 * i + 2], ex, ey, ez, x0, y1, cell, sx, sy, w);
    int cx = (int)rintf(sx), cy = (int)rintf(sy);
    unsigned char ok = 0;
    for (int dy = -1; dy <= 1 && !ok; dy++)
        for (int dx = -1; dx <= 1; dx++) {
            int x = cx + dx, y = cy + dy;
            if (x < 0 || y < 0 || x >= W || y >= H) continue;
            unsigned long long key = zbuf[(long long)y * W + x];
            if (key == 0xFFFFFFFFFFFFFFFFull) continue;
            float d = __uint_as_float((unsigned int)(key >> 32));
            if (fabsf(d - w) <= tau) { ok = 1; break; }
        }
    out[i] = ok;
}

// how bright the point looks from a camera at (cx, cy, cz): linear RGB before the tone mapping
extern "C" __global__ void shade(const float* p, const float* nrm, const float* tng, const float* uv, const int* mat, int n,
                                 const int* kind, const int* t_base, const int* t_toon, const int* t_sphere, const int* t_rmo, const int* t_nrm,
                                 const float* mpar, const unsigned char* atlas, const long long* off, const int* tw, const int* th,
                                 const float* L, int nl, const float* Ld, int nd, float env, float cx, float cy, float cz,
                                 float* out) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    int m = mat[i];
    float px = p[3 * i], py = p[3 * i + 1], pz = p[3 * i + 2];
    float vx = cx - px, vy = cy - py, vz = cz - pz;
    float vn = rsqrtf(vx * vx + vy * vy + vz * vz); vx *= vn; vy *= vn; vz *= vn;
    float nx = nrm[3 * i], ny = nrm[3 * i + 1], nz = nrm[3 * i + 2];
    float nn = rsqrtf(nx * nx + ny * ny + nz * nz + 1e-20f); nx *= nn; ny *= nn; nz *= nn;
    float u = uv[2 * i], v = uv[2 * i + 1];
    float4 base = sample(atlas, off, tw, th, t_base[m], u, v);
    float ar = s2l(base.x), ag = s2l(base.y), ab = s2l(base.z);
    float rough = 0.5f, metal = 0.f;
    if (kind[m] == 1) {                                     // game material: rmo and the normal map
        if (t_rmo[m] >= 0) {
            float4 rmo = sample(atlas, off, tw, th, t_rmo[m], u, v);
            rough = fmaxf(rmo.x, 0.04f); metal = rmo.y;
            ar *= rmo.z; ag *= rmo.z; ab *= rmo.z;
        }
        if (t_nrm[m] >= 0) {
            float4 q = sample(atlas, off, tw, th, t_nrm[m], u, v);
            float tx = tng[4 * i], ty = tng[4 * i + 1], tz = tng[4 * i + 2], sg = tng[4 * i + 3];
            float d = tx * nx + ty * ny + tz * nz; tx -= d * nx; ty -= d * ny; tz -= d * nz;
            float tn = rsqrtf(tx * tx + ty * ty + tz * tz + 1e-20f); tx *= tn; ty *= tn; tz *= tn;
            float bx = sg * (ny * tz - nz * ty), by = sg * (nz * tx - nx * tz), bz = sg * (nx * ty - ny * tx);
            float a = 2.f * q.x - 1.f, b = 2.f * q.y - 1.f, c = 2.f * q.z - 1.f;
            nx = a * tx + b * bx + c * nx; ny = a * ty + b * by + c * ny; nz = a * tz + b * bz + c * nz;
            nn = rsqrtf(nx * nx + ny * ny + nz * nz + 1e-20f); nx *= nn; ny *= nn; nz *= nn;
        }
    } else if (kind[m] >= 2) {                              // glTF: factors, metallic-roughness, occlusion, normal map
        const float* q8 = mpar + 16 * m;
        ar *= q8[0]; ag *= q8[1]; ab *= q8[2];
        if (kind[m] == 2) {
            rough = q8[4]; metal = q8[5];
            if (t_rmo[m] >= 0) {
                float4 mr = sample(atlas, off, tw, th, t_rmo[m], u, v);
                rough *= mr.y; metal *= mr.z;
            }
            rough = fmaxf(rough, 0.04f);
            int to = (int)q8[11];
            if (to >= 0) {
                float o = sample(atlas, off, tw, th, to, u, v).x;
                float occ = 1.f + q8[7] * (o - 1.f);
                ar *= occ; ag *= occ; ab *= occ;
            }
            if (t_nrm[m] >= 0) {
                float4 q = sample(atlas, off, tw, th, t_nrm[m], u, v);
                float tx = tng[4 * i], ty = tng[4 * i + 1], tz = tng[4 * i + 2], sg = tng[4 * i + 3];
                float d = tx * nx + ty * ny + tz * nz; tx -= d * nx; ty -= d * ny; tz -= d * nz;
                float tn = rsqrtf(tx * tx + ty * ty + tz * tz + 1e-20f); tx *= tn; ty *= tn; tz *= tn;
                float bx = sg * (ny * tz - nz * ty), by = sg * (nz * tx - nx * tz), bz = sg * (nx * ty - ny * tx);
                float a = (2.f * q.x - 1.f) * q8[6], b = (2.f * q.y - 1.f) * q8[6], c = 2.f * q.z - 1.f;
                nx = a * tx + b * bx + c * nx; ny = a * ty + b * by + c * ny; nz = a * tz + b * bz + c * nz;
                nn = rsqrtf(nx * nx + ny * ny + nz * nz + 1e-20f); nx *= nn; ny *= nn; nz *= nn;
            }
        }
    } else {                                                // MMD: diffuse colour
        ar *= mpar[16 * m + 0]; ag *= mpar[16 * m + 1]; ab *= mpar[16 * m + 2];
    }
    if (kind[m] == 3) {                                     // glTF unlit: the colour as it is
        out[3 * i] = ar; out[3 * i + 1] = ag; out[3 * i + 2] = ab;
        return;
    }
    if (nx * vx + ny * vy + nz * vz < 0.f) { nx = -nx; ny = -ny; nz = -nz; }   // both sides of cloth and cards
    float nv = fmaxf(nx * vx + ny * vy + nz * vz, 1e-4f);
    float dr = 0.f, dg = 0.f, db = 0.f, sr = 0.f, sgc = 0.f, sb = 0.f, lit = 0.f, litmax = 0.f;
    float a2 = rough * rough; a2 *= a2;
    float f0r = 0.04f * (1 - metal) + ar * metal, f0g = 0.04f * (1 - metal) + ag * metal, f0b = 0.04f * (1 - metal) + ab * metal;
    for (int k = 0; k < nl; k++) {
        const float* q = L + 10 * k;                       // pos(3) dir(3) power colour(3)
        float lx = q[0] - px, ly = q[1] - py, lz = q[2] - pz;
        float r2 = lx * lx + ly * ly + lz * lz, ri = rsqrtf(r2);
        lx *= ri; ly *= ri; lz *= ri;
        float emit = fmaxf(-(q[3] * lx + q[4] * ly + q[5] * lz), 0.f);          // the panel faces the point
        float irr = q[6] / PI_F * emit / r2;                                     // W/m^2-like, cosine at the surface below
        float nl_ = fmaxf(nx * lx + ny * ly + nz * lz, 0.f);
        litmax += q[6] / PI_F * emit / r2;
        float e = irr * nl_;
        lit += e;
        dr += e * q[7]; dg += e * q[8]; db += e * q[9];
        if (kind[m] >= 1 && nl_ > 0.f) {
            float hx = lx + vx, hy = ly + vy, hz = lz + vz;
            float hn = rsqrtf(hx * hx + hy * hy + hz * hz); hx *= hn; hy *= hn; hz *= hn;
            float nh = fmaxf(nx * hx + ny * hy + nz * hz, 0.f), vh = fmaxf(vx * hx + vy * hy + vz * hz, 0.f);
            float dd = nh * nh * (a2 - 1.f) + 1.f;
            float D = a2 / (PI_F * dd * dd);
            float kk = (rough + 1.f) * (rough + 1.f) / 8.f;
            float G = (nl_ / (nl_ * (1 - kk) + kk)) * (nv / (nv * (1 - kk) + kk));
            float fw = powf(1.f - vh, 5.f);
            float spec = D * G / (4.f * nl_ * nv + 1e-4f) * e;
            sr += spec * (f0r + (1 - f0r) * fw) * q[7]; sgc += spec * (f0g + (1 - f0g) * fw) * q[8]; sb += spec * (f0b + (1 - f0b) * fw) * q[9];
        }
        if (kind[m] == 0) {                                // MMD Blinn-Phong with its own colour and shininess
            float hx = lx + vx, hy = ly + vy, hz = lz + vz;
            float hn = rsqrtf(hx * hx + hy * hy + hz * hz);
            float nh = fmaxf((nx * hx + ny * hy + nz * hz) * hn, 0.f);
            float ph = powf(nh, fmaxf(mpar[16 * m + 7], 1.f)) * e;
            sr += ph * mpar[16 * m + 4]; sgc += ph * mpar[16 * m + 5]; sb += ph * mpar[16 * m + 6];
        }
    }
    for (int k = 0; k < nd; k++) {                         // directional lights: towards the light (3), irradiance, colour (3)
        const float* q = Ld + 7 * k;
        float lx = q[0], ly = q[1], lz = q[2];
        float nl_ = fmaxf(nx * lx + ny * ly + nz * lz, 0.f);
        litmax += q[3];
        float e = q[3] * nl_;
        lit += e;
        dr += e * q[4]; dg += e * q[5]; db += e * q[6];
        if (kind[m] >= 1 && nl_ > 0.f) {
            float hx = lx + vx, hy = ly + vy, hz = lz + vz;
            float hn = rsqrtf(hx * hx + hy * hy + hz * hz); hx *= hn; hy *= hn; hz *= hn;
            float nh = fmaxf(nx * hx + ny * hy + nz * hz, 0.f), vh = fmaxf(vx * hx + vy * hy + vz * hz, 0.f);
            float dd = nh * nh * (a2 - 1.f) + 1.f;
            float D = a2 / (PI_F * dd * dd);
            float kk = (rough + 1.f) * (rough + 1.f) / 8.f;
            float G = (nl_ / (nl_ * (1 - kk) + kk)) * (nv / (nv * (1 - kk) + kk));
            float fw = powf(1.f - vh, 5.f);
            float spec = D * G / (4.f * nl_ * nv + 1e-4f) * e;
            sr += spec * (f0r + (1 - f0r) * fw) * q[4]; sgc += spec * (f0g + (1 - f0g) * fw) * q[5]; sb += spec * (f0b + (1 - f0b) * fw) * q[6];
        }
        if (kind[m] == 0) {
            float hx = lx + vx, hy = ly + vy, hz = lz + vz;
            float hn = rsqrtf(hx * hx + hy * hy + hz * hz);
            float nh = fmaxf((nx * hx + ny * hy + nz * hz) * hn, 0.f);
            float ph = powf(nh, fmaxf(mpar[16 * m + 7], 1.f)) * e;
            sr += ph * mpar[16 * m + 4]; sgc += ph * mpar[16 * m + 5]; sb += ph * mpar[16 * m + 6];
        }
    }
    float r, g, b;
    if (kind[m] >= 1) {
        float kd = (1.f - metal) / PI_F;
        r = kd * ar * dr + sr + env * (ar * (1 - metal) + f0r);
        g = kd * ag * dg + sgc + env * (ag * (1 - metal) + f0g);
        b = kd * ab * db + sb + env * (ab * (1 - metal) + f0b);
        if (kind[m] == 2) {                                 // emission
            float er = mpar[16 * m + 8], eg = mpar[16 * m + 9], eb = mpar[16 * m + 10];
            int te = (int)mpar[16 * m + 12];
            if (te >= 0 && (er > 0.f || eg > 0.f || eb > 0.f)) {
                float4 e4 = sample(atlas, off, tw, th, te, u, v);
                er *= s2l(e4.x); eg *= s2l(e4.y); eb *= s2l(e4.z);
            }
            r += er; g += eg; b += eb;
        }
    } else {
        float shade_ = litmax > 0.f ? fminf(lit / litmax, 1.f) : 0.f;
        float tr = 1.f, tg_ = 1.f, tb = 1.f;
        if (t_toon[m] >= 0) {
            float4 t4 = sample(atlas, off, tw, th, t_toon[m], 0.5f, shade_);    // toon: lit at the top of the ramp
            tr = s2l(t4.x); tg_ = s2l(t4.y); tb = s2l(t4.z);
        }
        float sphr = 1.f, sphg = 1.f, sphb = 1.f;
        if (t_sphere[m] >= 0) {                            // sphere map by the normal as seen from the camera
            float rx = -vz, rz = vx;                       // camera right (looking along -v, up = +Y)
            float rn = rsqrtf(rx * rx + rz * rz + 1e-20f); rx *= rn; rz *= rn;
            float ux_ = vy * rz, uy_ = vz * rx - vx * rz, uz_ = -vy * rx;
            float un = rsqrtf(ux_ * ux_ + uy_ * uy_ + uz_ * uz_ + 1e-20f); ux_ *= un; uy_ *= un; uz_ *= un;
            float su = (nx * rx + nz * rz) * 0.5f + 0.5f, sv = (nx * ux_ + ny * uy_ + nz * uz_) * 0.5f + 0.5f;
            float4 s4 = sample(atlas, off, tw, th, t_sphere[m], su, sv);
            sphr = s2l(s4.x); sphg = s2l(s4.y); sphb = s2l(s4.z);
        }
        float add = mpar[16 * m + 3];
        float kd = 1.f / PI_F;
        r = ar * tr * (kd * dr + env * mpar[16 * m + 8]); g = ag * tg_ * (kd * dg + env * mpar[16 * m + 9]); b = ab * tb * (kd * db + env * mpar[16 * m + 10]);
        if (add > 0.5f) { r += sphr * 0.1f; g += sphg * 0.1f; b += sphb * 0.1f; } else { r *= sphr; g *= sphg; b *= sphb; }
        r += sr; g += sgc; b += sb;
    }
    out[3 * i] = r; out[3 * i + 1] = g; out[3 * i + 2] = b;
}
'''
_MOD = None


def kernels():
    global _MOD
    if _MOD is None:
        _MOD = cp.RawModule(code=_SRC, options=("--use_fast_math",))
    return {k: _MOD.get_function(k) for k in ("raster", "surface", "visible", "shade")}


def agx_luma(rgb, exposure_ev, calib=1.0):
    """Linear scene RGB -> the luminance the engine would read from the rendered frame (AgX-like display values,
    made linear by the sRGB curve, Rec.709 weights)."""
    x = rgb * (2.0 ** exposure_ev) * calib
    inset = cp.asarray([[0.842479062253094, 0.0423282422610123, 0.0423756549057051],
                        [0.0784335999999992, 0.878468636469772, 0.0784336],
                        [0.0792237451477643, 0.0791661274605434, 0.879142973793104]], dtype=cp.float32)
    outset = cp.asarray([[1.19687900512017, -0.0528968517574562, -0.0529716355144438],
                         [-0.0980208811401368, 1.15190312990417, -0.0980434501171241],
                         [-0.0990297440797205, -0.0989611768448433, 1.15107367264116]], dtype=cp.float32)
    y = x @ inset.T
    lo, hi = -12.47393, 4.026069
    y = cp.clip((cp.log2(cp.maximum(y, 1e-10)) - lo) / (hi - lo), 0.0, 1.0)
    y2 = y * y
    y4 = y2 * y2
    y = 15.5 * y4 * y2 - 40.14 * y4 * y + 31.96 * y4 - 6.868 * y2 * y + 0.4298 * y2 + 0.1191 * y - 0.00232
    y = cp.clip(y @ outset.T, 0.0, 1.0)
    disp = cp.round(y * 255.0) / 255.0                      # as an 8-bit frame would hold it
    lin = cp.where(disp <= 0.04045, disp / 12.92, ((disp + 0.055) / 1.055) ** 2.4)
    return lin @ cp.asarray([0.2126, 0.7152, 0.0722], dtype=cp.float32)


def _srgb_to_linear(c):
    c = np.asarray(c, dtype=np.float64)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


class Mapping:
    """Model metres -> design-frame mm: X = Xp + k (p - pivot).ex etc. (rows of `basis` = ex, ey, ez)."""

    def __init__(self, basis, pivot, k, at):
        self.basis = np.asarray(basis, dtype=np.float64).reshape(3, 3)
        self.pivot = np.asarray(pivot, dtype=np.float64).reshape(3)
        self.k = float(k)
        self.at = np.array([float(at[0]), float(at[1]), 0.0])

    def points(self, p):
        q = (np.asarray(p, dtype=np.float64) - self.pivot) @ self.basis.T
        return q * self.k + self.at

    def dirs(self, d):
        return np.asarray(d, dtype=np.float64) @ self.basis.T


class Renderer:
    """The kernels' inputs on the card. Built by from_model() (a model file) or by hand."""

    def __init__(self, P, UV, N, TG, M, mats, images, box, eye_z, pivot, lights=(), env=0.0, exposure=0.0,
                 rig=True, cell=CELL_MM):
        """P (T,3,3) mm; UV (T,3,2) v up; N (T,3,3); TG (T,3,4); M (T,) material; mats: dict of
        per-material arrays kind, base, toon, sphere, rmo, normal (texture ids, -1 none), par (n,16), alpha, cut;
        images: RGBA uint8 arrays, row 0 at the top; box (x0, x1, y0, y1) mm; eye_z: the eyes' distance (mm);
        pivot (3,) mm: the camera's turning line; lights: area lights (pos 3, dir 3, power, colour 3) in mm;
        rig: three lights that turn with each camera (and RIG_ENV) instead of `env` alone."""
        t0 = time.time()
        self.box, self.cell, self.eye_z = tuple(float(v) for v in box), float(cell), float(eye_z)
        self.pivot = np.asarray(pivot, dtype=np.float64)
        self.P = cp.asarray(np.asarray(P, dtype=np.float32).reshape(-1))
        self.UV = cp.asarray(np.asarray(UV, dtype=np.float32).reshape(-1))
        self.N = cp.asarray(np.asarray(N, dtype=np.float32).reshape(-1))
        self.TG = cp.asarray(np.asarray(TG, dtype=np.float32).reshape(-1))
        self.M = cp.asarray(np.asarray(M, dtype=np.int32))
        self.T = int(np.asarray(M).size)
        i32 = lambda k: cp.asarray(np.asarray(mats[k], dtype=np.int32))
        self.kind, self.t_base, self.t_toon = i32("kind"), i32("base"), i32("toon")
        self.t_sphere, self.t_rmo, self.t_nrm = i32("sphere"), i32("rmo"), i32("normal")
        self.mpar = cp.asarray(np.asarray(mats["par"], dtype=np.float32).reshape(-1))
        self.m_alpha = cp.asarray(np.asarray(mats["alpha"], dtype=np.float32))
        self.m_cut = cp.asarray(np.asarray(mats["cut"], dtype=np.float32))
        if images:
            sizes = np.array([im.size for im in images], np.int64)
            self.off = cp.asarray(np.concatenate([[0], np.cumsum(sizes)[:-1]]).astype(np.int64))
            self.tw = cp.asarray(np.array([im.shape[1] for im in images], np.int32))
            self.th = cp.asarray(np.array([im.shape[0] for im in images], np.int32))
            self.atlas = cp.asarray(np.concatenate([np.ascontiguousarray(im, dtype=np.uint8).reshape(-1) for im in images]))
        else:
            self.off, self.tw, self.th = cp.zeros(1, cp.int64), cp.ones(1, cp.int32), cp.ones(1, cp.int32)
            self.atlas = cp.full(4, 255, dtype=cp.uint8)
        L = np.asarray(lights, dtype=np.float32).reshape(-1, 10)
        self.L, self.nl = cp.asarray(L.reshape(-1) if L.size else np.zeros(10, np.float32)), int(L.shape[0])
        self.rig = bool(rig)
        self.env = float(RIG_ENV if rig else env)
        self.exposure = float(exposure)
        self.lighting = None              # lighting.checked(...) or None: RIG and RIG_ENV (set_lighting)
        self.basis = None                 # model -> design frame (Mapping.basis): lights fixed on the model need it
        self.laid = 0                     # the model lies along the track (arc.head_side +1 / -1): the lights' up is the figure's
        self._shadows = None              # shadow.ShadowMaps, made when 投影 is asked for
        self.k_ = kernels()
        x0, x1, y0, y1 = self.box
        self.W, self.H = int(round((x1 - x0) / self.cell)), int(round((y1 - y0) / self.cell))
        self.load_s = time.time() - t0

    # ---------------------------------------------------------------- from a model file
    @classmethod
    def from_model(cls, model, hidden, mapping, box, eye_z, cell=CELL_MM, lighting=None):
        """A model (scene.Model) put on the disc by `mapping` (Mapping), its hidden parts left out. lighting: the
        object's "lighting" (model3d.lighting; None: the rig that turns with the camera)."""
        R = cls._from_model(model, hidden, mapping, box, eye_z, cell)
        R.basis = np.asarray(mapping.basis, dtype=np.float64).reshape(3, 3).copy()
        from .arc import side_of
        R.laid = side_of(R.basis)                                           # arc.head_side: 0, or +1 / -1 (where the head is)
        R.set_lighting(lighting)
        return R

    def set_lighting(self, lighting):
        """Another lighting (model3d.lighting.checked; None: the default rig and RIG_ENV)."""
        from . import lighting as lt
        lighting = lt.checked(lighting)
        self.lighting = None if lt.is_default(lighting) else lighting
        self.env = float(RIG_ENV if self.rig else self.env) if self.lighting is None else float(self.lighting["ambient"])

    @classmethod
    def _from_model(cls, model, hidden, mapping, box, eye_z, cell=CELL_MM):
        sel = model.shown(hidden)
        if not sel.any():
            raise ValueError("every part of the model is hidden")
        P = mapping.points(model.pos[sel])
        N = mapping.dirs(model.nrm[sel])
        tg = model.tan[sel]
        TG = np.concatenate([mapping.dirs(tg[..., :3]), tg[..., 3:]], axis=-1)
        UV = model.uv[sel].copy()
        UV[..., 1] = 1.0 - UV[..., 1]                               # the kernels sample with v up
        used = sorted({int(m) for m in np.unique(model.mat[sel])})
        remap = {m: k for k, m in enumerate(used)}
        M = np.array([remap[int(m)] for m in model.mat[sel]], np.int32) if len(used) > 1 else np.zeros(int(sel.sum()), np.int32)
        images, img_of = [], {}

        def tex(ref, srgb=None):
            if not ref or ref.get("image") is None:
                return -1
            i = ref["image"]
            if i not in img_of:
                img_of[i] = len(images)
                images.append(model.texture(i))
            return img_of[i]

        n = len(used)
        mats = {k: np.full(n, -1, np.int32) for k in ("kind", "base", "toon", "sphere", "rmo", "normal")}
        mats["par"] = np.zeros((n, 16), np.float32)
        mats["alpha"] = np.ones(n, np.float32)
        mats["cut"] = np.full(n, -1.0, np.float32)
        for k, mi in enumerate(used):
            m = model.materials[mi] if mi >= 0 else {"base_color": [0.8, 0.8, 0.8, 1.0], "roughness": 0.6, "metallic": 0.0}
            unlit = "KHR_materials_unlit" in (m.get("extensions") or {})
            mats["kind"][k] = 3 if unlit else 2
            mats["base"][k] = tex(m.get("base_tex"))
            mats["rmo"][k] = tex(m.get("mr_tex"))
            mats["normal"][k] = tex(m.get("normal_tex"))
            bc = list(m.get("base_color") or [1, 1, 1, 1]) + [1.0] * 4
            par = mats["par"][k]
            par[0:3] = bc[:3]                                       # factors are linear already
            par[4] = float(m.get("roughness", 1.0))
            par[5] = float(m.get("metallic", 1.0))
            par[6] = float((m.get("normal_tex") or {}).get("scale", 1.0))
            par[7] = float((m.get("occlusion_tex") or {}).get("strength", 1.0))
            par[8:11] = [float(v) for v in (m.get("emissive") or [0, 0, 0])[:3]]
            par[11] = tex(m.get("occlusion_tex"))
            par[12] = tex(m.get("emissive_tex"))
            mats["alpha"][k] = float(bc[3])
            mode = m.get("alpha_mode", "OPAQUE")
            mats["cut"][k] = float(m.get("alpha_cutoff", 0.5)) if mode == "MASK" else 0.5 if mode == "BLEND" else -1.0
        pivot = mapping.points(mapping.pivot[None])[0]
        return cls(P, UV, N, TG, M, mats, images, box, eye_z, pivot, rig=True, cell=cell)

    # ---------------------------------------------------------------- lights that turn with a camera
    def rig_for(self, cam):
        """(n, 7) directional lights (towards the light 3, irradiance, colour 3) for a camera at `cam`."""
        if not self.rig:
            return cp.zeros(7, dtype=cp.float32), 0
        from .lighting import camera_frame
        right, up, c = camera_frame(cam, self.pivot, self.laid)
        out = []
        if self.lighting is None:
            for (a, b, z), e in RIG:
                d = a * right + b * up + z * c
                d = d / np.linalg.norm(d)
                out.append([*d, e, 1.0, 1.0, 1.0])
        else:                                                # the object's own lights (model3d.lighting)
            from .lighting import unit
            for L in self.lighting["lights"]:
                if L["power"] <= 0:
                    continue
                x, y, z = unit(L["az"], L["el"])
                if self.lighting["mode"] == "camera":
                    d = x * right + y * up + z * c
                else:                                        # in the model's axes: turned onto the disc as its normals are
                    d = np.array([x, y, z]) @ self.basis.T
                d = d / max(np.linalg.norm(d), 1e-12)
                out.append([*d, L["power"], 1.0, 1.0, 1.0])
            if not out:
                return cp.zeros(7, dtype=cp.float32), 0
        return cp.asarray(np.asarray(out, np.float32).reshape(-1)), len(out)

    def light_vis(self, p, nrm, Ld, nd):
        """(n, nd) how much of each of the nd lights reaches the points (投影), or None when the lighting casts no
        shadows (every light reaches every point it faces)."""
        if nd == 0 or self.lighting is None or not self.lighting.get("cast_shadows"):
            return None
        if self._shadows is None:
            from .shadow import ShadowMaps
            self._shadows = ShadowMaps(self)
        dirs = cp.asnumpy(Ld.reshape(-1, 7)[:nd, :3]).astype(np.float64)
        return self._shadows.vis(p, nrm, list(dirs))

    # ---------------------------------------------------------------- raster
    def zbuffer(self, eye):
        zb = cp.full(self.W * self.H, 0xFFFFFFFFFFFFFFFF, dtype=cp.uint64)
        x0, x1, y0, y1 = self.box
        self.k_["raster"](((self.T + 127) // 128,), (128,),
                          (self.P, self.UV, self.M, np.int32(self.T), self.t_base, self.m_alpha, self.m_cut, self.atlas,
                           self.off, self.tw, self.th, np.float32(eye[0]), np.float32(eye[1]), np.float32(eye[2]),
                           np.float32(x0), np.float32(y1), np.float32(self.cell), np.int32(self.W), np.int32(self.H), zb))
        return zb

    def surface(self, eye, zb):
        n = self.W * self.H
        out = {k: cp.empty(n * s, dtype=cp.float32) for k, s in (("p", 3), ("uv", 2), ("n", 3), ("t", 4))}
        m = cp.empty(n, dtype=cp.int32)
        ok = cp.empty(n, dtype=cp.int32)
        x0, x1, y0, y1 = self.box
        self.k_["surface"](((n + 255) // 256,), (256,),
                           (zb, np.int32(self.W), np.int32(self.H), self.P, self.UV, self.N, self.TG, self.M,
                            np.float32(eye[0]), np.float32(eye[1]), np.float32(eye[2]), np.float32(x0), np.float32(y1),
                            np.float32(self.cell), out["p"], out["uv"], out["n"], out["t"], m, ok))
        sel = cp.flatnonzero(ok)
        return {"p": out["p"].reshape(-1, 3)[sel], "uv": out["uv"].reshape(-1, 2)[sel], "n": out["n"].reshape(-1, 3)[sel],
                "t": out["t"].reshape(-1, 4)[sel], "m": m[sel], "pix": sel}

    def visible(self, pts, eye, zb, tau=TAU_MM):
        n = pts.shape[0]
        out = cp.empty(n, dtype=cp.uint8)
        x0, x1, y0, y1 = self.box
        self.k_["visible"](((n + 255) // 256,), (256,),
                           (cp.ascontiguousarray(pts), np.int32(n), zb, np.int32(self.W), np.int32(self.H), np.float32(eye[0]),
                            np.float32(eye[1]), np.float32(eye[2]), np.float32(x0), np.float32(y1), np.float32(self.cell),
                            np.float32(tau), out))
        return out.astype(bool)

    def shade(self, s, cam):
        n = s["p"].shape[0]
        Ld, nd = self.rig_for(cam)
        vis = self.light_vis(s["p"], s["n"], Ld, nd) if n else None
        if vis is None:
            return self._shade(s, cam, Ld, nd, self.env)
        # 投影: each light's own share (its pass less the pass without lights) times how much of it reaches the point,
        # on top of the ambient light and the emission. The glTF materials (kinds 2, 3) are sums over the lights; the
        # MMD toon ramp (kind 0) is not, and never has lighting of its own.
        zero = cp.zeros(7, dtype=cp.float32)
        out = self._shade(s, cam, zero, 0, self.env)
        bare = self._shade(s, cam, zero, 0, 0.0)
        Ld = Ld.reshape(-1, 7)
        for k in range(nd):
            out += vis[:, k:k + 1] * (self._shade(s, cam, cp.ascontiguousarray(Ld[k]), 1, 0.0) - bare)
        return out

    def _shade(self, s, cam, Ld, nd, env):
        n = s["p"].shape[0]
        out = cp.empty(max(n, 1) * 3, dtype=cp.float32)
        self.k_["shade"](((n + 255) // 256,), (256,),
                         (cp.ascontiguousarray(s["p"]), cp.ascontiguousarray(s["n"]), cp.ascontiguousarray(s["t"]),
                          cp.ascontiguousarray(s["uv"]), cp.ascontiguousarray(s["m"]), np.int32(n), self.kind, self.t_base,
                          self.t_toon, self.t_sphere, self.t_rmo, self.t_nrm, self.mpar, self.atlas, self.off, self.tw, self.th,
                          self.L, np.int32(self.nl), Ld, np.int32(nd), np.float32(env), np.float32(cam[0]),
                          np.float32(cam[1]), np.float32(cam[2]), out))
        return out[:n * 3].reshape(n, 3)

    # ---------------------------------------------------------------- cameras for a turning angle s
    def cameras(self, eyes_x, s, middle=None):
        """Camera of each view: the eye (x, 0, eye_z) carried about the vertical line through the pivot by (s - 1)
        times its own angle, measured from the middle eye's when `middle` is given."""
        px, pz = self.pivot[0], self.pivot[2]
        ez = self.eye_z
        th0 = 0.0 if middle is None else math.atan2(eyes_x[middle] - px, ez - pz)
        cams = []
        for x in eyes_x:
            th = math.atan2(x - px, ez - pz)
            a = (s - 1.0) * (th - th0)
            dx, dz = x - px, ez - pz
            cams.append(np.array([px + dx * math.cos(a) + dz * math.sin(a), 0.0, pz - dx * math.sin(a) + dz * math.cos(a)]))
        return cams

    def auto_exposure(self, eye, target=TARGET_LUMA):
        """The exposure (EV) at which the brightest 1 % of what `eye` sees comes out at `target` luminance."""
        zb = self.zbuffer(eye)
        S = self.surface(eye, zb)
        if S["p"].shape[0] == 0:
            return 0.0
        rgb = self.shade(S, eye)
        lo, hi = -16.0, 16.0
        for _ in range(40):
            mid = 0.5 * (lo + hi)
            v = float(cp.percentile(agx_luma(rgb, mid), 99))
            if v < target:
                lo = mid
            else:
                hi = mid
        return 0.5 * (lo + hi)

    def view_luma(self, eye, cam=None, calib=1.0):
        """(H, W) float32 luminance of the box as `eye` projects it (shaded from `cam`, default the eye); 0 off the model."""
        cam = eye if cam is None else cam
        zb = self.zbuffer(cam)
        S = self.surface(cam, zb)
        img = cp.zeros(self.W * self.H, dtype=cp.float32)
        if S["p"].shape[0]:
            img[S["pix"]] = agx_luma(self.shade(S, cam), self.exposure, calib)
        return img.reshape(self.H, self.W)

    def on_disc(self, img, pts, eye):
        """(n,) what `img` ((H, W) on this renderer's box and cells, as zbuffer / surface lay them out) has where each
        point is seen through `eye`: bilinear between the four nearest cells, 0 off the picture."""
        x0, x1, y0, y1 = self.box
        p = pts.astype(cp.float32)
        ex, ey, ez = (float(v) for v in eye)
        t = ez / (ez - p[:, 2])
        sx = (ex + (p[:, 0] - ex) * t - x0) / self.cell - 0.5                 # as the kernels' proj (cell centres at .0)
        sy = (y1 - (ey + (p[:, 1] - ey) * t)) / self.cell - 0.5
        H, W = img.shape
        ix, iy = cp.floor(sx).astype(cp.int64), cp.floor(sy).astype(cp.int64)
        fx, fy = (sx - ix).astype(cp.float32), (sy - iy).astype(cp.float32)
        flat = img.reshape(-1)
        out = cp.zeros(p.shape[0], dtype=cp.float32)
        for dy, wy in ((0, 1.0 - fy), (1, fy)):
            for dx, wx in ((0, 1.0 - fx), (1, fx)):
                x, y = ix + dx, iy + dy
                ok = (x >= 0) & (y >= 0) & (x < W) & (y < H)
                out += cp.where(ok, flat[cp.where(ok, y * W + x, 0)], 0.0) * wx * wy
        return out

    def point_cloud(self, eyes_x, gains, s=1.0, calib=1.0, middle=None, about_middle=True, drawn=None):
        """C's points for turning angle s: (px, py, d, y_cross, amp (n, views), info), numpy, design frame mm.
        drawn: (views, H, W) 0..1, each view's drawing on this renderer's box and cells (toon.Drawer.draw for the same
        cameras); a point's brightness in a view is then the drawing's where that view's camera sees it, instead of
        the model's light (二值全息 with outlines and flat tones)."""
        t0 = time.time()
        middle = len(eyes_x) // 2 if middle is None else middle
        ez = self.eye_z
        cams = self.cameras(eyes_x, s, middle if about_middle else None)
        e_mid = np.array([eyes_x[middle], 0.0, ez])
        zb_mid = self.zbuffer(e_mid)
        S = self.surface(e_mid, zb_mid)
        parts = [S]
        seen_by = []
        for v in (0, len(eyes_x) - 1):
            zb = self.zbuffer(cams[v])
            Q = self.surface(cams[v], zb)
            hidden = ~self.visible(Q["p"], e_mid, zb_mid)
            for prev in seen_by:
                hidden &= ~self.visible(Q["p"], prev[0], prev[1])
            parts.append({k: x[hidden] for k, x in Q.items() if k != "pix"})
            seen_by.append((cams[v], zb))
        pts = {k: cp.concatenate([p[k] for p in parts]) for k in ("p", "uv", "n", "t", "m")}
        n = pts["p"].shape[0]
        # each view's amplitudes go to the computer's memory as they are made (255 views of 4 million points would
        # hold 4 GB of the card)
        amp = np.zeros((n, len(eyes_x)), dtype=np.float32)
        if drawn is not None and tuple(drawn.shape) != (len(eyes_x), self.H, self.W):
            raise ValueError(f"drawings {tuple(drawn.shape)} for {len(eyes_x)} views of {self.H} x {self.W} cells")
        for v, cam in enumerate(cams):
            zb = self.zbuffer(cam)
            vis = self.visible(pts["p"], cam, zb)
            if drawn is None:
                rgb = self.shade(pts, cam)
                lum = agx_luma(rgb, self.exposure, calib)
            else:
                rgb = None
                lum = self.on_disc(cp.asarray(drawn[v], dtype=cp.float32), pts["p"], cam)
            amp[:, v] = cp.asnumpy(cp.where(vis, cp.sqrt(cp.clip(lum * float(gains[v]), 0, None)), 0.0).astype(cp.float32))
            del zb, vis, rgb, lum
        # depths stretched s times along the middle eye's lines of sight (the picture seen from the middle stays put)
        p = pts["p"]
        d = -p[:, 2]
        f = (ez + s * d) / (ez + d)
        ex = float(e_mid[0])
        px_ = ex + (p[:, 0] - ex) * f
        py_ = p[:, 1] * f
        d_ = s * d
        ycr = py_ * ez / (ez + d_)
        info = {"points": int(n), "from_middle": int(S["p"].shape[0]), "added": [int(x["p"].shape[0]) for x in parts[1:]],
                "depth_mm_1_99": [float(cp.percentile(d_, 1)), float(cp.percentile(d_, 99))] if n else [0.0, 0.0],
                "seconds": round(time.time() - t0, 2), "s": s}
        return (cp.asnumpy(px_), cp.asnumpy(py_), cp.asnumpy(d_), cp.asnumpy(ycr), amp, info)
