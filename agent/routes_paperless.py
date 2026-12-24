"""Paperless-ngx from the phone: full-text search, download a document, send it a new file. Manager devices only.

  GET  /v1/paperless/status                    {ok, documents, pending?}
  GET  /v1/paperless/search?q=&page=&size=     {q, count, more, results: [HIT]}
  GET  /v1/paperless/recent?size=              {count, results: [{id, title, created, added, file_name, download, file}]}
  GET  /v1/paperless/doc/{id}/thumb            image/webp thumbnail for a document card (Paperless's own thumb)
  GET  /v1/paperless/doc/{id}/download?original=0|1&offset=&length=
                                               the PDF (archived version) or the original, exactly like /v1/files/read: offset >= 0 =
                                               one piece of at most 4 MB, a Range header = 206, else the whole file up to 64 MB;
                                               headers x-file-size and x-file-name (URL-encoded). The agent keeps a downloaded copy
                                               (paperless-cache/, per document version) so the pieces come from disk.
  HIT = {id, title, snippet, created, added, tags, tag_names, score, mime_type, file_name, download, file}
        tag_names = tag labels for the card (tags keeps Paperless's ids).
        download = "/v1/paperless/doc/{id}/download" (always works);  file = {root, path, size} when the same original
        is also in a file-manager root (same name, and the same size / MD5 as Paperless's original), else null -
        then the phone can open it with /v1/files/read like any other file.
  POST /v1/paperless/upload?name=&title=       raw bytes   (or JSON {name, data: base64, title?})  -> {task, name}
Search and recent rows also carry `summary` + `summary_state` (the AI summary, routes_docai.py); that module (automatic import
of new documents, the summaries, GET /v1/paperless/doc/{id}, /v1/paperless/ai) is loaded at the end of this one.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import time
import urllib.error
from typing import Any

from fastapi import Depends, HTTPException, Request, Response

import paperless as pl_mod
from integrations import short_error
from server_app import CONFIG_PATH, app, manager_auth
from smart import integrations

CACHE = CONFIG_PATH.parent / "paperless-cache"
ROOT_ORDER = ("paperless", "cloud", "downloads")  # where a matching original is looked for first
MD5_MAX = 256 * 1024 * 1024

UPLOAD_MAX = 64 * 1024 * 1024


def client() -> pl_mod.Paperless:
    c = integrations.get("paperless")
    if not c:
        raise HTTPException(409, "Paperless is not connected yet (Server > Integrations)")
    return pl_mod.Paperless(c["url"], c.get("token", ""))


async def _call(fn: Any, *a: Any) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(fn, *a)
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise HTTPException(404, "no such document in Paperless") from None
        raise HTTPException(502, "Paperless: " + short_error(e)) from None
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "Paperless: " + short_error(e)) from None


def _md5(path: Any) -> str:  # noqa: ANN401
    h = hashlib.md5()  # noqa: S324 - Paperless's own checksum is MD5
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def attach_files(pl: pl_mod.Paperless, hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give each hit `file: {root, path, size}` when its original also sits in a file-manager root: same name, then the
    same size as Paperless's original (and the same MD5 when several have that size)."""
    import routes_files

    try:
        found = routes_files.index.by_name(h.get("file_name", "") for h in hits)
    except Exception:  # noqa: BLE001 - no index yet: downloads still work
        return hits
    for h in hits:
        cands = found.get(str(h.get("file_name", "")).lower(), [])
        if not cands:
            continue
        try:
            meta = pl.metadata(h["id"])
        except Exception:  # noqa: BLE001
            meta = {}
        size, md5 = meta.get("original_size"), meta.get("original_checksum")
        if size is not None:
            cands = [c for c in cands if c["size"] == size]
        if len(cands) > 1 and md5:
            same = []
            for c in cands[:4]:
                try:
                    path = routes_files.files.file(c["root"], c["path"])
                    if c["size"] <= MD5_MAX and _md5(path) == md5:
                        same.append(c)
                except Exception:  # noqa: BLE001
                    pass
            cands = same or cands
        if not cands or (size is None and len(cands) > 1):
            continue
        cands.sort(key=lambda c: next((i for i, r in enumerate(ROOT_ORDER) if c["root"].startswith(r)), len(ROOT_ORDER)))
        h["file"] = {"root": cands[0]["root"], "path": cands[0]["path"], "size": cands[0]["size"]}
    return hits


TAG_NAMES: dict[str, Any] = {"at": 0.0, "names": {}}


