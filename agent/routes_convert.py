"""File converter API (converter.py does the work, one job at a time). The phone's File tools > Convert, the Files /
Photos / Library "Convert..." actions and the public converter page of a share link (convert_link.py) use it.

  GET  /v1/convert/formats                     {from: {ext: [{to, label, op?, note?}]}, multi: [{op, to, label, from}], tools, same, options}
  GET  /v1/convert/targets?ext=a,b             {single: [...targets of ONE such file], multi: [...ops that fit the whole selection]}
  POST /v1/convert/upload?name=&id=&offset=&total=&final=    raw bytes of one piece (offset 0 without id starts one)
                                               {id, name, size, complete}
  POST /v1/convert {source | sources: [SOURCE], to, op?, options?, save?: true, dest_library?: "books"}
       SOURCE = {root, path} (file manager, manager devices) | {cloud: path} (the signed-in account, X-Profile-Session)
                | {upload: id}
       One file, or a "many -> one" op (merge, images_pdf, audiobook, cover) -> {job: JOB}; several files with a plain
       target -> one job each: {jobs: [JOB]}. The result is saved NEXT TO THE ORIGINAL under a new name (never over a file)
       when save is not false and the folder is writable; it can always be downloaded for 24 h.
  GET  /v1/convert/jobs?limit=&offset=         {jobs: [JOB], total}     (newest first)
  GET  /v1/convert/jobs/{id}                   JOB = {id, status: queued|running|done|failed|cancelled, progress (0..1, -1 unknown),
                                               stage, to, op, sources, result: {name, size, saved: {root, path} | {cloud} | null,
                                               download} | null, error, where: "server"}
  POST /v1/convert/jobs/{id}/cancel            DELETE /v1/convert/jobs/{id}  (also removes its temp result)
  GET  /v1/convert/jobs/{id}/result?offset=&length=   the converted file (pieces / Range like /v1/files/read)
  POST /v1/convert/link {days?, password?}     a public converter page: {token, url, expires, ...} (manager devices)
  GET  /v1/convert/links                       DELETE /v1/convert/link/{token}

Limits: jobs run one at a time at low priority with a memory cap ([convert] mem_mb, default 3072) and timeouts; an upload
from a device may be 4 GB, from a link page 500 MB ([convert] link_max_mb).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import converter as conv_mod
import convert_link
import file_manager as fm_mod
import routes_files
from converter import ConvertError, Source
from routes_cloud import _needs, profile_session
from routes_cloud import media_library
from server_app import CFG, CONFIG_PATH, app, auth, cloud, library, manager_auth, profiles, security, share_links, share_server, share_url

_C = CFG.get("convert") or {}
converter = conv_mod.Converter(CONFIG_PATH.parent / "convert-work", mem_mb=int(_C.get("mem_mb", 3072)),
                               keep_hours=float(_C.get("keep_hours", 24)), log=lambda m: security.log("convert", m, ""))
LINK_MAX = int(_C.get("link_max_mb", 500)) << 20
DEVICE_MAX = int(_C.get("device_max_mb", 4096)) << 20
share_server.convert = convert_link.LinkConverter(converter, max_bytes=LINK_MAX)


def _owner(request: Request) -> str:
    return "dev:" + (request.headers.get("x-device-id", "") or "token")


def _is_manager(request: Request) -> bool:
    try:
        manager_auth(request)
        return True
    except HTTPException:
        return False


def _job_view(j: conv_mod.Job) -> dict[str, Any]:
    return j.view()


@app.get("/v1/convert/formats", dependencies=[Depends(auth)])
async def convert_formats() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(conv_mod.formats)


@app.get("/v1/convert/targets", dependencies=[Depends(auth)])
async def convert_targets(ext: str = "") -> Any:  # noqa: ANN401
    exts = [conv_mod.SAME.get(e, e) for e in (x.strip().lower().lstrip(".") for x in ext.split(",")) if e]
    single = conv_mod.targets(exts[0]) if exts and len(set(exts)) == 1 else []
    return {"single": single, "multi": conv_mod.multi_ops(exts)}


@app.post("/v1/convert/upload", dependencies=[Depends(auth)])
async def convert_upload(request: Request, name: str, id: str = "", offset: int = 0, total: int = 0, final: int = 0) -> Any:  # noqa: A002, ANN401
    data = await request.body()
    if len(data) > routes_files.WRITE_PIECE_MAX:
        raise HTTPException(413, "send it in smaller pieces")
    try:
        return await asyncio.to_thread(converter.upload_piece, _owner(request), id, name, offset, data, total, bool(final), DEVICE_MAX)
    except ConvertError as e:
        raise HTTPException(409 if "offset" in str(e) else 400, str(e)) from None


def _source(request: Request, s: dict[str, Any], save: bool) -> tuple[Source, Path | None, Any]:
    """(the source, the folder its result is saved in or None, how to name a saved file back to the caller)."""
    if not isinstance(s, dict):
        raise HTTPException(400, "a source is an object")
    if "upload" in s:
        try:
            return converter.upload_source(_owner(request), str(s["upload"])), None, None
        except ConvertError as e:
            raise HTTPException(404, str(e)) from None
    if "cloud" in s:
        name = profile_session(request); _needs(name, "cloud")
        rel = str(s["cloud"]).strip("/")
        try:
            p = Path(cloud.abspath(name, rel))
        except Exception as e:  # noqa: BLE001
            raise HTTPException(400, str(e)) from None
        if not p.is_file():
            raise HTTPException(404, "no such file")
        base = cloud.profile_root(name).resolve()

        def place(t: Path, base: Path = base, name: str = name) -> dict[str, Any]:
            media_library.invalidate(base)
            try:
                cloud.forget_used(name)
                profiles.set_cloud_used(name, cloud.used_bytes(name))
            except KeyError:
                pass
            return {"cloud": t.resolve().relative_to(base).as_posix()}
        return Source(p, p.name, {"cloud": rel}), (p.parent if save else None), place
    if "root" in s:
        manager_auth(request)
        try:
            root, p, rel = routes_files.files.resolve(str(s["root"]), str(s.get("path", "")), must_exist=True)
        except fm_mod.FileError as e:
            raise HTTPException(e.status, str(e)) from None
        if not p.is_file():
            raise HTTPException(400, "pick a file, not a folder")
        dest = None
        if save and root.writable and not routes_files._writes_frozen(root.path):
            dest = p.parent
        base = root.path.resolve()

        def place(t: Path, rid: str = root.id, base: Path = base) -> dict[str, Any]:
            relt = t.resolve().relative_to(base).as_posix()
            routes_files._changed((rid, relt))
            return {"root": rid, "path": relt}
        return Source(p, p.name, {"root": root.id, "path": rel}), dest, place
    raise HTTPException(400, "name the file: {root, path}, {cloud} or {upload}")


@app.post("/v1/convert", dependencies=[Depends(auth)])
async def convert_start(request: Request) -> Any:  # noqa: ANN401
    b = await routes_files._json(request)
    raw = b.get("sources") or ([b["source"]] if b.get("source") else [])
    if not isinstance(raw, list) or not raw:
        raise HTTPException(400, "send source or sources")
    save = b.get("save", True) is not False
    srcs = [_source(request, s, save) for s in raw[:conv_mod.MAX_SOURCES + 1]]
    to, op = str(b.get("to", "")).lower().lstrip("."), str(b.get("op", "") or "")
    opts = b.get("options") if isinstance(b.get("options"), dict) else {}
    owner = _owner(request)
    multi = len(srcs) > 1 and op in ("merge", "images_pdf", "audiobook", "cover")
    dest, place = srcs[0][1], srcs[0][2]
    tolib = str(b.get("dest_library") or "").strip().lower()
    if tolib:
        # owner: "audiobook import with one audio file per chapter" - let the result land straight in the Books
        # library, so the joined M4B/MP3 shows up as a book (and its audio beside an ebook) without a manual copy.
        if not (multi and op == "audiobook" and tolib == "books"):
            raise HTTPException(400, "only a multi-file audiobook can be imported into Books")
        roots = [r for r in library.dirs.get("books", []) if r.is_dir()]
        if not roots:
            raise HTTPException(409, "no books folder is set up")
        dest = roots[0]

        def place(t: Path, root: Path = dest) -> dict[str, Any]:
            library.scan("books", True)
            return {"library": "books", "name": t.name}
    try:
        if len(srcs) == 1 or multi:
            j = converter.submit([s for s, _, _ in srcs], to, op, opts, owner=owner, dest=dest, place_of=place)
            return {"job": _job_view(j)}
        jobs = [converter.submit([s], to, op, opts, owner=owner, dest=d, place_of=pl) for s, d, pl in srcs]
        return {"jobs": [_job_view(j) for j in jobs]}
    except ConvertError as e:
        raise HTTPException(400, str(e)) from None


def _mine(request: Request, jid: str) -> conv_mod.Job:
    j = converter.get(jid)
    if j is None or not j.owner.startswith("dev:") or (j.owner != _owner(request) and not _is_manager(request)):
        raise HTTPException(404, "no such job")
    return j


@app.get("/v1/convert/jobs", dependencies=[Depends(auth)])
async def convert_jobs(request: Request, limit: int = 30, offset: int = 0) -> Any:  # noqa: ANN401
    every = converter.list(prefix="dev:") if _is_manager(request) else converter.list(_owner(request))
    limit = max(1, min(limit, 100))
    return {"jobs": [_job_view(j) for j in every[offset:offset + limit]], "total": len(every),
            "busy": sum(1 for j in converter.jobs.values() if j.status in ("queued", "running"))}


@app.get("/v1/convert/jobs/{jid}", dependencies=[Depends(auth)])
async def convert_job(request: Request, jid: str) -> Any:  # noqa: ANN401
    return _job_view(_mine(request, jid))


@app.post("/v1/convert/jobs/{jid}/cancel", dependencies=[Depends(auth)])
async def convert_cancel(request: Request, jid: str) -> Any:  # noqa: ANN401
    _mine(request, jid)
    return {"ok": converter.cancel(jid)}


@app.delete("/v1/convert/jobs/{jid}", dependencies=[Depends(auth)])
async def convert_delete(request: Request, jid: str) -> Any:  # noqa: ANN401
    _mine(request, jid)
    return {"ok": converter.remove(jid)}


@app.get("/v1/convert/jobs/{jid}/result", dependencies=[Depends(auth)])
async def convert_result(request: Request, jid: str, offset: int = -1, length: int = routes_files.READ_PIECE_MAX) -> Any:  # noqa: ANN401
    j = _mine(request, jid)
    if j.result is None or not j.result.exists():
        raise HTTPException(404 if j.status == "done" else 409, "no result" if j.status in ("done", "failed", "cancelled") else "not ready yet")
    return routes_files.piece_response(request, j.result, offset, length)


# --------------------------------------------------------------------------- the public converter page (a share link)
CONVERT_OWNER = "@converter"


@app.post("/v1/convert/link", dependencies=[Depends(manager_auth)])
async def convert_link_create(request: Request) -> Any:  # noqa: ANN401
    try:
        b = await request.json()
    except Exception:  # noqa: BLE001
        b = {}
    b = b if isinstance(b, dict) else {}
    try:
        s = share_links.create(CONVERT_OWNER, "", False, days=int(b.get("days", 7)), password=str(b.get("password", "") or ""),
                               kind="convert", max_bytes=LINK_MAX)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from None
    security.log("share", f"converter page link made for {int(b.get('days', 7))} day(s)", request.headers.get("x-device-id", ""))
    out = {**s, "url": share_url(s["token"]), "max_mb": LINK_MAX >> 20}
    if not out["url"]:
        out["warning"] = "no tunnel or public_url yet - the link only works once the server is reachable from outside"
    return out


@app.get("/v1/convert/links", dependencies=[Depends(manager_auth)])
async def convert_links() -> Any:  # noqa: ANN401
    return {"links": [{**s, "url": share_url(s["token"])} for s in share_links.list(CONVERT_OWNER)]}


@app.delete("/v1/convert/link/{token}", dependencies=[Depends(manager_auth)])
async def convert_link_delete(token: str) -> Any:  # noqa: ANN401
    ok = share_links.revoke(token, CONVERT_OWNER)
    for j in converter.list(f"link:{token}"):
        converter.remove(j.id)
    return {"ok": ok}
