"""The file manager API: the phone's Library > Files tab (file_manager.py does the file work, file_index.py the search).
Manager devices only. The contract below is what the app is built against - keep it stable.

  GET  /v1/files/roots                                  {roots: [{id, name, path_hint, kind, writable, account, exists,
                                                         total, free, used, disk}], disks: [{id, mount, total, free, used, roots}]}
  GET  /v1/files/list?root=&path=&sort=name|size|mtime&desc=0|1&hidden=0|1
                                                        {root, path, entries: [{name, dir, size, mtime, kind}]}
  GET  /v1/files/stat?root=&path=                       {name, dir, size, mtime, kind, path}
  GET  /v1/files/folder?root=&path=                   {name, dir, size (recursive), files, dirs, mtime, path} - one folder's aggregate + the date of the last change inside it
  GET  /v1/files/search?q=&root=&kind=&min_size=&max_size=&limit=&offset=     (root, kind: comma lists)
                                                        {q, total, offset, results: [{root, path, name, dir, size, mtime, kind}], indexed_at}
  GET  /v1/files/recent?limit=&root=&kind=&offset=      {results: [...same rows], indexed_at}
  GET  /v1/files/stats?root=                            {kinds: {kind: {count, bytes}}, files, bytes, dirs, roots: {id: {files, bytes}}, indexed_at, scanning}
  GET  /v1/files/index    POST /v1/files/reindex        the index's state / rescan now
  GET  /v1/files/read?root=&path=&offset=&length=       bytes; offset >= 0 = one piece (at most 4 MB); an HTTP Range header
                                                        works too (206); a whole file over 64 MB must be fetched in pieces
  GET  /v1/files/thumb?root=&path=&size=                image/jpeg (pictures; videos when ffmpeg is installed)
  POST /v1/files/write?root=&path=&offset=&total=&final=&mtime=   raw bytes of one piece
                                                        (or JSON {root, path, offset, data: base64, total?, final?, mtime?})
                                                        {root, path, size, complete, scan?: {ok, detail}}; 409 {detail, size} when offset
                                                        is not where the file ends. complete = final=1, or size reached `total`, or (with
                                                        neither) this piece is taken as the whole file. A complete file is virus-scanned
                                                        like a cloud upload (scan.ok: true clean, null no scanner / could not scan); an
                                                        infected one goes to the root's trash: 422 {detail, infected, root, path, quarantined}
  POST /v1/files/mkdir {root, path}                     {root, path}
  POST /v1/files/rename {root, path, name}              {root, path}
  POST /v1/files/move {root, from, to_root?, to}        {root, path}  (`to` = new path; an existing folder or "" = into it)
  POST /v1/files/copy {root, from, to_root?, to}        {root, path}
  POST /v1/files/delete {root, path | paths: [...]}     {deleted: [{root, path, token}]}  - into <root>/.trash, restorable
  POST /v1/files/delete-permanent {root, path | paths: [...]}  {deleted: [{root, path, bytes, permanent: true}]}
                                                         - explicit permanent delete; NO restore, manager devices only
  GET  /v1/files/trash?root=    POST /v1/files/restore {root, token}    POST /v1/files/trash/empty {root}
  POST /v1/files/content-search?q=   (or {q})           {configured, q, count, hits: [HIT]} - Paperless full-text search (when
                                                        Paperless is connected; configured = that) plus the text of voice memos.
                                                        HIT: {source: paperless|memo, id, title, snippet, created, added, tags, score,
                                                        mime_type, file_name, download, file: {root, path, size} | null}; a memo's file is
                                                        its note in the "notes" root, its download null

The pen client's older file routes share three of these paths (GET /v1/files/list, POST /v1/files/mkdir and
/v1/files/delete): a request that names a `share` (not a `root`) still goes to the pen's handler, unchanged.
Errors: 400 bad/unsafe path, 403 read-only, 404 missing, 409 exists / wrong offset, 413 over quota or too big,
423 the drive is failing (writes frozen).
"""

from __future__ import annotations

import asyncio
import sys
import subprocess
import base64
import mimetypes
import os
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.routing import APIRoute

import file_index
import file_manager as fm_mod
import gaming_pc_files as gpc
import video as video_mod
from file_manager import FileError, Root
from routes_cloud import FFMPEG, FFPROBE, _writes_frozen, media_library
from host_monitor import run
from server_app import CFG, CLOUD_ROOT, CONFIG_PATH, NOTES_DIR, app, auth, cloud, library, manager_auth, profiles, retro_library, scanner
from smart import integrations

READ_PIECE_MAX = 4 * 1024 * 1024
WHOLE_MAX = 64 * 1024 * 1024
WRITE_PIECE_MAX = 16 * 1024 * 1024


