"""Cover pictures for the book lists: pulled out of the book itself (epub, mobi / azw / azw3, fb2, cbz / zip) or taken
from a picture next to it, then shrunk to a small JPEG so a grid of them is cheap to send. a book with no cover
picture gets its first page instead (pdf and djvu rendered, rar comics' first picture, text formats drawn as a page);
only what cannot be drawn at all is left to the apps' title card.

Privacy note: when no local cover exists (and only then), [openlibrary_cover] may send the book's title - and an author
name if one can be derived from the file name - to the public Open Library service to ask for a cover. No file content,
path or server detail is sent. Failures are cached locally for 24 hours so an offline PC never hammers the service."""

from __future__ import annotations

import base64
import io
import json
import posixpath
import re
import shutil
import struct
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

IMG = (".jpg", ".jpeg", ".png", ".gif", ".webp")
MAX_RAW = 12 * 1024 * 1024
MAX_FETCH = 4 * 1024 * 1024
FETCH_TIMEOUT = 6          # seconds: a slow public service must never hold up a book list
FETCH_FAIL_TTL = 24 * 3600 # remember a failed lookup for a day
OPEN_LIBRARY = "https://openlibrary.org"
COVER_CDN = "https://covers.openlibrary.org/b"


def _epub(path: Path) -> bytes | None:
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("META-INF/container.xml"))
        opf_path = next(e.get("full-path") for e in root.iter() if e.tag.endswith("rootfile"))
        opf = ET.fromstring(z.read(opf_path))
        items = {e.get("id"): e for e in opf.iter() if e.tag.endswith("}item")}
        pick = next((e for e in items.values() if "cover-image" in (e.get("properties") or "")), None)
        if pick is None:
            meta = next((m.get("content") for m in opf.iter() if m.tag.endswith("}meta") and m.get("name") == "cover"), None)
            pick = items.get(meta)
        if pick is None:
            pick = next((e for e in items.values() if "cover" in (e.get("id") or "").lower()
                         and (e.get("media-type") or "").startswith("image/")), None)
        if pick is None:
            return None
        href = urllib.parse.unquote((pick.get("href") or "").split("#")[0])
        return z.read(posixpath.normpath(posixpath.join(posixpath.dirname(opf_path), href)))


def _archive(path: Path) -> bytes | None:
    """First picture (by name) of a cbz / zip."""
    with zipfile.ZipFile(path) as z:
        names = sorted(n for n in z.namelist() if n.lower().endswith(IMG) and not n.startswith("__MACOSX"))
        return z.read(names[0]) if names else None


def _mobi(path: Path) -> bytes | None:
    with open(path, "rb") as f:
        data = f.read(64 * 1024 * 1024)
    n = struct.unpack(">H", data[76:78])[0]
    offs = [struct.unpack(">I", data[78 + 8 * i:82 + 8 * i])[0] for i in range(n)] + [len(data)]
    r0 = data[offs[0]:offs[1]]
    if r0[16:20] != b"MOBI":
        return None
    hlen = struct.unpack(">I", r0[20:24])[0]
    first_img = struct.unpack(">I", r0[108:112])[0]
    if not struct.unpack(">I", r0[128:132])[0] & 0x40 or r0[16 + hlen:20 + hlen] != b"EXTH":
        return None
    count = struct.unpack(">I", r0[24 + hlen:28 + hlen])[0]
    p, cover = 28 + hlen, None
    for _ in range(count):
        t, ln = struct.unpack(">II", r0[p:p + 8])
        if t in (201, 202) and (cover is None or t == 201):
            cover = struct.unpack(">I", r0[p + 8:p + 12])[0]
        p += max(8, ln)
    if cover is None or first_img + cover >= n:
        return None
    return data[offs[first_img + cover]:offs[first_img + cover + 1]]


def _fb2(path: Path) -> bytes | None:
    text = path.read_bytes()[:20 * 1024 * 1024].decode("utf-8", "replace")
    m = re.search(r'<coverpage>\s*<image[^>]*href="#([^"]+)"', text)
    if not m:
        return None
    b = re.search(r'<binary[^>]*id="' + re.escape(m.group(1)) + r'"[^>]*>(.*?)</binary>', text, re.S)
    return base64.b64decode("".join(b.group(1).split())) if b else None


def raw_cover(path: Path) -> bytes | None:
    for ext in IMG:  # a picture with the same name beside the book
        side = path.with_suffix(ext)
        if side.is_file() and side.stat().st_size < MAX_RAW:
            return side.read_bytes()
    ext = path.suffix.lower()
    try:
        if ext == ".epub":
            return _epub(path)
        if ext in (".cbz", ".zip"):
            return _archive(path)
        if ext in (".mobi", ".azw", ".azw3", ".prc"):
            return _mobi(path)
        if ext == ".fb2":
            return _fb2(path)
    except Exception:  # noqa: BLE001 - a damaged or locked book just has no cover of its own
        return None
    return None