def tag_labels(pl: pl_mod.Paperless, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add `tag_names` to card rows. The tag list is small and changes rarely, so keep it in memory for 5 minutes."""
    now = time.monotonic()
    if not TAG_NAMES["names"] or now - TAG_NAMES["at"] > 300:
        try:
            r = pl.http.call("/api/tags/?page_size=1000")
            raw = r.get("results") if isinstance(r, dict) else r
            TAG_NAMES["names"] = {int(t.get("id")): str(t.get("name") or f"Tag {t.get('id')}") for t in (raw or [])}
        except Exception:  # noqa: BLE001 - tags are a label, never a reason to fail the list
            TAG_NAMES["names"] = TAG_NAMES["names"] or {}
        TAG_NAMES["at"] = now
    names: dict[int, str] = TAG_NAMES["names"]
    for h in rows:
        ids = h.get("tags") or []
        h["tag_names"] = [names.get(int(x), f"Tag {x}") if str(x).isdigit() else str(x) for x in ids]
    return rows


async def search(q: str, page: int = 1, size: int = 25) -> dict[str, Any]:
    pl = client()
    r = await _call(pl.search, q, page, size)
    r["results"] = await asyncio.to_thread(attach_files, pl, r.get("results") or [])
    r["results"] = await asyncio.to_thread(tag_labels, pl, r["results"])
    r["results"] = await asyncio.to_thread(_annotate, r["results"])
    return r


def _annotate(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each document's AI summary (routes_docai, kept on this server), when it has one."""
    try:
        import routes_docai
    except Exception:  # noqa: BLE001 - the summaries are an extra
        return rows
    return routes_docai.annotate(rows)


@app.get("/v1/paperless/status", dependencies=[Depends(manager_auth)])
async def paperless_status() -> Any:  # noqa: ANN401
    return await _call(client().status)


@app.get("/v1/paperless/search", dependencies=[Depends(manager_auth)])
async def paperless_search(q: str = "", page: int = 1, size: int = 25) -> Any:  # noqa: ANN401
    return await search(q, page, size)


@app.get("/v1/paperless/recent", dependencies=[Depends(manager_auth)])
async def paperless_recent(size: int = 20) -> Any:  # noqa: ANN401
    pl = client()
    r = await _call(pl.recent, max(1, min(int(size), 100)))
    # paperless.recent() leaves tags out; a small fields-only list adds them without changing that helper.
    try:
        more = await asyncio.to_thread(pl.http.call, f"/api/documents/?ordering=-added&page_size={max(1, min(int(size), 100))}&fields=id,tags")
        by_id = {str(d.get("id")): d.get("tags") or [] for d in (more.get("results") if isinstance(more, dict) else more) or []}
        for h in r.get("results") or []:
            h["tags"] = by_id.get(str(h.get("id")), [])
    except Exception:  # noqa: BLE001 - tags are extra; the cards still work without them
        pass
    r["results"] = await asyncio.to_thread(attach_files, pl, r.get("results") or [])
    r["results"] = await asyncio.to_thread(tag_labels, pl, r["results"])
    r["results"] = await asyncio.to_thread(_annotate, r["results"])
    return r


@app.get("/v1/paperless/doc/{doc_id}/thumb", dependencies=[Depends(manager_auth)])
async def paperless_thumb(doc_id: int) -> Response:
    """Paperless renders its own small WebP thumb; just proxy it (manager auth, no new server storage)."""
    def fetch() -> tuple[bytes, str]:
        return client().http.raw(f"/api/documents/{int(doc_id)}/thumb/")

    data, ctype = await _call(fetch)
    return Response(content=data, media_type=str(ctype) if str(ctype).startswith("image/") else "image/webp",
                    headers={"cache-control": "private, max-age=3600"})


@app.get("/v1/paperless/doc/{doc_id}/download", dependencies=[Depends(manager_auth)])
async def paperless_download(request: Request, doc_id: int, original: int = 0, offset: int = -1, length: int = 4 * 1024 * 1024) -> Any:  # noqa: ANN401
    import routes_files

    path, ctype, name = await _call(client().fetch_to, doc_id, bool(original), CACHE)
    return await asyncio.to_thread(routes_files.piece_response, request, path, offset, length, ctype, name)


@app.post("/v1/paperless/upload", dependencies=[Depends(manager_auth)])
async def paperless_upload(request: Request) -> Any:  # noqa: ANN401
    q = request.query_params
    if "name" in q:
        name, title, data = q.get("name", ""), q.get("title", ""), await request.body()
    else:
        try:
            b = await request.json()
            name, title = str(b.get("name", "")), str(b.get("title", ""))
            data = base64.b64decode(str(b.get("data", "")), validate=True)
        except Exception:  # noqa: BLE001
            raise HTTPException(400, "send the file as raw bytes with ?name=, or JSON {name, data: base64}") from None
    if len(data) > UPLOAD_MAX:
        raise HTTPException(413, "that file is too big for one upload")
    return await _call(client().upload, name or "document.pdf", data, title)


import routes_docai  # noqa: E402,F401 - automatic import + AI summaries (needs client() above)
