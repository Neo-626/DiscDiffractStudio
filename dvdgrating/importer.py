"""Import: from source material (pictures, a folder of frames, a GIF, a video, a .npy stack) to an object of
a project.

  probe(source)             what it is and how many frames it has
  pick_frames(...)          a number of frames evenly spread over a range, both ends included
  extract(...)              write chosen frames of a GIF / video / stack as PNG files (pictures are used as they are)
  thumbnails(...)           small pictures of frames spread over the source, for a frame strip
  auto_converge(...)        convergence shifts that keep a horizontal band of the scene on the disc surface
  import_object(...)        all of it: a project object for a preset

Frames of a video or GIF are written out once, next to the project, and the project names those files: a
build then reads plain pictures, and the layout file records their checksums.

Video needs the package imageio-ffmpeg (it brings its own ffmpeg); everything else needs only Pillow.
"""
import glob
import json
import os
import re

import numpy as np

from . import frames
from .presets import ANIMATION_STEPS, MAX_FRAMES, ProjectError

# a JSON file where what probe() found out about videos is kept between runs, by path, size and time (counting a
# video's frames decodes all of it, seconds for a long one); None keeps nothing. The desktop program sets it.
PROBE_CACHE = None
_kept = None

IMAGE_EXT = (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif")
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".wmv", ".mpg", ".mpeg", ".flv")
MODEL_EXT = (".glb", ".gltf", ".vrm")
BAND = (8 / 240, 60 / 240)             # rows of the frame (as fractions of its height) that auto_converge keeps still
# the parts of a picture an automatic convergence can keep on the disc surface: converge "auto" is "top",
# "auto:middle", "auto:bottom", "auto:whole" the others (what lies on the surface is what stays sharpest)
REGIONS = {"top": BAND, "middle": (0.35, 0.65), "bottom": (0.70, 0.95), "whole": (0.05, 0.95)}
WIDE_REACH = 60                        # pixels (of 240) looked over for the regions other than the top: 6 mm of 24
FRAMES_FOR = {"stereo": 2, "flip": 2, "colorflip": 2, "single": 1, "color": 6, "animation": 8}


def _natural(text):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", text)]


def _ffmpeg():
    try:
        import imageio_ffmpeg
    except ImportError:
        raise ProjectError("reading video needs the package imageio-ffmpeg (pip install imageio-ffmpeg)") from None
    return imageio_ffmpeg


def _files_of(source):
    """Picture files of a folder, a pattern or a list, sorted the natural way; None if `source` is none of these."""
    if isinstance(source, (list, tuple)):
        return [str(s) for s in source]
    if os.path.isdir(source):
        found = [os.path.join(source, n) for n in os.listdir(source) if n.lower().endswith(IMAGE_EXT)]
    elif any(c in source for c in "*?["):
        found = [p for p in glob.glob(source) if p.lower().endswith(IMAGE_EXT)]
    else:
        return None
    return sorted(found, key=lambda p: _natural(os.path.basename(p)))


def _mpo_pair(im):
    """Are the pictures of an MPO file (a JPEG holding several) frames of one scene, as a 3-D camera's left and right
    pictures are (all the same size)? A camera's preview picture inside its JPEG is smaller."""
    sizes = set()
    try:
        for k in range(im.n_frames):
            im.seek(k)
            sizes.add(im.size)
    except (EOFError, OSError):
        return False
    finally:
        im.seek(0)
    return len(sizes) == 1


