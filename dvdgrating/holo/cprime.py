"""C' (无横纹写法): a field of stripes written only with bytes the recorder reproduces exactly.

Rules (as the burning engine keeps them, efmplus.py): after every SYNC code the modulator is in state 1; a byte is
"safe" when the recorder has no choice for it: 88..255 (0..87 have a substitution word) and, in state 1 or 4, not a
byte whose state-1 and state-4 words would both fit after the previous word (the recorder would pick by DSV). Safe
bytes follow the main table, so the pits are fixed by the bytes, and the table keeps every pit and land 3T..11T.

Per sync frame a Viterbi search (GPU kernel `dp`, one block per frame) picks the 91 bytes:
  state = (modulator state 1..4, trailing zeros of the last code word 0..9, current level land/pit): 80 states;
  byte k of the frame is one of: "forced" (not ours: header, EDC, parity; the pseudo-random bytes of random_bytes_gpu),
  "lit" (the dither of C says this byte's 16 channel bits are lit: cost = -sum of h * level over its 16 bits, h = C's
  field H scaled to rms 1 over the frame's lit bits, so the search matches the hologram's fringes where they are
  strong), or "unlit" (filler 0xA5 at cost 0, any other safe byte at a penalty).
The whole frame may come out inverted (the recorder flips frames at random anyway): both starting levels are tried.
"""
import numpy as np

from ..tables import default_tables
from .channel import FRAME_BITS, T_MM, PAYLOAD_OF

try:
    import cupy as cp                                     # the graphics card: needed to write C' (gpu.card() decides)
except ImportError:                                       # pragma: no cover - a machine without CuPy
    cp = None

NS = 80                  # (state 1..4) x (trailing zeros 0..9) x (level)
LAMBDA0_MM = 550e-6      # the design wavelength of the stripes
DITHER_CELL_MM = 0.025   # the grid the lit decision's dither runs on
FILLER = 0xA5
PENALTY = 50.0
# The dark filler: 0xA7 0xB1 0xA5 repeating; each of the three keeps the modulator
# in state 1 with no trailing zeros (where a frame starts after SYNC and where three 0xA5 leave it), so it is safe
# anywhere that state holds. About 80 % of its runs are 3T: its light goes mostly below 400 nm.
DARK_CYCLE = (0xA7, 0xB1, 0xA5)
DARK_PLAN = np.array([[DARK_CYCLE[k % 3] for k in range(91)] for _ in range(26)], dtype=np.uint8)   # (26, 91) by kind
DARK_PLAN[0, 12:15] = FILLER          # after the sector header (and the PO row's first 12 bytes) the three 0xA5 that
DARK_PLAN[24, 12:15] = FILLER         # resync the modulator stay; byte 15 then continues the cycle (15 % 3 = 0: 0xA7)


def sidx(s, tz, lev):
    return ((s - 1) * 10 + tz) * 2 + lev


class Tables:
    def __init__(self):
        T = default_tables()
        mw = T.main_word.astype(np.int64)
        self.next_any = np.full((NS, 256), -1, dtype=np.int16)
        self.safe = np.zeros((NS, 256), dtype=np.uint8)
        self.pat = np.zeros((4, 256), dtype=np.uint16)          # levels (1 = land) of the word entered at land, MSB = first bit
        lev_land = T.levels_from_land
        for s in range(1, 5):
            for b in range(256):
                w = int(mw[b, s - 1])
                bits = lev_land[w]
                self.pat[s - 1, b] = int("".join(str(int(x)) for x in bits), 2)
        for s in range(1, 5):
            for tz in range(10):
                for lev in range(2):
                    i = sidx(s, tz, lev)
                    for b in range(256):
                        w = int(mw[b, s - 1])
                        lz = int(T.leading_zeros[w])
                        fits = 2 <= tz + lz <= 10
                        last = int(lev_land[w][-1]) if lev == 1 else 1 - int(lev_land[w][-1])
                        ntz = int(T.trailing_zeros[w])
                        self.next_any[i, b] = sidx(int(T.main_next[b, s - 1]), min(ntz, 9), last)
                        branch = False
                        if s in (1, 4):
                            w1, w4 = int(mw[b, 0]), int(mw[b, 3])
                            branch = (2 <= tz + int(T.leading_zeros[w1]) <= 10) and (2 <= tz + int(T.leading_zeros[w4]) <= 10)
                        self.safe[i, b] = 1 if (b >= 88 and fits and not branch) else 0
        self.g_next = cp.asarray(self.next_any)
        self.g_safe = cp.asarray(self.safe)
        self.g_pat = cp.asarray(self.pat)


