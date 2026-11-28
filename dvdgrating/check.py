"""Check a multi-view picture ISO against its layout, using the bytes and the pits themselves.

1. Read-back: the whole ISO is read and descrambled. Bytes in the picture sectors are placed on the
   disc with a spiral table computed separately from the generator's (200,001 points, plain linear
   interpolation instead of the generator's piecewise-exact formula). Counting carrier bytes per cell
   rebuilds each view's picture from the ISO alone; every other byte must be the background byte.
   Layouts with carrier strings (dvdgrating/strings.py): there a byte depends on where its lit stretch
   began, so every block is compared with the bytes the layout produces, and the views are rebuilt
   from which bytes are lit, placed with the separate spiral table.
2. Channel: sampled ECC blocks through the pictures are pushed through the whole recording chain
   (sector headers, EDC, scrambler, PI/PO parity, SYNC, EFMPlus with DSV control). Every single-byte
   code word must show the transition count of its byte, every lit stretch of a carrier string must
   show exactly that string's waveform, and run lengths must stay legal.
3. Light budget: from those pits, how much of the light that reaches an eye comes from its own view,
   from the other views, and from everything else (filler, bytes we do not control, switching), as a
   function of u = sin(lamp) + sin(eye) and of the angular acceptance delta.

Parts 2 and 3 cover picture A, or every picture on discs whose pictures each have their own design
position. With --no-iso they run on the bytes the layout itself produces, which is what
there is to check after a --dry-run.

Writes check.json, check.md, check_readback.png and check_light.png (check_light_<picture>.png) into --out.

The read-back goes through the ISO in batches of ECC blocks and parts 2 and 3 picture by picture; with
--jobs above 1 (the default is one per processor core) worker processes share that work. The numbers do
not depend on --jobs: the read-back adds up whole-number counts, and a picture is analysed by one process.
"""
import argparse
import json
import os
import time

import numpy as np

from . import BITS_PER_SECTOR, BITS_PER_SYNC_FRAME
from . import lang
from . import dvd_chain as dc
from .geometry import Spiral, preset_from_meta
from .multiview import STRING_CODE, BlockMapper, for_workers, linear_to_srgb, load_layout, per_cell_bytes, read_block_bytes, sibling
from .parallel import add_jobs_argument, batches, in_order, jobs_for_memory, resolve_jobs, worker_pool
from .strings import VARIANTS
from .verify import chain_check, new_tally
from .viewing import LAMBDA_NM, T_UM, Response, cmf_xyz, lamp_spectrum

SLOTS = 93                 # code-word slots per sync frame (2 for SYNC + 91 bytes)
NFFT = 8192
FINE = 4                   # read-back counting grid: this many bins per cell side
EYE_BLUR_MM = 0.06         # Gaussian sigma on the disc: 1 arc minute FWHM at 50 cm
READBACK_BATCH_BLOCKS = 64    # ECC blocks per read-back task: 2 MiB of image


def payload_slots():
    """(frame index 0..25, slot index 0..92) of every payload byte of a sector."""
    fb = 12 + np.arange(dc.PAYLOAD_BYTES)
    row, col = fb // dc.DATA_COLUMNS, fb % dc.DATA_COLUMNS
    return row * 2 + col // 91, 2 + col % 91


class Context:
    """What the block-by-block work needs. The main process has one, and so has every worker process."""

    def __init__(self, layout, spiral, spiral_ref, meta, iso_path, args):
        self.layout, self.spiral, self.spiral_ref, self.meta, self.iso_path, self.args = layout, spiral, spiral_ref, meta, iso_path, args
        self.mapper = BlockMapper(layout, spiral)
        self.bridge_bytes = sorted({c for _, _, c in layout.bridges if c is not None})
        self._iso = None
        self.holo, self.holo_pictures = holo_written(meta, getattr(args, "layout", None))

    def c_written(self, lba0):
        """(16 * 2048,) bool: the bytes of the block that the C' search wrote (None when there are none)."""
        if self.holo is None:
            return None
        m = self.holo.block_mask(lba0)
        return m if m.any() else None

    @property
    def iso(self):
        """The ISO, opened on first use; None when there is none (--no-iso)."""
        if self._iso is None and self.iso_path:
            self._iso = open(self.iso_path, "rb")
        return self._iso

    def close(self):
        if self._iso is not None:
            self._iso.close()
            self._iso = None

    def read_blocks(self, first, stop):
        """The ISO bytes of the ECC blocks first..stop-1, in one read."""
        self.iso.seek(first * 16 * dc.PAYLOAD_BYTES)
        return self.iso.read((stop - first) * 16 * dc.PAYLOAD_BYTES)

    def descrambled(self, data, k, lba0):
        """Scrambled-domain bytes (16, 2048) of the ECC block at lba0: the k-th block of `data` (from
        read_blocks), or read from the ISO when data is None. The same as multiview.read_block_bytes."""
        if data is None:
            return read_block_bytes(self.iso, lba0, self.meta["psn_offset"])[1]
        n = 16 * dc.PAYLOAD_BYTES
        raw = np.frombuffer(data, dtype=np.uint8, count=n, offset=k * n).reshape(16, dc.PAYLOAD_BYTES)
        return raw ^ dc.scrambler_mask(int(lba0) + self.meta["psn_offset"])[None, :]


def holo_written(meta, layout_path):
    """(holo.post.Written, {picture index}) of an image with pictures written the C' way, else (None, set())."""
    holo = meta.get("holo")
    if not holo:
        return None, set()
    from .holo.post import Written
    with np.load(os.path.join(os.path.dirname(os.path.abspath(layout_path)), holo["file"])) as z:
        written = Written({k: z[k] for k in z.files}, holo.get("writing"))
    return written, {int(d["index"]) for d in holo["pictures"]}


def writing_part(ctx, result, n_blocks=24):
    """管住纠错字节 / 暗背景: ECC blocks spread over the whole image, and some through every picture, pushed through the
    recorder's whole chain (holo.post.writing_check). Fills result["writing"]."""
    from .holo.post import writing_check
    from .multiview import read_block_bytes
    w = ctx.holo
    t0 = time.time()
    total = ctx.meta["total_sectors"] // 16
    blocks = {int(b) * 16 for b in np.linspace(0, total - 1, n_blocks).round()}
    for p in ctx.layout.pictures:
        blocks |= set(sample_blocks(ctx.layout, ctx.spiral, p, 4))
    # a picture reaching past the recordable ring samples a block at the image's very end, or past it: reading it
    # gives nothing, so only whole blocks inside the image are kept
    blocks = {b for b in blocks if 0 <= b and b + 16 <= total * 16}
    acc = {"blocks": 0}
    for lba0 in sorted(blocks):
        raw, _ = read_block_bytes(ctx.iso, lba0, ctx.meta["psn_offset"])
        for k, v in writing_check(raw, lba0, ctx.meta["psn_offset"], w).items():
            acc[k] = acc.get(k, 0) + v
        acc["blocks"] += 1
    acc.update({"steer_po": w.steer, "dark_background": w.dark, "seconds": time.time() - t0})
    result["writing"] = acc
    print(f"writing: {acc['blocks']} blocks, {acc['po_bytes']} steered PO bytes checked, {acc['po_bytes_wrong']} not as wanted; "
          f"{acc['frames']} dark / steered frames, {acc['frames_differ']} not as written; {acc['rll_violations']} run-length violations")