def _paperless_inbox() -> Path | None:
    c = integrations.get("paperless") or {}
    if c.get("inbox"):
        return Path(os.path.expanduser(str(c["inbox"])))
    for p in profiles.list():  # the Paperless container consumes <cloud>/<account>/Paperless (or the account's own cloud folder's)
        cands = [CLOUD_ROOT / p["name"] / "Paperless"]
        try:
            cands.insert(0, cloud.profile_root(p["name"]) / "Paperless")
        except Exception:  # noqa: BLE001
            pass
        for cand in cands:
            if cand.is_dir():
                return cand
    return None


def _roots() -> list[Root]:
    accounts = []
    for p in profiles.list():
        try:
            accounts.append((p["name"], cloud.profile_root(p["name"])))
        except Exception:  # noqa: BLE001
            pass
    out = fm_mod.build_roots((CFG.get("files") or {}).get("roots"), library=library.dirs, cloud=accounts,
                             retro=retro_library.root, paperless=_paperless_inbox(), home=Path(os.path.expanduser("~")), notes=NOTES_DIR)
    out.extend(gpc.roots())  # the paired gaming PC's folders, read only, over the home network
    if not (CFG.get("files") or {}).get("roots") and (CFG.get("files") or {}).get("system_roots", True):
        out.extend(fm_mod.system_roots(Path(os.path.expanduser("~"))))   # 2026-12-08: whole drives (manager, not indexed)
    return out


files = fm_mod.FileManager(_roots)


class RootSizes:
    """2026-12-08: each folder root's real size (du), measured at low priority in the background, again every hour."""
    def __init__(self) -> None:
        self.sizes: dict[str, tuple[int, int]] = {}
        self.lock = threading.Lock()

    def get(self) -> dict[str, tuple[int, int]]:
        with self.lock:
            return dict(self.sizes)

    def measure(self) -> None:
        for r in list(files.roots()):
            if r.kind == "system" or r.id.startswith("gpc:") or not r.path.is_dir():
                continue
            try:
                p = subprocess.run(["ionice", "-c3", "nice", "-n", "19", "du", "-sb", "--apparent-size", str(r.path)],
                                   capture_output=True, text=True, timeout=1800)
                n = int(p.stdout.split()[0]) if p.stdout.strip() else None
            except (subprocess.TimeoutExpired, ValueError, OSError):
                n = None
            if n is not None:
                with self.lock:
                    self.sizes[r.id] = (n, int(time.time()))

    def loop(self) -> None:
        time.sleep(120)
        while True:
            try:
                self.measure()
            except Exception as e:  # noqa: BLE001
                print(f"root sizes: {e}", file=sys.stderr)
            time.sleep(3600)


SIZES = RootSizes()
if os.environ.get("HOMELAB_FILES_INDEX", "1") != "0":
    threading.Thread(target=SIZES.loop, daemon=True, name="root-sizes").start()
index = file_index.FileIndex(CONFIG_PATH.parent / "files-index.db", lambda: [r for r in files.roots() if r.kind != "system"],
                             every=float((CFG.get("files") or {}).get("rescan_minutes", 10)) * 60)
if os.environ.get("HOMELAB_FILES_INDEX", "1") != "0":
    index.start(delay=30)


# --------------------------------------------------------------------------- helpers
async def _do(fn: Callable[..., Any], *a: Any, **kw: Any) -> Any:  # noqa: ANN401
    """Run file work off the event loop; file-manager errors become their HTTP status."""
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except FileError as e:
        if e.info:
            return JSONResponse({"detail": str(e), **e.info}, status_code=e.status)
        raise HTTPException(e.status, str(e)) from None
    except PermissionError:
        raise HTTPException(403, "the server may not touch that file") from None
    except FileNotFoundError:
        raise HTTPException(404, "no such file or folder") from None
    except OSError as e:
        raise HTTPException(500, f"the disk said no: {e.strerror or e}") from None


def _parent(rel: str) -> str:
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


def _changed(*places: tuple[str, str]) -> None:
    """Put (root id, path) changes into the search index and the gallery caches, in the background."""
    def work() -> None:
        for rid, rel in places:
            try:
                root = files.root(rid)
                index.refresh_dir(root, _parent(fm_mod.clean_rel(rel)))
                if root.account:
                    media_library.invalidate(root.path)
                    _recount(root.account)
            except Exception:  # noqa: BLE001 - the next index pass catches up
                pass
    threading.Thread(target=work, daemon=True).start()


_recounted: dict[str, float] = {}


