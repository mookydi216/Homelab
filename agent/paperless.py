"""Paperless-ngx: full-text search over the scanned / filed documents, download one, and hand it a new file.

Signs in with an API token (`Authorization: Token ...`, made in Paperless under the user's profile). Search uses
Paperless's own full-text index (`/api/documents/?query=`); the highlights it returns become a plain-text snippet.
"""

from __future__ import annotations

import html
import os
import re
import secrets
import shutil
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from integrations import Http, multipart

TAG_RE = re.compile(r"<[^>]+>")
CACHE_MAX = 2 * 1024 ** 3  # downloaded documents kept for piece-wise reads (oldest used go first)
CACHE_AGE = 2 * 86400


def prune_cache(cache: Path, max_bytes: int = CACHE_MAX, max_age: float = CACHE_AGE) -> None:
    files = sorted((p for p in cache.glob("*.bin")), key=lambda p: p.stat().st_mtime)
    total = sum(p.stat().st_size for p in files)
    now = time.time()
    for p in files:
        if total <= max_bytes and now - p.stat().st_mtime < max_age:
            break
        total -= p.stat().st_size
        p.unlink(missing_ok=True)
        p.with_suffix(".type").unlink(missing_ok=True)


def snippet(highlights: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(TAG_RE.sub("", highlights or ""))).strip()[:400]


class Paperless:
    def __init__(self, url: str, token: str, http: Http | None = None) -> None:
        self.http = http or Http(url.rstrip("/"), {"Authorization": f"Token {token}"}, timeout=20)

    def status(self) -> dict[str, Any]:
        d = self.http.call("/api/documents/?page_size=1&fields=id")
        out: dict[str, Any] = {"ok": True, "documents": d.get("count", 0)}
        try:
            t = self.http.call("/api/tasks/?status=PENDING&page_size=1")
            out["pending"] = t.get("count") if isinstance(t, dict) else len(t or [])
        except Exception:  # noqa: BLE001
            pass
        return out

    def search(self, q: str, page: int = 1, size: int = 25) -> dict[str, Any]:
        q = str(q or "").strip()
        if not q:
            return {"q": q, "count": 0, "results": []}
        qs = urllib.parse.urlencode({"query": q, "page": max(1, int(page)), "page_size": max(1, min(int(size), 100))})
        r = self.http.call(f"/api/documents/?{qs}")
        rows = []
        for d in r.get("results") or []:
            hit = d.get("__search_hit__") or {}
            rows.append({"id": d.get("id"), "title": d.get("title", ""), "created": d.get("created_date") or d.get("created", ""),
                         "added": d.get("added", ""), "snippet": snippet(hit.get("highlights", "")) or (d.get("content") or "")[:200].strip(),
                         "score": hit.get("score"), "file_name": d.get("original_file_name") or "", "tags": d.get("tags") or [],
                         "mime_type": d.get("mime_type") or "", "download": f"/v1/paperless/doc/{d.get('id')}/download", "file": None})
        return {"q": q, "count": r.get("count", len(rows)), "results": rows, "more": bool(r.get("next"))}

    def recent(self, size: int = 20) -> dict[str, Any]:
        r = self.http.call(f"/api/documents/?ordering=-added&page_size={max(1, min(int(size), 100))}")
        return {"results": [{"id": d.get("id"), "title": d.get("title", ""), "created": d.get("created_date") or d.get("created", ""),
                             "added": d.get("added", ""), "file_name": d.get("original_file_name") or "",
                             "download": f"/v1/paperless/doc/{d.get('id')}/download", "file": None} for d in r.get("results") or []],
                "count": r.get("count", 0)}

    def metadata(self, doc_id: int) -> dict[str, Any]:
        """original_checksum (MD5), original_size, original_mime_type, archive_size, ... (Paperless's metadata view)."""
        return self.http.call(f"/api/documents/{int(doc_id)}/metadata/") or {}

    def _name(self, meta: dict[str, Any], did: int, original: bool) -> str:
        return ((meta.get("original_file_name") if original else meta.get("archived_file_name")) or meta.get("original_file_name")
                or f"document-{did}.pdf")

    def download(self, doc_id: int, original: bool = False) -> tuple[bytes, str, str]:
        """(bytes, content type, file name) - for small files; big ones go through `fetch_to`."""
        did = int(doc_id)
        meta = self.http.call(f"/api/documents/{did}/")
        data, ctype = self.http.raw(f"/api/documents/{did}/download/" + ("?original=true" if original else ""), limit=512 * 1024 * 1024)
        return data, ctype, self._name(meta, did, original)

    def fetch_to(self, doc_id: int, original: bool, cache: Path) -> tuple[Path, str, str]:
        """The document as a file in `cache`, downloaded once per version (Paperless's `modified` time is in the cache name),
        so the phone can read it in pieces without the agent holding it in memory. (path, content type, file name)"""
        did = int(doc_id)
        meta = self.http.call(f"/api/documents/{did}/")
        name = self._name(meta, did, original)
        stamp = re.sub(r"[^0-9A-Za-z]", "", str(meta.get("modified") or meta.get("added") or ""))[:20]
        cache.mkdir(parents=True, exist_ok=True)
        dst = cache / f"{did}-{'o' if original else 'a'}-{stamp}.bin"
        ctype_file = dst.with_suffix(".type")
        if dst.is_file() and ctype_file.is_file():
            os.utime(dst)
            return dst, ctype_file.read_text().strip() or "application/octet-stream", name
        for old in cache.glob(f"{did}-{'o' if original else 'a'}-*"):  # an older version of this document
            if not old.name.startswith(dst.stem):   # (another request may be fetching this same version now)
                old.unlink(missing_ok=True)
        req = urllib.request.Request(self.http.base + f"/api/documents/{did}/download/" + ("?original=true" if original else ""), headers=self.http.headers)
        tmp = dst.with_name(f"{dst.stem}-{secrets.token_hex(4)}.tmp")   # the phone asks for several pieces at once: each its own file
        with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:  # noqa: S310 - the owner chose this address
            ctype = r.headers.get("Content-Type", "application/octet-stream")
            shutil.copyfileobj(r, f, 1024 * 1024)
        ctype_file.write_text(ctype)
        os.replace(tmp, dst)
        prune_cache(cache)
        return dst, ctype, name

    def upload(self, name: str, data: bytes, title: str = "") -> dict[str, Any]:
        if not data:
            raise ValueError("the file is empty")
        fields = {"title": title.strip()} if title.strip() else {}
        body, ctype = multipart(fields, {"document": (name or "document.pdf", data, "application/octet-stream")})
        out, _ = self.http.raw("/api/documents/post_document/", body, "POST", {"Content-Type": ctype, "Accept": "application/json"})
        task = out.decode(errors="replace").strip().strip('"')
        return {"task": task, "name": name}


