"""Optional book search and download from a mirror the owner names (R18). OFF unless config.toml says

    [annas]
    enabled = true
    mirror = "https://<the mirror you use>"
    flaresolverr = "http://127.0.0.1:8191"   # optional; solves the mirror's browser check

Nothing is bundled and no address is built in: whether and where to use it is the owner's decision (and
responsibility). Searching reads the mirror's search page; a download takes a direct file link the owner picks, keeps
only book formats, caps the size, runs the antivirus, and files the book in the first library books folder.
"""

from __future__ import annotations

import html
import json
import re
import shutil
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

BOOK_EXT = {"pdf", "epub", "mobi", "azw3", "azw", "fb2", "djvu", "cbz", "cbr", "zip", "rar", "txt", "docx", "rtf", "odt"}
MAX_BYTES = 400 * 1024 * 1024
LINK = re.compile(r'<a[^>]+href="(/md5/([0-9a-fA-F]{32}))"[^>]*>(.*?)</a>', re.S)
TAG = re.compile(r"<[^>]+>")
SIZE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:KB|MB|GB)\b", re.I)
YEAR = re.compile(r"\b(?:19|20)\d{2}\b")


def parse_results(page: str, limit: int = 40) -> list[dict[str, str]]:
    """Result rows from a search page: md5, title text and the page path."""
    seen: dict[str, dict[str, str]] = {}
    for path, md5, inner in LINK.findall(page):
        text = " ".join(html.unescape(TAG.sub(" ", inner)).split())
        row = seen.setdefault(md5.lower(), {"md5": md5.lower(), "path": path, "title": ""})
        if len(text) > len(row["title"]):
            row["title"] = text[:200]
    return [r for r in seen.values() if r["title"]][:limit]


def safe_name(url: str) -> str | None:
    """A file name from the link, only if it is a book format."""
    name = re.split(r"[\\/]", urllib.parse.unquote(urllib.parse.urlparse(url).path))[-1]
    name = re.sub(r"[^\w .()\[\]-]", "_", name).strip(" .")[:150]
    return name if name.rsplit(".", 1)[-1].lower() in BOOK_EXT and "." in name else None


