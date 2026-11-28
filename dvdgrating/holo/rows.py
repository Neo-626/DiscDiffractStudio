"""Where the PO steering puts its solved rows, and which sync frames get the dark filler.

The recorder appends to every ECC block 16 PO rows, parity of its 172 columns, and writes PO row j as frames 24 and 25
of sector j: random-looking bytes on 2 of every 26 sync frames, inside the pictures too (the short slanted lines and the
haze of the background). PO is linear in the data, so 16 data rows of every block that lie outside every picture can
be chosen so that the PO rows come out as wanted (po.py). Those rows then carry the random-looking bytes instead:
they are the "lines" the window shows, and they are kept RESERVE_MM away from every picture (first 1 mm; where a block
has too few rows that far away, rows 0.2 to 1 mm away; where even those run out, some PO rows stay as the recorder
makes them, pictures' PO rows steered first).

Frames are numbered along the track from LBA 0: frame f is frame f % 26 of sector f // 26; ECC block b holds frames
416 b to 416 b + 415. Row r (0..11) of sector s of a block is ECC row 12 s + r; its first half (columns 12..90 steered)
is frame 2 r of the sector, its second half (columns 91..167) frame 2 r + 1.

Everything here is numpy on the processor and needs only where the pictures are (their boxes): the window asks for
it while pictures are moved (overlay()), the export uses the same plan (plan())."""
import math

import numpy as np

from .channel import FRAME_BITS, FRAMES_PER_SECTOR
from .pieces import Pieces

FRAMES_PER_BLOCK = 16 * FRAMES_PER_SECTOR
NPO = 16
RESERVE_MM = (1.0, 0.2)          # solved rows: this far from every picture's box, first choice first
DARK_MARGIN_MM = 0.2             # frames this close to a picture keep the ordinary filler 0xA5
_ROW_FRAME = (np.arange(16)[:, None] * FRAMES_PER_SECTOR + 2 * np.arange(12)[None, :]).reshape(-1)   # (192,) half 0
_PO_FRAME = np.arange(16) * FRAMES_PER_SECTOR + 24                                                  # (16,) half 0


def _quarter(box):
    x0, x1, y0, y1 = box
    return int(round(math.degrees(math.atan2(0.5 * (x0 + x1), 0.5 * (y0 + y1))) / 90.0)) % 4


def _turned_back(box, q):
    x0, x1, y0, y1 = box
    pts = np.array([(x0, y0), (x0, y1), (x1, y0), (x1, y1)], dtype=np.float64)
    for _ in range(q % 4):
        pts = np.stack([-pts[:, 1], pts[:, 0]], 1)
    return float(pts[:, 0].min()), float(pts[:, 0].max()), float(pts[:, 1].min()), float(pts[:, 1].max())


def frame_runs(box, preset, spiral, theta_ref=0.0):
    """(k, 2) [first, stop) frame runs whose track crosses the canvas box (Pieces, in the quarter frame where the
    box's centre is nearest 12 o'clock). A box that reaches across the hub's line there: every frame between its
    smallest and largest radius (more than it needs, never less)."""
    q = _quarter(box)
    b = _turned_back(box, q)
    if b[2] > 0:
        P = Pieces(preset, b, theta_ref=theta_ref + q * math.pi / 2, spiral=spiral)
        return P.pieces[:, 1:3].copy()
    x0, x1, y0, y1 = box
    corners = np.hypot([x0, x0, x1, x1], [y0, y1, y0, y1])
    r_lo = 0.0 if (x0 < 0 < x1 and y0 < 0 < y1) else max(float(corners.min()) - 0.2, preset.inner_mm)
    r_hi = min(float(corners.max()) + 0.2, preset.outer_mm)
    t_mm = preset.channel_bit_nm * 1e-6
    a, b_ = spiral.arc_at_radius(np.array([max(r_lo, preset.inner_mm), r_hi])) / (FRAME_BITS * t_mm)
    return np.array([[int(a), int(b_) + 1]], dtype=np.int64)


def busy(boxes, preset, spiral, n_frames, margin, theta_ref=0.0):
    """bool (n_frames,): the frame's track crosses some box grown by margin (mm) on every side."""
    d = np.zeros(n_frames + 1, dtype=np.int16)
    for x0, x1, y0, y1 in boxes:
        runs = frame_runs((x0 - margin, x1 + margin, y0 - margin, y1 + margin), preset, spiral, theta_ref)
        runs = np.clip(runs, 0, n_frames)
        runs = runs[runs[:, 1] > runs[:, 0]]
        np.add.at(d, runs[:, 0], 1)
        np.add.at(d, runs[:, 1], -1)
    return np.cumsum(d[:-1], dtype=np.int16) > 0