def probe(source):
    """{"kind": "image" | "sequence" | "animation" | "video" | "stack", "frames": n, "size": (w, h), ...}.
    A sequence also has "files"; a video "fps" and "seconds"."""
    from PIL import Image
    files = _files_of(source)
    if files is not None:
        if not files:
            raise ProjectError(f"no pictures in {source!r}")
        with Image.open(files[0]) as im:
            size = im.size
        return {"kind": "sequence" if len(files) > 1 else "image", "frames": len(files), "size": size, "files": files}
    if not os.path.exists(source):
        raise ProjectError(f"{source!r} is not there")
    ext = os.path.splitext(source)[1].lower()
    if ext == ".npy":
        a = np.load(source, mmap_mode="r")
        if a.ndim == 2:
            return {"kind": "image", "frames": 1, "size": (a.shape[1], a.shape[0]), "files": [source]}
        if a.ndim not in (3, 4):
            raise ProjectError(f"{source}: a stack of frames is expected, got an array of shape {a.shape}")
        return {"kind": "stack", "frames": int(a.shape[0]), "size": (a.shape[2], a.shape[1])}
    if ext in VIDEO_EXT:
        return _video_info(source)
    if ext in MODEL_EXT:                                   # a 3D model (dvdgrating.model3d): one "frame", its own window
        from .model3d.scene import ModelError, open_model
        try:
            m = open_model(source)
        except ModelError as e:
            raise ProjectError(str(e)) from None
        return {"kind": "model", "frames": 1, "size": (1, 1), "triangles": int(len(m.pos)),
                "animations": len(m.animations)}
    try:
        with Image.open(source) as im:
            n = getattr(im, "n_frames", 1)
            if n > 1 and im.format == "MPO" and not _mpo_pair(im):
                # a camera's JPEG with a smaller preview picture inside (Sony, ...): one photograph, not two frames
                # (otherwise the photo and its preview would be taken as a stereo pair)
                n = 1
            return {"kind": "animation" if n > 1 else "image", "frames": int(n), "size": im.size,
                    **({"files": [source]} if n == 1 else {})}
    except OSError:
        raise ProjectError(f"{source}: not a picture, an animation, a video or a .npy stack this program can read") from None


def _video_info(source):
    global _kept
    key = None
    if PROBE_CACHE:
        st = os.stat(source)
        key = f"{os.path.abspath(source)}|{st.st_size}|{st.st_mtime_ns}"
        if _kept is None:
            try:
                with open(PROBE_CACHE, encoding="utf-8") as f:
                    _kept = dict(json.load(f))
            except (OSError, ValueError, TypeError):
                _kept = {}
        if key in _kept:
            return {**_kept[key], "size": tuple(_kept[key]["size"])}
    ff = _ffmpeg()
    reader = ff.read_frames(source)
    meta = next(reader)
    reader.close()
    n, seconds = ff.count_frames_and_secs(source)
    info = {"kind": "video", "frames": int(n), "size": tuple(meta["size"]), "fps": float(meta["fps"]), "seconds": float(seconds)}
    if key is not None:
        _kept[key] = {**info, "size": list(info["size"])}
        try:
            tmp = f"{PROBE_CACHE}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(_kept, f, ensure_ascii=False)
            os.replace(tmp, PROBE_CACHE)
        except OSError:                                    # not kept: counted again next time, the same
            pass
    return info


def pick_frames(n_frames, count, first=0, last=None):
    """`count` frame numbers evenly spread from `first` to `last` (default: the last frame), both included.
    first may be larger than last: the frames then run backwards."""
    last = n_frames - 1 if last is None else last
    if not (0 <= first < n_frames and 0 <= last < n_frames):
        raise ProjectError(f"frames {first} to {last}: the source has frames 0 to {n_frames - 1}")
    if count < 1:
        raise ProjectError("at least one frame is needed")
    if count == 1:
        return [int(round((first + last) / 2))]
    span = abs(last - first)
    if span + 1 < count:
        raise ProjectError(f"{count} frames are wanted, the range {first} to {last} has only {span + 1}")
    step = 1 if last >= first else -1
    return [first + step * int(round(k * span / (count - 1))) for k in range(count)]


def _stack_frame(path, index, flip_vertical):
    a = np.load(path, mmap_mode="r")
    f = np.asarray(a[index] if a.ndim > 2 else a)
    if np.issubdtype(f.dtype, np.integer):
        f = f.astype(np.float64) / np.iinfo(f.dtype).max
    f = np.clip(np.asarray(f, dtype=np.float64), 0.0, 1.0)
    return f[::-1] if flip_vertical else f