def _recount(account: str, every: float = 10.0) -> None:
    if time.time() - _recounted.get(account, 0) >= every:
        _recounted[account] = time.time()
        try:
            cloud.forget_used(account)
            profiles.set_cloud_used(account, cloud.used_bytes(account))
        except KeyError:
            pass


def _room(root: Root, adding: int) -> None:
    """Called before bytes land: the failing-drive freeze, then an account's cloud quota."""
    if _writes_frozen(root.path):
        raise HTTPException(423, "a drive is failing - writes are frozen")
    if root.account and adding > 0:
        p = next((p for p in profiles.list() if p["name"] == root.account), None)
        if p and p["quota"] > 0 and p["used"] + adding > p["quota"]:
            raise HTTPException(413, f"over {root.account}'s cloud quota")


def _guard_write(root_id: str) -> None:
    root = files.root(root_id)
    if _writes_frozen(root.path):
        raise HTTPException(423, "a drive is failing - writes are frozen")


def _csv(v: str) -> list[str]:
    return [x.strip() for x in str(v or "").split(",") if x.strip()]


async def _json(request: Request) -> dict[str, Any]:
    try:
        b = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "send JSON") from None
    if not isinstance(b, dict):
        raise HTTPException(400, "send a JSON object")
    return b


# --------------------------------------------------------------------------- roots, listing, search
@app.get("/v1/files/roots", dependencies=[Depends(manager_auth)])
async def files_roots_v2(refresh: int = 0) -> Any:  # noqa: ANN401
    # review C5 (2026-11-24): this took 93 s on average - every call rebuilt the roots and stat()ed every drive on
    # the busy USB disk. Now roots_view is cached briefly; ?refresh=1 (pull to refresh) still rebuilds at once.
    if refresh:
        files.refresh()
    view = await _do(files.roots_view, bool(refresh))
    if not isinstance(view, dict):
        return view
    out = {**view, "roots": [dict(r) for r in view["roots"]]}   # the cached view stays untouched
    used = await asyncio.to_thread(index.root_bytes)
    real = SIZES.get()
    for r in out["roots"]:
        r["used"] = used.get(r["id"], 0 if r.get("exists") else None)  # empty / not indexed yet = 0, never the whole disk
        # 2026-12-08 (owner: "the size shown on the folders is wrong"): the index sum missed whole folders (Books showed
        # 25 GB with 88 GB of manga in it). The real size, measured in the background with du, wins when known.
        if r["id"] in real:
            r["used"] = real[r["id"]][0]
            r["measured_at"] = real[r["id"]][1]
        if r.get("kind") == "system" and r.get("total") and r.get("free") is not None:
            r["used"] = r["total"] - r["free"]   # a whole drive: what the drive itself says
        if r.get("total") and r.get("free") is not None:
            r["disk_used_pct"] = round((r["total"] - r["free"]) * 100 / r["total"])   # how full the DRIVE is
        meta = gpc.info(r["id"])
        if meta:  # the PC's helper reports its own drive sizes; this root has no local path to stat
            r["exists"] = bool(meta.get("exists", True))
            r["total"] = int(meta.get("total") or 0) or None
            r["free"] = int(meta.get("free") or 0) or None
            if r["total"] is not None and r["free"] is not None:
                r["used"] = max(0, r["total"] - r["free"])
    return out


@app.get("/v1/files/gamingpc", dependencies=[Depends(manager_auth)])
async def files_gamingpc_state() -> Any:  # noqa: ANN401
    """Whether the paired gaming PC is awake and which of its folders are in the file manager."""
    gpc.refresh()
    files.refresh()
    return await asyncio.to_thread(gpc.status)


async def _list(root: str, path: str, sort: str, desc: str, hidden: str, kind: str = "") -> Any:  # noqa: ANN401
    d, h = str(desc).lower() in ("1", "true", "yes"), str(hidden).lower() in ("1", "true", "yes")
    if gpc.is_root(root):
        return await _do(gpc.list_dir, root, path, sort if sort in ("name", "size", "mtime") else "name", d, h, kind)
    return await _do(files.list, root, path, sort if sort in ("name", "size", "mtime") else "name", d, h, kind)


@app.get("/v1/files/stat", dependencies=[Depends(manager_auth)])
async def files_stat(root: str, path: str = "") -> Any:  # noqa: ANN401
    if gpc.is_root(root):
        return await _do(gpc.stat, root, path)
    return await _do(files.stat, root, path)


@app.get("/v1/files/folder", dependencies=[Depends(manager_auth)])
async def files_folder(root: str, path: str = "") -> Any:
    """One folder's aggregate: size (recursive), file / sub-folder counts and the date of the last change inside it."""
    if gpc.is_root(root):
        return await _do(gpc.folder_info, root, path)
    return await _do(files.folder_info, root, path)


