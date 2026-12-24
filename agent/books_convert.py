"""Book formats a browser reader cannot open itself (R18): djvu -> pdf (djvulibre's `ddjvu`, a separate program),
rar / cb7 / cbr -> cbz (bsdtar, 7z or unrar, whichever is installed), and the "other" book types -> epub:
docx / odt / md / rtf are converted by built-in code (text, headings, bold, italic; Calibre's `ebook-convert` is used
instead when installed, which also keeps pictures), and lit / chm / pdb / lrf / fbz / htmlz / txtz need Calibre.
A Kindle book the apps cannot read themselves can be turned into an epub the same way (`force`).
Results are cached next to the config so a book is converted once."""

from __future__ import annotations

import hashlib
import html
import re
import shutil
import subprocess
import tempfile
import threading
import uuid
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

IMAGES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif"}
NEEDS_CONVERT = {".djvu": ".pdf", ".djv": ".pdf", ".rar": ".cbz", ".cbr": ".cbz", ".cb7": ".cbz", ".7z": ".cbz",
                 **{e: ".epub" for e in (".docx", ".odt", ".rtf", ".md", ".markdown", ".lit", ".chm", ".pdb", ".lrf",
                                         ".fbz", ".htmlz", ".txtz")}}
BUILTIN = {".docx", ".odt", ".rtf", ".md", ".markdown"}  # converted without Calibre (text only)
KINDLE = {".mobi", ".azw", ".azw3", ".prc"}
_LOCKS: dict[str, threading.Lock] = {}   # one per converted copy
_LOCKS_GUARD = threading.Lock()


def target_ext(src: Path, force: bool = False) -> str | None:
    """The format a browser can open instead, or None when `src` needs no conversion. `force` also converts
    Kindle books (for an app that cannot read one itself)."""
    if force and src.suffix.lower() in KINDLE:
        return ".epub"
    return NEEDS_CONVERT.get(src.suffix.lower())


def _run(cmd: list[str], timeout: int = 600) -> bool:
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _extract(src: Path, out: Path) -> bool:
    for cmd in (["bsdtar", "-xf", str(src), "-C", str(out)], ["tar", "-xf", str(src), "-C", str(out)],
                ["7z", "x", "-y", f"-o{out}", str(src)], ["7za", "x", "-y", f"-o{out}", str(src)],
                ["unrar", "x", "-y", str(src), f"{out}/"]):
        if shutil.which(cmd[0]) and _run(cmd):
            return True
    return False