def _video_frames(path, indices, fps, size=None):
    """Frames of a video as (h, w, 3) uint8 arrays: one seek per frame."""
    ff = _ffmpeg()
    out = []
    for i in indices:
        t = max(0.0, (i - 0.5) / fps)                      # the first frame at or after this time is frame i
        scale = ["-vf", f"scale={size[0]}:{size[1]}"] if size else []
        reader = ff.read_frames(path, input_params=["-ss", f"{t:.6f}"], output_params=["-frames:v", "1"] + scale)
        meta = next(reader)
        w, h = meta["size"]
        try:
            data = next(reader)
        except StopIteration:
            raise ProjectError(f"{os.path.basename(path)}: frame {i} could not be read") from None
        finally:
            reader.close()
        out.append(np.frombuffer(data, dtype=np.uint8).reshape(h, w, 3).copy())
    return out


def video_strip(path, size, step=1, limit=None):
    """Every `step`-th frame of a video, read in one pass (one seek per frame is far slower), scaled to `size`
    (w, h) while decoding: [(frame number, (h, w, 3) uint8)].
    For the window's frame picker; the frames a project takes are still read by _video_frames."""
    ff = _ffmpeg()
    reader = ff.read_frames(path, output_params=["-vf", f"scale={size[0]}:{size[1]}"])
    out = []
    try:
        meta = next(reader)
        w, h = meta["size"]
        for k, data in enumerate(reader):
            if limit is not None and k >= limit:
                break
            if k % step == 0:
                out.append((k, np.frombuffer(data, dtype=np.uint8).reshape(h, w, 3).copy()))
    finally:
        reader.close()
    return out


def check_pick(pick, n_frames, preset=None):
    """Frame numbers chosen by hand (in the order they are to be used), checked: whole numbers within the
    source, as many as the preset takes. Returns them as a list of ints; ProjectError in plain words otherwise."""
    try:
        picks = [int(v) for v in pick]
        if any(isinstance(v, bool) or float(v) != int(v) for v in pick):
            raise ValueError
    except (TypeError, ValueError):
        raise ProjectError("自选的帧要是一组帧号（整数）。") from None
    if not picks:
        raise ProjectError("至少要选 1 帧。")
    bad = [v for v in picks if not 0 <= v < n_frames]
    if bad:
        raise ProjectError(f"第 {bad[0]} 帧不在素材里：素材有第 0 到第 {n_frames - 1} 帧。")
    # 彩色: 6, 9 with the wide carrier range, 2 colour pictures: which of them depends on the object (server checks it)
    # 黑白动画: 2 to MAX_FRAMES
    need = {"stereo": (2,), "flip": (2,), "colorflip": (2,), "single": (1,), "animation": tuple(range(2, MAX_FRAMES + 1))}.get(preset)
    if need is not None and len(picks) not in need:
        names = {"stereo": "立体", "flip": "黑白两帧切换", "colorflip": "彩色两帧切换", "single": "单张图", "color": "彩色动画", "animation": "黑白动画"}
        want = "、".join(str(v) for v in need) if len(need) < 4 else f"{need[0]} 到 {need[-1]}"
        raise ProjectError(f"{names[preset]}要 {want} 帧，选了 {len(picks)} 帧。")
    return picks


def _animation_frame(path, index):
    from PIL import Image
    with Image.open(path) as im:
        im.seek(index)
        rgba = im.convert("RGBA")
        return Image.alpha_composite(Image.new("RGBA", rgba.size, (0, 0, 0, 255)), rgba).convert("RGB")


def _is_stack(source, info):
    return info["kind"] == "stack" or (isinstance(source, str) and source.lower().endswith(".npy"))


def _is_pictures(source, info):
    return info["kind"] in ("image", "sequence") and not _is_stack(source, info)


TURNS = (0, 90, 180, 270)      # degrees clockwise that make a source's frames upright (a phone's portrait recording
                               # is often stored lying on its side: 90)


def _turn_of(turn):
    t = int(turn or 0) % 360
    if t not in TURNS:
        raise ProjectError(f"turn {turn!r}: 0, 90, 180 or 270 (degrees clockwise)")
    return t


