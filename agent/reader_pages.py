"""Pages for the e-ink reader: a book (txt, epub, pdf) laid out like a printed book and drawn to a 16-grey bitmap.

The reader is a thin client on purpose: it only asks for "page n" and shows what comes back, so the same typography
works on every e-ink board, and font size / margins can change here without new firmware.

Page bitmap (what the reader receives), little-endian:
    bytes 0-3   magic  b"EP4\\0"
    bytes 4-5   width  | 6-7 height (the whole page) | 8-9 page number (0 based) | 10-11 pages in the book
    bytes 12-13 first row sent | 14-15 rows sent | 16-19 payload length
    payload     width*rows 4-bit pixels, row after row, high nibble = left pixel, 0 = black ... 15 = white
A reader with little RAM asks for a few rows at a time (y0, rows) and passes each strip on to its display.
"""

from __future__ import annotations

import html
import os
import re
import struct
import threading
import zipfile
from collections import OrderedDict
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

from PIL import Image, ImageDraw, ImageFont

MAGIC = b"EP4\x00"
TEXT_EXT = {"txt", "epub"}
READABLE = TEXT_EXT | {"pdf"}

_SERIF = ("C:/Windows/Fonts/georgia.ttf", "/System/Library/Fonts/Supplemental/Georgia.ttf",
          "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf", "/usr/share/fonts/dejavu/DejaVuSerif.ttf")
_SERIF_B = ("C:/Windows/Fonts/georgiab.ttf", "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf", "/usr/share/fonts/dejavu/DejaVuSerif-Bold.ttf")