def byte_cost(pat, lev, h):
    """-sum h * level for a word pattern entered at level lev (1 land)."""
    bits = np.array([(pat >> (15 - n)) & 1 for n in range(16)], dtype=np.float64)
    level = 2 * bits - 1
    if lev == 0:
        level = -level
    return -float(np.dot(h, level))


def dp_reference(tab, mode, forced, h):
    """The search in plain numpy for one frame (for checking the kernel). mode (91,), forced (91,), h (91, 16)."""
    INF = 1e30
    cost = np.full(NS, INF)
    cost[sidx(1, 0, 0)] = cost[sidx(1, 0, 1)] = 0.0
    bp = np.zeros((91, NS), dtype=np.int64)
    for k in range(91):
        new = np.full(NS, INF)
        arg = np.full(NS, -1, dtype=np.int64)
        for i in range(NS):
            if cost[i] >= INF:
                continue
            s, lev = i // 20 + 1, i % 2
            if mode[k] == 2:
                cands = [(int(forced[k]), 0.0)]
            elif mode[k] == 0:
                cands = [(b, 0.0 if b == FILLER else PENALTY) for b in range(256) if tab.safe[i, b]]
            else:
                cands = [(b, byte_cost(int(tab.pat[s - 1, b]), lev, h[k])) for b in range(256) if tab.safe[i, b]]
            for b, c in cands:
                j = int(tab.next_any[i, b])
                v = cost[i] + c
                if v < new[j]:
                    new[j], arg[j] = v, i * 256 + b
        cost, bp[k] = new, arg
    j = int(np.argmin(cost))
    best = float(cost[j])
    out = np.zeros(91, dtype=np.uint8)
    for k in range(90, -1, -1):
        v = int(bp[k, j])
        out[k] = v & 255
        j = v >> 8
    return out, best