def frame_images(source, indices, info=None, flip_vertical=False, size=None, depth=16, turn=0):
    """The chosen frames as Pillow images: grey for a stack (16 or 8 bits), RGB otherwise.
    size: (w, h) that a video's frames are scaled to while they are read. turn: degrees clockwise, after the flip."""
    from PIL import Image
    info = info or probe(source)
    turn = _turn_of(turn)
    if _is_stack(source, info):
        scale, kind = (65535, np.uint16) if depth == 16 else (255, np.uint8)
        out = [Image.fromarray((_stack_frame(source, i, flip_vertical) * scale + 0.5).astype(kind)) for i in indices]
        return [im.rotate(-turn, expand=True) for im in out] if turn else out
    if info["kind"] == "video":
        out = [Image.fromarray(a) for a in _video_frames(source, indices, info["fps"], size)]
    elif info["kind"] == "animation":
        out = [_animation_frame(source, i) for i in indices]
    else:
        out = [frames.open_rgb(info["files"][i]) for i in indices]
    if flip_vertical:
        out = [im.transpose(Image.FLIP_TOP_BOTTOM) for im in out]
    return [im.rotate(-turn, expand=True) for im in out] if turn else out


def extract(source, indices, out_dir, prefix="frame", flip_vertical=False, depth=16, info=None, turn=0):
    """Write frames of a GIF, a video or a stack as PNG files into out_dir; returns their paths, in the order
    of `indices`. Pictures and sequences of pictures are not copied: their own paths are returned, unless they
    have to be turned (turn: degrees clockwise), when turned copies are written. Turned frames get their own
    names (frame_r90_0012.png), so that the same source can be used turned and not.
    depth: bits of the grey PNGs written from a stack of floats, 16 or 8."""
    info = info or probe(source)
    turn = _turn_of(turn)
    if _is_pictures(source, info):
        if flip_vertical:
            raise ProjectError("flip_vertical is for stacks, GIFs and videos; flip a picture in a picture editor")
        if not turn:
            return [info["files"][i] for i in indices]
    os.makedirs(out_dir, exist_ok=True)
    stem = f"{prefix}_r{turn}" if turn else prefix
    paths = []
    for i, im in zip(indices, frame_images(source, indices, info, flip_vertical, depth=depth, turn=turn)):
        paths.append(os.path.join(out_dir, f"{stem}_{i:04d}.png"))
        im.save(paths[-1])
    return paths


def thumbnails(source, count=12, height=96, first=0, last=None, info=None, flip_vertical=False, turn=0):
    """[(frame number, small RGB picture), ...] spread over the source, for a strip to choose frames from."""
    from PIL import Image
    info = info or probe(source)
    end = info["frames"] - 1 if last is None else last
    indices = pick_frames(info["frames"], min(count, abs(end - first) + 1), first, end)
    w, h = info["size"]
    if _turn_of(turn) in (90, 270):
        w, h = h, w
    size = (max(2, int(round(w * height / h / 2)) * 2), height)
    read = None if _turn_of(turn) in (90, 270) else size     # a video is read at the size it is shown, upright
    out = []
    for i, im in zip(indices, frame_images(source, indices, info, flip_vertical, read, depth=8, turn=turn)):
        out.append((i, im.convert("RGB").resize(size, Image.BILINEAR) if im.size != size else im.convert("RGB")))
    return out


def band_shift(a, b, rows, reach):
    """Horizontal shift (pixels) of picture b relative to a within a band of rows, by cross-correlation of the
    column profiles; a and b are (h, w, 3) arrays, reach the largest shift looked for."""
    pa, pb = a[rows].mean((0, 2)), b[rows].mean((0, 2))
    pa, pb = pa - pa.mean(), pb - pb.mean()
    lags = np.arange(-reach, reach + 1)
    return int(lags[int(np.argmax([np.sum(pa[reach:-reach] * np.roll(pb, -l)[reach:-reach]) for l in lags]))])


def first_and_last(specs, size_mm, crop=None, w=240):
    """The first and the last frame as small linear RGB arrays (w wide, in the shape of the object), the way
    auto_converge looks at them."""
    from PIL import Image
    h = max(8, int(round(w * size_mm[1] / size_mm[0])))
    small = []
    for spec in (specs[0], specs[-1]):
        im = frames.open_rgb(spec)
        box = frames.crop_box(im.size, crop, w / h)
        if box != (0, 0) + im.size:
            im = im.crop(box)
        small.append(frames.srgb_to_linear(np.asarray(im.resize((w, h), Image.LANCZOS), dtype=np.float64) / 255.0))
    return small


