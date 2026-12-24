"""Find and add free books from sources that publish them for download (R18b): Project Gutenberg (public-domain
books, search through its OPDS catalogue), Standard Ebooks (carefully made public-domain epubs) and, since 2026-12-17
(Anna's Archive went offline; owner asked for a replacement - only lawful sources), the Internet Archive's texts that
it offers for free download (public-domain scans; lending-only books are excluded). The server
builds the download address itself from the book's id, only ever fetches from those two sites over https, caps the
size, and the caller runs the antivirus before the book is kept.
"""

from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MAX_BYTES = 200 * 1024 * 1024
HOSTS = {"www.gutenberg.org", "gutenberg.org", "standardebooks.org", "www.standardebooks.org", "archive.org"}
ARCHIVE_COLLECTIONS = ("americana", "gutenberg", "googlebooks", "toronto", "europeanlibraries", "cdl", "university_of_toronto")
UA = {"User-Agent": "Mozilla/5.0 (Homelab)"}
TAG = re.compile(r"<[^>]+>")
SE_ITEM = re.compile(r'<li typeof="schema:Book" about="(/ebooks/[a-z0-9/\-]+)">(.*?)</li>', re.S)
SE_NAME = re.compile(r'property="schema:name">([^<]+)<')
GB_ENTRY = re.compile(r"<entry>(.*?)</entry>", re.S)


def parse_standard(page: str, limit: int = 20) -> list[dict[str, str]]:
    """Result rows from a Standard Ebooks search page."""
    out = []
    for path, inner in SE_ITEM.findall(page):
        names = [html.unescape(n).strip() for n in SE_NAME.findall(inner)]
        if not names:
            continue
        out.append({"source": "standardebooks", "id": path.removeprefix("/ebooks/"), "title": names[0][:160],
                    "author": (names[1] if len(names) > 1 else "")[:100]})
        if len(out) >= limit:
            break
    return out


def parse_gutenberg(xml: str, limit: int = 20) -> list[dict[str, str]]:
    """Result rows from a Project Gutenberg OPDS search (books only, not the 'Authors' sections)."""
    out = []
    for e in GB_ENTRY.findall(xml):
        m = re.search(r"<id>https://www\.gutenberg\.org/ebooks/(\d+)\.opds</id>", e)
        t = re.search(r"<title>(.*?)</title>", e, re.S)
        if not m or not t:
            continue
        a = re.search(r"<content[^>]*>(.*?)</content>", e, re.S)
        out.append({"source": "gutenberg", "id": m.group(1), "title": html.unescape(t.group(1)).strip()[:160],
                    "author": html.unescape(TAG.sub("", a.group(1))).strip()[:100] if a else ""})
        if len(out) >= limit:
            break
    return out


def parse_archive(data: dict, limit: int = 12) -> list[dict[str, str]]:
    """Rows from an archive.org advancedsearch answer (only items anyone may download)."""
    out = []
    for d in ((data or {}).get("response") or {}).get("docs") or []:
        ident = str(d.get("identifier") or "")
        if not re.fullmatch(r"[A-Za-z0-9._-]{3,100}", ident):
            continue
        creator = d.get("creator") or ""
        if isinstance(creator, list):
            creator = creator[0] if creator else ""
        out.append({"source": "archive", "id": ident, "title": str(d.get("title") or ident)[:160], "author": str(creator)[:100],
                    "site": "Internet Archive"})
        if len(out) >= limit:
            break
    return out


def archive_file(ident: str) -> tuple[str, str]:
    """The item's best book file: an epub, else a pdf. -> (url, ext)."""
    meta = json.loads(_get(f"https://archive.org/metadata/{ident}", 3_000_000).decode("utf-8", "replace"))
    if (meta.get("metadata") or {}).get("access-restricted-item") in (True, "true"):
        raise ValueError("that book is lending-only")
    files = [f for f in meta.get("files") or [] if isinstance(f, dict) and f.get("name")]
    for ext in ("epub", "pdf"):
        cands = [f for f in files if str(f["name"]).lower().endswith("." + ext) and "_text" not in str(f["name"]).lower()]
        if cands:
            name = min(cands, key=lambda f: int(f.get("size") or 0) or 1 << 40)["name"]
            return f"https://archive.org/download/{ident}/{urllib.parse.quote(name)}", ext
    raise ValueError("that item has no epub or pdf")


def download_url(source: str, ident: str) -> str:
    if source == "gutenberg" and re.fullmatch(r"\d{1,8}", ident):
        return f"https://www.gutenberg.org/ebooks/{ident}.epub3.images"
    if source == "standardebooks" and re.fullmatch(r"[a-z0-9\-]+(/[a-z0-9\-]+){1,3}", ident):
        return f"https://standardebooks.org/ebooks/{ident}/downloads/{ident.replace('/', '_')}.epub"
    raise ValueError("unknown book")


def _host_ok(url: str, hosts: set[str] | frozenset[str] = frozenset(HOSTS)) -> bool:
    p = urllib.parse.urlparse(url)
    h = (p.hostname or "").lower()
    # archive.org serves each file from one of its own storage hosts (ia800100.us.archive.org)
    return p.scheme == "https" and (h in hosts or ("archive.org" in hosts and h.endswith(".archive.org")))