@app.get("/v1/files/text", dependencies=[Depends(manager_auth)])
async def files_read_text(root: str, path: str = "") -> Any:  # noqa: ANN401
    """Read a small text file (note, script, playlist) from inside a root."""
    return await _do(files.read_text, root, path)


@app.post("/v1/files/text", dependencies=[Depends(manager_auth)])
async def files_write_text(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Write a small text file: {root, path, text}."""
    return await _do(files.write_text, body.get("root", ""), body.get("path", ""), body.get("text", ""))


@app.get("/v1/files/compare", dependencies=[Depends(manager_auth)])
async def files_compare(root: str, path: str, other_root: str, other_path: str) -> Any:  # noqa: ANN401
    """Compare two files byte for byte (used after a copy or a download)."""
    return await _do(files.compare, root, path, other_root, other_path)


@app.get("/v1/files/largest-in-tree", dependencies=[Depends(manager_auth)])
async def files_largest_in_tree(root: str, path: str = "", limit: int = 50) -> Any:  # noqa: ANN401
    """Biggest files in one folder tree, biggest first (a 'free up space' view).

    This used to share `/v1/files/largest` with the indexed list, so one of the two never answered. The paths
    are now distinct: this one walks a tree now, `/v1/files/largest` uses the file index.
    """
    return await _do(files.largest, root, path, limit=limit)


@app.get("/v1/files/hash", dependencies=[Depends(manager_auth)])
async def files_hash(root: str, path: str = "", algo: str = "sha256") -> Any:  # noqa: ANN401
    """Checksum of one file inside a root (sha256 / sha1 / md5)."""
    return await _do(files.file_hash, root, path, algo)


@app.get("/v1/files/duplicates", dependencies=[Depends(manager_auth)])
async def files_duplicates(root: str, path: str = "", limit: int = 5000) -> Any:  # noqa: ANN401
    """Find byte-identical files in a folder tree, biggest space saving first."""
    return await _do(files.duplicates, root, path, limit=limit)


@app.get("/v1/files/find-name", dependencies=[Depends(manager_auth)])
async def files_find_name(q: str, root: str, path: str = "", limit: int = 200) -> Any:  # noqa: ANN401
    """Live name search inside one folder tree (the indexed /v1/files/search covers everything)."""
    if gpc.is_root(root):
        try:
            rows = await asyncio.to_thread(gpc.find_name, q, root, path, limit)
            return {"results": rows, "total": len(rows), "offset": 0}
        except FileError as e:
            return JSONResponse({"detail": str(e)}, status_code=e.status)
    return await _do(files.search, root, q, path, limit=limit)


@app.get("/v1/files/search", dependencies=[Depends(manager_auth)])
async def files_search(q: str = "", root: str = "", kind: str = "", min_size: int | None = None, max_size: int | None = None,
                       limit: int = 100, offset: int = 0) -> Any:  # noqa: ANN401
    wanted = _csv(root) or [r.id for r in await asyncio.to_thread(files.roots)]
    remote = [r for r in wanted if gpc.is_root(r)]
    local = [r for r in wanted if not gpc.is_root(r)]
    if local:
        out = await asyncio.to_thread(index.search, q, local, _csv(kind), min_size, max_size, limit, offset)
    else:      # only the gaming PC's folders: no roots would mean "everywhere" to the index
        out = {"q": q, "total": 0, "offset": max(0, offset), "results": [], "indexed_at": index.state["last_scan"]}
    if not remote:
        return out
    try:
        rows, total, _ = await asyncio.to_thread(gpc.search, q, remote, kind, limit, offset)
    except FileError as e:  # a sleeping PC must not take the whole file search down
        return {**out, "gaming_pc_error": str(e)}
    return {**out, "results": list(out.get("results") or []) + rows,
            "total": int(out.get("total") or 0) + total}


@app.get("/v1/files/recent", dependencies=[Depends(manager_auth)])
async def files_recent(limit: int = 50, root: str = "", kind: str = "", offset: int = 0) -> Any:  # noqa: ANN401
    return await asyncio.to_thread(index.recent, limit, _csv(root), _csv(kind), offset)


@app.get("/v1/files/stats", dependencies=[Depends(manager_auth)])
async def files_stats(root: str = "") -> Any:  # noqa: ANN401
    return await asyncio.to_thread(index.stats, _csv(root))


@app.get("/v1/files/largest", dependencies=[Depends(manager_auth)])
async def files_largest(limit: int = 20, root: str = "", kind: str = "") -> Any:  # noqa: ANN401
    """The biggest files first, for a 'space hogs' list."""
    return {"files": await asyncio.to_thread(index.largest, limit, _csv(root), _csv(kind))}


@app.get("/v1/files/by-ext", dependencies=[Depends(manager_auth)])
async def files_by_ext(ext: str, root: str = "", limit: int = 100) -> Any:  # noqa: ANN401
    """Files whose name ends in `.ext`, newest first."""
    return {"files": await asyncio.to_thread(index.by_ext, ext, _csv(root), limit)}


@app.get("/v1/files/older", dependencies=[Depends(manager_auth)])
async def files_older(days: float = 90, root: str = "", limit: int = 100) -> Any:  # noqa: ANN401
    """Files not touched in `days`, oldest first (a tidy-up list)."""
    return {"files": await asyncio.to_thread(index.older_than, days, _csv(root), limit)}


@app.get("/v1/files/empty", dependencies=[Depends(manager_auth)])
async def files_empty(root: str = "", limit: int = 100) -> Any:  # noqa: ANN401
    """Zero-byte files that can usually be removed."""
    return {"files": await asyncio.to_thread(index.empty_files, _csv(root), limit)}


@app.get("/v1/files/changed-since", dependencies=[Depends(manager_auth)])
async def files_changed_since(seconds: float = 3600, root: str = "") -> Any:  # noqa: ANN401
    """How many files changed in the last `seconds` (a 'new since last time' badge)."""
    return {"count": await asyncio.to_thread(index.changed_since, seconds, _csv(root))}


@app.get("/v1/files/name-counts", dependencies=[Depends(manager_auth)])
async def files_name_counts(limit: int = 20) -> Any:  # noqa: ANN401
    """The most repeated file names and their counts."""
    return {"names": await asyncio.to_thread(index.name_counts, limit)}


@app.get("/v1/files/largest-dirs", dependencies=[Depends(manager_auth)])
async def files_largest_dirs(limit: int = 10, root: str = "") -> Any:  # noqa: ANN401
    """Folders using the most space by summing the files inside them."""
    return {"dirs": await asyncio.to_thread(index.largest_dirs, limit, root or None)}


@app.get("/v1/files/kinds", dependencies=[Depends(manager_auth)])
async def files_kinds(root: str = "") -> Any:  # noqa: ANN401
    """Counts per kind with a friendly label, for the category chips."""
    return {"kinds": await asyncio.to_thread(index.kind_summary, _csv(root))}


@app.get("/v1/files/summary-line", dependencies=[Depends(manager_auth)])
async def files_summary_line() -> Any:  # noqa: ANN401
    """One-line status for a watch glance / notification."""
    return {"line": await asyncio.to_thread(index.summary_line)}


@app.get("/v1/files/index", dependencies=[Depends(manager_auth)])
async def files_index_state() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(index.status)


@app.post("/v1/files/reindex", dependencies=[Depends(manager_auth)])
async def files_reindex(body: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
    if index.state["scanning"]:
        return {"started": False, "scanning": True}
    full = bool((body or {}).get("full", True))
    threading.Thread(target=index.scan, kwargs={"full": full}, daemon=True).start()
    return {"started": True, "full": full}


# --------------------------------------------------------------------------- reading
def piece_response(request: Request, p: Path, offset: int = -1, length: int = READ_PIECE_MAX, ctype: str = "",
                   name: str = "") -> Response:
    """How a file goes to the phone: `offset >= 0` = one piece (at most 4 MB; the encrypted channel holds a whole answer in
    memory), an HTTP Range header = 206, else the whole file up to 64 MB. Always says the full size in `x-file-size`."""
    size = p.stat().st_size
    name = name or p.name
    ctype = ctype or mimetypes.guess_type(name)[0] or "application/octet-stream"
    head = {"x-file-size": str(size), "x-file-name": _quote(name), "accept-ranges": "bytes"}
    if offset >= 0:
        with open(p, "rb") as f:
            f.seek(offset)
            data = f.read(max(1, min(length, READ_PIECE_MAX)))
        return Response(data, media_type="application/octet-stream", headers=head)
    rng = request.headers.get("range", "")
    if rng:
        r = fm_mod.parse_range(rng, size)
        if r is None:
            return Response(status_code=416, headers={"content-range": f"bytes */{size}"})
        start, end = r

        def stream() -> Any:  # noqa: ANN401
            with open(p, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(1024 * 1024, left))
                    if not chunk:
                        break
                    left -= len(chunk)
                    yield chunk
        return StreamingResponse(stream(), status_code=206, media_type=ctype,
                                 headers={**head, "content-range": f"bytes {start}-{end}/{size}", "content-length": str(end - start + 1)})
    if size > WHOLE_MAX:
        raise HTTPException(413, "a big file: fetch it in pieces with offset and length (at most 4 MB each)")
    return Response(p.read_bytes(), media_type=ctype, headers={**head, "content-disposition": f"inline; filename*=UTF-8''{_quote(name)}"})


@app.get("/v1/files/read", dependencies=[Depends(manager_auth)])
async def files_read(request: Request, root: str, path: str, offset: int = -1, length: int = READ_PIECE_MAX) -> Any:  # noqa: ANN401
    if gpc.is_root(root):
        data, head = await _do(gpc.read, root, path, offset if offset >= 0 else 0, length)
        size = int(head.get("x-file-size") or 0)
        if offset < 0 and size > WHOLE_MAX:
            raise HTTPException(413, "a big file: fetch it in pieces with offset and length (at most 4 MB each)")
        return Response(data, media_type="application/octet-stream", headers=head)
    p = await _do(files.file, root, path)
    if isinstance(p, Response):
        return p
    return await asyncio.to_thread(piece_response, request, p, offset, length)


def _quote(name: str) -> str:
    return urllib.parse.quote(name, safe="")


@app.get("/v1/files/thumb", dependencies=[Depends(manager_auth)])
async def files_thumb(root: str, path: str, size: int = 320) -> Any:  # noqa: ANN401
    if gpc.is_root(root):
        raise HTTPException(415, "no thumbnail for files on the gaming PC")  # its helper is read-only, JPEG thumbs stay local
    p = await _do(files.file, root, path)
    if isinstance(p, Response):
        return p
    k = fm_mod.kind_of(p.name)
    if k not in ("image", "video"):
        raise HTTPException(415, "no thumbnail for this kind of file")
    try:
        data = await asyncio.to_thread(media_library.thumbnail, p, size, FFMPEG, FFPROBE)
    except video_mod.VideoError as e:
        raise HTTPException(415 if FFMPEG else 503, str(e)) from None
    except ImportError:
        raise HTTPException(503, "thumbnails need Pillow on the server") from None
    except Exception:  # noqa: BLE001 - not a picture Pillow can read
        raise HTTPException(415, "no thumbnail for this file") from None
    return Response(data, media_type="image/jpeg", headers={"cache-control": "private, max-age=86400"})


# --------------------------------------------------------------------------- changing
def _flag(v: Any) -> bool | None:  # noqa: ANN401
    if v is None or v == "":
        return None
    return str(v).lower() in ("1", "true", "yes")


async def _scan(root_id: str, rel: str) -> dict[str, Any]:
    """The cloud API's virus scan (ClamAV / Defender when installed, else a no-op that says so) on a finished upload."""
    p = await asyncio.to_thread(files.file, root_id, rel)
    return await scanner.scan_file(str(p), run)


@app.post("/v1/files/write", dependencies=[Depends(manager_auth)])
async def files_write(request: Request) -> Any:  # noqa: ANN401
    q = request.query_params
    if "root" in q:
        root, path, data = q.get("root", ""), q.get("path", ""), await request.body()
        offset, mtime = int(q.get("offset") or 0), float(q.get("mtime") or 0) or None
        total, final = q.get("total"), _flag(q.get("final"))
    else:
        b = await _json(request)
        root, path = str(b.get("root", "")), str(b.get("path", ""))
        try:
            data = base64.b64decode(str(b.get("data", "")), validate=True)
        except Exception:  # noqa: BLE001
            raise HTTPException(400, "data must be base64") from None
        offset, mtime = int(b.get("offset") or 0), float(b.get("mtime") or 0) or None
        total, final = b.get("total"), _flag(b.get("final"))
    if len(data) > WRITE_PIECE_MAX:
        raise HTTPException(413, "send the file in pieces of at most 16 MB")
    out = await _do(files.write, root, path, offset, data, mtime, _room)
    if not isinstance(out, dict):
        return out
    # The upload is complete with final=1, or once it reaches `total` bytes; a piece with neither is taken as the whole file.
    out["complete"] = final if final is not None else (out["size"] >= int(total) if str(total or "").isdigit() else True)
    if out["complete"]:
        verdict = await _scan(root, out["path"])
        out["scan"] = {"ok": verdict.get("ok"), "detail": verdict.get("detail", "")}
        if verdict.get("ok") is False:  # like the cloud: an infected file goes to the trash at once and the upload is refused
            gone = await _do(files.delete, root, out["path"])
            _changed((root, path))
            return JSONResponse({"detail": f"file rejected by virus scan: {verdict.get('infected')}", "infected": verdict.get("infected"),
                                 "root": root, "path": out["path"], "quarantined": gone.get("token") if isinstance(gone, dict) else None},
                                status_code=422)
    _changed((root, path))
    return out


async def _mkdir_v2(b: dict[str, Any]) -> Any:  # noqa: ANN401
    root, path = str(b.get("root", "")), str(b.get("path", ""))
    await _do(_guard_write, root)
    out = await _do(files.mkdir, root, path)
    if isinstance(out, dict):
        _changed((root, path))
    return out


@app.post("/v1/files/rename", dependencies=[Depends(manager_auth)])
async def files_rename(request: Request) -> Any:  # noqa: ANN401
    b = await _json(request)
    root, path = str(b.get("root", "")), str(b.get("path", ""))
    out = await _do(files.rename, root, path, str(b.get("name", "")))
    if isinstance(out, dict):
        _changed((root, path), (root, out["path"]))
    return out


async def _move(request: Request, copy: bool) -> Any:  # noqa: ANN401
    b = await _json(request)
    root, src = str(b.get("root", "")), str(b.get("from", b.get("path", "")))
    to_root, to = str(b.get("to_root") or root), str(b.get("to", ""))
    await _do(_guard_write, to_root)
    out = await _do(files.move, root, src, to_root, to, copy=copy, room=_room)
    if isinstance(out, dict):
        _changed(*([] if copy else [(root, src)]), (to_root, out["path"]))
    return out


@app.post("/v1/files/move", dependencies=[Depends(manager_auth)])
async def files_move(request: Request) -> Any:  # noqa: ANN401
    return await _move(request, False)


@app.post("/v1/files/copy", dependencies=[Depends(manager_auth)])
async def files_copy(request: Request) -> Any:  # noqa: ANN401
    return await _move(request, True)


async def _delete_each(b: dict[str, Any], fn: Callable[[str, str], dict[str, Any]]) -> Any:  # noqa: ANN401
    root = str(b.get("root", ""))
    paths = [str(x) for x in (b.get("paths") or [])] or [str(b.get("path", ""))]
    deleted = []
    try:
        for path in paths:
            out = await _do(fn, root, path)
            if not isinstance(out, dict):
                return out
            deleted.append(out)
    finally:      # also when one of them failed: the ones before it are gone
        if deleted:
            _changed(*[(root, d["path"]) for d in deleted])
    return {"deleted": deleted}


async def _delete_v2(b: dict[str, Any]) -> Any:  # noqa: ANN401
    return await _delete_each(b, files.delete)


@app.post("/v1/files/delete-permanent", dependencies=[Depends(manager_auth)])
async def files_delete_permanent(request: Request) -> Any:  # noqa: ANN401
    return await _delete_each(await _json(request), files.delete_permanent)


@app.get("/v1/files/trash", dependencies=[Depends(manager_auth)])
async def files_trash(root: str) -> Any:  # noqa: ANN401
    return await _do(files.trash, root)


@app.post("/v1/files/restore", dependencies=[Depends(manager_auth)])
async def files_restore(request: Request) -> Any:  # noqa: ANN401
    b = await _json(request)
    root = str(b.get("root", ""))
    out = await _do(files.restore, root, str(b.get("token", "")))
    if isinstance(out, dict):
        _changed((root, out["path"]))
    return out


@app.post("/v1/files/trash/empty", dependencies=[Depends(manager_auth)])
async def files_trash_empty(request: Request) -> Any:  # noqa: ANN401
    b = await _json(request)
    out = await _do(files.empty_trash, str(b.get("root", "")))
    if isinstance(out, dict):
        root = await asyncio.to_thread(files.root, out["root"])
        if root.account:
            await asyncio.to_thread(_recount, root.account, 0)
    return out


@app.post("/v1/files/content-search", dependencies=[Depends(manager_auth)])
async def files_content_search(request: Request, q: str = "", limit: int = 25) -> Any:  # noqa: ANN401
    if not q:
        try:
            q = str((await request.json() or {}).get("q", ""))
        except Exception:  # noqa: BLE001
            q = ""
    import data_hub as dh
    import routes_paperless

    memo_hits = []
    has_notes = any(r.id == "notes" for r in await asyncio.to_thread(files.roots))
    for m in (await asyncio.to_thread(dh.memos.search, q, None, limit)) if q.strip() else []:
        note = f"{m['note']}.md" if m.get("note") else ""
        memo_hits.append({"source": "memo", "id": m["id"], "title": m["text"][:60], "snippet": m["text"][:300],
                          "created": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(m["t"])), "added": "", "tags": [], "score": None,
                          "mime_type": "text/markdown", "file_name": note, "download": None,
                          "file": {"root": "notes", "path": note, "size": None} if note and has_notes else None})
    if not integrations.get("paperless"):
        return {"configured": False, "q": q, "count": len(memo_hits), "hits": memo_hits}
    r = await routes_paperless.search(q, 1, limit)
    return {"configured": True, "q": q, "count": r.get("count", 0) + len(memo_hits),
            "hits": [{"source": "paperless", **h} for h in r.get("results", [])] + memo_hits}


