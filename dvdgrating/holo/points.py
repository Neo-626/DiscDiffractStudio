"""C: the point-cloud hologram of a 3D model, for the 3D-model objects.

Per channel bit at design-frame point (X, Y):
  H = Re{ sum_j a_j(view of x_eye) / sqrt(rho_j) * exp(i (s_j k rho_j + phi_j,turn)) * exp(-i k rho_L) },  P = |sum|^2
  j: points whose height seen from the eye line (y_cross = y_j D / (D + d_j)) is within half a cell of the bit's
  height (vertical light is spread by the turns: a turn only holds its slice); rho_j: point to bit; s_j = +1 behind the
  disc, -1 in front; phi random per point and turn; rho_L: lamp to bit; x_eye: where the line point -> bit meets the
  eye line (points that send the bit's light outside the eyes' range are left out). A point nearer than D_MIN to the
  disc is written as two points at +-D_MIN sharing its power (too short fringe runs come out in wrong colours).
P is then averaged over 25 um of track and compared with s_full (what a white surface 3 mm behind the disc gives) by
cprime.frame_inputs, exactly as for the multi-view pictures.

The design frame: the eyes at (x_v, 0, D) (post.design_geometry). A picture turned on the disc (quarter or free turn
turn_deg) is computed there: fields() turns the bits' canvas positions back by turn_deg. .box and .lamp are the
canvas ones (cprime.frame_inputs reads them for the cells of the lit decision)."""
import numpy as np

from .cprime import LAMBDA0_MM

try:
    import cupy as cp
except ImportError:                                       # pragma: no cover
    cp = None

D_MIN = 0.4                 # mm (0.15 gives wrong colours near the disc surface)
BUCKET_MM = 0.1
WHITE_DEPTH_MM = 3.0