def thumb(raw: bytes, width: int = 360) -> bytes | None:
    """A JPEG at most `width` wide, or None when `raw` is not a picture."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(raw))
        im = im.convert("RGB")
        im.thumbnail((width, width * 2))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=82)
        return out.getvalue()
    except Exception:  # noqa: BLE001 - any unreadable picture just means "no cover"
        return None


def _pdf_page(path: Path) -> bytes | None:
    import pypdfium2 as pdfium
    from reader_pages import PDF_LOCK
    with PDF_LOCK:
        pdf = pdfium.PdfDocument(str(path))
        try:
            img = pdf[0].render(scale=0.8).to_pil()
        finally:
            pdf.close()
    out = io.BytesIO()
    img.convert("RGB").save(out, "PNG")
    return out.getvalue()


def _djvu_page(path: Path) -> bytes | None:
    if not shutil.which("ddjvu"):
        return None
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "p.png"
        subprocess.run(["ddjvu", "-format=png", "-page=1", "-scale=25", str(path), str(out)], capture_output=True, timeout=120, check=False)
        return out.read_bytes() if out.is_file() else None


def _rar_page(path: Path) -> bytes | None:
    import books_convert
    with tempfile.TemporaryDirectory() as td:
        dst = Path(td) / "c.cbz"
        return _archive(dst) if books_convert.to_cbz(path, dst) else None


def _text_page(path: Path) -> bytes | None:
    """The start of a text book drawn on a white page, so a plain document still gets a recognisable face."""
    import books_convert as bc
    ext = path.suffix.lower()
    if ext in (".docx", ".odt", ".rtf", ".md", ".markdown"):
        blocks = {".docx": bc.docx_blocks, ".odt": bc.odt_blocks, ".rtf": bc.rtf_blocks}.get(ext, lambda p: bc.md_blocks(p.read_text("utf-8", "replace")))(path)
        text = "\n\n".join(html_text(h) for _, h in blocks[:40])
    elif ext == ".txt":
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read(4000)
    else:
        return None
    if not text.strip():
        return None
    from PIL import Image, ImageDraw, ImageFont
    w, h = 400, 600
    img = Image.new("RGB", (w, h), "#fbfaf6")
    d = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=15)
    y = 34
    for para in text.replace("\r", "").split("\n"):
        words, line = para.split(), ""
        for wd in words + [None]:
            if wd is not None and d.textlength((line + " " + wd).strip(), font=font) < w - 60:
                line = (line + " " + wd).strip()
                continue
            if line:
                d.text((30, y), line, fill="#222", font=font)
                y += 21
            line = wd or ""
            if y > h - 30:
                break
        if y > h - 30:
            break
        y += 9 if para.strip() else 0
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def image_kind(data: bytes) -> str:
    """The picture format from a file's first bytes (png/jpeg/gif/webp), else "" - no PIL needed."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return ""