# --------------------------------------------------------------------------- the paths shared with the pen's file routes
def _share_path(method: str, path: str, mine: Callable[..., Any], body: bool) -> None:
    """Replace the pen's route at `path` with one that sends `root` requests here and `share` requests to the pen."""
    old = next((r for r in app.router.routes if isinstance(r, APIRoute) and r.path == path and method in r.methods), None)
    pen = old.endpoint if old is not None else None
    if old is not None:
        app.router.routes.remove(old)

    if body:
        async def endpoint(request: Request) -> Any:  # noqa: ANN401
            auth(request)  # before reading anything
            b = await _json(request)
            if "share" in b and "root" not in b and pen is not None:
                return await pen(b)
            manager_auth(request)
            return await mine(b)
    else:
        async def endpoint(request: Request) -> Any:  # noqa: ANN401
            q = request.query_params
            auth(request)
            if "share" in q and "root" not in q and pen is not None:
                return await pen(share=q.get("share", ""), path=q.get("path", ""), sess=q.get("sess", ""))
            manager_auth(request)
            if not q.get("root"):
                raise HTTPException(422, "name a root (GET /v1/files/roots)")
            return await mine(q.get("root", ""), q.get("path", ""), q.get("sort", "name"), q.get("desc", "0"),
                              q.get("hidden", "0"), q.get("kind", ""))
    endpoint.__name__ = "files_" + path.rsplit("/", 1)[-1] + "_shared"
    app.add_api_route(path, endpoint, methods=[method])


