"""光栅拼接: a model's views drawn as outlines and flat tones instead of rendered as they are.

A view is drawn on a grid SS times finer than the picture's cells and averaged down (smooth line edges, grey cells
along lines and tone borders):
  - lines, each kind with its own width on the disc: the silhouette, occlusion edges (a jump in depth), borders
    between material groups, creases. Materials that share a base texture are one group (the pieces of one garment,
    the two hair materials); inside a group a line needs a larger jump or a sharper crease, so hair is not hatched.
    Fragments of inner lines shorter than MIN_LINE_MM are dropped. The jump is measured in the model's own space
    (so a picture made larger keeps its lines) and scaled with the model's size (a model need not be 1.6 units tall).
  - tones: "grey3" the realistic luminance smoothed, then three flat greys; "texture2" the model's own painted
    texture (unlit base colour) under two flat light levels per group (lit / shadow by the smooth normals; the levels
    are the medians of rendered / base luminance over a group's lit and shadowed surface, found once, in the middle
    view, and used for every view); "flat3" texture2 with its lines, cut on the cells into white / grey / black
    (FLAT3, at shares of the middle view's 99th percentile).
A big picture is drawn in horizontal strips (MAX_FINE_PX fine pixels at a time, with a margin wider than anything a
line or the smoothing reaches), so that it fits a small card."""
import math

import numpy as np

from . import render as er

SS = 4
MIN_LINE_MM = 0.3
OCC_OTHER_MM, OCC_SAME_MM = 0.2, 0.6     # the jump in depth that makes a line (between groups, inside one) for a figure
REF_K = 53.0                             # REF_SIZE model units tall put on the disc at REF_K mm per model unit
REF_SIZE = 1.5956785678863525            # the reference figure's height in metres, to the last digit
CREASE_DEG = 60.0
LIT_SPLIT = 0.35                         # share of the lamps' light a surface must get to count as lit
SMOOTH_MM = 0.06                         # grey3: the luminance is smoothed this far (sigma) before it is cut into greys
GREY3 = ((0.22, 0.14), (0.58, 0.46), (None, 0.92))     # (below this smoothed luminance, this grey)
#        line widths in mm on the disc: silhouette, occlusion, material border, crease
LINES = {"medium": (0.10, 0.08, 0.06, 0.05), "bold": (0.16, 0.13, 0.10, 0.08), "thick": (0.40, 0.32, 0.24, 0.20)}
#        "flat3": texture2 drawn with its lines, then cut on the cells into white / grey /
#        black at these shares of the middle view's 99th percentile (found with the light levels, find_levels)
TONES = ("grey3", "texture2", "flat3")
FLAT3 = ((0.42, 1.0), (0.42 * 0.52, 0.4), (None, 0.0))   # (above this share of the top, this level)
DEFAULT = {"tone": "texture2", "line": "medium"}
COMBOS = tuple((t, ln) for t in TONES for ln in LINES)
MAX_FINE_PX = 12_000_000                 # fine pixels drawn at a time (about 2 GB on the card)
LEVELS_PX = 1200                         # the two light levels are found on a grid of at most this many pixels a side