_SRC = r'''
#define TWO_PI 6.283185307179586
__device__ __forceinline__ unsigned int mix(unsigned int x) {
    x ^= x >> 16; x *= 0x7feb352dU; x ^= x >> 15; x *= 0x846ca68bU; x ^= x >> 16; return x;
}
// Per sync frame, in double: where the frame starts (X0, Y0), its radius, and the lamp's phase there with its first
// and second derivative along the track. The bits then need only single precision.
extern "C" __global__ void pt_geo(const double* r_f, const double* th_f, int F, double theta_ref, double lx, double ly,
                                  double lz, double k0, float* g) {
    int f = blockIdx.x * blockDim.x + threadIdx.x;
    if (f >= F) return;
    double r = r_f[f], phi = th_f[f] - theta_ref;
    double X = r * sin(phi), Y = r * cos(phi);
    double tx = cos(phi), ty = -sin(phi);                 // track direction (increasing angle)
    double dx = X - lx, dy = Y - ly, rl = sqrt(dx * dx + dy * dy + lz * lz);
    double gl = (dx * tx + dy * ty) / rl;                 // d rho_L / ds
    double cl = (1.0 - gl * gl) / rl - (dx * X + dy * Y) / (r * r * rl);
    double ph0 = fmod(k0 * rl, 6.283185307179586);
    g[8 * f + 0] = (float)X; g[8 * f + 1] = (float)Y; g[8 * f + 2] = (float)(1.0 / r);
    g[8 * f + 3] = (float)ph0; g[8 * f + 4] = (float)(k0 * gl); g[8 * f + 5] = (float)(0.5 * k0 * cl);
}

// The same sum as pt_field_ref, the same arithmetic in the same order: each point's four numbers in one float4, and
// the view below the eye point found from a table instead of a binary search (then corrected by a step or two: the
// very same index). j0: the number of the first point on the card (a band of the picture's rows holds only its own
// points, numbered from 0 there; the random phase of a point stays that of its number in the whole picture).
extern "C" __global__ void pt_field(const float* g, const int* turn_f, int F, float t_mm,
        const float4* pt, int nbins, float y1, float h, const float* amp, const float* camx, int nv, float x_lo,
        float x_hi, float eye_z, float k0f, float dmin, const int* qstart, const int* qidx, int nbuck, float qx0,
        float bw, const int* lut, int nlut, float lut_inv, int j0, float* H, float* P) {
    long long i = (long long)blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= (long long)F * 1488) return;
    int f = (int)(i / 1488), s = (int)(i % 1488);
    const float* q8 = g + 8 * f;
    float ds = s * t_mm, e = ds * q8[2];
    float ce = 1.f - 0.5f * e * e, se = e - e * e * e * (1.f / 6.f);
    float Xf = q8[0] * ce + q8[1] * se, Yf = q8[1] * ce - q8[0] * se;
    float phl = q8[3] + ds * (q8[4] + ds * q8[5]);
    int b0 = (int)floorf((y1 - (Yf + 0.5f * h)) / h), b1 = (int)floorf((y1 - (Yf - 0.5f * h)) / h);
    if (b0 < 0) b0 = 0; if (b1 > nbins - 1) b1 = nbins - 1;
    int qb = (int)floorf((Xf - qx0) / bw);
    float sr = 0.f, si = 0.f;
    if (qb >= 0 && qb < nbuck) {
        unsigned int tn = (unsigned int)turn_f[f] * 0x9E3779B1U;
        for (int b = b0; b <= b1; b++) {
            int cell = b * nbuck + qb;
            for (int e2 = qstart[cell]; e2 < qstart[cell + 1]; e2++) {
                int j = qidx[e2];
                float4 p4 = pt[j];
                if (fabsf(p4.w - Yf) > 0.5f * h) continue;
                float d0 = p4.z;
                int parts = fabsf(d0) < dmin ? 2 : 1;
                for (int q = 0; q < parts; q++) {
                    float d = d0, share = 1.f;
                    if (parts == 2) {
                        d = q == 0 ? dmin : -dmin;
                        share = 0.5f * (1.f + (q == 0 ? d0 : -d0) / dmin);
                        if (share <= 0.f) continue;
                    }
                    float dX = Xf - p4.x;
                    float xe = Xf + dX * (eye_z / d);
                    if (!(xe >= x_lo && xe <= x_hi)) continue;
                    int lo = lut[min(max((int)((xe - x_lo) * lut_inv), 0), nlut - 1)];
                    while (lo < nv - 2 && camx[lo + 1] <= xe) lo++;
                    while (lo > 0 && camx[lo] > xe) lo--;
                    int hi = lo + 1;
                    float t = (xe - camx[lo]) / (camx[hi] - camx[lo]);
                    float a = amp[j * nv + lo] * (1.f - t) + amp[j * nv + hi] * t;
                    if (a <= 0.f) continue;
                    float dY = Yf - p4.y;
                    float rho = sqrtf(dX * dX + dY * dY + d * d);
                    float w = a * sqrtf(share) * rsqrtf(rho);
                    float ph = (d > 0.f ? 1.f : -1.f) * k0f * rho;
                    ph -= TWO_PI * rintf(ph * (float)(1.0 / TWO_PI));
                    ph += (float)(mix(((unsigned int)(j + j0) * 2u + (unsigned int)q) ^ tn) * (TWO_PI / 4294967296.0));
                    float sn, cs;
                    __sincosf(ph, &sn, &cs);
                    sr += w * cs; si += w * sn;
                }
            }
        }
    }
    phl -= TWO_PI * rintf(phl * (float)(1.0 / TWO_PI));
    float sl, cl;
    __sincosf(phl, &sl, &cl);
    H[i] = sr * cl + si * sl;
    P[i] = sr * sr + si * si;
}

// The same field, 8 bits per thread (the phase of every point at every bit, sqrt + sincos, would be most of the
// time). For each point the run's first bit is done exactly as pt_field does it; along the next 7 bits
// (1 um of track) the distance is its Taylor series to second order (the third-order term is below 3e-9 mm even for a
// point 0.4 mm from the disc: 3e-5 rad) and the phasor is turned on by a multiplier that is itself turned on (the
// phase's second difference is constant). Which points count for a bit (its height bin and the eye range), their
// amplitude (the views) and the order of the sum are exactly pt_field's.
#define RUN 8
extern "C" __global__ void pt_field_run(const float* g, const int* turn_f, int F, float t_mm,
        const float4* pt, int nbins, float y1, float h, const float* amp, const float* camx, int nv, float x_lo,
        float x_hi, float eye_z, float k0f, float dmin, const int* qstart, const int* qidx, int nbuck, float qx0,
        float bw, const int* lut, int nlut, float lut_inv, int j0, float* H, float* P) {
    long long tid = (long long)blockIdx.x * blockDim.x + threadIdx.x;
    const int runs = 1488 / RUN;
    if (tid >= (long long)F * runs) return;
    int f = (int)(tid / runs), s0 = (int)(tid % runs) * RUN;
    const float* q8 = g + 8 * f;
    float Xs[RUN], Ys[RUN], ar[RUN], ai[RUN];
    int qbs[RUN];
    for (int t = 0; t < RUN; t++) {
        float ds = (s0 + t) * t_mm, e = ds * q8[2];
        float ce = 1.f - 0.5f * e * e, se = e - e * e * e * (1.f / 6.f);
        Xs[t] = q8[0] * ce + q8[1] * se; Ys[t] = q8[1] * ce - q8[0] * se;
        qbs[t] = (int)floorf((Xs[t] - qx0) / bw);
        ar[t] = 0.f; ai[t] = 0.f;
    }
    unsigned int tn = (unsigned int)turn_f[f] * 0x9E3779B1U;
    int ta = 0;
    while (ta < RUN) {                                     // bits sharing a bucket (consecutive: X rises along a frame)
        int qb = qbs[ta], tb = ta + 1;
        while (tb < RUN && qbs[tb] == qb) tb++;
        if (qb >= 0 && qb < nbuck) {
            float ylo = Ys[ta], yhi = Ys[ta];
            for (int t = ta + 1; t < tb; t++) { ylo = fminf(ylo, Ys[t]); yhi = fmaxf(yhi, Ys[t]); }
            int b0 = (int)floorf((y1 - (yhi + 0.5f * h)) / h), b1 = (int)floorf((y1 - (ylo - 0.5f * h)) / h);
            if (b0 < 0) b0 = 0; if (b1 > nbins - 1) b1 = nbins - 1;
            // the step from one bit to the next along the track, from the derivative (the difference of two positions
            // some 40 mm from the hub would lose 3 % of it to float rounding)
            float dsa = (s0 + ta) * t_mm, ea = dsa * q8[2], sa = t_mm * q8[2];
            float xs = sa * (q8[1] * (1.f - 0.5f * ea * ea) - q8[0] * ea), ys = sa * (-q8[0] * (1.f - 0.5f * ea * ea) - q8[1] * ea);
            for (int b = b0; b <= b1; b++) {
                int cell = b * nbuck + qb;
                for (int e2 = qstart[cell]; e2 < qstart[cell + 1]; e2++) {
                    int j = qidx[e2];
                    float4 p4 = pt[j];
                    if (p4.w < ylo - 0.5f * h || p4.w > yhi + 0.5f * h) continue;
                    float d0 = p4.z;
                    int parts = fabsf(d0) < dmin ? 2 : 1;
                    for (int q = 0; q < parts; q++) {
                        float d = d0, share = 1.f;
                        if (parts == 2) {
                            d = q == 0 ? dmin : -dmin;
                            share = 0.5f * (1.f + (q == 0 ? d0 : -d0) / dmin);
                            if (share <= 0.f) continue;
                        }
                        float ez = eye_z / d, sq = sqrtf(share), sg = d > 0.f ? 1.f : -1.f;
                        // the run's first bit exactly as pt_field
                        float dX = Xs[ta] - p4.x, dY = Ys[ta] - p4.y;
                        float rho0 = sqrtf(dX * dX + dY * dY + d * d);
                        float ph = sg * k0f * rho0;
                        ph -= TWO_PI * rintf(ph * (float)(1.0 / TWO_PI));
                        ph += (float)(mix(((unsigned int)(j + j0) * 2u + (unsigned int)q) ^ tn) * (TWO_PI / 4294967296.0));
                        float zs, zc;
                        __sincosf(ph, &zs, &zc);
                        float r1 = (dX * xs + dY * ys) / rho0;
                        float r2 = (xs * xs + ys * ys - r1 * r1) / (2.f * rho0);
                        float ms, mc, cs_, cc_;
                        __sincosf(sg * k0f * (r1 + r2), &ms, &mc);
                        __sincosf(2.f * sg * k0f * r2, &cs_, &cc_);
                        for (int t = ta; t < tb; t++) {
                            float dXt = Xs[t] - p4.x;
                            float xe = Xs[t] + dXt * ez;
                            if (fabsf(p4.w - Ys[t]) <= 0.5f * h && xe >= x_lo && xe <= x_hi) {
                                int lo = lut[min(max((int)((xe - x_lo) * lut_inv), 0), nlut - 1)];
                                while (lo < nv - 2 && camx[lo + 1] <= xe) lo++;
                                while (lo > 0 && camx[lo] > xe) lo--;
                                int hi = lo + 1;
                                float tt = (xe - camx[lo]) / (camx[hi] - camx[lo]);
                                float a = amp[j * nv + lo] * (1.f - tt) + amp[j * nv + hi] * tt;
                                if (a > 0.f) {
                                    float u = (float)(t - ta);
                                    float rho = (t == ta) ? rho0 : rho0 + u * (r1 + u * r2);
                                    float w = a * sq * rsqrtf(rho);
                                    ar[t] += w * zc; ai[t] += w * zs;
                                }
                            }
                            // on to the next bit: the phasor by the multiplier, the multiplier by its own step
                            float nzc = zc * mc - zs * ms, nzs = zs * mc + zc * ms;
                            zc = nzc; zs = nzs;
                            float nmc = mc * cc_ - ms * cs_, nms = ms * cc_ + mc * cs_;
                            mc = nmc; ms = nms;
                        }
                    }
                }
            }
        }
        ta = tb;
    }
    for (int t = 0; t < RUN; t++) {
        float ds = (s0 + t) * t_mm;
        float phl = q8[3] + ds * (q8[4] + ds * q8[5]);
        phl -= TWO_PI * rintf(phl * (float)(1.0 / TWO_PI));
        float sl, cl;
        __sincosf(phl, &sl, &cl);
        long long i = (long long)f * 1488 + s0 + t;
        H[i] = ar[t] * cl + ai[t] * sl;
        P[i] = ar[t] * ar[t] + ai[t] * ai[t];
    }
}

extern "C" __global__ void pt_field_ref(const float* g, const int* turn_f, int F, float t_mm,
        const float* px, const float* py, const float* pd, const float* ycr, int nbins,
        float y1, float h, const float* amp, const float* camx, int nv, float x_lo, float x_hi, float eye_z,
        float k0f, float dmin, const int* qstart, const int* qidx, int nbuck, float qx0, float bw, int j0, float* H, float* P) {
    long long i = (long long)blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= (long long)F * 1488) return;
    int f = (int)(i / 1488), s = (int)(i % 1488);
    const float* q8 = g + 8 * f;
    float ds = s * t_mm, e = ds * q8[2];
    float ce = 1.f - 0.5f * e * e, se = e - e * e * e * (1.f / 6.f);
    float Xf = q8[0] * ce + q8[1] * se, Yf = q8[1] * ce - q8[0] * se;
    float phl = q8[3] + ds * (q8[4] + ds * q8[5]);
    int b0 = (int)floorf((y1 - (Yf + 0.5f * h)) / h), b1 = (int)floorf((y1 - (Yf - 0.5f * h)) / h);
    if (b0 < 0) b0 = 0; if (b1 > nbins - 1) b1 = nbins - 1;
    int qb = (int)floorf((Xf - qx0) / bw);
    float sr = 0.f, si = 0.f;
    if (qb >= 0 && qb < nbuck) {
        unsigned int tn = (unsigned int)turn_f[f] * 0x9E3779B1U;
        for (int b = b0; b <= b1; b++) {
            int cell = b * nbuck + qb;
            for (int e2 = qstart[cell]; e2 < qstart[cell + 1]; e2++) {
                int j = qidx[e2];
                if (fabsf(ycr[j] - Yf) > 0.5f * h) continue;
                float d0 = pd[j];
                int parts = fabsf(d0) < dmin ? 2 : 1;
                for (int q = 0; q < parts; q++) {
                    float d = d0, share = 1.f;
                    if (parts == 2) {
                        d = q == 0 ? dmin : -dmin;
                        share = 0.5f * (1.f + (q == 0 ? d0 : -d0) / dmin);
                        if (share <= 0.f) continue;
                    }
                    float dX = Xf - px[j];
                    float xe = Xf + dX * (eye_z / d);
                    if (!(xe >= x_lo && xe <= x_hi)) continue;
                    int lo = 0, hi = nv - 1;
                    while (hi - lo > 1) { int m = (lo + hi) >> 1; if (camx[m] <= xe) lo = m; else hi = m; }
                    float t = (xe - camx[lo]) / (camx[hi] - camx[lo]);
                    float a = amp[j * nv + lo] * (1.f - t) + amp[j * nv + hi] * t;
                    if (a <= 0.f) continue;
                    float dY = Yf - py[j];
                    float rho = sqrtf(dX * dX + dY * dY + d * d);
                    float w = a * sqrtf(share) * rsqrtf(rho);
                    float ph = (d > 0.f ? 1.f : -1.f) * k0f * rho;
                    ph -= TWO_PI * rintf(ph * (float)(1.0 / TWO_PI));
                    ph += (float)(mix(((unsigned int)(j + j0) * 2u + (unsigned int)q) ^ tn) * (TWO_PI / 4294967296.0));
                    float sn, cs;
                    __sincosf(ph, &sn, &cs);
                    sr += w * cs; si += w * sn;
                }
            }
        }
    }
    phl -= TWO_PI * rintf(phl * (float)(1.0 / TWO_PI));
    float sl, cl;
    __sincosf(phl, &sl, &cl);
    H[i] = sr * cl + si * sl;
    P[i] = sr * sr + si * si;
}
'''
_MOD = None