_SRC = r'''
__device__ __forceinline__ unsigned int ord(float c) {
    unsigned int u = __float_as_uint(c);
    return (u & 0x80000000u) ? ~u : (u | 0x80000000u);
}
__device__ __forceinline__ float unord(unsigned int u) {
    return __uint_as_float((u & 0x80000000u) ? (u & 0x7fffffffu) : ~u);
}
extern "C" __global__ void dp(const float* tgt, const unsigned char* mode, const unsigned char* forced,
                              const short* nxt_tab, const unsigned char* safe, const unsigned short* pat,
                              unsigned short* bp, unsigned char* out, float* best, float pen, int F) {
    const int NS = 80;
    int f = blockIdx.x;
    if (f >= F) return;
    int t = threadIdx.x;
    __shared__ float cost[80];
    __shared__ unsigned long long nx[80];
    __shared__ float C[4 * 256];
    __shared__ float h[16];
    const float INF = 1e30f;
    if (t < NS) cost[t] = (t == 0 || t == 1) ? 0.f : INF;     // state 1, tz 0, either level
    __syncthreads();
    for (int k = 0; k < 91; k++) {
        int m = mode[f * 91 + k];
        if (m == 1) {
            if (t < 16) h[t] = tgt[((long long)f * 91 + k) * 16 + t];
            __syncthreads();
            for (int q = t; q < 4 * 256; q += blockDim.x) {
                int b = q & 255;
                if (b < 88) continue;
                unsigned int p = pat[q];
                float c = 0.f;
                for (int n = 0; n < 16; n++) c -= h[n] * (((p >> (15 - n)) & 1u) ? 1.f : -1.f);
                C[q] = c;
            }
        }
        if (t < NS) nx[t] = 0xFFFFFFFFFFFFFFFFull;
        __syncthreads();
        if (t < NS && cost[t] < INF) {
            int i = t, s = i / 20, lev = i & 1;
            float c0 = cost[i];
            if (m == 2) {
                int b = forced[f * 91 + k];
                int j = nxt_tab[i * 256 + b];
                atomicMin(&nx[j], ((unsigned long long)ord(c0) << 32) | (unsigned int)(i * 256 + b));
            } else if (m == 0 && safe[i * 256 + 0xA5]) {
                // a byte that should be dark: the filler when it is safe here (any other byte would cost the penalty,
                // which the search practically never pays; trying only the filler makes these steps ~100x cheaper)
                int j = nxt_tab[i * 256 + 0xA5];
                atomicMin(&nx[j], ((unsigned long long)ord(c0) << 32) | (unsigned int)(i * 256 + 0xA5));
            } else {
                for (int b = 88; b < 256; b++) {
                    if (!safe[i * 256 + b]) continue;
                    float c;
                    if (m == 0) c = (b == 0xA5) ? 0.f : pen;
                    else { c = C[s * 256 + b]; if (!lev) c = -c; }
                    int j = nxt_tab[i * 256 + b];
                    atomicMin(&nx[j], ((unsigned long long)ord(c0 + c) << 32) | (unsigned int)(i * 256 + b));
                }
            }
        }
        __syncthreads();
        if (t < NS) {
            unsigned long long v = nx[t];
            if (v == 0xFFFFFFFFFFFFFFFFull) { cost[t] = INF; bp[((long long)f * 91 + k) * NS + t] = 0xFFFF; }
            else { cost[t] = unord((unsigned int)(v >> 32)); bp[((long long)f * 91 + k) * NS + t] = (unsigned short)(v & 0xFFFF); }
        }
        __syncthreads();
    }
    if (t == 0) {
        int j = 0; float c = cost[0];
        for (int q = 1; q < NS; q++) if (cost[q] < c) { c = cost[q]; j = q; }
        best[f] = c;
        for (int k = 90; k >= 0; k--) {
            unsigned short v = bp[((long long)f * 91 + k) * NS + j];
            out[f * 91 + k] = (unsigned char)(v & 255);
            j = v >> 8;
        }
    }
}

extern "C" __global__ void litflags(const float* Pm, const float* g, const int* turn_f, int F,
        float t_mm, float x0, float y1, float cell, int nx, int ny, float s_full,
        const float* thr, const float* dither, unsigned char* out) {
    long long i = (long long)blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= (long long)F * 1488) return;
    int f = (int)(i / 1488), s = (int)(i % 1488);
    const float* q8 = g + 8 * f;                          // cgh.frame_geo: the frame's start, 1/r
    float ds = s * t_mm, e = ds * q8[2];
    float ce = 1.f - 0.5f * e * e, se = e - e * e * e * (1.f / 6.f);
    float X = q8[0] * ce + q8[1] * se, Y = q8[1] * ce - q8[0] * se;
    int ci = (int)floorf((X - x0) / cell), cj = (int)floorf((y1 - Y) / cell);
    bool inside = ci >= 0 && ci < nx && cj >= 0 && cj < ny;
    float dth = inside ? dither[(cj & 3) * 4 + (ci & 3)] : 0.f;
    out[i] = (inside && (Pm[i] / s_full + dth > thr[turn_f[f] & 31])) ? 1 : 0;
}

// Per sync frame, in double: where the frame starts (X0, Y0), its radius, and the lamp's phase there with its first
// and second derivative along the track. The bits then need only single precision.
extern "C" __global__ void frame_geo(const double* r_f, const double* th_f, int F, double theta_ref, double lx, double ly,
                                     double lz, double k0, float* g) {
    int f = blockIdx.x * blockDim.x + threadIdx.x;
    if (f >= F) return;
    double r = r_f[f], phi = th_f[f] - theta_ref;
    double X = r * sin(phi), Y = r * cos(phi);
    double tx = cos(phi), ty = -sin(phi);
    double dx = X - lx, dy = Y - ly, rl = sqrt(dx * dx + dy * dy + lz * lz);
    double gl = (dx * tx + dy * ty) / rl;
    double cl = (1.0 - gl * gl) / rl - (dx * X + dy * Y) / (r * r * rl);
    double ph0 = fmod(k0 * rl, 6.283185307179586);
    g[8 * f + 0] = (float)X; g[8 * f + 1] = (float)Y; g[8 * f + 2] = (float)(1.0 / r);
    g[8 * f + 3] = (float)ph0; g[8 * f + 4] = (float)(k0 * gl); g[8 * f + 5] = (float)(0.5 * k0 * cl);
}
'''
_MOD = None