def _spread(free, k):
    """For every row of free (n, 192) bool with at least k True: the indices of k of them spread evenly
    (np.round(np.linspace(0, count - 1, k))). Returns (n, k) int16."""
    n, w = free.shape
    if n == 0:
        return np.zeros((0, k), dtype=np.int16)
    cums = np.cumsum(free, axis=1, dtype=np.int32)                 # rank + 1 of every free row
    count = cums[:, -1].astype(np.int64)
    pick = np.round(np.linspace(0.0, 1.0, k)[None, :] * (count[:, None] - 1)).astype(np.int64)   # ranks wanted
    # one sorted array for all rows (row r's ranks shifted by r * (w + 1)): the first place whose rank + 1 reaches
    # the wanted rank + 1 is that free row
    rowoff = np.arange(n, dtype=np.int64)[:, None] * (w + 1)
    flat = (cums + rowoff).reshape(-1)
    pos = np.searchsorted(flat, (pick + 1 + rowoff).reshape(-1), side="left").reshape(n, k)
    return (pos - np.arange(n, dtype=np.int64)[:, None] * w).astype(np.int16)


def plan(boxes, preset, spiral, total_sectors, theta_ref=0.0):
    """The PO plan of the whole image for pictures with these canvas boxes.

    Returns {"free": (B, 2, 16) int16 rows (0..191) that carry the solved bytes, per half; "want": (B, 2, 16) int16
    the PO rows (0..15) they steer; "m": (B, 2) how many of each are used (16 almost everywhere); "near": (n_frames,)
    bool frames within DARK_MARGIN_MM of a picture (PO targets there: the filler 0xA5, unless a picture's own
    search wrote them; elsewhere the background's), "stats": numbers}."""
    n_blocks = total_sectors // 16
    n_frames = n_blocks * FRAMES_PER_BLOCK
    far, mid = (busy(boxes, preset, spiral, n_frames, m, theta_ref) for m in RESERVE_MM)
    near = busy(boxes, preset, spiral, n_frames, DARK_MARGIN_MM, theta_ref)
    free_rows = np.zeros((n_blocks, 2, NPO), dtype=np.int16)
    want = np.zeros((n_blocks, 2, NPO), dtype=np.int16)
    m = np.zeros((n_blocks, 2), dtype=np.int32)
    short_rows = second = 0
    for h in (0, 1):
        idx = _ROW_FRAME + h
        a = ~far.reshape(n_blocks, FRAMES_PER_BLOCK)[:, idx]           # (B, 192) rows at least 1 mm away
        b = ~mid.reshape(n_blocks, FRAMES_PER_BLOCK)[:, idx] & ~a       # 0.2 to 1 mm away
        na = a.sum(axis=1)
        ok = na >= NPO
        free_rows[ok, h] = _spread(a[ok], NPO)
        m[ok, h] = NPO
        want[ok, h] = np.arange(NPO)
        po_near = near.reshape(n_blocks, FRAMES_PER_BLOCK)[:, _PO_FRAME + h]    # (B, 16) PO frames in pictures
        for blk in np.flatnonzero(~ok):                                   # few: dense layouts at small radii
            rows = np.flatnonzero(a[blk])
            more = np.flatnonzero(b[blk])
            need = NPO - rows.size
            if more.size > need:
                more = more[np.round(np.linspace(0, more.size - 1, need)).astype(int)]
            second += more.size
            rows = np.concatenate([rows, more])
            n = rows.size
            m[blk, h] = n
            free_rows[blk, h, :n] = rows
            order = np.concatenate([np.flatnonzero(po_near[blk]), np.flatnonzero(~po_near[blk])])
            want[blk, h, :n] = np.sort(order[:n])
            short_rows += NPO - n
    stats = {"blocks": int(n_blocks), "halves_short": int((m < NPO).sum()), "po_rows_not_steered": int(short_rows),
             "rows_0.2_to_1_mm_from_a_picture": int(second)}
    return {"free": free_rows, "want": want, "m": m, "near": near, "stats": stats}


def row_frames(p):
    """Frame numbers (n,) of every solved row of a plan (both halves), and the PO frames left as the recorder makes
    them (k,)."""
    n_blocks = p["m"].shape[0]
    base = np.arange(n_blocks, dtype=np.int64)[:, None] * FRAMES_PER_BLOCK
    used = np.arange(NPO)[None, None, :] < p["m"][:, :, None]                   # (B, 2, 16)
    rows = p["free"].astype(np.int64)
    sec, r = rows // 12, rows % 12
    f = base[:, :, None] + sec * FRAMES_PER_SECTOR + 2 * r + np.arange(2)[None, :, None]
    solved = f[used]
    lost = []
    for blk, h in zip(*np.nonzero(p["m"] < NPO)):
        steered = set(p["want"][blk, h, :p["m"][blk, h]].tolist())
        lost += [blk * FRAMES_PER_BLOCK + j * FRAMES_PER_SECTOR + 24 + h for j in range(NPO) if j not in steered]
    return np.sort(solved), np.array(sorted(lost), dtype=np.int64)


def dark_frames(near, total_sectors):
    """bool (n_frames,): frames that get the dark filler: every frame not near a picture."""
    return ~near[:total_sectors * FRAMES_PER_SECTOR]


def frame_xy(frames, spiral, theta_ref=0.0):
    """Canvas points of the middles of frames."""
    t_mm = spiral.preset.channel_bit_nm * 1e-6
    r, th = spiral.locate((np.asarray(frames, dtype=np.float64) + 0.5) * FRAME_BITS * t_mm)
    phi = th - theta_ref
    return r * np.sin(phi), r * np.cos(phi)