def image_size(data: bytes) -> tuple[int, int]:
    """Width and height from a PNG / JPEG / GIF / WebP header, or (0, 0) when unreadable."""
    kind = image_kind(data)
    try:
        if kind == "png":
            return (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"))
        if kind == "gif":
            return (int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little"))
        if kind == "webp" and data[12:16] in (b"VP8X", b"VP8 ", b"VP8L"):
            return _webp_size(data)
        if kind == "jpeg":
            return _jpeg_size(data)
    except (IndexError, ValueError):
        return (0, 0)
    return (0, 0)


def _webp_size(data: bytes) -> tuple[int, int]:
    tag = data[12:16]
    if tag == b"VP8X":
        return (1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little"))
    if tag == b"VP8 ":
        return (int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF)
    bits = int.from_bytes(data[21:25], "little")
    return (1 + (bits & 0x3FFF), 1 + ((bits >> 14) & 0x3FFF))


def _jpeg_size(data: bytes) -> tuple[int, int]:
    pos, n = 2, len(data)
    while pos + 9 < n:
        if data[pos] != 0xFF:
            pos += 1
            continue
        marker = data[pos + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if length < 2:
            return (0, 0)
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            return (int.from_bytes(data[pos + 7:pos + 9], "big"), int.from_bytes(data[pos + 5:pos + 7], "big"))
        pos += 2 + length
    return (0, 0)


def html_text(h: str) -> str:
    import html as _h
    return _h.unescape(re.sub(r"<[^>]+>", "", h))


def first_page(path: Path) -> bytes | None:
    ext = path.suffix.lower()
    try:
        if ext == ".pdf":
            return _pdf_page(path)
        if ext in (".djvu", ".djv"):
            return _djvu_page(path)
        if ext in (".rar", ".cbr", ".cb7", ".7z"):
            return _rar_page(path)
        return _text_page(path)
    except Exception:  # noqa: BLE001 - no first page just means no cover
        return None


def cover_jpeg(path: Path) -> bytes | None:
    raw = raw_cover(path) or first_page(path)
    return thumb(raw) if raw else None


def _name_hints(path: Path) -> tuple[str | None, str | None]:
    """Best-effort ISBN and author from a file name only (never from the book's content)."""
    stem = path.stem
    plain = re.sub(r"[\[(][^\])]*[\])]", " ", stem)
    isbn = None
    for candidate in re.findall(r"(?<!\d)[0-9Xx][0-9Xx -]{8,20}(?!\d)", stem):
        digits = re.sub(r"\D", "", candidate)
        if len(digits) in (10, 13):
            isbn = digits
            break
    author = None
    m = re.search(r"\bby\s+([A-Za-zÀ-ÿ][\w .,'-]{1,60})$", plain, re.I)
    if m:
        author = m.group(1).strip(" .,-")
    if not author and " - " in plain:
        parts = [p.strip(" .,-") for p in plain.split(" - ") if p.strip(" .,-")]
        if len(parts) > 1 and 2 <= len(parts[-1]) <= 60 and " " in parts[-1]:
            author = parts[-1]
    return isbn, author or None


def _fetch_bytes(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "HomelabLibrary/1.0 (own-library cover lookup)"})
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as reply:
        return reply.read(MAX_FETCH)


def openlibrary_cover(path: Path, cache: Path, force: bool = False) -> bytes | None:
    """Last-resort cover from Open Library's public API, cached on disk like a local cover.

    Only the title (and an author guessed from the file name) goes over the network; a missing or unreachable cover
    writes an empty cache file plus a timestamped failure marker, so offline servers retry no sooner than a day later.
    `force` ignores both and is used by the explicit "Fetch cover" action. Never raises.
    """
    marker = cache.with_name(cache.name + ".fetchfail")

    def failed() -> None:
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(b"")  # the existing "no cover" cache convention
            marker.write_text(str(int(time.time())), encoding="utf-8")
        except OSError:
            pass

    if not force:
        if cache.is_file() and cache.stat().st_size > 0:
            return cache.read_bytes()
        if marker.is_file():
            try:
                if time.time() - float(marker.read_text(encoding="utf-8").strip()) < FETCH_FAIL_TTL:
                    return None
            except (OSError, ValueError):
                pass
    else:
        try:
            marker.unlink(missing_ok=True)
        except OSError:
            pass

    isbn, author = _name_hints(path)
    try:
        if isbn:
            url = f"{COVER_CDN}/isbn/{urllib.parse.quote(isbn)}-M.jpg"
        else:
            args: dict[str, str | int] = {"title": path.stem[:200], "limit": 1}
            if author:
                args["author"] = author[:120]
            search = json.loads(_fetch_bytes(OPEN_LIBRARY + "/search.json?" + urllib.parse.urlencode(args)).decode("utf-8", "replace"))
            cover_id = next((d.get("cover_i") for d in (search.get("docs") or []) if isinstance(d, dict) and d.get("cover_i")), None)
            if not cover_id:
                failed()
                return None
            url = f"{COVER_CDN}/id/{int(cover_id)}-M.jpg"
        raw = _fetch_bytes(url)
        if not is_image(raw):
            failed()
            return None
        w, h = image_size(raw)
        if w and h and min(w, h) < 32:   # Open Library's 1x1 "no image" placeholder
            failed()
            return None
        jpeg = thumb(raw) or raw
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(jpeg)
        try:
            marker.unlink(missing_ok=True)
        except OSError:
            pass
        return jpeg
    except Exception:  # noqa: BLE001 - a network failure is never a failed endpoint
        failed()
        return None


def is_image(data: bytes | None) -> bool:
    """Whether the bytes are a picture format we recognise (png / jpeg / gif / webp)."""
    return bool(image_kind(data or b""))


def aspect(data: bytes | None) -> float:
    """Width / height ratio of a picture rounded to 2 places, or 0 when unreadable."""
    w, h = image_size(data or b"")
    return round(w / h, 2) if w and h else 0.0


def orientation(data: bytes | None) -> str:
    """'portrait', 'landscape' or 'square' for a picture, 'unknown' when unreadable."""
    w, h = image_size(data or b"")
    if not w or not h:
        return "unknown"
    if w > h * 1.05:
        return "landscape"
    if h > w * 1.05:
        return "portrait"
    return "square"


def cover_size_text(data: bytes | None) -> str:
    """'360x540' for a picture, '' when unreadable (for a cover info line)."""
    w, h = image_size(data or b"")
    return f"{w}x{h}" if w and h else ""


def cover_info(data: bytes | None) -> dict[str, Any]:
    """One cover card: format, size, orientation, aspect and byte count - all from the header, no PIL."""
    w, h = image_size(data or b"")
    return {"kind": image_kind(data or b""), "width": w, "height": h,
            "orientation": orientation(data), "aspect": aspect(data), "bytes": len(data or b"")}
