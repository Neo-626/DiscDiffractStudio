"""Steering the PO parity: the recorder appends to every ECC block 16 PO rows, RS(208,192) parity of
each of the 172 columns, and records PO row j as row 12 of sector j (sync frames 24 and 25 of that sector). PO is linear
in the scrambled data (GF(256)), so 16 data bytes per column that lie outside every picture can be chosen so that the
column's PO bytes come out as wanted: filler in the background, the searched bytes (holo.cprime) inside a picture.

Only columns 12..167 are steered: columns 0..11 carry the sector headers in row 0 and columns 168..171 the EDC in row 11,
both written by the recorder with contents we do not know exactly. Every entry of columns 12..167 is a user byte.

  A          (16, 192) uint8: PO = A d for a column d (from dvd_chain.rs_parity of unit vectors)
  encode     PO of many blocks' columns on the graphics card (the same division as dvd_chain.rs_parity)
  solve      the free rows' bytes for wanted PO rows, per (block, half) a Gauss-Jordan in GF(256) on the card

Halves: columns 12..90 are bytes 12..90 of a row's first sync frame (even frame of the sector), columns 91..167 bytes
0..76 of its second (odd frame); PO row j: frame 24 holds columns 0..90, frame 25 columns 91..181.
"""
import numpy as np

try:
    import cupy as cp
except ImportError:                                       # pragma: no cover - a machine without CuPy
    cp = None

from .. import dvd_chain as dc

COLS = (np.arange(12, 91), np.arange(91, 168))         # steered columns of half 0 and half 1
ROWS = 192
NPO = 16


def matrix():
    eye = np.eye(ROWS, dtype=np.int32)
    return dc.rs_parity(eye, NPO)                        # (16, 192): column i = parity of unit vector i


_SRC = r'''
__device__ __forceinline__ int gmul(const int* EXP, const int* LOG, int a, int b) {
    return (a == 0 || b == 0) ? 0 : EXP[LOG[a] + LOG[b]];
}
// one thread per (block, column): PO of the column (16 bytes), as dvd_chain.rs_parity
extern "C" __global__ void po_encode(const unsigned char* d, int B, const int* gen, const int* EXP, const int* LOG,
                                     unsigned char* po) {
    __shared__ int sEXP[512], sLOG[256], sgen[17];
    for (int i = threadIdx.x; i < 512; i += blockDim.x) sEXP[i] = EXP[i];
    for (int i = threadIdx.x; i < 256; i += blockDim.x) sLOG[i] = LOG[i];
    for (int i = threadIdx.x; i < 17; i += blockDim.x) sgen[i] = gen[i];
    __syncthreads();
    long long t = (long long)blockIdx.x * blockDim.x + threadIdx.x;
    if (t >= (long long)B * 172) return;
    int b = (int)(t / 172), c = (int)(t % 172);
    int p[16];
    for (int i = 0; i < 16; i++) p[i] = 0;
    const unsigned char* col = d + (long long)b * 192 * 172 + c;
    for (int r = 0; r < 192; r++) {
        int fb = col[r * 172] ^ p[0];
        for (int i = 0; i < 15; i++) p[i] = p[i + 1] ^ gmul(sEXP, sLOG, fb, sgen[i + 1]);
        p[15] = gmul(sEXP, sLOG, fb, sgen[16]);
    }
    unsigned char* out = po + (long long)b * 16 * 172 + c;
    for (int i = 0; i < 16; i++) out[i * 172] = (unsigned char)p[i];
}
// one thread per (block, half): rows free[0..m), PO rows want[0..m); rhs = target ^ PO(data with the free rows zeroed)
// for the half's columns; solves A[want, free] x = rhs and writes x into the free rows of d.
extern "C" __global__ void po_solve(unsigned char* d, const unsigned char* rhs, int B, const unsigned char* A,
                                    const short* free_rows, const short* want_rows, const int* m_of, const int* EXP,
                                    const int* LOG) {
    int t = blockIdx.x * blockDim.x + threadIdx.x;
    if (t >= B * 2) return;
    int b = t >> 1, h = t & 1;
    int m = m_of[t];
    if (m == 0) return;
    int c0 = h == 0 ? 12 : 91, nc = h == 0 ? 79 : 77;
    unsigned char M[16][16];
    unsigned char R[16][79];
    const short* fr = free_rows + t * 16;
    const short* wr = want_rows + t * 16;
    for (int i = 0; i < m; i++) {
        for (int k = 0; k < m; k++) M[i][k] = A[wr[i] * 192 + fr[k]];
        for (int c = 0; c < nc; c++) R[i][c] = rhs[((long long)b * 16 + wr[i]) * 172 + c0 + c];
    }
    for (int p = 0; p < m; p++) {
        int q = p;
        while (q < m && M[q][p] == 0) q++;
        if (q == m) return;                              // cannot happen for an MDS code; leave the rows as they are
        if (q != p) {
            for (int k = 0; k < m; k++) { unsigned char s = M[p][k]; M[p][k] = M[q][k]; M[q][k] = s; }
            for (int c = 0; c < nc; c++) { unsigned char s = R[p][c]; R[p][c] = R[q][c]; R[q][c] = s; }
        }
        int inv = EXP[255 - LOG[M[p][p]]];
        for (int k = 0; k < m; k++) M[p][k] = (unsigned char)gmul(EXP, LOG, M[p][k], inv);
        for (int c = 0; c < nc; c++) R[p][c] = (unsigned char)gmul(EXP, LOG, R[p][c], inv);
        for (int i = 0; i < m; i++) {
            if (i == p || M[i][p] == 0) continue;
            int f = M[i][p];
            for (int k = 0; k < m; k++) M[i][k] ^= (unsigned char)gmul(EXP, LOG, f, M[p][k]);
            for (int c = 0; c < nc; c++) R[i][c] ^= (unsigned char)gmul(EXP, LOG, f, R[p][c]);
        }
    }
    for (int k = 0; k < m; k++)
        for (int c = 0; c < nc; c++) d[((long long)b * 192 + fr[k]) * 172 + c0 + c] = R[k][c];
}
'''
_K = {}


