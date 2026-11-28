"""Which sync frames cross the picture, turn by turn, and where every channel bit of them lies on the disc.

A "piece" is one turn's crossing of the picture box (plus a margin), as a run of whole consecutive sync frames:
consecutive frames are consecutive along the track, so a piece is one continuous stretch of grating.
Positions follow the engine's spiral (geometry.Spiral.locate at every frame start; inside a frame the angle grows by
T / r per bit, exact to far below a channel bit)."""
import numpy as np

from ..geometry import Spiral

from .channel import FRAME_BITS


class Pieces:
    def __init__(self, preset, box, theta_ref=0.0, margin_mm=0.16, spiral=None):
        self.spiral = sp = spiral if spiral is not None else Spiral(preset)
        self.box, self.theta_ref = box, theta_ref
        self.t_mm = T_MM = preset.channel_bit_nm * 1e-6     # the calibration's channel bit (the engine's BlockMapper too)
        x0, x1, y0, y1 = box
        r_lo = max(y0 - margin_mm, preset.inner_mm) if x0 < 0 < x1 else np.hypot(min(abs(x0), abs(x1)), y0)
        r_hi = min(np.hypot(max(abs(x0), abs(x1)), y1) + margin_mm, preset.outer_mm)
        t_lo, t_hi = np.interp([r_lo, r_hi], sp.r_grid, sp.theta_grid)
        m = np.arange(int(np.floor((t_lo - theta_ref) / (2 * np.pi))) - 1, int(np.ceil((t_hi - theta_ref) / (2 * np.pi))) + 2)
        tc = theta_ref + 2 * np.pi * m                       # the turn's 12 o'clock
        r = np.interp(tc, sp.theta_grid, sp.r_grid)
        keep = (tc >= sp.theta_grid[0]) & (tc <= sp.theta_grid[-1])
        m, tc, r = m[keep], tc[keep], r[keep]
        with np.errstate(invalid="ignore"):
            px_lo = np.arcsin(np.clip(x0 / r, -1, 1))
            px_hi = np.arcsin(np.clip(x1 / r, -1, 1))
            py0 = np.arccos(np.clip(y0 / r, -1, 1))         # |phi| <= py0 keeps Y >= y0
            py1 = np.where(r > y1, np.arccos(np.clip(y1 / r, -1, 1)), 0.0)   # |phi| >= py1 keeps Y <= y1
        pad = margin_mm / r
        lo_a, hi_a = np.maximum(px_lo, -py0), np.minimum(px_hi, np.where(py1 > 0, -py1, py0))
        lo_b, hi_b = np.maximum(px_lo, py1), np.minimum(px_hi, py0)
        # every turn's one or two spans at once, vectorised over the turns
        lo = np.stack([lo_a, lo_b], 1).reshape(-1)
        hi = np.stack([hi_a, hi_b], 1).reshape(-1)
        use = (np.stack([np.ones(m.size, dtype=bool), py1 > 0], 1).reshape(-1)) & (hi > lo)
        mm_, tcc, padd = np.repeat(m, 2)[use], np.repeat(tc, 2)[use], np.repeat(pad, 2)[use]
        sa = np.interp(tcc + lo[use] - padd, sp.theta_grid, sp.L_grid)
        sb = np.interp(tcc + hi[use] + padd, sp.theta_grid, sp.L_grid)
        fa = np.floor(sa / T_MM / FRAME_BITS).astype(np.int64)
        fb = np.floor(sb / T_MM / FRAME_BITS).astype(np.int64) + 1
        order = np.lexsort((fa, mm_))
        p = np.stack([mm_[order].astype(np.int64), fa[order], fb[order]], 1)
        # merge overlapping spans of one turn (the two spans near the top corners can touch; a turn has two at most)
        if p.shape[0] > 1:
            join = np.concatenate([[False], (p[1:, 0] == p[:-1, 0]) & (p[1:, 1] <= p[:-1, 2])])
            for j in np.flatnonzero(join):
                p[j - 1, 2] = max(p[j - 1, 2], p[j, 2])
            p = p[~join]
        self.pieces = p.reshape(-1, 3)                       # (n, 3): turn, first frame, frame after the last
        self.n_frames = int((self.pieces[:, 2] - self.pieces[:, 1]).sum())

    def frames(self, which=None):
        """Global frame indices (in piece order) and the piece each belongs to; which: piece numbers (default all)."""
        p = self.pieces if which is None else self.pieces[which]
        counts = p[:, 2] - p[:, 1]
        piece = np.repeat(np.arange(len(p)) if which is None else np.asarray(which), counts)
        start = np.repeat(p[:, 1], counts)
        offs = np.arange(counts.sum()) - np.repeat(np.cumsum(counts) - counts, counts)
        return start + offs, piece

    def frame_starts(self, f):
        """(r, theta) at the first channel bit of frames f."""
        return self.spiral.locate(np.asarray(f, dtype=np.float64) * FRAME_BITS * self.t_mm)

    def xy(self, r, theta):
        phi = theta - self.theta_ref
        return r * np.sin(phi), r * np.cos(phi)

    def chunks(self, max_frames):
        """Lists of piece numbers holding about max_frames frames each."""
        counts = self.pieces[:, 2] - self.pieces[:, 1]
        out, cur, n = [], [], 0
        for i, c in enumerate(counts):
            if cur and n + c > max_frames:
                out.append(cur)
                cur, n = [], 0
            cur.append(i)
            n += int(c)
        if cur:
            out.append(cur)
        return out
