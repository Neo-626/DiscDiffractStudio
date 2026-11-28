"""The codes of the bytes worked out on the graphics card (optional).

DiscLayout.codes_at() done with CuPy on a CUDA card (the CUDA installed on the computer); without it everything stays
on the processor. DDSTUDIO_GPU=0 switches the card off. The rule is the engine's own, in the same order and in
float64, so the codes come out the same up to last-bit differences of sin and cos (1e-16 mm). Pictures with overlays
(a tint), cells or tone interleave are not done here (supported() says why); the string carriers (finish_stream)
stay on the processor."""
import os
import threading

import numpy as np

from . import dvd_chain as dc
from .multiview import CELL_DITHER, STRING_CODE, TURN_LEVELS, TURN_THRESHOLD, BlockMapper
from .strings import FILLER, RUN_BYTES, VARIANTS, CarrierGroup

BATCH_BLOCKS = 256                    # ECC blocks per trip to the graphics card (some 8 million positions)
BYTES_PER_BLOCK = 8 * 2**20            # the card's memory one block of a batch takes at most (codes_at's arrays)
MIN_BATCH_BLOCKS = 8
_card = False                         # not looked for yet
why = None                            # when there is no card here: what went wrong looking for it (in words)


def card():
    """The cupy module when the graphics card can be used here (CuPy installed, a CUDA card and toolkit, not
    switched off with DDSTUDIO_GPU=0), else None. Looked for once."""
    global _card, why
    if os.environ.get("DDSTUDIO_GPU", "1") == "0":
        why = "switched off (DDSTUDIO_GPU=0)"
        return None
    if _card is False:
        _card = None
        try:
            import cupy as cp
            if cp.cuda.runtime.getDeviceCount() > 0:
                float(cp.sin(cp.arange(4, dtype=cp.float64)).sum())     # compiles a kernel: the toolkit is there
                _card = cp
            else:
                why = "no CUDA device"
        except Exception as e:                                         # an ordinary case: no CUDA on this computer
            why = f"{type(e).__name__}: {e}"[-3000:]
            _card = None
    return _card


# What the graphics-card work needs: CuPy and onnxruntime are the CUDA 13 builds, CUDA itself is not shipped. CUDA 13
# runs on cards of compute capability 7.5 and up (RTX 20 / GTX 16 and later) with a driver for CUDA 13 (NVIDIA 580+).
CUDA_MAJOR = 13
LEAST_CC = (7, 5)
_checked = None
_check_lock = threading.Lock()                         # the engine looks on a thread of its own at the start


