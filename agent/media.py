"""Media tools (Pillar 4): photo info/EXIF, non-destructive edits, batch format conversion and
photo stacking (mean / median / lighten / darken, with optional alignment).

Uses Pillow (permissive HPND licence; see CREDITS.md) when it is installed, otherwise every image
operation raises `MediaUnavailable` with a one-line install hint — we never silently do nothing. Edits
always write a NEW file and never touch the original (the user's rule: keep the original, even if bigger).

The request validator `normalize_ops` is pure (no Pillow, no I/O) so the API contract is unit-tested
regardless of whether Pillow is present on the test host.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any

SUPPORTED_OUT = ("jpeg", "png", "webp", "bmp", "gif", "tiff")
_EXT = {"jpeg": ".jpg", "png": ".png", "webp": ".webp", "bmp": ".bmp", "gif": ".gif", "tiff": ".tiff"}


class MediaUnavailable(Exception):
    pass


def available() -> bool:
    try:
        import PIL  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def _require() -> None:
    if not available():
        raise MediaUnavailable("photo editing needs Pillow — run: pip install Pillow")
    try:  # HEIC/HEIF (phone photos) when pillow-heif is installed
        import pillow_heif  # type: ignore
        pillow_heif.register_heif_opener()
    except Exception:  # noqa: BLE001
        pass


FILTERS = ("none", "bw", "sepia", "vivid", "invert", "auto")


def _num(ops: dict[str, Any], key: str, lo: float, hi: float, what: str, cast: Any = float) -> Any:
    v = cast(ops[key])
    if not lo <= v <= hi:
        raise ValueError(f"{key} must be {what}")
    return v


def normalize_ops(ops: dict[str, Any]) -> dict[str, Any]:
    """Validate and clean an edit request. Pure — safe to call without Pillow.

    Everything is optional; the editor applies them in this order:
      rotate (0/90/180/270, clockwise), flip ("h", "v", "hv"),
      crop {x, y, w, h} as fractions 0–1 of the picture,
      size: width / height in pixels (one of them keeps the proportions; both = exactly that, or
            fitted inside it with "fit": true), scale (1–400 %), max_dim (longest side),
      colour: exposure (-3…3 EV), brightness / contrast / saturation / sharpness (0–4, 1 = as is),
              warmth (-1…1), hue (-180…180 degrees), filter (bw, sepia, vivid, invert, auto),
              blur (0–50 px),
      output: format (jpeg, png, webp, bmp, gif, tiff), quality (1–100), strip_meta (drop EXIF/GPS)."""
    out: dict[str, Any] = {}
    if "format" in ops and ops["format"] not in (None, "", "same"):
        fmt = str(ops["format"]).lower().lstrip(".")
        fmt = {"jpg": "jpeg", "tif": "tiff"}.get(fmt, fmt)
        if fmt not in SUPPORTED_OUT:
            raise ValueError(f"unsupported format: {ops['format']}")
        out["format"] = fmt
    if ops.get("max_dim") is not None:
        out["max_dim"] = _num(ops, "max_dim", 16, 20000, "16–20000", int)
    for k in ("width", "height"):
        if ops.get(k) not in (None, 0, ""):
            out[k] = _num(ops, k, 16, 20000, "16–20000 pixels", int)
    if ops.get("fit"):
        out["fit"] = True
    if ops.get("scale") not in (None, 100):
        out["scale"] = _num(ops, "scale", 1, 400, "1–400 %")
    if ops.get("quality") is not None:
        out["quality"] = _num(ops, "quality", 1, 100, "1–100", int)
    if ops.get("rotate") is not None:
        r = int(ops["rotate"]) % 360
        if r not in (0, 90, 180, 270):
            raise ValueError("rotate must be 0, 90, 180 or 270")
        if r:
            out["rotate"] = r
    if ops.get("flip"):
        f = str(ops["flip"]).lower()
        if f not in ("h", "v", "hv", "vh"):
            raise ValueError("flip must be h, v or hv")
        out["flip"] = "hv" if f == "vh" else f
    if ops.get("crop"):
        c = ops["crop"]
        try:
            x, y, w, h = (float(c[k]) for k in ("x", "y", "w", "h"))
        except (KeyError, TypeError, ValueError):
            raise ValueError("crop needs x, y, w, h (fractions 0–1)") from None
        if not (0 <= x < 1 and 0 <= y < 1 and 0.01 <= w <= 1 and 0.01 <= h <= 1
                and x + w <= 1.0001 and y + h <= 1.0001):
            raise ValueError("crop must stay inside the picture (fractions 0–1)")
        if (x, y, w, h) != (0, 0, 1, 1):
            out["crop"] = {"x": x, "y": y, "w": w, "h": h}
    for k in ("brightness", "contrast", "saturation", "sharpness"):
        if ops.get(k) is not None and float(ops[k]) != 1.0:
            out[k] = _num(ops, k, 0.0, 4.0, "0.0–4.0 (1.0 = unchanged)")
    for k, lo, hi in (("exposure", -3, 3), ("warmth", -1, 1), ("hue", -180, 180), ("blur", 0, 50)):
        if ops.get(k) not in (None, 0):
            out[k] = _num(ops, k, lo, hi, f"{lo}–{hi}")
    if ops.get("filter") not in (None, "", "none"):
        f = str(ops["filter"]).lower()
        if f not in FILTERS:
            raise ValueError(f"filter must be one of {', '.join(FILTERS)}")
        out["filter"] = f
    if ops.get("strip_meta"):
        out["strip_meta"] = True
    return out


def info(path: str) -> dict[str, Any]:
    """Dimensions, format and EXIF (date, camera, GPS, exposure…) for one image."""
    _require()
    from PIL import ExifTags, Image, ImageOps
    with Image.open(path) as im:
        exif_raw = {}
        try:
            raw = im.getexif()
            exif_raw = {ExifTags.TAGS.get(k, str(k)): str(v) for k, v in raw.items()}
        except Exception:  # noqa: BLE001
            pass
        upright = ImageOps.exif_transpose(im) if im.getexif().get(0x0112, 1) != 1 else im
        return {"width": upright.width, "height": upright.height, "format": (im.format or "").lower(),
                "mode": im.mode, "bytes": Path(path).stat().st_size, "exif": exif_raw}


def _colour(im: Any, clean: dict[str, Any]) -> Any:
    """Colour work on an RGB or L picture."""
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps

    if "exposure" in clean:
        f = 2.0 ** clean["exposure"]
        im = im.point(lambda v: min(255, int(v * f + 0.5)))
    for attr, cls in (("brightness", ImageEnhance.Brightness), ("contrast", ImageEnhance.Contrast),
                      ("saturation", ImageEnhance.Color)):
        if attr in clean:
            im = cls(im).enhance(clean[attr])
    if "warmth" in clean and im.mode == "RGB":
        w = clean["warmth"] * 0.25
        r, g, b = im.split()
        im = Image.merge("RGB", (r.point(lambda v: min(255, int(v * (1 + w)))), g,
                                 b.point(lambda v: min(255, int(v * (1 - w))))))
    if "hue" in clean and im.mode == "RGB":
        shift = int(round(clean["hue"] / 360 * 256))
        h, s_, v = im.convert("HSV").split()
        im = Image.merge("HSV", (h.point(lambda x: (x + shift) % 256), s_, v)).convert("RGB")
    f = clean.get("filter")
    if f == "bw":
        im = ImageOps.grayscale(im)
    elif f == "sepia":
        im = ImageOps.colorize(ImageOps.grayscale(im), black="#1e1408", white="#fff3dc", mid="#a8814f")
    elif f == "vivid":
        im = ImageEnhance.Contrast(ImageEnhance.Color(im).enhance(1.35)).enhance(1.1)
    elif f == "invert":
        im = ImageOps.invert(im)
    elif f == "auto":
        im = ImageOps.autocontrast(im, cutoff=1)
    if "sharpness" in clean:
        im = ImageEnhance.Sharpness(im).enhance(clean["sharpness"])
    if "blur" in clean:
        im = im.filter(ImageFilter.GaussianBlur(clean["blur"]))
    return im


def _out_format(dst: Path, clean: dict[str, Any]) -> str:
    if clean.get("format"):
        return clean["format"]
    from PIL import Image

    fmt = Image.registered_extensions().get(dst.suffix.lower(), "JPEG").lower()
    return fmt if fmt in SUPPORTED_OUT else "jpeg"


def edit_copy(src_path: str, dst_path: str, ops: dict[str, Any]) -> dict[str, Any]:
    """Apply `ops` and write a NEW file at dst_path. The source is never modified."""
    _require()
    clean = normalize_ops(ops)
    from PIL import Image, ImageOps
    src, dst = Path(src_path), Path(dst_path)
    if dst.resolve() == src.resolve():
        raise ValueError("edit must write to a new path (originals are kept)")
    fmt = _out_format(dst, clean)
    with Image.open(src) as im0:
        im0.load()
        icc = im0.info.get("icc_profile")
        im = ImageOps.exif_transpose(im0)  # phone photos: stand them upright first
        exif = im.getexif()
        # ---- geometry
        if clean.get("rotate"):
            im = im.rotate(-clean["rotate"], expand=True)  # clockwise
        if "h" in clean.get("flip", ""):
            im = ImageOps.mirror(im)
        if "v" in clean.get("flip", ""):
            im = ImageOps.flip(im)
        if "crop" in clean:
            c = clean["crop"]
            box = (round(c["x"] * im.width), round(c["y"] * im.height),
                   round((c["x"] + c["w"]) * im.width), round((c["y"] + c["h"]) * im.height))
            im = im.crop(box)
        w, h = im.size
        if "scale" in clean:
            w, h = w * clean["scale"] / 100, h * clean["scale"] / 100
        if "width" in clean or "height" in clean:
            tw, th = clean.get("width"), clean.get("height")
            if tw and th and clean.get("fit"):
                k = min(tw / w, th / h)
                w, h = w * k, h * k
            elif tw and th:
                w, h = tw, th
            elif tw:
                w, h = tw, h * tw / w
            else:
                w, h = w * th / h, th
        if "max_dim" in clean and max(w, h) > clean["max_dim"]:
            k = clean["max_dim"] / max(w, h)
            w, h = w * k, h * k
        size = (max(1, round(w)), max(1, round(h)))
        if size != im.size:
            im = im.resize(size, Image.Resampling.LANCZOS)
        # ---- colour (alpha kept aside)
        alpha = None
        if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
            im = im.convert("RGBA")
            alpha = im.getchannel("A")
            im = im.convert("RGB")
        elif im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        im = _colour(im, clean)
        if alpha is not None:
            if fmt in ("jpeg", "bmp"):  # no transparency there: put it on white
                bg = Image.new(im.mode, im.size, "white")
                bg.paste(im, mask=alpha)
                im = bg
            else:
                im = im.convert("RGBA")
                im.putalpha(alpha)
        # ---- save
        kw: dict[str, Any] = {}
        if fmt in ("jpeg", "webp"):
            q = clean.get("quality", 92)
            kw["quality"] = q
            if fmt == "jpeg":
                kw.update(optimize=True, subsampling=0 if q >= 90 else 2)
        elif fmt == "png":
            kw["optimize"] = True
        if icc and fmt in ("jpeg", "png", "webp", "tiff"):
            kw["icc_profile"] = icc
        if not clean.get("strip_meta") and len(exif) and fmt in ("jpeg", "png", "webp", "tiff"):
            kw["exif"] = exif.tobytes()
        dst.parent.mkdir(parents=True, exist_ok=True)
        im.save(dst, format=fmt.upper(), **kw)
        return {"path": str(dst), "width": im.width, "height": im.height, "bytes": dst.stat().st_size,
                "format": fmt}


def preview(src_path: str, ops: dict[str, Any], size: int = 1024) -> bytes:
    """A small JPEG of what `ops` will make — the editor's live preview. Size and output settings
    are left out (the preview is always small); blur is scaled down with the picture."""
    _require()
    import tempfile

    from PIL import Image, ImageOps
    clean = normalize_ops(ops)
    with Image.open(src_path) as im0:
        full = max(im0.size)            # before draft(), which changes it: blur is scaled by it
        im0.draft("RGB", (size, size))  # JPEG: decode at a reduced size (much faster)
        im = ImageOps.exif_transpose(im0)
        im.thumbnail((size, size))
        k = max(im.size) / max(1, full)
    look = {key: v for key, v in clean.items()
            if key not in ("format", "quality", "width", "height", "scale", "max_dim", "fit", "strip_meta")}
    if "blur" in look:
        look["blur"] = max(0.0, look["blur"] * k)
    with tempfile.TemporaryDirectory() as d:
        src, dst = Path(d) / "in.png", Path(d) / "out.jpg"
        im.save(src, compress_level=1)  # thrown away at once: speed over size
        edit_copy(str(src), str(dst), {**look, "format": "jpeg", "quality": 80, "strip_meta": True})
        return dst.read_bytes()


def default_format(rel: str, ops: dict[str, Any]) -> dict[str, Any]:
    """Phone HEIC/HEIF/AVIF photos are saved as JPEG unless another format is asked for."""
    if not ops.get("format") and PurePosixPath(rel).suffix.lower() in (".heic", ".heif", ".avif", ".dng"):
        return {**ops, "format": "jpeg"}
    return ops


def suggest_name(rel: str, fmt: str | None) -> str:
    """A sensible output name for an edited copy, keeping it next to the original."""
    p = PurePosixPath(rel)  # cloud paths always use "/", even when the agent runs on Windows
    ext = _EXT.get(fmt, p.suffix or ".jpg") if fmt else (p.suffix or ".jpg")
    return str(p.with_name(p.stem + "_edited").with_suffix(ext))


def unique_path(path: Path) -> Path:
    """`path`, or `name_1.ext`, `name_2.ext`… if it already exists (never overwrite anything)."""
    if not path.exists():
        return path
    for i in range(1, 10_000):
        cand = path.with_name(f"{path.stem}_{i}{path.suffix}")
        if not cand.exists():
            return cand
    raise ValueError("too many files with that name")


def convert_name(rel: str, fmt: str) -> str:
    """Name for a converted copy: same folder and name, the new format's extension."""
    p = PurePosixPath(rel)
    return str(p.with_suffix(_EXT[fmt]))