def band_travel(small, band, size_mm, reach=None):
    """How far what is in a horizontal band (fractions of the height) moves from the first of two small pictures
    to the second: (mm, True if the search ran into its limit `reach`, in pixels; default a sixth of the width)."""
    h, w = small[0].shape[:2]
    rows = slice(int(round(band[0] * h)), max(int(round(band[1] * h)), int(round(band[0] * h)) + 1))
    reach = w // 6 if reach is None else reach
    found = band_shift(small[0], small[1], rows, reach)
    return found * (size_mm[0] / w), abs(found) >= reach


def auto_region(converge):
    """The region of an automatic convergence: "auto" -> "top", "auto:middle" -> "middle", ...; None when
    `converge` does not ask for an automatic one."""
    if not isinstance(converge, str) or not converge.startswith("auto"):
        return None
    region = "top" if converge == "auto" else converge[5:] if converge.startswith("auto:") else ""
    if region not in REGIONS:
        raise ProjectError(f"converge {converge!r}: auto, or auto: followed by one of " + ", ".join(REGIONS))
    return region


def auto_converge(specs, size_mm, band=BAND, crop=None, reach=None):
    """Shifts in mm, one per frame, that keep what is in a horizontal band of the frames (default: the top of a
    head) on the disc surface: the travel of that band between the first and the last frame is measured (on a
    grid 240 wide) and shared out evenly over the frames. Returns (shifts, travel in mm).
    reach: the largest travel looked for, in pixels of that grid (default 40, a sixth of the width)."""
    if len(specs) < 2:
        return None, 0.0
    w = 240
    travel, at_limit = band_travel(first_and_last(specs, size_mm, crop, w), band, size_mm, reach)
    if at_limit:
        raise ProjectError(f"automatic convergence: the band moves more than {abs(travel):.1f} mm between the first and "
                           "the last frame, further than is looked for; give the shift per frame by hand")
    n = len(specs)
    return [-travel * k / (n - 1) for k in range(n)], travel


def relative(path, base):
    """A path as a project file in `base` would write it: relative with forward slashes where it can be."""
    path, index = frames.split_spec(path)
    try:
        rel = os.path.relpath(path, base).replace("\\", "/")
    except ValueError:                                     # another drive
        rel = os.path.abspath(path)
    return rel if index is None else f"{rel}[{index}]"