def kernels():
    global _MOD
    if _MOD is None:
        _MOD = cp.RawModule(code=_SRC, options=("--use_fast_math",))
    return _MOD.get_function("dp"), _MOD.get_function("litflags")


def frame_geo():
    kernels()
    return _MOD.get_function("frame_geo")


def search(tab, target, mode, forced, pen=PENALTY, batch=20000, dark=None):
    """target (F, 91, 16) float32, mode (F, 91) uint8, forced (F, 91) uint8 (cupy) -> bytes (F, 91), cost (F,).
    dark: (F, 91) uint8 bytes for frames with nothing lit (the dark filler) instead of 0xA5."""
    dp, _ = kernels()
    F = mode.shape[0]
    # frames with nothing lit need no search: filler where the bytes are ours (the engine's own background)
    out = cp.where(mode == 2, forced, cp.uint8(FILLER) if dark is None else dark).astype(cp.uint8)
    best = cp.zeros(F, dtype=cp.float32)
    todo = cp.flatnonzero((mode == 1).any(axis=1))
    if todo.size == 0:
        return out, best
    tgt_t, mode_t, forced_t = target[todo], mode[todo], forced[todo]
    out_t = cp.empty((todo.size, 91), dtype=cp.uint8)
    best_t = cp.empty(todo.size, dtype=cp.float32)
    for a in range(0, int(todo.size), batch):
        b = min(int(todo.size), a + batch)
        n = b - a
        bp = cp.empty((n, 91, NS), dtype=cp.uint16)
        dp((n,), (128,), (cp.ascontiguousarray(tgt_t[a:b]), cp.ascontiguousarray(mode_t[a:b]),
                          cp.ascontiguousarray(forced_t[a:b]), tab.g_next, tab.g_safe, tab.g_pat, bp,
                          out_t[a:b], best_t[a:b], np.float32(pen), np.int32(n)))
        del bp
    out[todo] = out_t
    best[todo] = best_t
    return out, best


def random_bytes_gpu(frames):
    """Pseudo-random bytes (F, 91) of the given frame numbers from a fixed hash, on the graphics card."""
    f = cp.asarray(np.asarray(frames, dtype=np.uint64))
    x = f[:, None] * cp.uint64(0x9E3779B97F4A7C15) + cp.arange(91, dtype=cp.uint64)[None, :] * cp.uint64(0xBF58476D1CE4E5B9)
    x ^= x >> cp.uint64(31)
    x *= cp.uint64(0x94D049BB133111EB)
    x ^= x >> cp.uint64(29)
    return (x & cp.uint64(0xFF)).astype(cp.uint8)


def _steered_po():
    """(26, 91) bool: bytes of a sector's frames that are ours when the PO rows are steered (po.py): the payload bytes,
    plus in frame 24 bytes 12..90 (PO columns 12..90) and in frame 25 bytes 0..76 (columns 91..167)."""
    m = PAYLOAD_OF >= 0
    m[24, 12:91] = True
    m[25, 0:77] = True
    return m


STEERED = _steered_po()