def checked(value):
    """An object's "drawing" checked: None (realistic) or {"tone", "line"} (ValueError in words)."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("画法“drawing”要是一个对象：{\"tone\": \"grey3\"、\"texture2\" 或 \"flat3\", "
                         "\"line\": \"medium\"、\"bold\" 或 \"thick\"}；二值全息时是 null。")
    tone, line = value.get("tone", DEFAULT["tone"]), value.get("line", DEFAULT["line"])
    if tone not in TONES:
        raise ValueError(f"画法的灰档只有三档灰 grey3、贴图原色两档明暗 texture2 和白灰黑三档 flat3，现在是 {tone!r}。")
    if line not in LINES:
        raise ValueError(f"画法的线粗只有中等线 medium、粗线 bold 和特粗线 thick，现在是 {line!r}。")
    return {"tone": tone, "line": line}


TONE_WORDS = {"grey3": "三档灰", "texture2": "贴图原色两档明暗", "flat3": "白灰黑三档"}
LINE_WORDS = {"medium": "中等线", "bold": "粗线", "thick": "特粗线"}


def words(drawing):
    """How a drawing is called in the progress lines."""
    if not drawing:
        return "二值全息"
    return f"{TONE_WORDS[drawing['tone']]}，{LINE_WORDS[drawing['line']]}"


_ALB_SRC = r'''
extern "C" __global__ void albedo(const float* uv, const int* mat, int n, const int* t_base, const float* mpar,
                                  const unsigned char* atlas, const long long* off, const int* tw, const int* th, float* out) {
    int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= n) return;
    int m = mat[i];
    float4 b = sample(atlas, off, tw, th, t_base[m], uv[2 * i], uv[2 * i + 1]);
    out[3 * i] = s2l(b.x) * mpar[16 * m]; out[3 * i + 1] = s2l(b.y) * mpar[16 * m + 1]; out[3 * i + 2] = s2l(b.z) * mpar[16 * m + 2];
}
'''
_ALB = None


def _albedo_kernel():
    global _ALB
    if _ALB is None:
        head = er._SRC.split("// project a disc point")[0]
        _ALB = er.cp.RawModule(code=head + _ALB_SRC, options=("--use_fast_math",)).get_function("albedo")
    return _ALB


class Drawer:
    """A model put on the disc by `mapping`, drawn over the cells of `box` (design frame, `cell` mm each).

    mm_per_cell: how big one of those cells is on the real disc (the lines' widths are millimetres there); it is
    `cell` itself except for the preview frames, which are drawn for a nominal picture and shown at another size."""

    def __init__(self, model, hidden, mapping, box, eye_z, exposure=0.0, cell=er.CELL_MM, mm_per_cell=None, ss=SS,
                 lighting=None):
        cp = er.cp
        x0, x1, y0, y1 = (float(v) for v in box)
        self.ss = int(ss)
        self.nx, self.ny = int(round((x1 - x0) / cell)), int(round((y1 - y0) / cell))
        self.box, self.cell = (x0, x1, y0, y1), float(cell)
        self.fine = float(cell) / self.ss                              # the renderer's mm per fine pixel
        self.disc_fine = float(mm_per_cell or cell) / self.ss          # the disc's mm per fine pixel
        self.W, self.H = self.nx * self.ss, self.ny * self.ss          # exactly ss fine pixels per cell
        R = er.Renderer.from_model(model, hidden, mapping, self.box, eye_z, cell=self.fine, lighting=lighting)
        R.exposure = float(exposure)
        R.W, R.H = self.W, self.H
        self.R = R
        lo, hi = model.bounds(hidden)
        self.jump = mapping.k / REF_K * (float(np.max(np.asarray(hi) - np.asarray(lo))) / REF_SIZE)
        base = cp.asnumpy(R.t_base).tolist()
        keys = [b if b >= 0 else -1 - i for i, b in enumerate(base)]   # untextured materials: each a group of its own
        ids = {b: i for i, b in enumerate(sorted(set(keys)))}
        self.group = cp.asarray(np.array([ids[b] for b in keys], np.int32))
        self.ngroup = len(ids)
        self.levels = None                                             # (ngroup, 2) light levels of texture2 (lit, shadow)
        self.flat_top = None                                           # flat3: the middle view's 99th percentile
        self.margin = self._margin_for(("medium", "bold"))             # "thick" left out: the strips stay the same

    def _margin_for(self, lines):
        """Rows drawn round a strip: wider than anything the widest of `lines` or the smoothing reaches."""
        reach = MIN_LINE_MM + max(max(LINES[ln]) for ln in lines) + 4 * SMOOTH_MM
        m = int(math.ceil(reach / self.disc_fine)) + self.ss
        return -(-m // self.ss) * self.ss

    def close(self):
        self.R = None
        er.cp.get_default_memory_pool().free_all_blocks()

    def cameras(self, eyes_x, s):
        return self.R.cameras(eyes_x, s, len(eyes_x) // 2)

    # ---------------------------------------------------------------- what the renderer looks at
    def _rows(self, a, b):
        """The renderer's window: fine rows a..b of the box (row 0 at the top)."""
        x0, x1, y0, y1 = self.box
        R = self.R
        R.box = (x0, x1, y1 - b * self.fine, y1 - a * self.fine)
        R.cell, R.W, R.H = self.fine, self.W, b - a

    def _strips(self):
        """[(core rows r0, r1, drawn rows a, b)]: the whole picture at once when it fits."""
        H, W, ss = self.H, self.W, self.ss
        if H * W <= MAX_FINE_PX:
            return [(0, H, 0, H)]
        m = self.margin
        core = max(ss, ((MAX_FINE_PX // W) - 2 * m) // ss * ss)
        out, r0 = [], 0
        while r0 < H:
            r1 = min(H, r0 + core)
            out.append((r0, r1, max(0, r0 - m), min(H, r1 + m)))
            r0 = r1
        return out

    def _maps(self, cam):
        """What `cam` sees in the renderer's window, per fine pixel and per lit pixel."""
        cp = er.cp
        R = self.R
        H, W = R.H, R.W
        S = R.surface(cam, R.zbuffer(cam))
        n = int(S["pix"].size)
        if n == 0:
            return {"n": 0}
        rgb = R.shade(S, cam)
        alb = cp.empty(n * 3, dtype=cp.float32)
        _albedo_kernel()(((n + 255) // 256,), (256,),
                         (cp.ascontiguousarray(S["uv"]), cp.ascontiguousarray(S["m"]), np.int32(n), R.t_base, R.mpar,
                          R.atlas, R.off, R.tw, R.th, alb))
        alb = alb.reshape(n, 3)
        p, nr = S["p"], S["n"]
        nr = nr / cp.maximum(cp.linalg.norm(nr, axis=1, keepdims=True), 1e-9)
        v = cp.asarray(np.asarray(cam, np.float32))[None, :] - p
        dist = cp.linalg.norm(v, axis=1)
        nr = cp.where(((nr * v).sum(axis=1) < 0)[:, None], -nr, nr)    # both sides of cloth and hair cards
        Ld, nd = R.rig_for(cam)
        vis = R.light_vis(p, nr, Ld, nd)                               # 投影 (None: every light reaches what faces it)
        Ld = Ld.reshape(-1, 7)
        lit = cp.zeros(n, cp.float32)
        top = 0.0
        for k in range(nd):
            if vis is None:
                lit += Ld[k, 3] * cp.maximum((nr * Ld[k, 0:3][None, :]).sum(axis=1), 0)
            else:
                lit += Ld[k, 3] * cp.maximum((nr * Ld[k, 0:3][None, :]).sum(axis=1), 0) * vis[:, k]
            top += float(Ld[k, 3])
        HW = H * W
        pix = S["pix"]
        on = cp.zeros(HW, bool); on[pix] = True
        dep = cp.zeros(HW, cp.float32); dep[pix] = dist
        grp = cp.full(HW, -1, cp.int32); grp[pix] = self.group[S["m"]]
        nrm = cp.zeros((HW, 3), cp.float32); nrm[pix] = nr
        return {"n": n, "pix": pix, "on": on.reshape(H, W), "dep": dep.reshape(H, W), "grp": grp.reshape(H, W),
                "nrm": nrm.reshape(H, W, 3), "rgb": rgb, "alb": alb, "lit": lit / max(top, 1e-20), "g": self.group[S["m"]]}

    # ---------------------------------------------------------------- lines
    def _lines(self, M, widths):
        cp = er.cp
        import cupyx.scipy.ndimage as cnd
        on, dep, grp, nrm = M["on"], M["dep"], M["grp"], M["nrm"]
        H, W = on.shape
        cls = [cp.zeros((H, W), bool) for _ in range(4)]               # silhouette, occlusion, material, crease
        cc = math.cos(math.radians(CREASE_DEG))
        for ax in (0, 1):
            a = (slice(0, -1), slice(None)) if ax == 0 else (slice(None), slice(0, -1))
            b = (slice(1, None), slice(None)) if ax == 0 else (slice(None), slice(1, None))
            both = on[a] & on[b]
            same = grp[a] == grp[b]
            jump = cp.abs(dep[a] - dep[b]) > cp.where(same, OCC_SAME_MM, OCC_OTHER_MM) * self.jump
            e = [on[a] != on[b], both & jump, both & ~same & ~jump,
                 both & same & ~jump & ((nrm[a] * nrm[b]).sum(axis=-1) < cc)]
            for k in range(4):
                cls[k][a] |= e[k]
                cls[k][b] |= e[k]
        # drop the short fragments (of everything but the silhouette)
        inner = cls[1] | cls[2] | cls[3]
        lab, nlab = cnd.label(inner, structure=cp.ones((3, 3), bool))
        if nlab:
            size = cp.bincount(lab.ravel(), minlength=nlab + 1)
            keep = (size >= int(MIN_LINE_MM / self.disc_fine))[lab] & inner
            for k in (1, 2, 3):
                cls[k] &= keep
        line = cp.zeros((H, W), bool)
        for k in range(4):
            if widths[k] <= 0 or not bool(cls[k].any()):
                continue
            line |= cnd.distance_transform_edt(~cls[k]) <= 0.5 * widths[k] / self.disc_fine
        return line

    # ---------------------------------------------------------------- tones (H, W) 0..1
    def _full(self, M, vals):
        cp = er.cp
        H, W = M["on"].shape
        out = cp.zeros(H * W, cp.float32)
        out[M["pix"]] = vals
        return out.reshape(H, W)

    def _luma(self, rgb):
        return er.agx_luma(rgb, self.R.exposure, 1.0)

    def _tone(self, M, kind):
        cp = er.cp
        if kind == "grey3":
            import cupyx.scipy.ndimage as cnd
            lum = self._full(M, self._luma(M["rgb"]))
            w = M["on"].astype(cp.float32)
            sg = SMOOTH_MM / self.disc_fine
            sm = cnd.gaussian_filter(lum, sg) / cp.maximum(cnd.gaussian_filter(w, sg), 1e-3)
            (c0, g0), (c1, g1), (_, g2) = GREY3
            t = cp.where(sm < c0, g0, cp.where(sm < c1, g1, g2)).astype(cp.float32)
            return t * w
        if self.levels is None:                                        # texture2, and flat3 before it is cut (draw)
            raise RuntimeError("the two light levels were not found (Drawer.find_levels)")
        lv = cp.asarray(self.levels.astype(np.float32))
        c = lv[M["g"], (M["lit"] < LIT_SPLIT).astype(cp.int32)]
        return self._full(M, self._luma(M["alb"] * c[:, None]))

    def _set_levels(self, M):
        """Per material group, the two flat light levels: the median of (rendered luminance / base colour's) over
        its lit and over its shadowed surface in this view."""
        cp = er.cp
        lv = np.zeros((self.ngroup, 2))
        if not M["n"]:
            lv[:] = 1.0, 0.6
            self.levels = lv
            return
        w = cp.asarray([0.2126, 0.7152, 0.0722], dtype=cp.float32)
        ya, yr = M["alb"] @ w, M["rgb"] @ w
        ok = ya > 0.02
        f = cp.asnumpy(cp.where(ok, yr / cp.maximum(ya, 1e-6), 0))
        ok, g, lit = cp.asnumpy(ok), cp.asnumpy(M["g"]), cp.asnumpy(M["lit"])
        allm = float(np.median(f[ok])) if ok.any() else 1.0
        for i in range(self.ngroup):
            s = ok & (g == i)
            a, b = s & (lit >= LIT_SPLIT), s & (lit < LIT_SPLIT)
            hi = float(np.median(f[a])) if a.sum() > 50 else (float(np.median(f[s])) if s.sum() > 50 else allm)
            lo = float(np.median(f[b])) if b.sum() > 50 else 0.6 * hi
            lv[i] = hi, min(lo, 0.8 * hi)
        side = (self.R.lighting or {}).get("shadow_side")             # 背光面亮度 chosen (model3d.lighting)
        if side is not None:
            lv[:, 1] = float(side) * lv[:, 0]
        self.levels = lv

    def find_levels(self, cam, box=None, cell=None):
        """The two light levels of texture2 from what `cam` (the middle camera) sees of `box` on a grid of `cell` mm
        (default: this picture's own box, on its cells)."""
        R = self.R
        x0, x1, y0, y1 = (float(v) for v in (box or self.box))
        cell = float(cell or self.cell)
        cell *= max(1.0, math.ceil(math.sqrt((x1 - x0) * (y1 - y0) / (cell * cell) / MAX_FINE_PX)))   # a huge picture: coarser
        R.box, R.cell = (x0, x1, y0, y1), cell
        R.W, R.H = max(1, int(round((x1 - x0) / cell))), max(1, int(round((y1 - y0) / cell)))
        try:
            M = self._maps(cam)
            self._set_levels(M)
            # flat3's top: the 99th percentile of texture2 over the whole box (background included)
            t = self._tone(M, "texture2") if M["n"] else None
            top = float(er.cp.percentile(t, 99)) if t is not None else 0.0
            self.flat_top = top if top > 1e-6 else (float(t.max()) if t is not None and float(t.max()) > 1e-6 else 1.0)
            del M, t
        finally:
            self._rows(0, self.H)
        return self.levels

    def _flat3(self, pic):
        """A texture2 picture on the cells cut into white / grey / black (FLAT3) at shares of flat_top."""
        cp = er.cp
        if self.flat_top is None:
            raise RuntimeError("flat3's top was not found (Drawer.find_levels)")
        (a, va), (b, vb), (_, vc) = FLAT3
        return cp.where(pic > a * self.flat_top, va, cp.where(pic > b * self.flat_top, vb, vc)).astype(cp.float32)

    # ---------------------------------------------------------------- pictures
    def draw(self, cam, combos):
        """[(tone, line), ...] -> the view from `cam` in each drawing: (ny, nx) float32 0..1 (on the card)."""
        cp = er.cp
        ss = self.ss
        out = [cp.zeros((self.ny, self.nx), cp.float32) for _ in combos]
        base = {"flat3": "texture2"}                                   # flat3 is texture2 until it is cut on the cells
        old_margin = self.margin
        if any(c[1] == "thick" for c in combos):
            self.margin = self._margin_for([c[1] for c in combos])
        try:
            for r0, r1, a, b in self._strips():
                self._rows(a, b)
                M = self._maps(cam)
                if not M["n"]:
                    continue
                tones = {base.get(t, t): self._tone(M, base.get(t, t)) for t in {c[0] for c in combos}}
                lines = {ln: self._lines(M, LINES[ln]) for ln in {c[1] for c in combos}}
                for o, (t, ln) in zip(out, combos):
                    pic = cp.where(lines[ln], 0.0, tones[base.get(t, t)])[r0 - a:r1 - a]
                    o[r0 // ss:r1 // ss] = pic.reshape((r1 - r0) // ss, ss, self.nx, ss).mean(axis=(1, 3))
                del M, tones, lines, pic
                cp.get_default_memory_pool().free_all_blocks()
        finally:
            self._rows(0, self.H)
            self.margin = old_margin
        return [self._flat3(o) if t == "flat3" else o for o, (t, _) in zip(out, combos)]

    def realistic(self, cam):
        """The view from `cam` as the renderer gives it, on the cells: (ny, nx) float32 luminance (on the card)."""
        R = self.R
        R.box, R.cell, R.W, R.H = self.box, self.cell, self.nx, self.ny
        try:
            return R.view_luma(cam)
        finally:
            self._rows(0, self.H)


def frame_box(nm, mapping):
    """The whole of a model object's frames (its views as imported, before any crop) as a design-frame box, and the
    size of one of its pixels there (mm): where the two light levels are found, so that they do not change with the
    crop or the size of the picture."""
    fr = nm["framing"]
    W, H = fr["size_px"]
    mpp, k = fr["m_per_px"], mapping.k
    x0, y1 = mapping.at[0] + k * fr["u0"], mapping.at[1] + k * fr["v1"]
    cell = k * mpp * max(1.0, max(W, H) / LEVELS_PX)
    return (x0, x0 + k * mpp * W, y1 - k * mpp * H, y1), cell