def _font(paths: tuple[str, ...], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for p in paths:
        if os.path.isfile(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


@dataclass(frozen=True)
class Look:
    """How a page is laid out (all in pixels of the panel)."""
    w: int = 1024
    h: int = 758
    size: int = 26              # text size
    margin: int = 56            # side margin
    top: int = 44               # top and bottom margin
    leading: float = 1.45       # line height / text size
    gap: int = 10               # extra space between paragraphs in px (0 = a first-line indent only, like a printed book)

    def clamp(self) -> "Look":
        return Look(min(max(self.w, 200), 1600), min(max(self.h, 200), 1200), min(max(self.size, 14), 60),
                    min(max(self.margin, 8), 200), min(max(self.top, 8), 200), min(max(self.leading, 1.1), 2.2),
                    min(max(self.gap, 0), 40))


# ---------------------------------------------------------------- text out of a book
class _Xhtml(HTMLParser):
    """Paragraphs and headings out of one xhtml page (what a reader needs; styles and scripts are dropped)."""
    SKIP = {"script", "style", "head", "title"}
    HEAD = {"h1", "h2", "h3", "h4", "h5", "h6"}
    BREAK = {"p", "div", "li", "blockquote", "section", "article", "tr", "br", "pre", "figure"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple[int, str]] = []
        self.buf: list[str] = []
        self.kind = 0
        self.skip = 0

    def flush(self) -> None:
        text = re.sub(r"\s+", " ", "".join(self.buf)).strip()
        self.buf = []
        if text:
            self.blocks.append((self.kind, text))
        self.kind = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:  # noqa: ARG002
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.HEAD:
            self.flush()
            self.kind = 1
        elif tag in self.BREAK:
            self.flush()

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in self.HEAD or tag in self.BREAK:
            self.flush()

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.buf.append(data)


def blocks_from_txt(path: Path) -> list[tuple[int, str]]:
    text = path.read_bytes().decode("utf-8", "replace").replace("\r", "")
    return [(0, re.sub(r"\s+", " ", p).strip()) for p in re.split(r"\n\s*\n", text) if p.strip()]


def blocks_from_epub(path: Path) -> list[tuple[int, str]]:
    with zipfile.ZipFile(path) as z:
        def read(name: str) -> str:
            return z.read(name).decode("utf-8", "replace")
        container = read("META-INF/container.xml")
        opf_path = re.search(r'full-path="([^"]+)"', container).group(1)  # type: ignore[union-attr]
        base = opf_path.rpartition("/")[0]
        opf = read(opf_path)
        manifest = {m.group(1): m.group(2) for m in re.finditer(r'<item\b[^>]*?\bid="([^"]+)"[^>]*?\bhref="([^"]+)"', opf)}
        manifest.update({m.group(2): m.group(1) for m in re.finditer(r'<item\b[^>]*?\bhref="([^"]+)"[^>]*?\bid="([^"]+)"', opf)
                         if m.group(2) not in manifest})
        out: list[tuple[int, str]] = []
        for ref in re.findall(r'<itemref\b[^>]*?\bidref="([^"]+)"', opf):
            href = manifest.get(ref)
            if not href:
                continue
            name = (base + "/" if base else "") + html.unescape(href).split("#")[0]
            parts: list[str] = []
            for seg in unquote(name).split("/"):
                if seg == "..":
                    if parts:
                        parts.pop()
                elif seg != ".":
                    parts.append(seg)
            try:
                page = _Xhtml()
                page.feed(read("/".join(parts)))
                page.flush()
                out += page.blocks
            except KeyError:
                continue
        return out


# ---------------------------------------------------------------- layout
@dataclass
class _Line:
    words: list[str]
    x: int
    justify: bool
    kind: int
    last: bool
    center: bool = False


class Book:
    """One book laid out for one Look: `pages` lists of lines, drawn on demand."""

    def __init__(self, blocks: list[tuple[int, str]], look: Look) -> None:
        self.look = look
        self.font = _font(_SERIF, look.size)
        self.bold = _font(_SERIF_B, int(look.size * 1.25))
        self.lh = int(look.size * look.leading)
        self.pages: list[list[tuple[int, _Line]]] = []
        self._layout(blocks)

    def _wrap(self, words: list[str], font, width: int, first_indent: int) -> list[list[str]]:
        lines, cur, used = [], [], first_indent
        space = font.getlength(" ")
        for w in words:
            wl = font.getlength(w)
            if cur and used + space + wl > width:
                lines.append(cur)
                cur, used = [w], wl
            else:
                used += (space if cur else 0) + wl
                cur.append(w)
        if cur:
            lines.append(cur)
        return lines

    def _layout(self, blocks: list[tuple[int, str]]) -> None:
        lk = self.look
        text_w = lk.w - 2 * lk.margin
        body_h = lk.h - 2 * lk.top - self.lh          # leave a line for the page number
        page: list[tuple[int, _Line]] = []
        y = 0

        def new_page() -> None:
            nonlocal page, y
            if page:
                self.pages.append(page)
            page, y = [], 0

        prev_kind = 1
        for kind, text in blocks:
            words = text.split()
            if not words:
                continue
            if kind == 1:                              # heading: centred, bold, air above and below
                if page:
                    y += self.lh
                    if y > body_h * 0.6:
                        new_page()
                for ln in self._wrap(words, self.bold, text_w, 0):
                    if y + self.lh > body_h:
                        new_page()
                    page.append((y, _Line(ln, 0, False, 1, True, center=True)))
                    y += int(self.lh * 1.15)
                y += self.lh // 2
            else:
                if page and lk.gap and prev_kind == 0:
                    y += lk.gap
                indent = int(lk.size * 1.4) if prev_kind == 0 else 0
                lines = self._wrap(words, self.font, text_w, indent)
                for i, ln in enumerate(lines):
                    if y + self.lh > body_h:
                        new_page()
                    page.append((y, _Line(ln, indent if i == 0 else 0, i < len(lines) - 1, 0, i == len(lines) - 1)))
                    y += self.lh
            prev_kind = kind
        if page:
            self.pages.append(page)
        if not self.pages:
            self.pages.append([])

    def image(self, n: int) -> tuple[Image.Image, int, int]:
        lk = self.look
        n = min(max(n, 0), len(self.pages) - 1)
        img = Image.new("L", (lk.w, lk.h), 255)
        d = ImageDraw.Draw(img)
        text_w = lk.w - 2 * lk.margin
        for y, ln in self.pages[n]:
            font = self.bold if ln.kind == 1 else self.font
            widths = [font.getlength(w) for w in ln.words]
            if ln.center:
                x = lk.margin + (text_w - (sum(widths) + font.getlength(" ") * (len(ln.words) - 1))) / 2
                gap = font.getlength(" ")
            else:
                x = lk.margin + ln.x
                free = text_w - ln.x - sum(widths)
                gap = free / (len(ln.words) - 1) if ln.justify and len(ln.words) > 1 else font.getlength(" ")
            for w, wl in zip(ln.words, widths):
                d.text((x, lk.top + y), w, font=font, fill=0)
                x += wl + gap
        label = f"{n + 1} / {len(self.pages)}"
        d.text(((lk.w - self.font.getlength(label)) / 2, lk.h - lk.top - self.lh + 6), label, font=_font(_SERIF, max(14, lk.size - 8)), fill=90)
        return img, n, len(self.pages)


HEADER = 20
_HIGH = bytes(v & 0xF0 for v in range(256))
_LOW = bytes(v >> 4 for v in range(256))


def pack(img: Image.Image, page: int, pages: int, y0: int = 0, rows: int = 0) -> bytes:
    """A grey image (or a strip of rows y0 .. y0+rows of it) as the reader's 4-bit page bitmap."""
    img = img.convert("L")
    w, h = img.size
    y0 = min(max(y0, 0), h)
    rows = h - y0 if rows <= 0 else min(rows, h - y0)
    px = img.crop((0, y0, w, y0 + rows)).tobytes()
    n = w * rows // 2
    # two pixels per byte, done on whole rows at once: a Python loop over 776k pixels is far slower
    left = int.from_bytes(px[0:2 * n:2].translate(_HIGH), "big")
    right = int.from_bytes(px[1:2 * n:2].translate(_LOW), "big")
    return MAGIC + struct.pack("<HHHHHHI", w, h, page, pages, y0, rows, n) + (left | right).to_bytes(n, "big")


def unpack(blob: bytes) -> tuple[Image.Image, int, int]:
    """Inverse of pack for a whole page (tests, the preview tool); a strip comes back as its own image."""
    if blob[:4] != MAGIC:
        raise ValueError("not a page bitmap")
    w, h, page, pages, y0, rows, n = struct.unpack("<HHHHHHI", blob[4:HEADER])
    data = blob[HEADER:HEADER + n]
    px = bytearray(w * rows)
    for i, b in enumerate(data):
        px[2 * i], px[2 * i + 1] = (b >> 4) * 17, (b & 15) * 17
    return Image.frombytes("L", (w, rows), bytes(px)), page, pages


# ---------------------------------------------------------------- pdf (rendered page by page, no re-flow)
PDF_LOCK = threading.Lock()   # pdfium is not thread-safe: two pages at once can crash the whole server


def pdf_pages(path: Path) -> int:
    import pypdfium2 as pdfium
    with PDF_LOCK:
        doc = pdfium.PdfDocument(str(path))
        try:
            return len(doc)
        finally:
            doc.close()


def pdf_page(path: Path, n: int, look: Look) -> tuple[Image.Image, int, int]:
    import pypdfium2 as pdfium
    with PDF_LOCK:
        doc = pdfium.PdfDocument(str(path))
        try:
            total = len(doc)
            n = min(max(n, 0), total - 1)
            page = doc[n]
            w0, h0 = page.get_size()
            bmp = page.render(scale=min(look.w / w0, look.h / h0)).to_pil().convert("L")
        finally:
            doc.close()
    canvas = Image.new("L", (look.w, look.h), 255)
    canvas.paste(bmp, ((look.w - bmp.width) // 2, (look.h - bmp.height) // 2))
    return canvas, n, total


# ---------------------------------------------------------------- entry points
_CACHE: "OrderedDict[tuple, Book]" = OrderedDict()
_LOCK = threading.Lock()


def _book(path: Path, ext: str, look: Look) -> Book:
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size, look)
    with _LOCK:
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
    blocks = blocks_from_epub(path) if ext == "epub" else blocks_from_txt(path)
    book = Book(blocks, look)
    with _LOCK:
        _CACHE[key] = book
        while len(_CACHE) > 3:
            _CACHE.popitem(last=False)
    return book


def page_count(path: Path, ext: str, look: Look) -> int:
    look = look.clamp()
    return pdf_pages(path) if ext == "pdf" else len(_book(path, ext, look).pages)


_IMAGES: "OrderedDict[tuple, tuple[Image.Image, int, int]]" = OrderedDict()


def render_page(path: Path, ext: str, n: int, look: Look, y0: int = 0, rows: int = 0) -> bytes:
    """Page n as a bitmap (the whole page, or rows y0 .. y0+rows). The page picture is kept for the next strip."""
    look = look.clamp()
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size, look, n)
    with _LOCK:
        hit = _IMAGES.get(key)
    if hit is None:
        hit = pdf_page(path, n, look) if ext == "pdf" else _book(path, ext, look).image(n)
        with _LOCK:
            _IMAGES[key] = hit
            while len(_IMAGES) > 4:
                _IMAGES.popitem(last=False)
    img, page, pages = hit
    return pack(img, page, pages, y0, rows)