def frame_inputs(holo, H, Pm, frames, r, th, turn, theta_ref=0.0, po=False, t_mm=T_MM):
    """mode, forced bytes and targets of a chunk's frames from C's field and dither. po: the PO frames (24, 25) are
    ours too (their bytes become the wanted PO, po.py); frame 24 then resyncs like frame 0 after its 12 bytes that are
    not ours. t_mm: the calibration's channel bit (mm)."""
    CELL = DITHER_CELL_MM
    _, litk = kernels()
    F = r.size
    n = F * FRAME_BITS
    x0, x1, y0, y1 = holo.box
    lit = cp.empty(n, dtype=cp.uint8)
    nx, ny = int(round((x1 - x0) / CELL)), int(round((y1 - y0) / CELL))
    g = cp.empty(F * 8, dtype=cp.float32)
    frame_geo()(((F + 127) // 128,), (128,),
                (cp.asarray(r, dtype=cp.float64), cp.asarray(th, dtype=cp.float64), np.int32(F),
                 np.float64(theta_ref), np.float64(holo.lamp[0]), np.float64(holo.lamp[1]),
                 np.float64(holo.lamp[2]), np.float64(2 * np.pi / LAMBDA0_MM), g))
    litk(((n + 255) // 256,), (256,),
         (Pm, g, cp.asarray(turn, dtype=cp.int32), np.int32(F), np.float32(t_mm), np.float32(x0), np.float32(y1),
          np.float32(CELL), np.int32(nx), np.int32(ny), np.float32(holo.s_full), holo.thr, holo.dither, lit))
    lit_b = lit.reshape(F, FRAME_BITS)[:, 32:].reshape(F, 91, 16).mean(axis=2) >= 0.5
    Hb = H.reshape(F, FRAME_BITS)[:, 32:].reshape(F, 91, 16)
    w = lit_b[:, :, None].astype(cp.float32)
    rms = cp.sqrt((Hb * Hb * w).sum(axis=(1, 2)) / cp.maximum(w.sum(axis=(1, 2)) * 16, 1.0))
    tgt = (Hb / cp.maximum(rms, 1e-20)[:, None, None]).astype(cp.float32)
    kind = np.asarray(frames) % 26
    ours = cp.asarray(STEERED[kind] if po else PAYLOAD_OF[kind] >= 0)
    mode = cp.where(ours, cp.where(lit_b, 1, 0), 2).astype(cp.uint8)
    forced = random_bytes_gpu(frames)
    # after a sector header (frame 0 of a sector, bytes 0..11) the recorder may have chosen other code words: three
    # filler bytes there bring the modulator to one known state whatever it chose (checked: two give state 1, the
    # third fixes the trailing zeros), so the bytes after them are written exactly as searched
    head = cp.asarray((kind == 0) | ((kind == 24) & po))
    for b in (12, 13, 14):
        mode[:, b] = cp.where(head, 2, mode[:, b])
        forced[:, b] = cp.where(head, FILLER, forced[:, b])
    return tgt, mode, forced, lit


def check_reference(n=6, seed=0):
    """GPU search against the numpy one on random targets with lit, unlit and forced bytes: same best cost."""
    rng = np.random.default_rng(seed)
    tab = Tables()
    tgt = rng.normal(size=(n, 91, 16)).astype(np.float32)
    mode = rng.choice([0, 1, 1, 1], size=(n, 91)).astype(np.uint8)
    mode[:, :12][rng.random((n, 12)) < 0.3] = 2
    forced = rng.integers(0, 256, size=(n, 91), dtype=np.uint8)
    out, best = search(tab, cp.asarray(tgt), cp.asarray(mode), cp.asarray(forced))
    out, best = cp.asnumpy(out), cp.asnumpy(best)
    rows = []
    for f in range(n):
        ref, c = dp_reference(tab, mode[f], forced[f], tgt[f])
        rows.append({"gpu_cost": float(best[f]), "ref_cost": c, "same_bytes": bool(np.array_equal(ref, out[f]))})
    return rows


