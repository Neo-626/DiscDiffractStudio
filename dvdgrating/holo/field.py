"""The stripes of a multi-view picture written the C' way: every byte carries all views, lit by the local brightness,
searched into safe bytes by cprime. No turn of the spiral belongs to one view, which is where the per-turn stereograms get their horizontal stripes.

Per channel bit at canvas point (X, Y) (GPU kernel `st_field`):
  H = sum_v a_v(cell) cos(k (rho_L + rho_v) - phi_{v,turn}),  P = sum_v a_v(cell)^2
rho_L: lamp to the bit; rho_v: the bit to view v's eye point E_v (3-D, canvas frame): a grating that sends the lamp's
light (550 nm) into that eye, exact for this lamp position (a holographic lens per view); a_v = sqrt(the picture's lit
share of view v in that cell, its gain included); phi random per view and turn (turns do not interfere). The phase per
view is a parabola along each sync frame from double-precision values at its start. P is the expected power (not
|sum|^2: neighbouring views beat over ~80 um, longer than the 25 um the lit decision averages); "fully lit" s_full is the
sum of the gains (every view white)."""
import numpy as np

from .channel import T_MM
from .cprime import LAMBDA0_MM

try:
    import cupy as cp
except ImportError:                                       # pragma: no cover
    cp = None

_SRC = r'''
#define TWO_PI 6.283185307179586
__device__ __forceinline__ unsigned int mix(unsigned int x) {
    x ^= x >> 16; x *= 0x7feb352dU; x ^= x >> 15; x *= 0x846ca68bU; x ^= x >> 16; return x;
}
// per frame, set of eye points and view, in double: phase k (rho_L + rho_v) at the frame start, its first and half
// second derivative. Set s of nq has its own lamp (lamp[3 s ..]) and eyes (eye[3 (s nv + v) ..]); set 0 is the design
// pose, the others the disc turned in its own plane by the turns of presets.turn90_cells. q: [frame][set][view][3]
extern "C" __global__ void st_geo(const double* r_f, const double* th_f, int F, double theta_ref, const double* lamp,
                                  const double* eye, int nv, int nq, double k0, float* g, float* q) {
    long long t = (long long)blockIdx.x * blockDim.x + threadIdx.x;
    if (t >= (long long)F * nv * nq) return;
    int f = (int)(t / (nv * nq)), sv = (int)(t % (nv * nq)), s = sv / nv;
    double r = r_f[f], phi = th_f[f] - theta_ref;
    double X = r * sin(phi), Y = r * cos(phi);
    double tx = cos(phi), ty = -sin(phi);
    double ph = 0.0, d1 = 0.0, d2 = 0.0;
    for (int w = 0; w < 2; w++) {
        double px = w == 0 ? lamp[3 * s] : eye[3 * sv], py = w == 0 ? lamp[3 * s + 1] : eye[3 * sv + 1];
        double pz = w == 0 ? lamp[3 * s + 2] : eye[3 * sv + 2];
        double dx = X - px, dy = Y - py, rr = sqrt(dx * dx + dy * dy + pz * pz);
        double gg = (dx * tx + dy * ty) / rr;
        double cc = (1.0 - gg * gg) / rr - (dx * X + dy * Y) / (r * r * rr);
        ph += k0 * rr; d1 += k0 * gg; d2 += 0.5 * k0 * cc;
    }
    q[3 * t + 0] = (float)fmod(ph, TWO_PI); q[3 * t + 1] = (float)d1; q[3 * t + 2] = (float)d2;
    if (sv == 0) { g[4 * f + 0] = (float)X; g[4 * f + 1] = (float)Y; g[4 * f + 2] = (float)(1.0 / r); }
}
// amp holds the rows row0 .. row0 + nyb - 1 of the picture's ny; a frame is only given to a band that holds every
// row its bits fall on. With nq > 1, orient (the same rows) says which set of eyes a cell's views go to: 0 the design
// pose, s the disc turned by the s-th turn.
extern "C" __global__ void st_field(const float* g, const float* q, const int* turn_f, int F, int nv, int nq, float t_mm,
                                    const float* amp, const unsigned char* orient, int nx, int ny, float x0, float y1,
                                    float cell, int row0, int nyb, float* H, float* P) {
    long long i = (long long)blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= (long long)F * 1488) return;
    int f = (int)(i / 1488), s = (int)(i % 1488);
    const float* g4 = g + 4 * f;
    float ds = s * t_mm, e = ds * g4[2];
    float ce = 1.f - 0.5f * e * e, se = e - e * e * e * (1.f / 6.f);
    float Xf = g4[0] * ce + g4[1] * se, Yf = g4[1] * ce - g4[0] * se;
    int ci = (int)floorf((Xf - x0) / cell), cj = (int)floorf((y1 - Yf) / cell);
    float h = 0.f, p = 0.f;
    if (ci >= 0 && ci < nx && cj >= 0 && cj < ny && cj - row0 >= 0 && cj - row0 < nyb) {
        long long cell_i = (long long)(cj - row0) * nx + ci, plane = (long long)nx * nyb;
        unsigned int tn = (unsigned int)turn_f[f] * 0x9E3779B1U;
        const float* qf = q + 3LL * f * nv * nq;
        if (nq > 1) qf += 3LL * nv * orient[cell_i];
        for (int v = 0; v < nv; v++) {
            float a = amp[v * plane + cell_i];
            if (a <= 0.f) continue;
            float ph = qf[3 * v] + ds * (qf[3 * v + 1] + ds * qf[3 * v + 2]);
            ph -= TWO_PI * rintf(ph * (float)(1.0 / TWO_PI));
            ph -= (float)(mix((unsigned int)v * 7919u ^ tn) * (TWO_PI / 4294967296.0));
            h += a * __cosf(ph);
            p += a * a;
        }
    }
    H[i] = h;
    P[i] = p;
}
'''
_MOD = None