# --------------------------------------------------------------------------- stacking

STACK_MODES = ("mean", "median", "lighten", "darken")
STACK_MAX_IMAGES = 32
STACK_MAX_BYTES = 1_200_000_000   # all frames as 8-bit RGB must fit in this (median keeps them all)


def normalize_stack(req: dict[str, Any]) -> dict[str, Any]:
    """Validate a stack request. Pure — safe without Pillow/numpy."""
    paths = [str(p) for p in req.get("paths") or []]
    if not 2 <= len(paths) <= STACK_MAX_IMAGES:
        raise ValueError(f"pick 2–{STACK_MAX_IMAGES} photos to stack")
    if len(set(paths)) != len(paths):
        raise ValueError("the same photo was picked twice")
    mode = str(req.get("mode", "mean")).lower()
    if mode not in STACK_MODES:
        raise ValueError(f"mode must be one of {', '.join(STACK_MODES)}")
    fmt = str(req.get("format", "jpeg")).lower()
    fmt = {"jpg": "jpeg", "tif": "tiff"}.get(fmt, fmt)
    if fmt not in ("jpeg", "png", "tiff", "webp"):
        raise ValueError("format must be jpeg, png, tiff or webp")
    q = int(req.get("quality", 95))
    if not 1 <= q <= 100:
        raise ValueError("quality must be 1–100")
    return {"paths": paths, "mode": mode, "align": bool(req.get("align", True)), "format": fmt, "quality": q}