def _kernels():
    global _MOD
    if _MOD is None:
        _MOD = cp.RawModule(code=_SRC, options=("--use_fast_math",))
    return _MOD.get_function("pt_geo"), _MOD.get_function("pt_field")


LUT_SIZE = 4096


TABLE_BLOCK_BYTES = 256 * 2**20      # the card's memory one block of the lookup table may take while it is built
TABLE_BUILD_BYTES_PER_ENTRY = 72     # an entry while its block is built: int64 k, j, q, key, the sort's keys and order


class PointsField:
    """What cprime.frame_inputs needs (box, lamp, s_full, thr, dither) and C's stripes.

    px, py, d, ycr (n,), amp (n, views): the points (design frame, mm) as render.Renderer.point_cloud gives them;
    eyes_x: the views' eye x (rising), eye_z: their distance; lamp_design: the lamp in the design frame;
    design_box: the picture's box in the design frame (the points' height bins); turn_deg: how far the picture is
    turned on the disc (design -> canvas, counter-clockwise); box, lamp: the canvas ones.

    The points stay in the computer's memory; use(lo, hi) puts those of the height bins lo..hi on the card with their
    lookup table (the table of a 97 x 58 mm picture has 383 million entries; built at once it needs 20-30 GB of the
    card). fields() of frames whose bits lie in those bins are the very numbers the whole picture gives. Without use()
    the first fields() puts all of it on the card."""

    def __init__(self, px, py, d, ycr, amp, eyes_x, eye_z, lamp_design, s_full, design_box, cell, box, lamp, turn_deg=0.0):
        from ..multiview import CELL_DITHER, TURN_THRESHOLD
        eyes_x = np.asarray(eyes_x, dtype=np.float64)
        px, py, d, ycr = (np.asarray(a) for a in (px, py, d, ycr))
        x0, x1, y0, y1 = design_box
        nbins = int(round((y1 - y0) / cell))
        b = np.clip(np.floor((y1 - ycr) / cell).astype(np.int64), -1, nbins)
        keep = (b >= 0) & (b < nbins)
        order = np.argsort(b[keep], kind="stable")
        sel = np.flatnonzero(keep)[order]
        self.n_points = int(sel.size)
        self.nbins = nbins
        half = 0.5 * (eyes_x[1] - eyes_x[0]), 0.5 * (eyes_x[-1] - eyes_x[-2])
        self.x_lo, self.x_hi = float(eyes_x[0] - half[0]), float(eyes_x[-1] + half[1])
        self.camx_ext = cp.asarray(np.concatenate([[self.x_lo], eyes_x, [self.x_hi]]).astype(np.float32))
        a = np.asarray(amp)[sel]
        # float32, as the card takes them
        self._amp = np.ascontiguousarray(np.concatenate([a[:, :1], a, a[:, -1:]], axis=1).astype(np.float32, copy=False))
        del a
        self.eye_z = float(eye_z)
        self.lamp_design = np.asarray(lamp_design, dtype=np.float64)
        self.design_box, self.cell = tuple(float(v) for v in design_box), float(cell)
        self.turn = np.radians(float(turn_deg))
        self.s_full = float(s_full)
        self.box, self.lamp = box, np.asarray(lamp, dtype=np.float64)
        self._pt = np.ascontiguousarray(np.stack([px[sel], py[sel], d[sel], ycr[sel]], 1).astype(np.float32))
        self._b = b[sel]
        # the view below an eye point x: the largest m (0 .. nv - 2) with camx[m] <= x, for LUT_SIZE points from x_lo
        cx = cp.asnumpy(self.camx_ext).astype(np.float64)
        grid = (np.float32(self.x_lo) + (np.arange(LUT_SIZE) / (LUT_SIZE / (self.x_hi - self.x_lo)))).astype(np.float32)
        self.lut = cp.asarray(np.clip(np.searchsorted(cx, grid, side="right") - 1, 0, cx.size - 2).astype(np.int32))
        self.lut_inv = np.float32(LUT_SIZE / (self.x_hi - self.x_lo))
        self.thr = cp.asarray(np.asarray(TURN_THRESHOLD, dtype=np.float32))
        self.dither = cp.asarray(np.asarray(CELL_DITHER, dtype=np.float32).reshape(-1))
        self._buckets(px[sel], d[sel])
        self._bin_start = np.searchsorted(self._b, np.arange(nbins + 1))     # the first point of every bin
        self._rows = None

    def _buckets(self, px, d):
        """Per point, the buckets of BUCKET_MM along X (qa..qb) its light reaches the eye range from."""
        x0, x1 = self.design_box[0] - 0.5, self.design_box[1] + 0.5
        nb = int(np.ceil((x1 - x0) / BUCKET_MM))
        dd = np.where(np.abs(d) < D_MIN, D_MIN, d)
        ends = []
        for dv in (dd, np.where(np.abs(d) < D_MIN, -D_MIN, d)):
            for xe in (self.x_lo, self.x_hi):
                ends.append((xe * dv + self.eye_z * px) / (self.eye_z + dv))
        ends = np.stack(ends) if px.size else np.zeros((4, 0))
        xa, xb = ends.min(axis=0), ends.max(axis=0)
        self._qa = np.clip(np.floor((xa - x0) / BUCKET_MM).astype(np.int64), 0, nb - 1)
        qb = np.clip(np.floor((xb - x0) / BUCKET_MM).astype(np.int64), 0, nb - 1)
        self._cnt = qb - self._qa + 1
        self._ecum = np.concatenate([[0], np.cumsum(self._cnt)])            # entries before every point
        self.entries = int(self._ecum[-1])
        self.nbuck, self.qx0 = nb, x0

    @property
    def points(self):
        """(n, 4) float32 in the computer's memory, in bin order: x, y, depth, height where seen from the eye line
        (what the card is given)."""
        return self._pt

    # ---- how much of the card a band takes
    @property
    def rows(self):
        return self.nbins

    def band_bytes(self, lo=0, hi=None):
        """The card's memory the bins lo..hi take while they are in use (points, views, lookup table)."""
        hi = self.nbins - 1 if hi is None else hi
        s0, s1 = int(self._bin_start[lo]), int(self._bin_start[hi + 1])
        return (s1 - s0) * (self._pt.shape[1] * 4 + self._amp.shape[1] * 4) + 4 * int(self._ecum[s1] - self._ecum[s0]) \
            + 4 * (self.nbins * self.nbuck + 1)

    def build_bytes(self, block_bytes=TABLE_BLOCK_BYTES):
        """What building a band's table takes on top of band_bytes (its blocks are built one after another)."""
        most = int(np.diff(self._ecum[self._bin_start]).max()) if self.nbins else 0     # the largest bin
        return max(block_bytes, most * TABLE_BUILD_BYTES_PER_ENTRY)

    def pass_bytes_per_frame(self):
        return 0

    def rows_of(self, r_f, th_f, theta_ref=0.0, t_mm=None):
        """(lo, hi) per frame: the height bins its bits read (the kernel's b0..b1 over the frame's bits, one more each
        side for rounding)."""
        from .channel import T_MM
        t_mm = T_MM if t_mm is None else t_mm
        r = np.asarray(r_f, dtype=np.float64)
        a0 = np.asarray(th_f, dtype=np.float64) - (theta_ref - self.turn)
        a1 = a0 + 1487 * t_mm / r
        ya, yb = r * np.cos(a0), r * np.cos(a1)
        ymax, ymin = np.maximum(ya, yb), np.minimum(ya, yb)
        k = np.floor(a1 / (2 * np.pi))                    # the top of the circle between the frame's ends
        ymax = np.where(k * 2 * np.pi > a0, r, ymax)
        k = np.floor((a1 - np.pi) / (2 * np.pi))
        ymin = np.where(k * 2 * np.pi + np.pi > a0, -r, ymin)
        y1, h = self.design_box[3], self.cell
        lo = np.floor((y1 - (ymax + 0.5 * h)) / h).astype(np.int64) - 1
        hi = np.floor((y1 - (ymin - 0.5 * h)) / h).astype(np.int64) + 1
        return np.clip(lo, 0, self.nbins - 1), np.clip(hi, 0, self.nbins - 1)

    # ---- on the card
    def drop(self):
        """Let the card's copy go."""
        for k in ("pt", "amp_ext", "qstart", "qidx", "px", "py", "pd", "ycr"):
            self.__dict__.pop(k, None)
        self._rows = None

    def use(self, lo=0, hi=None, block_bytes=TABLE_BLOCK_BYTES):
        """Put the points of the height bins lo..hi and their lookup table on the card."""
        hi = self.nbins - 1 if hi is None else hi
        if self._rows == (lo, hi):
            return
        self.drop()
        cp.get_default_memory_pool().free_all_blocks()
        s0, s1 = int(self._bin_start[lo]), int(self._bin_start[hi + 1])
        self.j0 = s0
        self.pt = cp.asarray(self._pt[s0:s1])
        self.amp_ext = cp.asarray(self._amp[s0:s1])
        self._table(lo, hi, s0, s1, block_bytes)
        self._rows = (lo, hi)
        # CuPy copies through page-locked staging buffers of the computer's memory and keeps them (Windows counts
        # them as the process's "shared GPU memory"); free them
        cp.get_default_pinned_memory_pool().free_all_blocks()

    def _table(self, lo, hi, s0, s1, block_bytes):
        """Per (bin, bucket): the points (ascending number, counted from s0) whose interval of X where their light
        reaches the eye range touches the bucket; qstart[key] the first entry of key = bin * nbuck + bucket.
        Built on the graphics card (integers only), a block of whole bins at a time (a block's entries are a run of the
        whole table: its keys are its own); the same arrays as built at once."""
        nb = self.nbuck
        E = int(self._ecum[s1] - self._ecum[s0])
        if E >= 2**31:
            raise MemoryError(f"{E} entries in one band of the lookup table")
        qstart = cp.empty(self.nbins * nb + 1, dtype=cp.int32)
        qidx = cp.empty(E, dtype=cp.int32)
        qstart[:lo * nb] = 0
        per = max(1, block_bytes // TABLE_BUILD_BYTES_PER_ENTRY)
        bs = self._bin_start
        b0, done = lo, 0
        while b0 <= hi:
            b1 = b0                                          # bins b0..b1 together up to `per` entries (one bin at least)
            while b1 < hi and self._ecum[bs[b1 + 2]] - self._ecum[bs[b0]] <= per:
                b1 += 1
            p0, p1 = int(bs[b0]), int(bs[b1 + 1])
            n = int(self._ecum[p1] - self._ecum[p0])
            if n:
                cnt = cp.asarray(self._cnt[p0:p1])
                qa_ = cp.asarray(self._qa[p0:p1])
                last = cp.cumsum(cnt)
                k = cp.arange(n, dtype=cp.int64)
                j = cp.searchsorted(last, k, side="right")                # the point each entry belongs to
                q = qa_[j] + (k - (last - cnt)[j])
                del k, last, cnt, qa_
                key = cp.asarray(self._b[p0:p1])[j] * nb + q
                del q
                order = cp.lexsort(cp.stack([j, key]))
                key, j = key[order], j[order]
                del order
                qstart[b0 * nb:(b1 + 1) * nb] = (cp.searchsorted(key, cp.arange(b0 * nb, (b1 + 1) * nb, dtype=cp.int64))
                                                 + done).astype(cp.int32)
                qidx[done:done + n] = (j + (p0 - s0)).astype(cp.int32)
                del key, j
            else:
                qstart[b0 * nb:(b1 + 1) * nb] = done
            done += n
            b0 = b1 + 1
        qstart[(hi + 1) * nb:] = done
        self.qstart, self.qidx = qstart, qidx

    def fields(self, r_f, th_f, turn_f, theta_ref=0.0, t_mm=None, reference=False, exact=False):
        """H and P (cupy float32, F * 1488) of frames starting at (r_f, th_f) on turns turn_f, 8 bits per thread
        (pt_field_run). exact: every bit's phase from its own distance (pt_field); reference: the plain kernel with a
        binary search for the view (pt_field_ref)."""
        from .channel import T_MM
        if self._rows is None:
            self.use()
        t_mm = T_MM if t_mm is None else t_mm
        geo, field = _kernels()
        F = r_f.size
        n = F * 1488
        H = cp.empty(n, dtype=cp.float32)
        P = cp.empty(n, dtype=cp.float32)
        g = cp.empty(F * 8, dtype=cp.float32)
        k0 = 2 * np.pi / LAMBDA0_MM
        geo(((F + 127) // 128,), (128,),
            (cp.asarray(r_f, dtype=cp.float64), cp.asarray(th_f, dtype=cp.float64), np.int32(F),
             np.float64(theta_ref - self.turn), np.float64(self.lamp_design[0]), np.float64(self.lamp_design[1]),
             np.float64(self.lamp_design[2]), np.float64(k0), g))
        y1 = self.design_box[3]
        tail = (np.int32(self.nbins), np.float32(y1), np.float32(self.cell), self.amp_ext, self.camx_ext,
                np.int32(self.camx_ext.size), np.float32(self.x_lo), np.float32(self.x_hi), np.float32(self.eye_z),
                np.float32(k0), np.float32(D_MIN), self.qstart, self.qidx, np.int32(self.nbuck), np.float32(self.qx0),
                np.float32(BUCKET_MM))
        head = (g, cp.asarray(turn_f, dtype=cp.int32), np.int32(F), np.float32(t_mm))
        j0 = np.int32(self.j0)
        if reference:
            if "px" not in self.__dict__:
                self.px, self.py, self.pd, self.ycr = (cp.ascontiguousarray(self.pt[:, c]) for c in range(4))
            _MOD.get_function("pt_field_ref")(((n + 255) // 256,), (256,),
                                              head + (self.px, self.py, self.pd, self.ycr) + tail + (j0, H, P))
        elif exact:
            field(((n + 255) // 256,), (256,), head + (self.pt,) + tail + (self.lut, np.int32(LUT_SIZE), self.lut_inv, j0, H, P))
        else:
            m = F * (1488 // 8)
            _MOD.get_function("pt_field_run")(((m + 127) // 128,), (128,),
                                              head + (self.pt,) + tail + (self.lut, np.int32(LUT_SIZE), self.lut_inv, j0, H, P))
        return H, P


SPOT_MM = 0.6                     # half size of the spot where s_full is measured


def white_points(centre, eyes_x, eye_z, cell, n_views, depth=WHITE_DEPTH_MM, half_width=4.0, margin=1.0):
    """A white flat surface `depth` mm behind the disc around the design-frame point `centre` (+-half_width along X,
    the spot +-margin along Y), on a grid of `cell`, seen from the middle eye: points (px, py, d, ycr, amp) and the
    design box they fill. What "fully lit" means."""
    cx, cy = centre
    x0, x1 = cx - half_width, cx + half_width
    y0, y1 = cy - SPOT_MM - margin, cy + SPOT_MM + margin
    W, H = int(round((x1 - x0) / cell)), int(round((y1 - y0) / cell))
    X = x0 + (np.arange(W) + 0.5) * cell
    Y = y1 - (np.arange(H) + 0.5) * cell
    XX, YY = np.meshgrid(X, Y)
    ex = float(eyes_x[len(eyes_x) // 2])
    t = (eye_z + depth) / eye_z
    px, py = ex + (XX.ravel() - ex) * t, YY.ravel() * t
    d = np.full(px.size, depth)
    ycr = py * eye_z / (eye_z + d)
    return (px, py, d, ycr, np.ones((px.size, n_views), dtype=np.float32)), (x0, x1, y0, y1)