def _kernels():
    global _MOD
    if _MOD is None:
        _MOD = cp.RawModule(code=_SRC, options=("--use_fast_math",))
    return _MOD.get_function("st_geo"), _MOD.get_function("st_field")


class ViewsField:
    """What cprime.frame_inputs needs (box, lamp, s_full, thr, dither) and the stripes of the views.

    amp: (nv, ny, nx) amplitudes on the cells of `grid` = (x0, x1, y0, y1, cell) (canvas mm, row 0 at y1); eyes: (nv, 3)
    eye points; lamp: (3,); gains: the views' gains (s_full = their sum); box: the canvas box whose frames are written
    (the lit decision's dither runs on its 0.025 mm grid). turned: ([(eyes (nv, 3), lamp (3,))] one per turn of the
    disc, index (ny, nx uint8: 0 the design pose, i the i-th turn)) of the cells written for the disc turned in its own
    plane (presets.turn90_cells), or None."""

    def __init__(self, amp, grid, eyes, lamp, gains, box, turned=None):
        from ..multiview import CELL_DITHER, TURN_THRESHOLD
        # the amplitudes stay in the computer's memory; use(lo, hi) puts the rows lo..hi on the card (without use()
        # the first fields() puts all of them there)
        self._amp = np.ascontiguousarray(np.asarray(amp).astype(np.float32, copy=False))
        self.nv, self.ny, self.nx = self._amp.shape
        self._rows = None
        self.grid = grid
        eyes = np.asarray(eyes, dtype=np.float64).reshape(-1, 3)
        self.nq, self._orient, self._lamp90 = 1, None, None
        if turned is not None and len(turned[0]):
            sets, index = turned
            self.nq = 1 + len(sets)
            eyes = np.concatenate([eyes] + [np.asarray(e, dtype=np.float64).reshape(-1, 3) for e, _ in sets])
            self._lamp90 = np.concatenate([np.asarray(l, dtype=np.float64).reshape(3) for _, l in sets])
            self._orient = np.ascontiguousarray(np.asarray(index, dtype=np.uint8))
            if self._orient.shape != (self.ny, self.nx):
                raise ValueError(f"turned cells {self._orient.shape}, amplitudes {(self.ny, self.nx)}")
        self.eyes = cp.asarray(eyes.reshape(-1))
        self.lamp = np.asarray(lamp, dtype=np.float64)
        self.s_full = float(np.sum(gains))
        self.box = box
        self.k0 = 2 * np.pi / LAMBDA0_MM
        self.thr = cp.asarray(np.asarray(TURN_THRESHOLD, dtype=np.float32))
        self.dither = cp.asarray(np.asarray(CELL_DITHER, dtype=np.float32).reshape(-1))

    @property
    def amplitudes(self):
        """(nv, ny, nx) float32 in the computer's memory (what the card is given, a band of rows at a time)."""
        return self._amp

    @property
    def rows(self):
        return self.ny

    def band_bytes(self, lo=0, hi=None):
        hi = self.ny - 1 if hi is None else hi
        return (self.nv * 4 + (self._orient is not None)) * (hi - lo + 1) * self.nx

    def build_bytes(self):
        return 0

    def pass_bytes_per_frame(self):
        return self.nv * self.nq * 3 * 4                      # the per-view phases of a frame (q), per set of eyes

    def rows_of(self, r_f, th_f, theta_ref=0.0, t_mm=T_MM):
        """(lo, hi) per frame: the rows its bits fall on (one more each side for rounding), clamped to the picture."""
        r = np.asarray(r_f, dtype=np.float64)
        a0 = np.asarray(th_f, dtype=np.float64) - (theta_ref - getattr(self, "turn", 0.0))
        a1 = a0 + 1487 * t_mm / r
        ya, yb = r * np.cos(a0), r * np.cos(a1)
        ymax, ymin = np.maximum(ya, yb), np.minimum(ya, yb)
        k = np.floor(a1 / (2 * np.pi))
        ymax = np.where(k * 2 * np.pi > a0, r, ymax)
        k = np.floor((a1 - np.pi) / (2 * np.pi))
        ymin = np.where(k * 2 * np.pi + np.pi > a0, -r, ymin)
        y1, cell = self.grid[3], self.grid[4]
        lo = np.floor((y1 - ymax) / cell).astype(np.int64) - 1
        hi = np.floor((y1 - ymin) / cell).astype(np.int64) + 1
        return np.clip(lo, 0, self.ny - 1), np.clip(hi, 0, self.ny - 1)

    def drop(self):
        self.__dict__.pop("amp", None)
        self.__dict__.pop("orient", None)
        self._rows = None

    def use(self, lo=0, hi=None):
        hi = self.ny - 1 if hi is None else hi
        if self._rows == (lo, hi):
            return
        self.drop()
        cp.get_default_memory_pool().free_all_blocks()
        self.amp = cp.ascontiguousarray(cp.asarray(self._amp[:, lo:hi + 1, :]))
        # (without turned cells the kernel never reads it: one byte stands in)
        self.orient = (cp.ascontiguousarray(cp.asarray(self._orient[lo:hi + 1, :])) if self._orient is not None
                       else cp.zeros(1, dtype=cp.uint8))
        self._rows = (lo, hi)
        cp.get_default_pinned_memory_pool().free_all_blocks()     # (the upload's staging buffers: see points.use)

    def fields(self, r_f, th_f, turn_f, theta_ref=0.0, t_mm=T_MM):
        """H and P (cupy float32, F * 1488) of frames starting at (r_f, th_f) on turns turn_f; t_mm: the channel bit."""
        if self._rows is None:
            self.use()
        geo, field = _kernels()
        F = r_f.size
        g = cp.empty(F * 4, dtype=cp.float32)
        q = cp.empty(F * self.nv * self.nq * 3, dtype=cp.float32)
        n = F * self.nv * self.nq
        # the lamp of each set of eyes: self.lamp as it is now (TurnedViewsField puts its design one there while it
        # works), then the turned disc's, one per turn
        lamps = cp.asarray(np.concatenate([self.lamp] + ([self._lamp90] if self.nq > 1 else [])).astype(np.float64))
        geo(((n + 127) // 128,), (128,), (cp.asarray(r_f, dtype=cp.float64), cp.asarray(th_f, dtype=cp.float64), np.int32(F),
                                          np.float64(theta_ref), lamps, self.eyes, np.int32(self.nv), np.int32(self.nq),
                                          np.float64(self.k0), g, q))
        H = cp.empty(F * 1488, dtype=cp.float32)
        P = cp.empty(F * 1488, dtype=cp.float32)
        x0, x1, y0, y1, cell = self.grid
        m = F * 1488
        field(((m + 255) // 256,), (256,), (g, q, cp.asarray(turn_f, dtype=cp.int32), np.int32(F), np.int32(self.nv),
                                            np.int32(self.nq), np.float32(t_mm), self.amp, self.orient,
                                            np.int32(self.nx), np.int32(self.ny),
                                            np.float32(x0), np.float32(y1), np.float32(cell),
                                            np.int32(self._rows[0]), np.int32(self._rows[1] - self._rows[0] + 1), H, P))
        return H, P


class TurnedViewsField(ViewsField):
    """A ViewsField given in a picture's design frame (the disc held so that the picture is upright: its grid, the
    eyes and the lamp there), for a picture turned turn_deg on the disc (design -> canvas, counter-clockwise), as
    points.PointsField is: the stripes are computed in the design frame by turning the angle the frames are counted
    from; .box and .lamp are the canvas ones (cprime.frame_inputs reads those). The kernels are ViewsField's own."""

    def __init__(self, amp, grid, eyes, lamp_design, gains, box, lamp, turn_deg=0.0):
        super().__init__(amp, grid, eyes, lamp_design, gains, box)
        self.lamp_design = self.lamp
        self.lamp = np.asarray(lamp, dtype=np.float64)
        self.turn = float(np.radians(float(turn_deg)))

    def fields(self, r_f, th_f, turn_f, theta_ref=0.0, t_mm=T_MM):
        keep, self.lamp = self.lamp, self.lamp_design
        try:
            return super().fields(r_f, th_f, turn_f, theta_ref - self.turn, t_mm)
        finally:
            self.lamp = keep