_share_path("GET", "/v1/files/list", _list, body=False)
_share_path("POST", "/v1/files/mkdir", _mkdir_v2, body=True)
_share_path("POST", "/v1/files/delete", _delete_v2, body=True)


# ---------------------------------------------------------------------------- 2026-12-08: go to a path / where is it
def locate_path(raw: str) -> dict[str, Any]:
    """'~/Splats/a5a7…' or '/hdd/x' -> the root that holds it (the most specific one) and the path inside it."""
    p = Path(os.path.expanduser(raw.strip() or "~")).resolve()
    best = None
    for r in files.roots():
        if r.id.startswith("gpc:"):
            continue
        try:
            rel = p.relative_to(r.path.resolve())
        except (ValueError, OSError):
            continue
        if best is None or len(str(r.path)) > len(str(best[0].path)):
            best = (r, rel)
    if best is None:
        raise HTTPException(404, "that path is not on this server's drives")
    r, rel = best
    if not p.exists():
        raise HTTPException(404, f"{raw} does not exist")
    return {"root": r.id, "rel": "" if str(rel) == "." else str(rel), "dir": p.is_dir(), "name": r.name}


@app.get("/v1/files/locate", dependencies=[Depends(manager_auth)])
async def files_locate(path: str) -> Any:  # noqa: ANN401
    return await asyncio.to_thread(locate_path, path)


