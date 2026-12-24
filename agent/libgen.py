"""Book search through Library Genesis (2026-11-22).

Every Anna's Archive address now sits behind a human-verification page, so its search can't be read by the server.
LibGen's search pages still answer, and a LibGen result carries the same MD5 that Anna's Archive and Stacks use, so
the book page searches here and hands the MD5 to Stacks, which downloads it (rotating mirrors, FlareSolverr,
resuming) and files it in ~/Books. Results look like Anna's rows so the rest of the code doesn't change.
"""

from __future__ import annotations

import html
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any

MIRRORS = ("https://libgen.li", "https://libgen.vg", "https://libgen.la", "https://libgen.bz", "https://libgen.gl")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
BOOK_EXT = {"epub", "pdf", "mobi", "azw3", "azw", "fb2", "djvu", "cbz", "cbr", "txt", "rtf", "doc", "docx"}
_cache: dict[str, tuple[float, list[dict[str, str]]]] = {}


def _text(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def parse(page: str, base: str, limit: int = 40) -> list[dict[str, str]]:
    i = page.find("tablelibgen")
    if i < 0:
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page[i:], re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        md5 = re.search(r"md5=([0-9a-fA-F]{32})", row)
        if len(cells) < 9 or not md5:
            continue
        digest = md5.group(1).lower()
        if digest in seen:
            continue
        seen.add(digest)
        a = re.search(r'href="edition\.php[^"]*"[^>]*>(.*?)</a>', cells[0], re.S)
        title = _text(a.group(1)) if a else _text(cells[0])
        b = re.search(r"<b>(.*?)</b>", cells[0], re.S)
        series = _text(b.group(1)) if b else ""
        ext = _text(cells[7]).lower()
        if ext and ext not in BOOK_EXT:
            continue
        author = _text(cells[1])
        out.append({"md5": digest, "title": title or series or "Untitled", "author": author[:120],
                    "year": _text(cells[3])[:4], "language": _text(cells[4]), "size": _text(cells[6]), "format": ext,
                    "detail": " · ".join(x for x in (author[:80], _text(cells[4]), series[:60]) if x),
                    "url": f"{base}/ads.php?md5={digest}", "source": "libgen"})
        if len(out) >= limit:
            break
    return out


_miss: dict[str, float] = {}


def _keep(key: str, rows: list[dict[str, str]]) -> None:
    now = time.time()
    for k in [k for k, (at, _) in list(_cache.items()) if now - at > 600]:
        _cache.pop(k, None)
    for k in [k for k, at in list(_miss.items()) if now - at > 30]:
        _miss.pop(k, None)
    _cache[key] = (now, rows)


def search(q: str, timeout: float = 12) -> list[dict[str, str]]:
    """Results for `q` (cached 10 min, so 'pick result N' matches what the phone saw). First mirror that answers."""
    key = q.strip().lower()[:120]
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    params = urllib.parse.urlencode([("req", key), ("res", "50"), ("columns[]", "t"), ("columns[]", "a"),
                                     ("objects[]", "f"), ("topics[]", "l"), ("topics[]", "f")])
    miss = _miss.get(key)
    if miss and time.time() - miss < 30:
        raise OSError("no LibGen mirror answered (tried a moment ago)")

    def one(base: str) -> list[dict[str, str]]:
        req = urllib.request.Request(f"{base}/index.php?{params}", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=min(timeout, 8)) as r:  # noqa: S310 - fixed LibGen mirrors
            return parse(r.read(4 << 20).decode("utf-8", "replace"), base)

    # Every mirror at once, first answer wins. A page without results may also be a mirror's error or
    # "are you human" page, so an empty answer only counts when no other mirror has rows shortly after.
    ex = ThreadPoolExecutor(max_workers=max(1, len(MIRRORS)), thread_name_prefix="libgen")
    last: Exception | None = None
    empty = False
    try:
        pending = {ex.submit(one, b) for b in MIRRORS}
        deadline = time.time() + min(timeout, 8) + 2
        while pending and time.time() < deadline:
            done, pending = wait(pending, timeout=max(0.1, deadline - time.time()), return_when=FIRST_COMPLETED)
            for f in done:
                try:
                    rows = f.result()
                except Exception as e:  # noqa: BLE001 - another mirror may still answer
                    last = e
                    continue
                if not rows:
                    if not empty:
                        empty, deadline = True, min(deadline, time.time() + 3)
                    continue
                # best first: EPUB, then the other reading formats
                rows.sort(key=lambda x: (x["format"] != "epub", x["format"] not in ("azw3", "mobi", "pdf")))
                _keep(key, rows)
                return rows
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    if empty:
        _keep(key, [])
        return []
    _miss[key] = time.time()
    raise OSError(f"no LibGen mirror answered ({last or 'timed out'})")


def cards(rows: list[dict[str, str]]) -> list[dict[str, Any]]:
    return [{"md5": r["md5"], "title": r["title"],
             "sub": " · ".join(x for x in (r["format"].upper(), r["size"], r["year"]) if x),
             "detail": r["detail"], "page": r["url"]} for r in rows]


def download(url: str, folder: Any, max_bytes: int = 200 << 20, timeout: float = 45, deadline_s: float = 150) -> Any:
    """Download the book behind a LibGen ads.php?md5= page: its one-time get.php link, into `folder`.
    Returns the saved Path. Raises OSError/ValueError with a plain reason."""
    m = re.match(r"^(https://[a-z0-9.-]+)/ads\.php\?md5=([0-9a-f]{32})$", url or "")
    if not m or m.group(1) not in MIRRORS:
        raise ValueError("not a LibGen book page")
    base, digest = m.group(1), m.group(2)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    started = time.time()
    with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 - fixed LibGen mirrors
        page = r.read(2 << 20).decode("utf-8", "replace")
    g = re.search(r'href="(get\.php\?md5=' + digest + r'&(?:amp;)?key=[A-Za-z0-9]+)"', page)
    if not g:
        raise OSError("LibGen did not offer a download for that book right now")
    link = f"{base}/{html.unescape(g.group(1))}"
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(link, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
        cd = r.headers.get("Content-Disposition") or ""
        name = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)', cd)
        fname = urllib.parse.unquote(name.group(1)) if name else f"{digest}.epub"
        fname = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", fname).strip(" .") or f"{digest}.epub"
        stem, _, ext = fname.rpartition(".")
        fname = f"{re.sub(r' ?libgen\.[a-z]+$', '', stem)[:140].strip()}.{ext}" if stem else fname   # keep the extension
        if fname.rsplit(".", 1)[-1].lower() not in BOOK_EXT:
            raise ValueError("that download is not a book file")
        dest = folder / fname
        tmp = dest.with_suffix(dest.suffix + ".part")
        total = 0
        try:
            with open(tmp, "wb") as out:
                while chunk := r.read(1 << 16):
                    total += len(chunk)
                    if time.time() - started > deadline_s:   # a trickling mirror must not hold a worker
                        raise OSError("the book mirror is too slow right now - try again later")
                    if total > max_bytes:
                        raise ValueError("that file is larger than the book size limit")
                    out.write(chunk)
            if getattr(r, "length", None):   # read(n) ends quietly when the connection drops
                raise OSError("the download was cut off - try again")
            if total < 1024:
                raise OSError("LibGen sent an empty file")
            n = 1
            while dest.exists() and dest.stat().st_size != total:   # another book with this name: keep both
                dest = folder / f"{Path(fname).stem} ({n}){Path(fname).suffix}"
                n += 1
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
    return dest