def _driver(fake=""):
    """What the NVIDIA driver says (nvcuda.dll, no CUDA toolkit needed): {"driver_cuda": (major, minor), "cards":
    [{"name", "cc": (major, minor), "memory_gb"}]}, or {"error": "nodriver" | "init <code>"}."""
    import ctypes
    if fake == "nodriver":
        return {"error": "nodriver"}
    if fake == "nocard":
        return {"error": "init 100"}
    try:
        nv = ctypes.WinDLL("nvcuda.dll") if os.name == "nt" else ctypes.CDLL("libcuda.so.1")
    except OSError:
        return {"error": "nodriver"}
    r = nv.cuInit(0)
    if r != 0:
        return {"error": f"init {r}"}
    v, n = ctypes.c_int(0), ctypes.c_int(0)
    nv.cuDriverGetVersion(ctypes.byref(v))
    nv.cuDeviceGetCount(ctypes.byref(n))
    cards = []
    for i in range(n.value):
        dev = ctypes.c_int(0)
        if nv.cuDeviceGet(ctypes.byref(dev), i) != 0:
            continue
        name = ctypes.create_string_buffer(256)
        nv.cuDeviceGetName(name, 256, dev)
        major, minor, mem = ctypes.c_int(0), ctypes.c_int(0), ctypes.c_size_t(0)
        nv.cuDeviceGetAttribute(ctypes.byref(major), 75, dev)          # CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MAJOR
        nv.cuDeviceGetAttribute(ctypes.byref(minor), 76, dev)          # ..._MINOR
        nv.cuDeviceTotalMem_v2(ctypes.byref(mem), dev)
        cards.append({"name": name.value.decode("utf-8", "replace"), "cc": (major.value, minor.value),
                      "memory_gb": round(mem.value / 2**30, 1)})
    driver = (v.value // 1000, v.value % 1000 // 10)
    if fake == "olddriver":
        driver = (12, 4)
    if fake == "oldcard" and cards:
        cards[0] = {**cards[0], "name": "NVIDIA GeForce GTX 1060", "cc": (6, 1)}
    if not cards:
        return {"error": "init 100"}
    return {"driver_cuda": driver, "cards": cards}


def _toolkit_found():
    """Is a CUDA 13 toolkit where CuPy looks for it (CUDA_PATH)? (path or None)"""
    root = os.environ.get("CUDA_PATH", "")
    for sub in ("bin", os.path.join("bin", "x64")):
        folder = os.path.join(root, sub)
        if root and os.path.isdir(folder) and any(f.lower().startswith(f"cudart64_{CUDA_MAJOR}") for f in os.listdir(folder)):
            return root
    return None


def check(pretend=None):
    """Can the work that needs the graphics card (3D models, 无横纹写法, 管住纠错字节) be done here? {"ok": True, "card",
    "cc", "driver_cuda", "memory_gb"} or {"ok": False, "why": what is missing, in words, "card", ...}. The driver is
    asked first (is there an NVIDIA card, what CUDA its driver runs, how new the card is), then CuPy (the CUDA 13
    toolkit installed on this computer, a kernel compiled and run). Looked at once."""
    # the tests: how another computer would answer ("nodriver", "nocard", "olddriver", "oldcard", "notoolkit")
    fake = pretend if pretend is not None else os.environ.get("DDSTUDIO_GPU_FAKE", "")
    with _check_lock:
        return _check(fake)


def _check(fake):
    global _checked
    if _checked is not None and not fake:
        return dict(_checked)
    out = {"ok": False, "card": None, "cc": None, "driver_cuda": None, "memory_gb": None}
    d = _driver(fake)
    if "error" in d:
        out["why"] = ("没有检测到 NVIDIA 显卡驱动：这台电脑没有 NVIDIA 显卡，或者还没装它的驱动。" if d["error"] == "nodriver"
                      else "装了 NVIDIA 显卡驱动，但没有检测到能用的 NVIDIA 显卡。")
    else:
        c = d["cards"][0]                                   # the card CuPy uses (device 0)
        out.update(card=c["name"], cc=f"{c['cc'][0]}.{c['cc'][1]}", driver_cuda=f"{d['driver_cuda'][0]}.{d['driver_cuda'][1]}",
                   memory_gb=c["memory_gb"])
        if tuple(c["cc"]) < LEAST_CC:
            out["why"] = (f"显卡 {c['name']} 太旧，算力只有 {c['cc'][0]}.{c['cc'][1]}：本程序用的 CUDA {CUDA_MAJOR} 只支持 "
                          "RTX 20、GTX 16 系列和更新的 NVIDIA 显卡。")
        elif d["driver_cuda"][0] < CUDA_MAJOR:
            out["why"] = (f"显卡驱动太旧：现在的驱动只支持到 CUDA {d['driver_cuda'][0]}.{d['driver_cuda'][1]}，本程序要 CUDA {CUDA_MAJOR}。"
                          "到 NVIDIA 官网把显卡驱动更新到 580 或更新的版本。")
        elif fake == "notoolkit" or (card() is None and _toolkit_found() is None):
            out["why"] = (f"显卡 {c['name']} 可以用，但这台电脑没装 CUDA {CUDA_MAJOR}：到 NVIDIA 官网下载安装 CUDA Toolkit {CUDA_MAJOR}，"
                          "装好后重新打开本程序。")
        elif card() is None:
            short = (why or "").strip().splitlines()[-1:] or [""]
            out["why"] = f"显卡 {c['name']} 和 CUDA {CUDA_MAJOR} 都在，但在显卡上算不起来：{short[0][:300]}"
        else:
            out["ok"] = True
    if not fake:
        _checked = out
    return dict(out)


# The card's own memory. On Windows a CUDA allocation the card cannot hold is not refused: the driver serves it from
# the computer's memory ("shared GPU memory"), and every kernel reading it then crawls over the bus. So the work that
# uses the card first asks how much of it is free, sizes its pieces to that, and holds CuPy's pool to it: a request
# beyond it raises OutOfMemoryError (the work then takes smaller pieces) instead of being moved out.
MEMORY_MARGIN = 0.08                  # of the card's memory left alone (the screen, other programs growing meanwhile)
MEMORY_MARGIN_MIN = 512 * 2**20


def _pretend_gb():
    """DDSTUDIO_GPU_MEMORY_GB: behave as if the card had only this much memory (tests: a smaller card)."""
    try:
        v = float(os.environ.get("DDSTUDIO_GPU_MEMORY_GB", "") or 0)
    except ValueError:
        return 0.0
    return v if v > 0 else 0.0


def card_room(cp=None):
    """Bytes of the card's own memory this process may still take: what the card has free once CuPy's pool has given
    back the blocks it keeps unused, less a margin. (onnxruntime's models and other programs are already counted out:
    the driver's free figure is the whole card's.)"""
    cp = cp or card()
    pool = cp.get_default_memory_pool()
    pool.free_all_blocks()
    free, total = cp.cuda.runtime.memGetInfo()
    fake = _pretend_gb()
    if fake:
        total = int(fake * 2**30)
        free = min(free, total - pool.total_bytes())
    return max(0, int(free - max(MEMORY_MARGIN_MIN, MEMORY_MARGIN * total)))


class Budget:
    """with gpu.Budget() as b: CuPy's pool may grow by at most b.room bytes (the card's free memory less a margin, at
    the start); a larger request raises cupy.cuda.memory.OutOfMemoryError instead of being served from the computer's
    memory. b.left(): what may still be taken now. The pool's limit is put back afterwards."""

    def __init__(self, cp=None):
        self.cp = cp or card()

    def __enter__(self):
        pool = self.cp.get_default_memory_pool()
        self._old = pool.get_limit()
        self.room = card_room(self.cp)
        self.limit = pool.used_bytes() + self.room
        pool.set_limit(size=max(1, self.limit))
        return self

    def left(self):
        pool = self.cp.get_default_memory_pool()
        pool.free_all_blocks()
        return max(0, self.limit - pool.total_bytes())

    def __exit__(self, *exc):
        pool = self.cp.get_default_memory_pool()
        pool.free_all_blocks()
        pool.set_limit(size=self._old)
        self.cp.get_default_pinned_memory_pool().free_all_blocks()   # (page-locked staging buffers of uploads)
        return False


def out_of_memory(e):
    """Is e the card being out of (budgeted) memory? (CuPy's pool limit, or the driver itself.)"""
    cp = card()
    if cp is None:
        return False
    if isinstance(e, cp.cuda.memory.OutOfMemoryError):
        return True
    return "out of memory" in str(e).lower() or "cudaErrorMemoryAllocation" in str(e)


def supported(layout):
    """None if the layout can be done on the graphics card, else why not (in words)."""
    for p in layout.pictures:
        if p.interleave != "tracks":
            return f"picture {p.name}: {p.interleave} interleave"
        if p.overlays:
            return f"picture {p.name}: has a tint (overlay)"
    return None


class GpuLayout:
    """A DiscLayout's per-cell arrays on the graphics card. codes_at() is DiscLayout.codes_at()."""

    def __init__(self, layout, spiral, cp=None):
        self.cp = cp or card()
        if self.cp is None:
            raise RuntimeError("no CuPy with a CUDA card here")
        why = supported(layout)
        if why:
            raise RuntimeError(why)
        cp = self.cp
        self.layout, self.spiral = layout, spiral
        self.mapper = BlockMapper(layout, spiral)
        self.threshold = cp.asarray(np.asarray(TURN_THRESHOLD, dtype=np.float64))
        self.dither = cp.asarray(np.asarray(CELL_DITHER, dtype=np.float64))
        self.L_grid = cp.asarray(spiral.L_grid)
        self.r_grid = cp.asarray(spiral.r_grid)
        self.theta_grid = cp.asarray(spiral.theta_grid)
        self.pics = []
        for p in layout.pictures:
            x0, x1, y0, y1 = p.bounds()
            variant = np.zeros((p.n_views, p.ny, p.nx), dtype=np.uint8)
            for v, c in enumerate(p.carriers):
                if isinstance(c, CarrierGroup) and c.variant is not None:
                    variant[v] = c.variant
            self.pics.append({
                "x0": float(x0), "x1": float(x1), "y0": float(y0), "y1": float(y1), "cell": float(p.cell_mm),
                "nx": int(p.nx), "ny": int(p.ny), "azimuth": float(p.azimuth()), "off": int(p.off_byte),
                "stagger": int(p.stagger), "cycle_turns": int(p.cycle_turns),
                "track_stagger": int(p.track_stagger), "track_block": float(p.track_block_mm),
                "levels": cp.asarray(np.ascontiguousarray(p.levels)),
                "variant": cp.asarray(variant),
                "code": cp.asarray(p._code.astype(np.int64)),
                "cycle": cp.asarray(p._cycle.astype(np.int64)),
                "rank": cp.asarray(p._rank.astype(np.int64)),
                "count": cp.asarray(p._count.astype(np.int64)),
                "mask": None if p.mask is None else cp.asarray(np.ascontiguousarray(p.mask))})
            del variant
            cp.get_default_pinned_memory_pool().free_all_blocks()    # (the uploads' page-locked staging buffers)

    def locate(self, L):
        """Spiral.locate() on the card."""
        cp = self.cp
        n = self.r_grid.size
        i = cp.clip(cp.searchsorted(self.L_grid, L, side="right") - 1, 0, n - 2)
        r0, r1 = self.r_grid[i], self.r_grid[i + 1]
        L0 = self.L_grid[i]
        frac = (L - L0) / (self.L_grid[i + 1] - L0)
        r = cp.sqrt(r0 * r0 + frac * (r1 * r1 - r0 * r0))
        t0 = self.theta_grid[i]
        theta = t0 + (self.theta_grid[i + 1] - t0) * (r - r0) / (r1 - r0)
        return r, theta

    def codes_at(self, r, theta):
        """DiscLayout.codes_at() on the card: r, theta float64 arrays -> int64 codes."""
        cp = self.cp
        ref = float(self.layout.theta_ref)
        phi = theta - ref
        X, Y = r * cp.sin(phi), r * cp.cos(phi)
        q = cp.full(r.shape, int(self.layout.off_byte), dtype=cp.int64)
        for g in self.pics:
            inside = (X >= g["x0"]) & (X < g["x1"]) & (Y > g["y0"]) & (Y <= g["y1"])
            idx = cp.nonzero(inside)[0]
            if idx.size == 0:
                continue
            Xs, Ys, ths, rs = X[idx], Y[idx], theta[idx], r[idx]
            i = cp.clip(cp.floor((Xs - g["x0"]) / g["cell"]).astype(cp.int64), 0, g["nx"] - 1)
            j = cp.clip(cp.floor((g["y1"] - Ys) / g["cell"]).astype(cp.int64), 0, g["ny"] - 1)
            if g["mask"] is not None:
                keep = g["mask"][j, i]
                idx, i, j, ths, rs = idx[keep], i[keep], j[keep], ths[keep], rs[keep]
            turn = cp.floor((ths - ref - g["azimuth"]) / (2 * np.pi) + 0.5).astype(cp.int64)
            m = cp.remainder(turn, g["cycle_turns"])
            v = g["cycle"][m]
            k = cp.floor_divide(turn, g["cycle_turns"]) * g["count"][v] + g["rank"][m]
            if g["stagger"]:
                k = k + g["stagger"] * v
            if g["track_stagger"]:                       # Picture.track_block, in the same order
                a = (ths - ref - g["azimuth"]) / (2 * np.pi)
                a = a - cp.floor(a + 0.5)
                k = k + g["track_stagger"] * cp.floor(rs * (2 * np.pi) * a / g["track_block"]).astype(cp.int64)
            lit = g["levels"][v, j, i].astype(cp.float64) + self.dither[j % 4, i % 4] > self.threshold[cp.remainder(k, TURN_LEVELS)]
            code = g["code"][v] + g["variant"][v, j, i].astype(cp.int64)
            q[idx] = cp.where(lit, code, g["off"])
        return q

    @staticmethod
    def resident_bytes(layout):
        """The card's memory the per-cell arrays of a layout take (levels, variants, masks, the code tables)."""
        n = 0
        for p in layout.pictures:
            n += int(np.asarray(p.levels).nbytes) + p.n_views * p.ny * p.nx
            n += 0 if p.mask is None else int(np.asarray(p.mask).nbytes)
            n += 8 * (np.asarray(p._code).size + np.asarray(p._cycle).size + np.asarray(p._rank).size + np.asarray(p._count).size)
        return n

    def batches(self, spiral, first, stop, size=None):
        """Yield (a, b, {block: bytes (16, 2048) uint8}) for consecutive batches of the blocks first..stop-1; the
        blocks that go through no picture are not in the dict (they are all background). size: blocks per batch
        (default: .batch_blocks, set from the card's free memory, else BATCH_BLOCKS)."""
        size = size or getattr(self, "batch_blocks", BATCH_BLOCKS)
        cp, layout, mapper = self.cp, self.layout, self.mapper
        dtype = layout.code_dtype if layout.groups else np.uint8
        rel_size = mapper.rel.size
        for a in range(first, stop, size):
            b_stop = min(stop, a + size)
            spans, arcs = [], []
            for b in range(a, b_stop):
                for ia, ib in mapper.slices(b * 16):
                    spans.append((b, ia, ib))
                    arcs.append(mapper.arcs(b * 16, ia, ib))
            out = {}
            if spans:
                L = cp.asarray(np.concatenate(arcs))
                codes = self.codes_at(*self.locate(L))
                del L
                blocks = sorted({s[0] for s in spans})
                where = {b: n for n, b in enumerate(blocks)}
                # the codes into their blocks on the card too, and the strings written out there (on the computer this
                # step kept the card waiting): the same bytes as finish_stream
                dest = np.concatenate([where[b] * rel_size + np.arange(ia, ib) for b, ia, ib in spans])
                q = cp.full(len(blocks) * rel_size, layout.off_byte, dtype=dtype)
                q[cp.asarray(dest)] = codes.astype(dtype)
                del codes
                data = cp.asnumpy(self.finish(q.reshape(len(blocks), 16, dc.PAYLOAD_BYTES)))
                del q
                out = {b: data[where[b]] for b in blocks}
            yield a, b_stop, out

    # ---- DiscLayout.finish_stream on the card (the same steps, the same bytes) ----------------------------------------
    def _tables(self):
        t = self.__dict__.get("_finish_tables")
        if t is None:
            from .multiview import _FRAME_START, _PREV_IS_PAYLOAD, _SECTOR_START
            cp, lay = self.cp, self.layout
            t = {"fs": cp.asarray(_FRAME_START), "ss": cp.asarray(_SECTOR_START), "prev": cp.asarray(_PREV_IS_PAYLOAD)}
            if lay.groups:
                t["tab"], t["trim"] = cp.asarray(lay._tab), cp.asarray(lay._trim)
            self.__dict__["_finish_tables"] = t
        return t

    def finish(self, q):
        """DiscLayout.finish_stream() for codes on the card: (..., 2048) -> bytes (uint8), on the card."""
        cp, lay = self.cp, self.layout
        from_string = None
        if q.dtype != cp.uint8:
            if lay.groups and bool((q >= STRING_CODE).any()):
                q, from_string = self._resolve_strings(q)
            else:
                q = q.astype(cp.uint8)
        if lay.bridges:
            t = self._tables()
            prev = cp.roll(q, 1, axis=-1)
            ok = t["prev"] if from_string is None else t["prev"] & ~from_string & ~cp.roll(from_string, 1, axis=-1)
            for a, b, c in lay.bridges:
                if c is not None:
                    q[(q == b) & (prev == a) & ok] = c
        return q

    def _resolve_strings(self, code):
        """DiscLayout.resolve_strings() on the card."""
        cp = self.cp
        shape = code.shape
        rows = code.reshape(-1, dc.PAYLOAD_BYTES)
        has = (rows >= STRING_CODE).any(axis=1)
        if not bool(has.all()):
            out, lit = rows.astype(cp.uint8), cp.zeros(rows.shape, dtype=bool)
            if bool(has.any()):
                o, li = self._resolve_sectors(rows[has])
                out[has], lit[has] = o, li
            return out.reshape(shape), lit.reshape(shape)
        return self._resolve_sectors(code)

    def _resolve_sectors(self, code):
        """DiscLayout._resolve_sectors() on the card. Its running maxima and minima of the breaks' positions are
        worked out from the pieces' numbers (cumsum): the same integers."""
        cp, lay = self.cp, self.layout
        t = self._tables()
        shape = code.shape
        c = code.reshape(-1).astype(cp.int64)
        n = c.size
        sectors = n // dc.PAYLOAD_BYTES
        fs, ss = cp.tile(t["fs"], sectors), cp.tile(t["ss"], sectors)
        is_str = c >= STRING_CODE
        grp = cp.where(is_str, STRING_CODE + (c - STRING_CODE) // VARIANTS * VARIANTS, c)   # variants share a run
        idx = cp.arange(n)
        brk = fs | ss
        brk[1:] |= grp[1:] != grp[:-1]
        brk[0] = True
        piece = cp.cumsum(brk) - 1                                           # which piece each byte is in
        bpos = cp.nonzero(brk)[0]
        start = bpos[piece]                                                  # first byte of the piece each byte is in
        nxt = cp.where(brk, idx, cp.concatenate([bpos, cp.asarray([n])])[cp.minimum(piece + 1, bpos.size)])
        end = cp.concatenate([nxt[1:], cp.asarray([n])])                     # first byte after the piece
        fill = grp == lay.off_byte
        s_prev = cp.maximum(idx - 1, 0)
        prev_fill = fill[s_prev] & ~fs & ~ss & (idx > 0)
        fill_len = idx - start[s_prev]
        behind_filler = cp.where(fs[start[s_prev]], 0, cp.clip(2 - fill_len, 0, 2))
        touching = (is_str | is_str[s_prev]) & (idx > 0)
        need = cp.where(fs, 0, cp.where(ss, 2, cp.where(prev_fill, behind_filler, cp.where(touching, 2, 0))))
        need = cp.where(is_str | (~fill & touching & ~prev_fill & ~fs & ~ss), need, 0)
        forced = need[start]
        offs = idx - start - forced
        first = cp.minimum(start + forced, n - 1)
        length = end - start - forced
        sid = cp.where(is_str & (length > 0), c[first] - STRING_CODE, 0)
        end_c = cp.minimum(end, n - 1)
        followed = (end < n) & ~fs[end_c] & ~ss[end_c]
        trim = cp.where(followed & is_str & (length > 0), t["trim"][sid, cp.clip(length, 0, RUN_BYTES)], 0)
        lit = is_str & (offs >= 0) & (offs < length - trim)
        out = cp.where(is_str, FILLER, cp.where(offs < 0, lay.off_byte, c))
        out[lit] = t["tab"][sid[lit], offs[lit]]
        return out.astype(cp.uint8).reshape(shape), lit.reshape(shape)