@app.get("/v1/files/where", dependencies=[Depends(manager_auth)])
async def files_where(name: str, limit: int = 60) -> Any:  # noqa: ANN401
    """Find files or folders by (part of) their name across home, the fast SSD and the hard disk - not just the indexed
    libraries. Runs `find` at low priority for at most 25 s."""
    q = name.strip()
    if len(q) < 2 or "/" in q:
        raise HTTPException(400, "type at least 2 letters of a file or folder name (no slashes)")
    home = os.path.expanduser("~")
    import drives
    places = [home] + drives.extra_places()
    cmd = ["ionice", "-c3", "nice", "-n", "19", "find", *places, "-xdev",
           "(", "-path", "*/.cache", "-o", "-path", "*/node_modules", "-o", "-path", "*/.gradle", "-o", "-path", "/hdd/home", ")", "-prune",
           "-o", "-iname", f"*{q}*", "-print"]

    def find() -> list[str]:
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
            return p.stdout.splitlines()
        except subprocess.TimeoutExpired as e:
            return (e.stdout or b"").decode(errors="ignore").splitlines() if isinstance(e.stdout, bytes) else (e.stdout or "").splitlines()
    hits = await asyncio.to_thread(find)

    def rows() -> list[dict[str, Any]]:
        out = []
        for h in hits[: max(1, min(limit, 200))]:
            try:
                out.append({"path": h.replace(home, "~", 1), **locate_path(h)})
            except HTTPException:
                continue
        return out
    out = await asyncio.to_thread(rows)
    return {"q": q, "results": out, "more": len(hits) > len(out)}
