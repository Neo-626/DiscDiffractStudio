"""What the window lays over the disc while 管住纠错字节 is on: where the solved rows go (holo.rows.plan for the
pictures where they are now), and where PO rows stay as the recorder makes them.

The solved rows carry random-looking bytes, like the PO rows they replace: blue, as dense as they are on the disc
(about one sync frame in thirteen, everywhere in the background). Around every picture they keep 1 mm away (a clear
ring). Red, as strong as their share there: PO rows that could not be steered (a stretch of track too full of
pictures: move them apart, or make them smaller). Only the pictures' boxes are needed: nothing is built, it takes a
few seconds for the whole disc."""
import time

import numpy as np

from . import rows

EXTENT_MM = 60.0                 # the picture covers -60 .. 60 mm in both directions, row 0 at the top
BLUE = (40, 150, 255)
RED = (230, 40, 30)


def boxes_of(project):
    """The canvas boxes of the project's objects (an object that cannot be placed is left out)."""
    from ..presets import Place, ProjectError
    out = []
    for k in range(len(project.objects)):
        try:
            out.append(Place(project.resolved(k)).bounds())
        except (ProjectError, KeyError, TypeError, ValueError):
            continue
    return out


def raster(X, Y, px):
    """Counts of points per pixel of the px x px picture of the disc."""
    step = 2 * EXTENT_MM / px
    i = np.floor((X + EXTENT_MM) / step).astype(np.int64)
    j = np.floor((EXTENT_MM - Y) / step).astype(np.int64)
    ok = (i >= 0) & (i < px) & (j >= 0) & (j < px)
    return np.bincount(j[ok] * px + i[ok], minlength=px * px).reshape(px, px)


def picture(project, px=600):
    """{"png": base64 RGBA, "extent_mm", "stats", "hint", "seconds"}."""
    import base64
    from ..geometry import Spiral
    from ..project import calibration
    from ..server import _png
    t0 = time.time()
    preset = calibration(project)[0]
    spiral = Spiral(preset)
    boxes = boxes_of(project)
    pl = rows.plan(boxes, preset, spiral, preset.total_sectors // 16 * 16)
    solved, lost = rows.row_frames(pl)
    rgba = np.zeros((px, px, 4), dtype=np.uint8)
    c = raster(*rows.frame_xy(solved, spiral), px)
    full = np.percentile(c[c > 0], 90) if (c > 0).any() else 1.0
    a = np.clip(c / max(full, 1.0), 0.0, 1.0) * 120
    rgba[..., :3] = BLUE
    rgba[..., 3] = a.astype(np.uint8)
    if lost.size:
        # red as strong as the share of the PO rows lying there that stay as the recorder makes them
        n_blocks = pl["m"].shape[0]
        po = (np.arange(n_blocks, dtype=np.int64)[:, None] * rows.FRAMES_PER_BLOCK
              + np.arange(rows.NPO)[None, :] * 26 + 24).reshape(-1)
        every = raster(*rows.frame_xy(np.concatenate([po, po + 1]), spiral), px)
        share = raster(*rows.frame_xy(lost, spiral), px) / np.maximum(every, 1)
        red = share > 0
        a_red = np.clip(share, 0.0, 1.0) * 120                  # the pictures stay visible under it
        rgba[red, :3] = RED
        rgba[red, 3] = np.maximum(a_red[red], 30).astype(np.uint8)
    st = pl["stats"]
    if st["po_rows_not_steered"]:
        lr, _ = spiral.locate(lost.astype(np.float64) * 1488 * preset.channel_bit_nm * 1e-6)
        share = 1.0 - st["po_rows_not_steered"] / max(1, st["blocks"] * 2 * rows.NPO)
        hint = (f"管住了 {100 * share:.0f}% 的纠错字节，{st['po_rows_not_steered']} 行管不住，是半径 {lr.min():.1f} 到 {lr.max():.1f} mm 的红点："
                "每一段约 82 mm 长的轨道里，要有约十二分之一落在离图 0.2 mm 以外，那一圈图之间的空隙不够。"
                "把图挪开一点留出空隙，或缩小一点。")
    elif st["rows_0.2_to_1_mm_from_a_picture"]:
        hint = (f"有 {st['rows_0.2_to_1_mm_from_a_picture']} 行解出来的字节离图只有 0.2 到 1 mm，那一圈图比较满；"
                "其余都在 1 mm 以外。")
    else:
        hint = "解出来的字节全部离图 1 mm 以上，是蓝色的；所有纠错字节都管住了。"
    return {"png": base64.b64encode(_png(rgba)).decode("ascii"), "extent_mm": EXTENT_MM, "px": int(px), "stats": st,
            "hint": hint, "seconds": round(time.time() - t0, 2)}