def to_cbz(src: Path, dst: Path) -> bool:
    """Repack the pictures inside an archive as a zip, in reading (name) order. Only images are kept."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        if not _extract(src, tmp):
            return False
        pics = sorted((p for p in tmp.rglob("*") if p.is_file() and p.suffix.lower() in IMAGES),
                      key=lambda p: _page_key(p.relative_to(tmp).as_posix()))
        if not pics:
            return False
        part = dst.with_suffix(".part")
        with zipfile.ZipFile(part, "w", zipfile.ZIP_STORED) as z:
            for i, p in enumerate(pics):
                z.write(p, f"{i:05d}{p.suffix.lower()}")
        part.replace(dst)
    return True


def _page_key(name: str) -> list[str | int]:
    """p2 before p10. The split always starts with text (maybe ""), so numbers only ever meet numbers."""
    return [int(t) if i % 2 else t for i, t in enumerate(re.split(r"(\d+)", name.lower()))]


def djvu_to_pdf(src: Path, dst: Path) -> bool:
    if not shutil.which("ddjvu"):
        return False
    part = dst.with_suffix(".part")
    ok = _run(["ddjvu", "-format=pdf", str(src), str(part)], 1800)
    if ok and part.exists():
        part.replace(dst)
        return True
    part.unlink(missing_ok=True)
    return False


# -- text-only converters to epub ---------------------------------------------------------------------------

def make_epub(title: str, blocks: list[tuple[str, str]], dst: Path) -> bool:
    """One-chapter epub from (tag, inner html) blocks; the h1-h3 headings become the contents list."""
    body, toc = [], []
    for tag, inner in blocks:
        if tag in ("h1", "h2", "h3"):
            toc.append((len(toc), re.sub(r"<[^>]+>", "", inner)))
            body.append(f'<{tag} id="h{len(toc) - 1}">{inner}</{tag}>')
        else:
            body.append(f"<{tag}>{inner}</{tag}>")
    if not body:
        return False
    t = html.escape(title)
    xhtml = ('<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
             f"<head><title>{t}</title></head><body>{''.join(body)}</body></html>")
    nav = ('<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
           f'<head><title>{t}</title></head><body><nav epub:type="toc"><ol>'
           + "".join(f'<li><a href="book.xhtml#h{i}">{html.escape(x) or "-"}</a></li>' for i, x in toc or [(0, title)])
           + "</ol></nav></body></html>")
    opf = ('<?xml version="1.0" encoding="utf-8"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
           f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">urn:uuid:{uuid.uuid4()}</dc:identifier>'
           f"<dc:title>{t}</dc:title><dc:language>en</dc:language></metadata><manifest>"
           '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
           '<item id="b" href="book.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="b"/></spine></package>')
    cont = ('<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
            '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
    part = dst.with_suffix(".part")
    with zipfile.ZipFile(part, "w") as z:
        z.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", cont, zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/content.opf", opf, zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/nav.xhtml", nav, zipfile.ZIP_DEFLATED)
        z.writestr("OEBPS/book.xhtml", xhtml, zipfile.ZIP_DEFLATED)
    part.replace(dst)
    return True


def _inline_md(t: str) -> str:
    t = html.escape(t)
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    t = re.sub(r"\*\*([^*]+)\*\*|__([^_]+)__", lambda m: f"<b>{m.group(1) or m.group(2)}</b>", t)
    t = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?!\w)|(?<!\w)_([^_\n]+)_(?!\w)", lambda m: f"<i>{m.group(1) or m.group(2)}</i>", t)
    return re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)


def md_blocks(text: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            out.append(("p", _inline_md(" ".join(para))))
            para.clear()

    for line in text.replace("\r", "").split("\n"):
        h = re.match(r"(#{1,6})\s+(.*)", line)
        li = re.match(r"\s*(?:[-*+]|\d+[.)])\s+(.*)", line)
        if h:
            flush()
            out.append((f"h{min(3, len(h.group(1)))}", _inline_md(h.group(2).strip("# "))))
        elif li:
            flush()
            out.append(("p", "&#8226; " + _inline_md(li.group(1))))
        elif not line.strip():
            flush()
        else:
            para.append(line.strip())
    flush()
    return out


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
T = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"


def docx_blocks(src: Path) -> list[tuple[str, str]]:
    with zipfile.ZipFile(src) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    out = []
    for p in root.iter(W + "p"):
        runs = []
        for r in p.iter(W + "r"):
            txt = "".join((n.text or "") if n.tag == W + "t" else "\t" if n.tag == W + "tab" else ""
                          for n in r if n.tag in (W + "t", W + "tab"))
            if not txt:
                continue
            txt = html.escape(txt)
            pr = r.find(W + "rPr")
            if pr is not None and pr.find(W + "b") is not None:
                txt = f"<b>{txt}</b>"
            if pr is not None and pr.find(W + "i") is not None:
                txt = f"<i>{txt}</i>"
            runs.append(txt)
        if not runs:
            continue
        st = p.find(W + "pPr/" + W + "pStyle")
        m = re.search(r"(?:Heading|heading)\s*(\d)|^Title$", (st.get(W + "val") or "") if st is not None else "")
        out.append((f"h{min(3, int(m.group(1) or 1))}" if m else "p", "".join(runs)))
    return out


def odt_blocks(src: Path) -> list[tuple[str, str]]:
    with zipfile.ZipFile(src) as z:
        root = ET.fromstring(z.read("content.xml"))
    out = []
    for n in root.iter():
        if n.tag in (T + "h", T + "p"):
            txt = html.escape("".join(n.itertext()).strip())
            if txt:
                out.append((f"h{min(3, int(n.get(T + 'outline-level') or 1))}" if n.tag == T + "h" else "p", txt))
    return out


def rtf_blocks(src: Path) -> list[tuple[str, str]]:
    """Plain text out of an RTF file: control words dropped, \\par = paragraph, \\'xx = one byte (cp1252)."""
    raw = src.read_bytes().decode("latin-1")
    raw = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes([int(m.group(1), 16)]).decode("cp1252", "replace"), raw)
    raw = re.sub(r"\{\\\*[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", "", raw)  # {\*\destination ...}
    raw = re.sub(r"\\(par|line)\b ?", "\n", raw)
    raw = re.sub(r"\\u(-?\d+)\??", lambda m: chr(int(m.group(1)) % 65536), raw)
    raw = raw.encode("utf-16", "surrogatepass").decode("utf-16", "replace")  # an emoji is written as two halves
    raw = re.sub(r"\\[a-zA-Z]+-?\d* ?|[{}]|\\[^a-zA-Z]", "", raw)
    return [("p", html.escape(" ".join(x.split()))) for x in raw.split("\n") if x.strip()]