def _gray_small(arr: Any, np: Any, size: int = 1024) -> tuple[Any, float]:
    """Grayscale, downscaled copy for fast alignment; returns (image, scale factor)."""
    h, w = arr.shape[:2]
    step = max(1, int(max(h, w) / size))
    g = arr[::step, ::step].astype(np.float32).mean(axis=2)
    return g - g.mean(), float(step)


def estimate_shift(ref: Any, img: Any, np: Any) -> tuple[int, int]:
    """(dy, dx) to move `img` by so it lines up with `ref` — FFT phase correlation (translation only)."""
    a, scale = _gray_small(ref, np)
    b, _ = _gray_small(img, np)
    h, w = a.shape
    win = np.outer(np.hanning(h), np.hanning(w)).astype(np.float32)  # soften the borders
    fa, fb = np.fft.fft2(a * win), np.fft.fft2(b * win)
    cross = fa * np.conj(fb)
    cross /= np.abs(cross) + 1e-9
    corr = np.fft.ifft2(cross).real
    dy, dx = np.unravel_index(int(np.argmax(corr)), corr.shape)
    if dy > h // 2:
        dy -= h
    if dx > w // 2:
        dx -= w
    return int(round(dy * scale)), int(round(dx * scale))


def stack(src_paths: list[str], dst_path: str, req: dict[str, Any]) -> dict[str, Any]:
    """Combine several photos of the same scene into ONE new picture (originals untouched).

    mean    – averages the frames: less noise in low light.
    median  – keeps what most frames agree on: people / cars passing through disappear.
    lighten – brightest pixel wins: star trails, light painting, fireworks.
    darken  – darkest pixel wins.
    With `align`, hand-held shots are shifted onto the first one first (translation only); the
    result is cropped to the area every frame covers."""
    _require()
    clean = normalize_stack({**req, "paths": src_paths})
    try:
        import numpy as np
    except ImportError:
        raise MediaUnavailable("photo stacking needs numpy — run: pip install numpy") from None
    from PIL import Image, ImageOps

    dst = Path(dst_path)
    if any(Path(p).resolve() == dst.resolve() for p in src_paths):
        raise ValueError("the stack must be written to a new file")

    def load(p: str) -> Any:
        with Image.open(p) as im:
            return np.asarray(ImageOps.exif_transpose(im).convert("RGB"))

    first = load(src_paths[0])
    h, w = first.shape[:2]
    if h * w * 3 * len(src_paths) > STACK_MAX_BYTES:
        raise ValueError("too many / too large photos to stack at once — pick fewer")
    shifts: list[tuple[int, int]] = [(0, 0)]
    frames = [first]
    for p in src_paths[1:]:
        arr = load(p)
        if arr.shape != first.shape:
            raise ValueError("all photos must be the same size and orientation")
        dy, dx = estimate_shift(first, arr, np) if clean["align"] else (0, 0)
        if abs(dy) > h // 4 or abs(dx) > w // 4:
            dy, dx = 0, 0  # implausible: probably a different scene; don't make it worse
        shifts.append((dy, dx))
        frames.append(arr)

    # Area every shifted frame covers; each frame is cut to it so the pixels line up.
    top = max(dy for dy, _ in shifts); bottom = h + min(dy for dy, _ in shifts)
    left = max(dx for _, dx in shifts); right = w + min(dx for _, dx in shifts)
    if bottom - top < h // 2 or right - left < w // 2:
        raise ValueError("the photos are too far apart to stack")

    def cut(arr: Any, dy: int, dx: int) -> Any:
        return arr[top - dy:bottom - dy, left - dx:right - dx]

    mode = clean["mode"]
    if mode == "median":
        stack_ = np.stack([cut(f, *s) for f, s in zip(frames, shifts, strict=True)])
        out = np.empty(stack_.shape[1:], dtype=np.uint8)
        for r in range(0, out.shape[0], 256):  # in strips: np.median works in float64
            out[r:r + 256] = np.median(stack_[:, r:r + 256], axis=0).round().astype(np.uint8)
    else:
        acc = cut(frames[0], *shifts[0]).astype(np.float32)
        for f, s in zip(frames[1:], shifts[1:], strict=True):
            part = cut(f, *s)
            if mode == "mean":
                acc += part
            elif mode == "lighten":
                np.maximum(acc, part, out=acc)
            else:
                np.minimum(acc, part, out=acc)
        if mode == "mean":
            acc /= len(frames)
        out = acc.round().clip(0, 255).astype(np.uint8)

    dst.parent.mkdir(parents=True, exist_ok=True)
    fmt = clean["format"]
    kw: dict[str, Any] = {"quality": clean["quality"]} if fmt in ("jpeg", "webp") else {}
    Image.fromarray(out).save(dst, format=fmt.upper(), **kw)
    return {"path": str(dst), "width": int(out.shape[1]), "height": int(out.shape[0]),
            "bytes": dst.stat().st_size, "frames": len(frames), "mode": mode,
            "shifts": [list(s) for s in shifts]}