_CTX = None                 # in a worker process: its Context


def _worker_init(*context_args):
    global _CTX
    _CTX = Context(*context_args)


def _readback_task(task):
    first, stop, data = task
    return readback_blocks(_CTX, range(first, stop), data)


def _analyse_task(n):
    return analyse_picture(_CTX.iso, _CTX.layout, _CTX.spiral, _CTX.meta, n, _CTX.args, _CTX.holo, n in _CTX.holo_pictures)


def new_readback_tally(with_strings, with_holo=False):
    tally = {"bytes_in_sectors": 0, "differ_from_rule": 0, "differ_far_from_any_edge": 0,
             "foreign_far_from_any_edge": 0, "outside_sectors_not_background": 0, "blocks_through_pictures": 0}
    if with_strings:
        tally["lit_bytes"] = 0
    if with_holo:                                          # bytes the C' search wrote: not the layout's rule, not compared
        tally["c_written_bytes"] = 0
    return tally


def fine_bins(p):
    """Bins of the read-back counting grid of one view of a picture."""
    return p.ny * FINE * p.nx * FINE


def readback_blocks(ctx, blocks, data=None):
    """Read-back of some ECC blocks (see read_back). Returns (tally, per picture (keys, counts, foreign bytes)).

    data: the ISO bytes of these blocks in one piece (they must be consecutive then), as Context.read_blocks
    returns them; without it every block is read from the ISO here.

    A key is ((view * fine_bins + bin) * 2 + lit) for a byte of a view's turn or cell lying in a bin of the
    counting grid, lit or not; counts says how many bytes of the blocks have that key. Only the bins that the
    blocks touch are listed, so the result is small and adding results up in any order gives the same grids."""
    layout = ctx.layout
    tally = new_readback_tally(bool(layout.groups), ctx.holo is not None)
    keys = [[] for _ in layout.pictures]
    foreign = [0] * len(layout.pictures)
    (_string_blocks if layout.groups else _plain_blocks)(ctx, blocks, data, tally, keys, foreign)
    out = []
    for p, k, f in zip(layout.pictures, keys, foreign):
        if k:
            u, c = np.unique(np.concatenate(k), return_counts=True)
            out.append((u.astype(np.min_scalar_type(2 * p.n_views * fine_bins(p))), c.astype(np.min_scalar_type(int(c.max()))), f))
        else:
            out.append((None, None, f))
    return tally, out


def merge_readback(acc, tally, part):
    """Add what readback_blocks() returned to the counting grids and the tally."""
    part_tally, pictures = part
    for k, v in part_tally.items():
        tally[k] += v
    for a, (keys, counts, foreign) in zip(acc, pictures):
        a["foreign"] += foreign
        if keys is None:
            continue
        keys = keys.astype(np.int64)
        bins, lit = keys >> 1, (keys & 1).astype(bool)
        every, on = a["all"].reshape(-1), a["lit"].reshape(-1)          # views of the grids
        # a bin comes up at most once as lit and once as unlit, so plain indexed += adds every count
        every[bins[lit]] += counts[lit]
        every[bins[~lit]] += counts[~lit]
        on[bins[lit]] += counts[lit]


def read_back(ctx, pool, progress):
    """Rebuild every view from the ISO. Every block is read; byte positions inside the picture sectors come
    from ctx.spiral_ref. Returns per picture the lit and total byte counts per view on a fine grid, plus
    counts of misplaced bytes.

    Layouts with carrier strings: every block of the ISO must hold exactly the bytes the layout produces (the
    generator's code, run again), and a byte counts as lit if it comes from a string or is a single-byte carrier.
    Without strings: every byte is compared with the layout rule at its position on the reference spiral.

    pool: a parallel.worker_pool whose workers were set up with _worker_init, or None to do it all here.
    Either way this process reads the ISO, front to back, and hands the bytes out with the batches. (Workers
    reading their own batches is several times slower when the ISO is on a hard disk and not in the system's
    file cache: eight readers at eight places keep the head seeking. Measured: 23 MB/s.)"""
    layout = ctx.layout
    n_blocks = ctx.meta["total_sectors"] // 16
    # counts are kept on a grid FINE times finer than the cells, so that they can be smoothed with the eye's
    # blur afterwards; counting per cell would beat against the 32-turn threshold cycle (47 um vs 50 um cells)
    # a picture written the C' way is not rebuilt: its bytes are not one view per turn (none are counted for it)
    acc = [{"lit": None, "all": None, "foreign": 0} if n in ctx.holo_pictures else
           {"lit": np.zeros((p.n_views, p.ny * FINE, p.nx * FINE), dtype=np.float32),
            "all": np.zeros((p.n_views, p.ny * FINE, p.nx * FINE), dtype=np.float32), "foreign": 0}
           for n, p in enumerate(layout.pictures)]
    tally = new_readback_tally(bool(layout.groups), ctx.holo is not None)
    spans = batches(n_blocks, READBACK_BATCH_BLOCKS)
    tasks = ((first, stop, ctx.read_blocks(first, stop)) for first, stop in spans)      # read as they are handed out
    parts = (readback_blocks(ctx, range(a, b), data) for a, b, data in tasks) if pool is None else in_order(pool, _readback_task, tasks)
    t0 = time.time()
    for (_, stop), part in zip(spans, parts):
        merge_readback(acc, tally, part)
        if time.time() - t0 > 20:
            t0 = time.time()
            progress(stop, n_blocks)
    return acc, tally