def _kernels():
    if not _K:
        mod = cp.RawModule(code=_SRC, options=("-std=c++11",))
        _K["encode"] = mod.get_function("po_encode")
        _K["solve"] = mod.get_function("po_solve")
        _K["EXP"] = cp.asarray(dc._EXP.astype(np.int32))
        _K["LOG"] = cp.asarray(dc._LOG.astype(np.int32))
        _K["gen"] = cp.asarray(np.asarray(dc._GEN[16], dtype=np.int32))
        _K["A"] = cp.asarray(matrix().astype(np.uint8))
    return _K


def encode(d):
    """d (B, 192, 172) uint8 cupy, scrambled-domain ECC data -> PO (B, 16, 172)."""
    k = _kernels()
    d = cp.ascontiguousarray(d)
    B = d.shape[0]
    po = cp.empty((B, NPO, 172), dtype=cp.uint8)
    n = B * 172
    k["encode"](((n + 127) // 128,), (128,), (d, np.int32(B), k["gen"], k["EXP"], k["LOG"], po))
    return po


def solve(d, target, free_rows, want_rows, m):
    """Overwrite the free rows of d (B, 192, 172) so that PO rows want_rows of the steered columns equal target.
    free_rows, want_rows (B, 2, 16) int16 (per half; the first m used), m (B, 2) int32. Returns d (changed in place)."""
    k = _kernels()
    B = d.shape[0]
    dz = d.copy()
    for h in (0, 1):
        cols = cp.asarray(COLS[h])
        rows_mask = cp.zeros((B, ROWS), dtype=cp.bool_)
        idx = cp.arange(16)[None, :] < cp.asarray(m[:, h])[:, None]
        bb = cp.broadcast_to(cp.arange(B)[:, None], (B, 16))[idx]
        rows_mask[bb, cp.asarray(free_rows[:, h])[idx]] = True
        sub = dz[:, :, cols]
        dz[:, :, cols] = cp.where(rows_mask[:, :, None], cp.uint8(0), sub)
    rhs = encode(dz) ^ target
    n = B * 2
    k["solve"](((n + 63) // 64,), (64,), (d, rhs, np.int32(B), k["A"], cp.asarray(free_rows, dtype=cp.int16),
                                          cp.asarray(want_rows, dtype=cp.int16), cp.asarray(m, dtype=cp.int32),
                                          k["EXP"], k["LOG"]))
    return d


def selftest(n=40, seed=3):
    """encode against dvd_chain on whole blocks; solve on random data: wanted PO rows come out, all else unchanged."""
    rng = np.random.default_rng(seed)
    res = {}
    # 1. encode == dvd_chain.build_ecc_block (all 172 columns, with the chain's header and EDC)
    same = 0
    for i in range(4):
        pay = rng.integers(0, 256, size=(16, 2048), dtype=np.uint8)
        psn = 0x30000 + 16 * int(rng.integers(0, 100000))
        ecc = dc.build_ecc_block(pay, psn)
        mine = cp.asnumpy(encode(cp.asarray(ecc[None, :192, :172])))[0]
        same += int(np.array_equal(mine, ecc[192:, :172]))
    res["encode_blocks_equal_to_chain"] = f"{same}/4"
    # 2. solve: random data, random free rows, random targets, some halves with fewer than 16 free rows
    d = rng.integers(0, 256, size=(n, ROWS, 172), dtype=np.uint8)
    free = np.zeros((n, 2, 16), dtype=np.int16)
    want = np.zeros((n, 2, 16), dtype=np.int16)
    m = np.full((n, 2), 16, dtype=np.int32)
    m[:3, 1] = (13, 7, 0)
    for b in range(n):
        for h in (0, 1):
            free[b, h] = np.sort(rng.choice(ROWS, 16, replace=False))
            want[b, h] = np.sort(rng.choice(NPO, 16, replace=False))
    target = rng.integers(0, 256, size=(n, NPO, 172), dtype=np.uint8)
    dg = cp.asarray(d)
    solve(dg, cp.asarray(target), free, want, m)
    out = cp.asnumpy(dg)
    po = cp.asnumpy(encode(dg))
    hit = tot = changed_elsewhere = 0
    for b in range(n):
        for h in (0, 1):
            cols = COLS[h]
            w = want[b, h, :m[b, h]]
            hit += int((po[b][np.ix_(w, cols)] == target[b][np.ix_(w, cols)]).sum())
            tot += w.size * cols.size
            keep = np.ones(ROWS, dtype=bool)
            keep[free[b, h, :m[b, h]]] = False
            changed_elsewhere += int((out[b][np.ix_(keep, cols)] != d[b][np.ix_(keep, cols)]).sum())
        other = np.setdiff1d(np.arange(172), np.concatenate(COLS))
        changed_elsewhere += int((out[b][:, other] != d[b][:, other]).sum())
    res["wanted_po_bytes_hit"] = f"{hit}/{tot}"
    res["bytes_changed_outside_free_rows"] = changed_elsewhere
    return res


if __name__ == "__main__":
    import json
    print(json.dumps(selftest(), indent=1))