class Annas:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.enabled = bool(cfg.get("enabled", False))
        self.mirror = str(cfg.get("mirror", "") or "").rstrip("/")
        # Optional FlareSolverr (already running on this machine) solves the mirror's browser check for us.
        fs = str(cfg.get("flaresolverr", "") or "").strip().rstrip("/")
        self.flaresolverr = fs if fs.startswith("http://") or fs.startswith("https://") else ""
        self._fs_session = ""
        self._cookies = ""
        self._ua = "Mozilla/5.0 (Homelab)"
        if not self.mirror.startswith("https://"):
            self.enabled = False

    def _fs_call(self, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self.flaresolverr + "/v1", data=data,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - owner-configured local service
            return json.loads(r.read(2_000_000))

    def _page(self, url: str, timeout: float) -> str:
        """Fetch a mirror page. Uses FlareSolverr when set, so a 403/challenge is handled by a real browser."""
        if not self.flaresolverr:
            req = urllib.request.Request(url, headers={"User-Agent": self._ua})
            with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - https only, checked in __init__
                return r.read(3_000_000).decode("utf-8", "replace")
        if not self._fs_session:
            out = self._fs_call({"cmd": "sessions.create", "session": "homelab-annas"}, min(timeout, 30))
            if out.get("status") != "ok":
                raise OSError(f"FlareSolverr could not start a session ({out.get('message', 'unknown error')})")
            self._fs_session = "homelab-annas"
        out = self._fs_call({"cmd": "request.get", "url": url, "session": self._fs_session,
                             "maxTimeout": int(timeout * 1000)}, timeout + 70)
        if out.get("status") != "ok":
            raise OSError(f"FlareSolverr could not open the mirror ({out.get('message', 'unknown error')})")
        sol = out.get("solution") or {}
        # Keep the solved cookies and user-agent for the file download below.
        self._cookies = "; ".join(f"{c.get('name')}={c.get('value')}" for c in (sol.get("cookies") or []) if c.get("name"))
        self._ua = str(sol.get("userAgent") or self._ua)
        page = str(sol.get("response") or "")
        if not page:
            raise OSError("FlareSolverr returned an empty page from the mirror")
        if "ddg-captcha" in page or "Checking your browser" in page:
            raise OSError("the mirror is showing a browser check FlareSolverr couldn't pass; try another mirror")
        return page

    def search(self, query: str, timeout: float = 20) -> list[dict[str, str]]:
        if not self.enabled:
            raise PermissionError("book search is off (see [annas] in config.toml)")
        page = self._page(self.search_url(query), timeout)
        rows = enrich_results(page, parse_results(page))
        for row in rows:
            row["url"] = self.mirror + row["path"]
        return rows

    def search_url(self, query: str) -> str:
        """The mirror's search address, for a settings preview (nothing is fetched)."""
        return f"{self.mirror}/search?q={urllib.parse.quote(query.strip()[:120])}"

    def fetch(self, url: str, folder: Path, timeout: float = 60) -> Path:
        """Download one book file into `folder` (a '.part' first). The caller scans it before it is kept."""
        if not self.enabled:
            raise PermissionError("book search is off")
        if not url.startswith("https://"):
            raise ValueError("use an https link to the file")
        name = safe_name(url)
        if name is None:
            raise ValueError("that link is not a book file (pdf, epub, mobi, azw3, fb2, djvu, cbz, cbr, zip, rar, txt)")
        folder.mkdir(parents=True, exist_ok=True)
        dst = folder / name
        n = 1
        while dst.exists():
            dst = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
            n += 1
        part = dst.with_name(dst.name + ".part")
        headers = {"User-Agent": self._ua}
        if self._cookies:
            headers["Cookie"] = self._cookies   # the session FlareSolverr solved, so the file link still works
        req = urllib.request.Request(url, headers=headers)
        got = 0
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r, open(part, "wb") as f:  # noqa: S310
                while chunk := r.read(1 << 20):
                    got += len(chunk)
                    if got > MAX_BYTES:
                        raise ValueError("that file is bigger than 400 MB")
                    f.write(chunk)
                if getattr(r, "length", None):   # read(n) ends quietly when the connection drops
                    raise OSError("the download was cut off - try again")
            if got < 1024:
                raise ValueError("the link gave no file (it may need a sign-in or a captcha in a browser)")
            shutil.move(str(part), str(dst))
        finally:
            part.unlink(missing_ok=True)
        return dst


# --------------------------------------------------------------------------- status helpers
def is_book_file(name: str) -> bool:
    """Whether a file name has a recognised book extension."""
    return "." in str(name) and str(name).rsplit(".", 1)[-1].lower() in BOOK_EXT


def ext_label(name: str) -> str:
    """A short uppercase label for a book file's format."""
    return str(name).rsplit(".", 1)[-1].upper() if "." in str(name) else "FILE"


def size_cap_text() -> str:
    """The download size cap in plain language, for a settings card."""
    return f"up to {MAX_BYTES // (1024 * 1024)} MB per book"


def result_line(row: dict[str, str]) -> str:
    """One line for a search result: title and format."""
    r = row or {}
    title = str(r.get("title") or "Untitled")[:70]
    return f"{title} - {ext_label(title)}" if "." in title else title


def results_summary(rows: list[dict[str, str]]) -> dict[str, Any]:
    """A status card for a search result list: count and a one-liner."""
    n = len(rows or [])
    return {"count": n, "text": f"{n} result{'s' if n != 1 else ''}" if n else "no results"}


def enrich_results(page: str, rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Add the little details a Radarr/Prowlarr-style result card shows: format, size, year and a snippet.

    The mirror's markup changes often, so this reads the text around each result link with loose patterns and
    leaves a field empty when it cannot be found. It never changes the md5, title or path used for a download.
    """
    for row in rows or []:
        md5 = str(row.get("md5") or "")
        m = re.search(r'href="/md5/' + re.escape(md5) + r'"', page or "", re.I)
        chunk = page[m.start(): m.start() + 1600] if m else ""
        text = " ".join(html.unescape(TAG.sub(" ", chunk)).split())
        fmt = next((e.upper() for e in sorted(BOOK_EXT) if re.search(r"\b" + e + r"\b", text, re.I)), "")
        size = SIZE.search(text)
        year = YEAR.search(text)
        row.setdefault("format", fmt)
        row.setdefault("size", size.group(0) if size else "")
        row.setdefault("year", year.group(0) if year else "")
        row.setdefault("detail", text[:160])
    return rows


def result_card(row: dict[str, str]) -> dict[str, str]:
    """A phone-friendly result: title, two short lines, format badge and a page link (no raw file link)."""
    r = row or {}
    title = str(r.get("title") or "Untitled").strip()[:200]
    fmt = str(r.get("format") or "").upper() or ext_label(title)
    bits = [fmt, str(r.get("size") or ""), str(r.get("year") or "")]
    sub = " · ".join(b for b in bits if b)
    return {"md5": str(r.get("md5") or ""), "title": title, "sub": sub,
            "detail": str(r.get("detail") or "")[:160], "page": str(r.get("url") or "")}


def cards(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """A whole result list shaped for the book page's search sheet."""
    return [result_card(r) for r in (rows or [])]


def limits() -> dict[str, Any]:
    """What the finder can do, for a 'how this works' card next to the search box."""
    return {"query_chars": 120, "max_results": 40, "max_bytes": MAX_BYTES,
            "cap_text": size_cap_text(), "formats": sorted(BOOK_EXT)}