def _plain_blocks(ctx, blocks, data, tally, keys, foreign):
    """readback_blocks() for layouts without carrier strings."""
    layout, mapper, spiral_ref, bridge_bytes = ctx.layout, ctx.mapper, ctx.spiral_ref, ctx.bridge_bytes
    for k, b in enumerate(blocks):
        lba0 = b * 16
        q = ctx.descrambled(data, k, lba0)
        qf = q.reshape(-1)
        not_bg = qf != layout.off_byte
        cw = ctx.c_written(lba0)                          # bytes the C' search wrote: not the layout's rule
        if cw is not None:
            tally["c_written_bytes"] += int(cw.sum())
            not_bg &= ~cw
        sl = mapper.slices(lba0)
        if not sl:
            tally["outside_sectors_not_background"] += int(np.count_nonzero(not_bg))
            continue
        tally["blocks_through_pictures"] += 1
        covered = 0
        for ia, ib in sl:
            arc = mapper.arcs(lba0, ia, ib)
            r, th = spiral_ref.radius_at_arc(arc), spiral_ref.angle_at_arc(arc)
            X, Y = layout.canvas_xy(r, th)
            qs = qf[ia:ib]
            # byte for byte against the layout rule, with positions from the reference spiral
            diff = (qs != layout.bytes_at(r, th)) & ~np.isin(qs, bridge_bytes)
            if cw is not None:
                diff &= ~cw[ia:ib]
            tally["bytes_in_sectors"] += int(qs.size)
            if diff.any():
                tally["differ_from_rule"] += int(diff.sum())
                tally["differ_far_from_any_edge"] += int(np.count_nonzero(edge_distance(layout, X[diff], Y[diff], th[diff]) > 1e-3))
            for n, p in enumerate(layout.pictures):
                if n in ctx.holo_pictures:
                    continue
                j, i, inside = p.cell_index(X, Y)
                if not inside.any():
                    continue
                x0, _, _, y1 = p.bounds()
                jj = np.clip(np.floor((y1 - Y[inside]) / p.cell_mm * FINE).astype(np.int64), 0, p.ny * FINE - 1)
                ii = np.clip(np.floor((X[inside] - x0) / p.cell_mm * FINE).astype(np.int64), 0, p.nx * FINE - 1)
                qq = qs[inside]
                if p.interleave == "tracks":
                    v = p.turn_index(th[inside], layout.theta_ref) % p.n_views
                else:
                    v = (i[inside] + {1: 0, 2: 1, 3: 1}[p.n_views] * j[inside]) % p.n_views
                carr = np.array(p.carriers, dtype=np.uint8)[v]
                rows = jj * (p.nx * FINE) + ii
                keys[n].append(((v * fine_bins(p) + rows) << 1) | (qq == carr))
                bad = ~((qq == carr) | (qq == p.off_byte) | np.isin(qq, bridge_bytes))
                if bad.any():                              # another view's carrier where this view's cell or turn is
                    foreign[n] += int(bad.sum())
                    far = edge_distance(layout, X[inside][bad], Y[inside][bad], None) > 1e-3
                    tally["foreign_far_from_any_edge"] += int(far.sum())
            covered += int(np.count_nonzero(not_bg[ia:ib]))
        tally["outside_sectors_not_background"] += int(np.count_nonzero(not_bg)) - covered


def view_lit_share(p):
    """(n_views, ny, nx): share of each view's own turns (or cells) that is lit by any of its carriers."""
    if p.interleave != "tracks":
        return p.area_shares().astype(np.float64) * p.n_views
    out = p.area_shares().astype(np.float64)
    for o, ov in enumerate(p.overlays):
        out[ov.view] += p.overlay_shares(o).sum(axis=0)
    return out / np.array([p.turn_share(v) for v in range(p.n_views)])[:, None, None]


def _string_blocks(ctx, blocks, data, tally, keys, foreign):
    """readback_blocks() for layouts with carrier strings, where a byte depends on where its lit stretch began.

    Every block of the ISO must hold exactly the bytes the layout produces (the generator's code, run again).
    Then every view is rebuilt from which bytes are lit, with their positions taken from the separately
    computed spiral table."""
    layout, mapper, spiral_ref = ctx.layout, ctx.mapper, ctx.spiral_ref
    for k, b in enumerate(blocks):
        lba0 = b * 16
        q = ctx.descrambled(data, k, lba0)
        codes = mapper.block_codes(lba0)
        cw = ctx.c_written(lba0)                          # bytes dvdgrating.holo wrote: not the layout's rule
        keep = np.ones(q.size, dtype=bool) if cw is None else ~cw
        if cw is not None:
            tally["c_written_bytes"] += int(cw.sum())
        if codes is None:
            tally["outside_sectors_not_background"] += int(np.count_nonzero((q.reshape(-1) != layout.off_byte) & keep))
            continue
        tally["blocks_through_pictures"] += 1
        if (codes >= STRING_CODE).any():
            want, lit = layout.resolve_strings(codes)
        else:
            want, lit = codes.astype(np.uint8), np.zeros(codes.shape, dtype=bool)
        tally["differ_from_rule"] += int(np.count_nonzero((q != want).reshape(-1) & keep))
        on = (lit | ((q != layout.off_byte) & (codes < STRING_CODE))).reshape(-1) & keep   # lit by a string or a single-byte carrier
        tally["lit_bytes"] += int(on.sum())
        covered = ~keep
        for ia, ib in mapper.slices(lba0):
            covered[ia:ib] = True
            arc = mapper.arcs(lba0, ia, ib)
            r, th = spiral_ref.radius_at_arc(arc), spiral_ref.angle_at_arc(arc)
            X, Y = layout.canvas_xy(r, th)
            tally["bytes_in_sectors"] += int(ib - ia)
            for n, p in enumerate(layout.pictures):
                if n in ctx.holo_pictures:
                    continue
                inside = p.contains(X, Y)
                if not inside.any():
                    continue
                x0, _, _, y1 = p.bounds()
                jj = np.clip(np.floor((y1 - Y[inside]) / p.cell_mm * FINE).astype(np.int64), 0, p.ny * FINE - 1)
                ii = np.clip(np.floor((X[inside] - x0) / p.cell_mm * FINE).astype(np.int64), 0, p.nx * FINE - 1)
                v, _ = p.view_of_turn(p.turn_index(th[inside], layout.theta_ref))
                rows = jj * (p.nx * FINE) + ii
                keys[n].append(((v * fine_bins(p) + rows) << 1) | on[ia:ib][inside])
        tally["outside_sectors_not_background"] += int(np.count_nonzero((q.reshape(-1) != layout.off_byte) & ~covered))


def edge_distance(layout, X, Y, theta):
    """Distance (mm) from each point to the nearest cell border of a picture (picture borders are cell
    borders too); infinite for points that are nowhere near a picture. A byte whose centre lies within a
    few nm of such a border can fall on either side depending on how the position is rounded."""
    d = np.full(np.shape(X), np.inf)
    for p in layout.pictures:
        x0, x1, y0, y1 = p.bounds()
        near = (X > x0 - 0.01) & (X < x1 + 0.01) & (Y > y0 - 0.01) & (Y < y1 + 0.01)
        fx = ((X - x0) / p.cell_mm) % 1.0
        fy = ((y1 - Y) / p.cell_mm) % 1.0
        cell = np.minimum(np.minimum(fx, 1 - fx), np.minimum(fy, 1 - fy)) * p.cell_mm
        d = np.where(near, np.minimum(d, cell), d)
    return d