# --------------------------------------------------------------------------- status helpers
def doc_line(doc: dict[str, Any]) -> str:
    """One line for a document search result: title, date and a short snippet."""
    d = doc or {}
    title = str(d.get("title") or d.get("file_name") or "Untitled")
    date = str(d.get("created") or d.get("added") or "")[:10]
    line = title + (f" ({date})" if date else "")
    snip = str(d.get("snippet") or "")[:70]
    return line + (f" - {snip}" if snip else "")


def results_summary(result: dict[str, Any]) -> dict[str, Any]:
    """A card for a search result: count, whether more pages exist and a one-liner."""
    r = result or {}
    n = int(r.get("count") or 0)
    q = str(r.get("q") or "")
    return {"count": n, "more": bool(r.get("more")),
            "text": f"{n} document{'s' if n != 1 else ''} found" + (f" for “{q}”" if q else "")}


def status_line(status: dict[str, Any]) -> str:
    """One-line Paperless health for a status card: connection, documents and pending tasks."""
    s = status or {}
    if not s.get("ok"):
        return "Paperless: not connected"
    bits = [f"{s.get('documents', 0)} documents"]
    if "pending" in s:
        bits.append(f"{s.get('pending', 0)} pending")
    return "Paperless: " + " · ".join(bits)


def date_label(value: str) -> str:
    """An ISO date string as a short friendly label ('2026-11-20' -> '20 Nov 2026')."""
    s = str(value or "")
    if len(s) < 10:
        return s or "unknown"
    y, m, d = s[:4], s[5:7], s[8:10]
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    try:
        return f"{int(d)} {months[int(m) - 1]} {y}"
    except (ValueError, IndexError):
        return s[:10]


def kind_label(mime: str) -> str:
    """A friendly file-kind word from a MIME type, for a result chip."""
    m = str(mime or "")
    if "pdf" in m:
        return "PDF"
    if "image" in m:
        return "Image"
    if "wordprocessing" in m or "msword" in m:
        return "Word document"
    if "spreadsheet" in m:
        return "Spreadsheet"
    if m.startswith("text/"):
        return "Text"
    return (m.split("/")[-1] or "document").upper()