def stack_name(first_rel: str, mode: str, fmt: str) -> str:
    p = PurePosixPath(first_rel)
    return str(p.with_name(f"{p.stem}_stack_{mode}{_EXT[fmt]}"))


# --------------------------------------------------------------------------- status helpers
def format_label(fmt: str) -> str:
    """A friendly file-format name from a format code."""
    return {"jpeg": "JPEG", "png": "PNG", "webp": "WebP", "bmp": "BMP", "gif": "GIF", "tiff": "TIFF"}.get(
        str(fmt or "").lower().lstrip("."), str(fmt or "same").upper())


def info_line(info: dict[str, Any]) -> str:
    """One-line image details: dimensions, format and size."""
    i = info or {}
    wh = f"{int(i.get('width') or 0)}x{int(i.get('height') or 0)}"
    bits = [wh]
    if i.get("format"):
        bits.append(format_label(str(i["format"])))
    if i.get("bytes"):
        n = int(i["bytes"])
        bits.append(f"{n / 1024 / 1024:.1f} MB" if n >= 1024 * 1024 else f"{n / 1024:.0f} KB")
    return " · ".join(bits)


def exif_line(info: dict[str, Any]) -> str:
    """The most useful EXIF facts (date and camera) in one line, or '' when there is none."""
    ex = (info or {}).get("exif") or {}
    date = ex.get("DateTimeOriginal") or ex.get("DateTime") or ""
    cam = ex.get("Model") or ex.get("Make") or ""
    bits = [b for b in (str(date)[:19], str(cam)) if b]
    return " · ".join(bits)


def ops_summary(ops: dict[str, Any]) -> dict[str, Any]:
    """A card describing which edits an image-edit request applies, without touching the picture."""
    o = ops or {}
    applied = [k for k in ("rotate", "flip", "crop", "width", "height", "scale", "max_dim", "brightness",
                           "contrast", "saturation", "sharpness", "exposure", "warmth", "hue", "blur", "filter",
                           "strip_meta", "format", "quality") if k in o]
    return {"count": len(applied), "applied": applied,
            "text": f"{len(applied)} edit{'s' if len(applied) != 1 else ''}" if applied else "no edits"}


def edit_line(name: str, ops: dict[str, Any]) -> str:
    """One line for a queued image edit: file name and which changes will be applied."""
    s = ops_summary(ops)
    detail = ", ".join(s["applied"][:4])
    if s["count"] > 4:
        detail += f" +{s['count'] - 4}"
    return f"{name or 'image'} - {detail}" if detail else f"{name or 'image'} - no edits"