def sample_blocks(layout, spiral, picture, n):
    """ECC blocks whose track crosses the middle of `picture`, spread over its radial range."""
    phi_c = picture.azimuth()
    rc = float(np.hypot(*picture.center_mm))
    half = min(picture.size_mm) / 2
    radii = np.linspace(rc - half + 0.2, rc + half - 0.2, n)
    out = []
    for r in radii:
        th = np.interp(r, spiral.r_grid, spiral.theta_grid)
        target = layout.theta_ref + phi_c + 2 * np.pi * np.round((th - layout.theta_ref - phi_c) / (2 * np.pi))
        arc = np.interp(target, spiral.theta_grid, spiral.L_grid)
        out.append(int(arc / spiral.sector_mm) // 16 * 16)
    return sorted(set(out))


def classes_of(layout, n):
    """What the light of picture n is split into: its views, then the string carriers of its overlays.
    Returns (names, carriers, {(overlay, slot): class index})."""
    p = layout.pictures[n]
    names = [f"view{v + 1}" for v in range(p.n_views)]
    carr = list(p.carriers)
    slot = {}
    for o, ov in enumerate(p.overlays):
        for s, c in enumerate(ov.carriers):
            if hasattr(c, "strings"):
                slot[(o, s)] = len(names)
                names.append(f"overlay{o + 1}.{s + 1}")
                carr.append(c)
    return names, carr, slot


def channel_and_light(iso, layout, spiral, meta, n, blocks, centre_mm=None, written=None):
    """Full-chain encode of sampled blocks through picture n; pit-level checks (dvdgrating.verify.chain_check);
    class-resolved spectra of the sync frames inside the picture.

    iso: open ISO, or None to take the bytes the layout produces. centre_mm: use only windows within this
    distance (along the track) of the picture's centre line. written: holo.post.Written of an image some of whose
    bytes dvdgrating.holo wrote (left out of the code-word tally; they are checked on their own)."""
    picture = layout.pictures[n]
    names, carr, slot = classes_of(layout, n)
    n_own = len(names)
    n_cls = n_own + 2                                    # ..., filler, uncontrolled
    mapper = BlockMapper(layout, spiral)
    frame_of, slot_of = payload_slots()
    win = np.hanning(BITS_PER_SYNC_FRAME)
    power = np.zeros((n_cls + 1, NFFT // 2 + 1))            # last row: the complete signal
    tally = new_tally()
    stats = {"frames_used": 0, "bits": np.zeros(n_cls, dtype=np.int64)}
    slot_bit = np.arange(SLOTS * 16) // 16
    az = picture.azimuth()
    for lba0 in blocks:
        codes = mapper.block_codes(lba0)
        if codes is None:
            continue
        q_iso = read_block_bytes(iso, lba0, meta["psn_offset"])[1] if iso is not None else None
        skip = written.block_mask(lba0).reshape(16, -1) if written is not None and iso is not None else None
        _, levels, q, lit = chain_check(layout, codes, lba0 + meta["psn_offset"], tally, q_iso, skip)
        x = levels.astype(np.float64) * 2 - 1
        # class of every payload byte, then of every code-word slot
        c = np.full(q.shape, n_own, dtype=np.int16)        # a class per view: more than 127 views happen
        for v, byte in enumerate(picture.carriers):
            if not hasattr(byte, "strings"):
                c[(q == byte) & ~lit] = v
        if lit.any():
            g = (codes.astype(np.int64) - STRING_CODE) // VARIANTS
            for gi, (pn, v, o, s) in enumerate(layout.string_views):
                if pn == n:
                    c[lit & (g == gi)] = v if o < 0 else slot[(o, s)]
        cls = np.full((16, 26, SLOTS), n_cls - 1, dtype=np.int16)
        cls[:, frame_of, slot_of] = c
        cls_bits = cls.reshape(16 * 26, SLOTS)[:, slot_bit].reshape(-1)     # class of every channel bit
        # analysis windows: one sync frame long (0.2 mm of track), half overlapping so that every bit gets
        # the same total weight under the Hann window; only windows inside the picture from end to end
        starts = np.arange(0, x.size - BITS_PER_SYNC_FRAME + 1, BITS_PER_SYNC_FRAME // 2, dtype=np.int64)
        inside = np.ones(starts.size, dtype=bool)
        for off in (0, BITS_PER_SYNC_FRAME // 2, BITS_PER_SYNC_FRAME - 1):
            r, th = spiral.locate(spiral.arc_at_channel_bit(np.int64(lba0) * BITS_PER_SECTOR + starts + off))
            X, Y = layout.canvas_xy(r, th)
            inside &= picture.cell_index(X, Y)[2]
            if centre_mm is not None:
                dphi = (np.arctan2(X, Y) - az + np.pi) % (2 * np.pi) - np.pi
                inside &= np.abs(dphi) * np.hypot(X, Y) < centre_mm
        if not inside.any():
            continue
        idx = starts[inside][:, None] + np.arange(BITS_PER_SYNC_FRAME)[None, :]
        xf, cf = x[idx], cls_bits[idx]
        stats["frames_used"] += int(inside.sum())
        norm = win.sum() ** 2
        power[-1] += (np.abs(np.fft.rfft(xf * win, n=NFFT, axis=1)) ** 2).sum(axis=0) / norm
        for k in range(n_cls):
            m = cf == k
            stats["bits"][k] += int(m.sum())
            power[k] += (np.abs(np.fft.rfft(np.where(m, xf, 0.0) * win, n=NFFT, axis=1)) ** 2).sum(axis=0) / norm
    power /= max(stats["frames_used"], 1)
    enbw = np.sum(win ** 2) / win.sum() ** 2
    return power / enbw, stats, tally, names, carr          # two-sided density per cycle/bit


def luminance_vs_u(density, lamp, u):
    """Luminance reaching an eye at u from a pattern with the given two-sided density (per cycle/bit)."""
    f = np.fft.rfftfreq(NFFT)
    lam_um = LAMBDA_NM * 1e-3
    w = lamp_spectrum(lamp) * cmf_xyz(LAMBDA_NM)[:, 1] / lam_um
    s = np.interp(u[:, None] * T_UM / lam_um[None, :], f, density, right=0.0) * T_UM
    return (getattr(np, "trapezoid", None) or np.trapz)(s * w[None, :], lam_um, axis=1)


def box(y, u, delta):
    k = int(round(delta / (u[1] - u[0])))
    if k < 1:
        return y
    return np.convolve(np.pad(y, k, mode="edge"), np.ones(2 * k + 1) / (2 * k + 1), mode="valid")


def carrier_period_um(c):
    if hasattr(c, "strings"):
        return float(T_UM * c.period_bits)
    from .carriers import line_spectrum
    return float(T_UM * line_spectrum([c])[0][0])


def holo_channel(iso, layout, spiral, meta, n, args, written):
    """Channel check of picture n written the C' way: sampled ECC blocks through it go through the recorder's whole
    chain (holo.post.chain_frames), and in every frame the search wrote the pits must be the bytes' own code words
    (the recorder had no choice). No light budget: the light of such a picture is not one carrier per view."""
    from .holo.post import chain_frames
    from .multiview import read_block_bytes
    t0 = time.time()
    pic = layout.pictures[n]
    runs = written.by_picture.get(n, np.zeros((0, 2), dtype=np.int64))
    psn = meta["psn_offset"]
    blocks = same = differ = rll = unsteered = 0
    for lba0 in sample_blocks(layout, spiral, pic, args.blocks):
        f0 = int(lba0) * 26
        fr = written.frames_in(f0, f0 + 16 * 26, runs)
        if fr.size == 0 or iso is None:
            continue
        rel = fr - f0
        if written.steer:                                  # PO frames in rows the steering could not reach: the recorder's
            off = np.isin(rel, written.unsteered_po(int(lba0) // 16))      # own PO bytes, as planned
            unsteered += int(off.sum())
            rel = rel[~off]
        raw, _ = read_block_bytes(iso, lba0, psn)
        s, d, r = chain_frames(raw, int(lba0) + psn, rel, written.steer)
        blocks += 1
        same, differ, rll = same + s, differ + d, rll + r
    channel = {"c_write": True, "blocks": blocks, "payload_words": blocks * 16 * dc.PAYLOAD_BYTES,
               "c_frames_checked": same + differ, "c_frames_differ": differ, "rll_violations": rll,
               "c_po_frames_unsteered": unsteered, "seconds": time.time() - t0}
    said = [f"picture {pic.name} (C' writing): {blocks} blocks, {same + differ} searched sync frames through the whole chain, "
            f"{differ} not as searched, {rll} run-length violations"
            + (f"; {unsteered} PO frames in rows the steering could not reach (the recorder's own PO bytes there)" if unsteered else "")]
    return {"channel": channel, "light_budget": [], "lit_share_in_windows": []}, None, said


def analyse_picture(iso, layout, spiral, meta, n, args, written=None, c_picture=False):
    """Channel check and light budget of picture n. Returns (result dict, things for the plot, lines to print).
    written: what dvdgrating.holo wrote into the image (holo.post.Written), if anything; c_picture: picture n was
    written the C' way (then its own check, holo_channel)."""
    if c_picture:
        return holo_channel(iso, layout, spiral, meta, n, args, written)
    pic = layout.pictures[n]
    chirped = any(getattr(c, "variant", None) is not None for c in pic.all_carriers())
    blocks = sample_blocks(layout, spiral, pic, args.blocks)
    t0 = time.time()
    density, stats, tally, names, carr = channel_and_light(iso, layout, spiral, meta, n, blocks, 2.0 if chirped else None,
                                                           written)
    all_names = names + ["filler", "uncontrolled"]
    channel = {"blocks": tally["blocks"], "payload_words": tally["blocks"] * 16 * dc.PAYLOAD_BYTES,
               "transition_mismatch": tally["single_mismatch"], "single_byte_words": tally["single_words"],
               "rll_violations": tally["rll_violations"],
               "string_stretches": tally["runs"], "string_stretches_wrong": int(tally["mismatched"]),
               "string_longest": tally["longest"], "string_bytes_wanted": tally["wanted"], "string_bytes_lit": tally["lit"],
               "ambiguous_after_stretch": int(tally["ambiguous"]), "unknown_state_before_stretch": int(tally["unknown_start"]),
               "stretches_shortened": int(tally["shortened"]),
               "sync_frames_inside_picture": stats["frames_used"], "windows_near_centre_line_only": chirped,
               "bit_share": {nm: float(b / max(stats["bits"].sum(), 1)) for nm, b in zip(all_names, stats["bits"])},
               "seconds": time.time() - t0}
    said = [f"picture {pic.name}: {channel['blocks']} blocks, {channel['single_byte_words']} single-byte code words with "
            f"{channel['transition_mismatch']} wrong transition counts, {channel['rll_violations']} run-length violations; "
            f"{channel['string_stretches']} string stretches, {channel['string_stretches_wrong']} wrong, "
            f"{channel['ambiguous_after_stretch']} followed by an ambiguous byte, {channel['unknown_state_before_stretch']} from an unknown state"]

    u = np.arange(0.10, 0.80, 0.001)
    lum = np.array([luminance_vs_u(density[k], args.lamp, u) for k in range(density.shape[0])])
    period = [carrier_period_um(c) for c in carr]
    payload = max(stats["bits"][:-1].sum(), 1)
    lit = [float(stats["bits"][v] / payload) for v in range(len(names))]
    budgets = []
    for delta in (0.003, 0.006, 0.010, 0.020, 0.040):
        sm = np.array([box(row, u, delta) for row in lum])
        resp = Response(layout.carriers_used(), args.lamp, delta)
        for v in range(len(names)):
            if lit[v] < 0.002:                               # too little of it in the analysed windows to say anything
                continue
            k = int(np.argmax(sm[v]))
            total = sm[-1][k]
            parts = {nm: float(sm[i][k] / total) for i, nm in enumerate(all_names)}
            parts["interference"] = float(1.0 - sum(parts.values()))
            other = sum(parts[names[w]] for w in range(len(names)) if w != v)
            # the viewing model's answer for the same content: lit shares x response tables
            haze = (1 - resp.coverage) * float(np.interp(u[k], resp.u, resp.haze_only[:, 1]))
            y = [resp.luminance(c, u[k]) for c in carr]
            model_total = sum(lit[w] * y[w] for w in range(len(names))) + (1 - sum(lit)) * resp.luminance(pic.off_byte, u[k])
            budgets.append({"delta": delta, "view": v + 1 if v < pic.n_views else names[v], "u": float(u[k]),
                            "wavelength_nm": float(u[k] * period[v] * 1e3),
                            "own": parts[names[v]], "other_views": float(other),
                            "rest": float(1.0 - parts[names[v]] - other), "parts": parts,
                            "model_own": float(lit[v] * (y[v] - haze) / model_total)})
    for b in budgets:
        if abs(b["delta"] - 0.010) < 1e-9:
            said.append(f"  delta {b['delta']:.3f}, view {b['view']} at u = {b['u']:.3f} ({b['wavelength_nm']:.0f} nm): "
                        f"own {b['own']:.1%} (viewing model {b['model_own']:.1%}), other views {b['other_views']:.1%}, "
                        f"everything else {b['rest']:.1%}")
    return ({"channel": channel, "light_budget": budgets, "lit_share_in_windows": lit},
            {"u": u, "lum": lum, "names": all_names, "carriers": carr, "budgets": budgets}, said)


def parser():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--layout", required=True)
    ap.add_argument("--iso", default=None, help="default: the ISO next to the layout file")
    ap.add_argument("--no-iso", action="store_true",
                    help="check the layout alone (after --dry-run): parts 2 and 3 on the bytes the layout produces "
                         "for the sampled blocks; no read-back")
    ap.add_argument("--out", required=True)
    ap.add_argument("--blocks", type=int, default=48, help="ECC blocks per picture pushed through the recording chain")
    ap.add_argument("--lamp", default="led", choices=("led", "flat", "halogen"))
    ap.add_argument("--skip-readback", action="store_true")
    add_jobs_argument(ap)
    return ap


def main(argv=None):
    run(parser().parse_args(argv))


def run(args):
    """The whole check for parsed arguments (see parser(); any object with those attributes will do).
    Writes the report files into args.out and returns the contents of check.json."""
    t_start = time.time()
    jobs = resolve_jobs(args.jobs)
    layout, meta = load_layout(args.layout)
    if jobs > 1:                                           # every worker gets a copy of the layout's per-cell arrays
        jobs = jobs_for_memory(jobs, per_cell_bytes(layout))
    preset = preset_from_meta(meta)
    spiral = Spiral(preset)
    os.makedirs(args.out, exist_ok=True)
    designed = any("design" in note for note in meta.get("notes", {}).values())
    iso_path = None if args.no_iso else (args.iso or sibling(args.layout, ".iso"))
    result = {"iso": os.path.basename(iso_path) if iso_path else None, "layout": os.path.basename(args.layout), "lamp": args.lamp}
    if iso_path:
        result["iso_bytes"] = os.path.getsize(iso_path)
        if result["iso_bytes"] != meta["total_sectors"] * 2048:
            raise SystemExit(f"ISO size {result['iso_bytes']} does not match the layout ({meta['total_sectors']} sectors)")
    with_readback = iso_path is not None and not args.skip_readback
    ref = Spiral(preset, grid=200_001) if with_readback else None
    ctx = Context(layout, spiral, ref, meta, iso_path, args)
    # discs whose pictures each have their own design position: every picture; otherwise picture A
    chosen = range(len(layout.pictures)) if designed else [0]
    try:
        pool_setup = (for_workers(layout), spiral, ref, meta, iso_path, args)
        with worker_pool(jobs, _worker_init, pool_setup) as pool:
            # parts 2 and 3 are handed out first, one picture per worker; they run while the read-back does
            analyses = [pool.submit(_analyse_task, n) for n in chosen] if pool is not None else None
            # ---- 1. read-back ------------------------------------------------------------
            rebuilt = None
            if with_readback:
                rebuilt = readback_part(ctx, pool, result)
            if ctx.holo is not None and (ctx.holo.steer or ctx.holo.dark) and ctx.iso is not None:
                writing_part(ctx, result)

            # ---- 2 and 3. channel and light budget ---------------------------------------------
            result["pictures"], plot_data = {}, {}
            for k, n in enumerate(chosen):
                res, extra, said = analyses[k].result() if pool is not None else analyse_picture(
                    ctx.iso, layout, spiral, meta, n, args, ctx.holo, n in ctx.holo_pictures)
                print("\n".join(said), flush=True)
                result["pictures"][layout.pictures[n].name] = res
                if extra is not None:                      # none for a picture written the C' way
                    plot_data[layout.pictures[n].name] = extra
    finally:
        ctx.close()
    first = result["pictures"][layout.pictures[chosen[0]].name]
    result.update({"channel": first["channel"], "light_budget": first["light_budget"],          # also at the top level, for picture A
                   "lit_share_in_windows": first["lit_share_in_windows"]})
    result["jobs"] = jobs
    with open(os.path.join(args.out, "check.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    write_md(os.path.join(args.out, "check.md"), result, layout)
    plots(args.out, layout, rebuilt, plot_data, designed)
    print("wrote", os.path.join(args.out, "check.md"), f"({time.time() - t_start:.0f}s in all, {jobs} process{'es' if jobs > 1 else ''})")
    return result


def readback_part(ctx, pool, result):
    """Part 1: run the read-back, compare the rebuilt views with the design, fill result["readback"].
    Returns the rebuilt views, one (n_views, ny, nx) array per picture."""
    from scipy.ndimage import gaussian_filter
    layout = ctx.layout
    t0 = time.time()
    acc, tally = read_back(ctx, pool, lambda n, m: print(f"  read-back {n / m:.0%}", flush=True))
    rebuilt, rows = [], []
    for p, a in zip(layout.pictures, acc):
        if a["lit"] is None:                                       # written the C' way: no view has turns of its own
            rows.append({"picture": p.name, "view": None, "carrier": "C'", "c_write": True})
            rebuilt.append(None)
            continue
        want = view_lit_share(p)
        sigma = EYE_BLUR_MM / p.cell_mm                              # in cells
        # a turned picture owns only the cells of its mask: the design is smoothed and compared there only
        # (the corners of its box are other pictures' or background, and nothing of it is read back there)
        own = np.ones((p.ny, p.nx), dtype=bool) if p.mask is None else p.mask
        weight = gaussian_filter(own.astype(np.float64), sigma, mode="constant")
        got_all = []
        for v in range(p.n_views):
            lit_s = gaussian_filter(a["lit"][v].astype(np.float64), sigma * FINE, mode="constant")
            all_s = gaussian_filter(a["all"][v].astype(np.float64), sigma * FINE, mode="constant")
            got = (lit_s / np.maximum(all_s, 1e-9)).reshape(p.ny, FINE, p.nx, FINE).mean(axis=(1, 3))
            want_s = gaussian_filter(want[v] * own, sigma, mode="constant") / np.maximum(weight, 1e-9)
            per_cell = a["all"][v].reshape(p.ny, FINE, p.nx, FINE).sum(axis=(1, 3))
            got_all.append(np.where(own, got, 0.0))
            g, w = got[own], want_s[own]
            rows.append({"picture": p.name, "view": v + 1, "carrier": p.carrier_label(v),
                         "cells_without_bytes": int(np.count_nonzero(per_cell[own] == 0)),
                         "bytes_per_cell_median": float(np.median(per_cell[own])),
                         "rms_error": float(np.sqrt(np.mean((g - w) ** 2))),
                         "max_error": float(np.max(np.abs(g - w))),
                         "correlation": float(np.corrcoef(g, w)[0, 1]),
                         "mean_lit_share": [float(a["lit"][v].sum() / a["all"][v].sum()), float(want[v][own].mean())],
                         **({"masked_share": float(own.mean())} if p.mask is not None else {})})
        rebuilt.append(np.stack(got_all))
    result["readback"] = {"views": rows, **tally, "eye_blur_mm": EYE_BLUR_MM, "with_strings": bool(layout.groups),
                          "foreign_bytes_in_pictures": int(sum(a["foreign"] for a in acc)),
                          "seconds": time.time() - t0}
    print(f"read-back of {tally['blocks_through_pictures']} blocks in {time.time() - t0:.0f}s: "
          f"{tally['differ_from_rule']} of {tally['bytes_in_sectors']} bytes differ from the layout rule, "
          f"{tally['differ_far_from_any_edge']} of them more than 1 um from a cell border; "
          f"{tally['outside_sectors_not_background']} stray bytes elsewhere")
    if "c_written_bytes" in tally:
        print(f"  {tally['c_written_bytes']} bytes written by the C' search, left out of the comparison")
    for row in rows:
        if row.get("c_write"):
            print(f"  picture {row['picture']}: written the C' way, not rebuilt view by view")
            continue
        print(f"  picture {row['picture']} view {row['view']}: correlation {row['correlation']:.5f}, "
              f"rms error {row['rms_error']:.4f}, largest error {row['max_error']:.3f}")
    return rebuilt


def write_md(path, res, layout):
    lines = [f"# 码流验收：{res['iso'] or res['layout'] + '（只有布局，没有 ISO）'}\n"]
    if res["iso"] is None:
        lines.append("这一份是对布局本身的验收：抽到的 ECC 块由布局在内存里生成，没有读 ISO，所以没有第 1 部分（回读）。"
                     "生成 ISO 之后要不带 `--no-iso` 重新跑一遍。\n")
    if "readback" in res:
        rb = res["readback"]
        lines += ["## 1. 从 ISO 字节回读画面\n"]
        if rb.get("with_strings"):
            lines += [f"整个 ISO 读回并解扰，其中 {rb['blocks_through_pictures']} 个 ECC 块经过图片所在的扇形区。"
                      "字节串载波的字节取决于它所在的那一段从哪里起头，不能逐字节按位置判断，所以分两步：\n",
                      f"- 每个块都用布局重新算一遍应有的字节，与 ISO 逐字节比较：扇形区内共 {rb['bytes_in_sectors']} 个用户字节，"
                      f"不一致的有 {rb['differ_from_rule']} 个。",
                      f"- 扇形区以外不是背景字节的字节数：{rb['outside_sectors_not_background']}。\n",
                      "再把点亮的字节用另一张螺旋位置表（200,001 点、线性插值，不同于生成器用的分段精确公式）放回盘面，"
                      f"按位置统计各视角点亮的比例，并用人眼在 50 cm 处的分辨率（高斯 σ = {rb['eye_blur_mm']} mm）平滑，"
                      "与同样平滑后的设计比较：\n"]
        else:
            lines += [f"整个 ISO 读回并解扰，其中 {rb['blocks_through_pictures']} 个 ECC 块经过图片所在的扇形区。这些字节用另一张螺旋位置表"
                      "（200,001 点、线性插值，不同于生成器用的分段精确公式）放回盘面。\n",
                      f"- 逐字节与排版规则比对：扇形区内共 {rb['bytes_in_sectors']} 个用户字节，不一致的有 {rb['differ_from_rule']} 个"
                      f"（{rb['differ_from_rule'] / rb['bytes_in_sectors']:.4%}），其中离小格边线超过 1 µm 的有 "
                      f"{rb['differ_far_from_any_edge']} 个。两套位置计算相差几纳米，字节中心恰好压在格线附近时会被判到不同的一侧，"
                      "不一致的字节都属于这种情况。",
                      f"- 上面这些格线上的字节里，有 {rb['foreign_bytes_in_pictures']} 个表现为“出现在别的视角的格子里的载波字节”"
                      f"（只发生在按小格交错的图里）；离格线超过 1 µm 的这类字节有 {rb['foreign_far_from_any_edge']} 个。",
                      f"- 扇形区以外不是背景字节的字节数：{rb['outside_sectors_not_background']}。\n",
                      f"再按位置统计各视角载波字节的比例，并用人眼在 50 cm 处的分辨率（高斯 σ = {rb['eye_blur_mm']} mm）平滑，"
                      "就得到只凭 ISO 字节重建出来的画面，与同样平滑后的设计比较：\n"]
        lines += ["| 图 | 视角 | 载波 | 相关系数 | 均方根误差 | 最大误差 | 平均点亮比例（回读 / 设计） |",
                  "|---|---|---|---|---|---|---|"]
        for r in rb["views"]:
            if r.get("c_write"):
                lines.append(f"| {r['picture']} | 全部 | 无横纹写法 | — | — | — | — |")
                continue
            lines.append(f"| {r['picture']} | {r['view']} | {r['carrier']} | {r['correlation']:.5f} | {r['rms_error']:.4f} | "
                         f"{r['max_error']:.3f} | {r['mean_lit_share'][0]:.4f} / {r['mean_lit_share'][1]:.4f} |")
        lines.append("\n误差以“该视角的轨道全部点亮”为 1。\n")
        if "c_written_bytes" in rb:
            lines.append(f"无横纹写法、暗背景、管住纠错字节写下的 {rb['c_written_bytes']} 个字节（无横纹写法的图每一小段轨道都带全部视角，"
                         "不按视角回读）不属于排版规则，上面的比对把它们除外；它们是否被刻录机原样写出，见第 2 部分。\n")
    names = list(res["pictures"])
    lines += ["## 2. 全链路信道检查\n",
              f"在图 {'、'.join(names)} 的径向范围内各均匀取若干个 ECC 块，补上扇区头、EDC、扰码、PI/PO 校验、SYNC，"
              "并按带 DSV 控制的 EFMPlus 编码成坑点序列。\n"]
    for name in names:
        ch = res["pictures"][name]["channel"]
        if ch.get("c_write"):
            lines += [f"**图 {name}**（无横纹写法，{ch['blocks']} 个块）\n",
                      f"- 显卡搜出来的同步帧 {ch['c_frames_checked']} 个：坑点序列与这些字节自己的码字（从同步码后的状态 1 起）"
                      f"不一致的有 {ch['c_frames_differ']} 个（允许整体反相；扇区头后面从第 15 个字节比起）。",
                      f"- 游程超出 3T–11T 的同步帧：{ch['rll_violations']} 个。\n"]
            continue
        lines += [f"**图 {name}**（{ch['blocks']} 个块，{ch['payload_words']} 个用户码字）\n",
                  f"- 单字节载波和填充的码字 {ch['single_byte_words']} 个，跳变数与该字节应有的不一致的有 {ch['transition_mismatch']} 个。",
                  f"- 游程超出 3T–11T 的同步帧：{ch['rll_violations']} 个。"]
        if ch["string_stretches"]:
            lines += [f"- 字节串载波点亮的轨道 {ch['string_stretches']} 段（最长 {ch['string_longest']} 字节）：坑点序列与字节串设计的波形不一致的有 "
                      f"{ch['string_stretches_wrong']} 段（允许整体反相）；从未知状态起头的 {ch['unknown_state_before_stretch']} 段；"
                      f"后面的填充字节有二选一的 {ch['ambiguous_after_stretch']} 段；因长度有歧义被缩短的 {ch['stretches_shortened']} 段。",
                      f"- 该由字节串点亮的 {ch['string_bytes_wanted']} 个字节里实际点亮 {ch['string_bytes_lit']} 个"
                      f"（{ch['string_bytes_lit'] / max(ch['string_bytes_wanted'], 1):.2%}），其余按规则改成了填充。"]
        lines.append(f"- 完全落在图片内的同步帧 {ch['sync_frames_inside_picture']} 个"
                     + ("（这幅图的载波周期随位置变化，只取离图片中线 2 mm 以内的）" if ch["windows_near_centre_line_only"] else "")
                     + "，其中信道位的归属：" + "，".join(f"{k} {v:.1%}" for k, v in ch["bit_share"].items()) + "。\n")
    if "writing" in res:
        wr = res["writing"]
        what = "、".join(w for w, on in (("管住纠错字节", wr["steer_po"]), ("暗背景", wr["dark_background"])) if on)
        lines += [f"**{what}**（全盘均匀取的块和每幅图里取的块，共 {wr['blocks']} 个，走一遍刻录机的全链路）\n",
                  f"- 管住的纠错字节（不是无横纹写法的图写的那些）{wr['po_bytes']} 个，没有算成要的样子的 {wr['po_bytes_wrong']} 个。",
                  f"- 暗填充的同步帧和管住的纠错字节所在的同步帧 {wr['frames']} 个，坑点序列与这些字节自己的码字不一致的 {wr['frames_differ']} 个。",
                  f"- 这些块里游程超出 3T–11T 的同步帧：{wr['rll_violations']} 个。\n"]
    lines += ["## 3. 进入眼睛的光从哪里来\n",
              f"用上面这些坑点序列的频谱计算（灯的光谱模型 `{res['lamp']}`）。每一行取该视角最亮的方向；"
              "δ 是接收角，即 灯半径÷灯距 + 瞳孔半径÷眼距。\n"]
    for name in names:
        pr = res["pictures"][name]
        if pr["channel"].get("c_write"):
            lines.append(f"**图 {name}**：无横纹写法的图每一小段轨道都带全部视角，不按载波分账，这一项不做。\n")
            continue
        many = len(pr["lit_share_in_windows"]) > 3
        lines += [f"**图 {name}**" + ("（只列 δ = 0.010）" if many else "") + "\n",
                  "| δ | 视角 | u | 颜色 (nm) | 该看的那幅图 | 其他视角 | 其余（填充、不可控字节、切换） | 观看模型对“该看的那幅图”的预测 |",
                  "|---|---|---|---|---|---|---|---|"]
        for b in pr["light_budget"]:
            if many and abs(b["delta"] - 0.010) > 1e-9:
                continue
            lines.append(f"| {b['delta']:.3f} | {b['view']} | {b['u']:.3f} | {b['wavelength_nm']:.0f} | {b['own']:.1%} | "
                         f"{b['other_views']:.1%} | {b['rest']:.1%} | {b['model_own']:.1%} |")
        lines.append("\n被分析的窗口里，各视角点亮的用户字节占 " + "、".join(f"{x:.1%}" for x in pr["lit_share_in_windows"]) + "。\n")
    lines.append("这些比例与画面内容有关。“其余”里包含各部分之间的干涉项，细分见 check.json。"
                 "视角多的图里，一个视角最亮的方向上本来就同时看得到相邻的几个视角（颜色不同），所以“其他视角”一栏很大是设计如此。"
                 "最后一列是观看模型（理想谱线 + 把不可控字节当随机数据）对同一内容的预测，"
                 "用来核对该模型。两者都是信道位波形的标量衍射估计，不含染料坑点的真实形貌，实盘数值要靠测量。")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lang.lines(lines)) + "\n")


def plots(out, layout, rebuilt, plot_data, designed):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib not available, skipping plots")
        return
    plt.rcParams["font.family"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    if rebuilt is not None:
        from scipy.ndimage import gaussian_filter
        wide = max(p.n_views for p in layout.pictures) > 3
        if wide:                                           # two rows per picture: design above, rebuilt below
            n_rows, n_cols = 2 * len(layout.pictures), max(p.n_views for p in layout.pictures)
            fig, axes = plt.subplots(n_rows, n_cols, figsize=(2.4 * n_cols, 2.6 * n_rows), squeeze=False)
        else:
            n_rows, n_cols = len(layout.pictures), 2 * max(p.n_views for p in layout.pictures)
            fig, axes = plt.subplots(n_rows, n_cols, figsize=(3.2 * n_cols, 3.3 * n_rows), squeeze=False)
        for r_, (p, got) in enumerate(zip(layout.pictures, rebuilt)):
            sigma = EYE_BLUR_MM / p.cell_mm
            weight = gaussian_filter(np.ones((p.ny, p.nx)), sigma, mode="constant")
            want = [gaussian_filter(w.astype(np.float64), sigma, mode="constant") / weight for w in view_lit_share(p)]
            for v in range(p.n_views):
                for c_, (img, title) in enumerate(((want[v], "设计"), (None if got is None else got[v], "从 ISO 字节重建"))):
                    if img is None:                        # written the C' way: not rebuilt
                        continue
                    ax = axes[2 * r_ + c_, v] if wide else axes[r_, 2 * v + c_]
                    ax.imshow(linear_to_srgb(np.clip(img, 0, 1)), cmap="gray", vmin=0, vmax=1, interpolation="lanczos")
                    ax.set_title(f"图 {p.name} 视角 {v + 1}（{p.carrier_label(v)}）：{title}", fontsize=8 if wide else 9)
        for ax in axes.ravel():
            ax.axis("off")
        fig.suptitle(f"两种都按人眼在 50 cm 处的分辨率平滑（高斯 σ = {EYE_BLUR_MM} mm）", fontsize=10)
        fig.tight_layout()
        fig.savefig(os.path.join(out, "check_readback.png"), dpi=120 if not wide else 90)
        plt.close(fig)

    colours = ["#2a78d6", "#d6452a", "#2aa35a", "#8a4fd6", "#d68a2a", "#2ab3b3", "#d62a8a", "#6b8e23", "#444444", "#a0522d"]
    for n, (name, d) in enumerate(plot_data.items()):
        pic = next(p for p in layout.pictures if p.name == name)
        u, lum, names = d["u"], d["lum"], d["names"]
        fig, ax = plt.subplots(figsize=(9, 4.6))
        sm = np.array([box(row, u, 0.01) for row in lum])
        labels = {}
        for k, nm in enumerate(names[:-2]):
            c = d["carriers"][k]
            what = f"{c.period_bits:.2f}T" if hasattr(c, "strings") else f"0x{c:02X}"
            labels[nm] = (f"视角 {k + 1}" if k < pic.n_views else f"虹膜载波 {nm[7:]}") + f"（{what}）点亮的轨道"
        labels.update({"filler": f"填充字节 0x{pic.off_byte:02X}", "uncontrolled": "不可控字节（扇区头、校验、SYNC）"})
        for k, nm in enumerate(names):
            grey = {"filler": "#888888", "uncontrolled": "#b08a00"}.get(nm)
            ax.plot(u, sm[k], color=grey or colours[k % len(colours)], lw=1.6, label=labels[nm])
        ax.plot(u, sm[-1], color="k", lw=0.8, ls=":", label="全部坑点一起算")
        for b in d["budgets"]:
            if abs(b["delta"] - 0.01) < 1e-9 and isinstance(b["view"], int):
                ax.axvline(b["u"], color=colours[(b["view"] - 1) % len(colours)], lw=0.6, ls="--")
        ax.set_yscale("log")
        top = float(sm[-1].max())
        ax.set_ylim(top * 3e-4, top * 2)
        ax.set_xlim(u[0], u[-1])
        ax.set_xlabel("u = sin(灯的方向) + sin(眼睛的方向)")
        ax.set_ylabel("进入眼睛的亮度（任意单位，对数）")
        ax.set_title(f"图 {name} 内实际坑点序列的亮度分解（δ = 0.01）")
        ax.grid(alpha=0.3, which="both")
        ax.legend(fontsize=7 if len(names) > 6 else 8, ncol=2 if len(names) > 6 else 1)
        fig.tight_layout()
        fig.savefig(os.path.join(out, f"check_light_{name}.png" if designed else "check_light.png"), dpi=130)
        plt.close(fig)