def import_object(source, preset, base, slot=12, count=None, first=0, last=None, assets=None, name=None,
                  flip_vertical=False, depth=16, crop=None, converge=None, mask_edges=None, sampling=None,
                  tint=None, size_mm=(24.0, 24.0), turn=0, pick=None, own_colour=True):
    """A project object made from `source` (a picture, a list / folder / pattern of pictures, a GIF, a video, a
    .npy stack) for a preset.

    base: the folder of the project file (paths in the object are written relative to it).
    count, first, last: how many frames to take and from which range (default: what the preset wants, over
    the whole source). assets: folder for frames written out of a GIF / video / stack (default:
    <base>/assets/<the source's name>). converge: None, a number of mm per frame, "auto" (the top of the
    picture stays on the disc surface) or "auto:middle" / "auto:bottom" / "auto:whole" (see REGIONS).
    tint: {"mask": picture, "view": n, "color": ...} as in a project file; the mask path is made relative.
    pick: frame numbers chosen by hand, in order (instead of count, first and last).
    own_colour: without a tint, a frame that is grey but for a coloured part is tinted there (own_colour_tint)."""
    info = probe(source)
    if pick:
        indices = check_pick(pick, info["frames"], preset)
    else:
        want = count or (min(info["frames"], FRAMES_FOR.get(preset, 1)) if preset != "animation"
                         else max(n for n in ANIMATION_STEPS if n <= max(2, info["frames"])))
        indices = pick_frames(info["frames"], want, first, last)
    stem = os.path.splitext(os.path.basename(str(source[0] if isinstance(source, (list, tuple)) else source).rstrip("\\/")))[0]
    files = extract(source, indices, assets or os.path.join(base, "assets", stem), "frame", flip_vertical, depth, info, turn)
    rel = [relative(p, base) for p in files]
    obj = {"slot": slot, "preset": preset}
    if name:
        obj["name"] = name
    if preset == "stereo":
        if len(rel) != 2:
            raise ProjectError("stereo takes two frames: the left eye's and the right eye's")
        obj["left"], obj["right"] = rel
    elif preset in ("flip", "colorflip"):
        if len(rel) != 2:
            raise ProjectError(f"{preset} takes two frames")
        obj["a"], obj["b"] = rel
    elif preset == "single":
        obj["image"] = rel[0]
    elif preset in ("animation", "color"):
        obj["frames"] = rel
    else:
        raise ProjectError(f"preset {preset!r} takes no material")
    if tuple(size_mm) != (24.0, 24.0):
        obj["size_mm"] = [float(v) for v in size_mm]
    if sampling:
        obj["sampling"] = sampling
    if crop is not None:
        obj["crop"] = [float(v) for v in crop]
    region = auto_region(converge)
    if region:
        # the top band as usual; the other regions lie further from a head's axis and move further: look further
        too_far = False
        try:
            shifts, travel = auto_converge(files, size_mm, REGIONS[region], crop=crop, reach=None if region == "top" else WIDE_REACH)
        except ProjectError:
            # the band moves further than is looked for: the frames are taken all the same, without a shift (rather
            # than failing); the object says why
            shifts, travel, too_far = [0.0] * len(files), 0.0, True
        if shifts is not None:
            if too_far:
                obj["converge"] = {"mm_per_frame": 0.0, "auto": {"band": list(REGIONS[region]), "travel_mm": 0.0, "too_far": True}}
            elif travel:
                obj["converge"] = {"shift_mm": shifts, "auto": {"band": list(REGIONS[region]), "travel_mm": travel}}
            else:
                # nothing to shift: the frames line up best as they are. The object stays automatic (a step of 0 is no
                # convergence to the build), so that the choice is still shown and measured again later
                obj["converge"] = {"mm_per_frame": 0.0, "auto": {"band": list(REGIONS[region]), "travel_mm": 0.0}}
            if region != "top":
                obj["converge"]["auto"]["region"] = region
    elif converge:
        obj["converge"] = converge if isinstance(converge, dict) else {"mm_per_frame": float(converge)}
    if mask_edges is not None:
        obj["mask_edges"] = bool(mask_edges)
    if tint:
        obj["tint"] = {**tint, "mask": relative(tint["mask"], base)}
    elif own_colour:
        found = own_colour_tint(files, preset)
        if found:
            obj["tint"] = found
    return obj


OWN_COLOUR_PRESETS = ("flip", "animation")    # two frames: the second one's view (0xB9) can be tinted
# Only the second view can: its carrier 0xB9 has its red and blue carriers at 12.02T and 8.92T, inside the usable
# 8T .. 17.24T; the first view's 0x92 (also a single picture's) would need 18.03T for red.
TINTABLE = 1


def coloured_frames(files):
    """[(frame number, share coloured)] of the frames that are grey with a little colour in them
    (frames.local_colour)."""
    out = []
    for k, f in enumerate(files):
        try:
            share = frames.local_colour(f)
        except (OSError, ValueError):
            share = None
        if share:
            out.append((k, share))
    return out


def own_colour_tint(files, preset):
    """The tint of a material that brings its own colour ("素材自带颜色"): when the second frame of a
    flip or a two-frame animation is grey but for a coloured part, that part is tinted in its own colours,
    {"view": 2, "color": "from_image", "auto": true} (no mask: presets._tint takes it from the picture). A coloured
    first frame or single picture cannot be (TINTABLE); engine.own_colour_notice says so. None when nothing is."""
    if preset not in OWN_COLOUR_PRESETS or len(files) != 2:
        return None
    if TINTABLE not in dict(coloured_frames(files)):
        return None
    return {"view": TINTABLE + 1, "color": "from_image", "auto": True}