def builtin_epub(src: Path, dst: Path) -> bool:
    ext = src.suffix.lower()
    try:
        if ext == ".docx":
            blocks = docx_blocks(src)
        elif ext == ".odt":
            blocks = odt_blocks(src)
        elif ext == ".rtf":
            blocks = rtf_blocks(src)
        else:
            blocks = md_blocks(src.read_text(encoding="utf-8", errors="replace"))
        return make_epub(src.stem, blocks, dst)
    except (OSError, KeyError, ET.ParseError, zipfile.BadZipFile):
        return False


def calibre_epub(src: Path, dst: Path) -> bool:
    exe = shutil.which("ebook-convert") or next((str(p) for p in (Path("C:/Program Files/Calibre2/ebook-convert.exe"),
                                                                    Path("C:/Program Files (x86)/Calibre2/ebook-convert.exe")) if p.exists()), "")
    if not exe:
        return False
    part = dst.with_suffix(".part.epub")
    ok = _run([exe, str(src), str(part)], 1800)
    if ok and part.exists():
        part.replace(dst)
        return True
    part.unlink(missing_ok=True)
    return False


def convert(src: Path, cache: Path, force: bool = False) -> Path | None:
    """The converted copy of `src` (made once, then reused), or None if the book needs no conversion or the
    needed program is not installed."""
    ext = target_ext(src, force)
    if ext is None:
        return None
    st = src.stat()
    key = hashlib.sha256(f"{src}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:24]
    dst = cache / f"{key}{ext}"
    if dst.exists():
        return dst
    cache.mkdir(parents=True, exist_ok=True)
    with _LOCKS_GUARD:
        lock = _LOCKS.setdefault(key, threading.Lock())
    with lock:   # an app that asks again meanwhile waits for this copy instead of writing into the same file
        if dst.exists():
            return dst
        if ext == ".pdf":
            ok = djvu_to_pdf(src, dst)
        elif ext == ".cbz":
            ok = to_cbz(src, dst)
        else:
            ok = calibre_epub(src, dst) or (src.suffix.lower() in BUILTIN and builtin_epub(src, dst))
    return dst if ok else None


# --------------------------------------------------------------------------- status helpers
FORMAT_WORDS = {".pdf": "PDF", ".epub": "EPUB", ".cbz": "Comic ZIP", ".djvu": "DjVu", ".mobi": "Kindle",
                ".azw": "Kindle", ".azw3": "Kindle", ".docx": "Word", ".odt": "OpenDocument",
                ".rtf": "Rich text", ".md": "Markdown", ".cbr": "Comic RAR"}


def format_word(ext: str) -> str:
    """A friendly name for a book file extension."""
    return FORMAT_WORDS.get(str(ext or "").lower(), str(ext or "?").lstrip(".").upper())


def needs_conversion(name: str, force: bool = False) -> bool:
    """Whether a book file needs converting for the browser reader (pure: checks the extension only)."""
    return target_ext(Path(str(name)), force) is not None


def target_label(ext: str) -> str:
    """Plain language for what a converter produces: 'a PDF', 'an EPUB', etc."""
    e = str(ext or "").lower()
    word = format_word(e)
    vowel = word[:1].lower() in ("a", "e", "i", "o", "u")
    return f"an {word}" if vowel else f"a {word}"


def conversion_line(src_name: str, dst: object) -> str:
    """One-line result of a conversion attempt, for a queue row or notification."""
    target = target_ext(Path(str(src_name)))
    if not target:
        return f"{src_name} - already readable"
    if dst is None:
        return f"{src_name} - conversion failed"
    return f"{src_name} - converted to {format_word(target)}"


def source_kind(name: str) -> str:
    """What conversion route a book takes: 'built-in', 'Calibre', 'archive' or 'none'."""
    ext = Path(str(name)).suffix.lower()
    if ext not in NEEDS_CONVERT:
        return "none"
    if ext in BUILTIN:
        return "built-in"
    if ext in {".rar", ".cbr", ".cb7", ".7z"}:
        return "archive"
    return "Calibre"