def _curl(url: str, dst: Path | None, limit: int, timeout: float, hosts: set[str] | frozenset[str] = frozenset(HOSTS)) -> bytes:
    """Same download through curl, which finds the certificate chain Python's store lacks (gutenberg.org)."""
    exe = shutil.which("curl") or shutil.which("curl.exe")
    if not exe:
        raise OSError("could not make a secure connection")
    cmd = [exe, "-sSL", "--max-time", str(int(timeout)), "--max-filesize", str(limit), "--proto", "=https", "--proto-redir", "=https",
           "-A", UA["User-Agent"], "-w", "\n%{url_effective}"]
    if dst is not None:
        cmd += ["-o", str(dst)]
    r = subprocess.run(cmd + [url], capture_output=True, timeout=timeout + 10)  # noqa: S603
    if r.returncode != 0:
        raise OSError(r.stderr.decode("utf-8", "replace").strip()[:150] or f"curl failed ({r.returncode})")
    body, _, final = r.stdout.rpartition(b"\n")
    if not _host_ok(final.decode("utf-8", "replace").strip(), hosts):
        raise OSError("the site sent us somewhere else")
    return body


def _get(url: str, limit: int = 3_000_000, timeout: float = 25, hosts: set[str] | frozenset[str] = frozenset(HOSTS)) -> bytes:
    if not _host_ok(url, hosts):
        raise ValueError("not an allowed site")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:  # noqa: S310 - https + host checked
            if not _host_ok(r.geturl(), hosts):
                raise OSError("the site sent us somewhere else")
            return r.read(limit)
    except (OSError, ValueError) as e:
        if "CERTIFICATE" not in str(e).upper():
            raise
        return _curl(url, None, limit, timeout, hosts)


def search(query: str, site: str = "") -> list[dict[str, str]]:
    """Built-in sites, plus every site the owner added (or only `site`, to test one)."""
    import custom_sites
    if site:
        return custom_sites.search(custom_sites.find(site), query)
    rows: list[dict[str, str]] = []
    err: OSError | None = None
    try:
        rows = _search_builtin(query)
    except OSError as e:
        err = e
    extra = custom_sites.search_all(query)
    if err and not extra and not custom_sites.load():
        raise err
    return rows + extra


def _search_builtin(query: str) -> list[dict[str, str]]:
    q = urllib.parse.quote(query.strip()[:100])

    def standard() -> list[dict[str, str]]:
        return parse_standard(_get(f"https://standardebooks.org/ebooks?query={q}").decode("utf-8", "replace"), 12)

    def gutenberg() -> list[dict[str, str]]:
        return parse_gutenberg(_get(f"https://www.gutenberg.org/ebooks/search.opds/?query={q}", 1_500_000).decode("utf-8", "replace"), 20)

    def archive() -> list[dict[str, str]]:
        coll = " OR ".join(f"collection:{c}" for c in ARCHIVE_COLLECTIONS)
        words = re.sub(r"[^\w ]", " ", query)[:100].split()
        term = " AND ".join(words) or "x"
        aq = urllib.parse.quote(f"(title:({term}) OR creator:({term})) AND mediatype:texts AND NOT access-restricted-item:true AND ({coll})")
        return parse_archive(json.loads(_get(
            f"https://archive.org/advancedsearch.php?q={aq}&fl%5B%5D=identifier&fl%5B%5D=title&fl%5B%5D=creator&rows=15&output=json",
            1_500_000).decode("utf-8", "replace")))

    # side by side: one slow site takes up to 25 s; the rows still come in this order
    rows: list[dict[str, str]] = []
    errors = 0
    with ThreadPoolExecutor(max_workers=3) as pool:
        for job in [pool.submit(f) for f in (standard, gutenberg, archive)]:
            try:
                rows += job.result()
            except (OSError, ValueError):
                errors += 1
    if errors == 3:
        raise OSError("none of the free sites answered")
    return rows


def safe_stem(title: str, author: str) -> str:
    s = f"{title} -- {author}" if author else title
    return re.sub(r"[^\w .,()'&-]", "_", s).strip(" .")[:110] or "book"


def fetch(source: str, ident: str, title: str, author: str, folder: Path, timeout: float = 90) -> Path:
    """Download one epub into `folder`; the caller scans it before it stays."""
    if source.startswith("site:"):
        import custom_sites
        return custom_sites.fetch(custom_sites.find(source[5:]), ident, title, author, folder, timeout)
    ext = "epub"
    if source == "archive" and re.fullmatch(r"[A-Za-z0-9._-]{3,100}", ident):
        url, ext = archive_file(ident)
    else:
        url = download_url(source, ident)
    folder.mkdir(parents=True, exist_ok=True)
    dst = folder / (safe_stem(title, author) + "." + ext)
    n = 1
    while dst.exists():
        dst = folder / f"{safe_stem(title, author)} ({n}).{ext}"
        n += 1
    part = dst.with_name(dst.name + ".part")
    try:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r, open(part, "wb") as f:  # noqa: S310
                if not _host_ok(r.geturl()):
                    raise OSError("the site sent us somewhere else")
                got = 0
                while chunk := r.read(1 << 20):
                    got += len(chunk)
                    if got > MAX_BYTES:
                        raise ValueError("that file is bigger than 200 MB")
                    f.write(chunk)
                if getattr(r, "length", None):   # read(n) ends quietly when the connection drops
                    raise OSError("the download was cut off - try again")
        except (OSError, ValueError) as e:
            if "CERTIFICATE" not in str(e).upper():
                raise
            _curl(url, part, MAX_BYTES, timeout)
        if part.stat().st_size < 2048:
            raise ValueError("the site gave no book")
        shutil.move(str(part), str(dst))
    finally:
        part.unlink(missing_ok=True)
    return dst
