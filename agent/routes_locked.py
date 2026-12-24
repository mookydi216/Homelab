"""2026-12-06 (owner): the locked place (locked_store.py) - password + manager device only.

  GET  /v1/locked/status                {setup, unlocked, count?, idle_minutes}
  POST /v1/locked/setup     {password}  first time only; this device is unlocked afterwards
  POST /v1/locked/unlock    {password}  this device only, until Lock or 15 idle minutes
  POST /v1/locked/lock
  GET  /v1/locked/files                 names, sizes, kinds (decrypted index)
  POST /v1/locked/import    {path, keep_original?}  a file in the Tor downloads folder / ~/Downloads -> encrypted
  GET  /v1/locked/importable            files that can be imported (the Tor downloads)
  POST /v1/locked/upload?name=&part=&last=  raw body, sent in pieces from the phone (encrypted as it arrives)
  POST /v1/locked/delete    {id}        moved to the store's own .trash (still encrypted)
  POST /v1/locked/rename    {id, name}
  GET  /v1/locked/file/{id}?offset&length   plain bytes of one piece (the library player uses kind "locked")
Every route needs the manager device (manager_auth). Reads also need THIS device to have unlocked the place.
"""
from __future__ import annotations

import asyncio
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request, Response

import locked_store
from server_app import CFG, app, manager_auth

_cfg = dict(CFG.get("locked") or {})
STORE = locked_store.LockedStore(Path(str(_cfg.get("dir") or Path.home() / "Private")).expanduser(),
                                 idle_s=int(_cfg.get("idle_minutes", 15) or 15) * 60)
# Where a plain file may be imported from (never the libraries or system folders).
IMPORT_ROOTS = [Path.home() / "Downloads" / "Tor Browser", Path.home() / "Downloads"]
_uploads: dict[str, dict[str, Any]] = {}
_up_lock = threading.Lock()
UPLOAD_IDLE_S = 3600


def _dev(request: Request) -> str:
    return request.headers.get("x-device-id", "")


def _err(e: Exception) -> HTTPException:
    return HTTPException(423 if "locked" in str(e).lower() else 400, str(e))


def require_unlocked(request: Request) -> str:
    """For other modules (the library player): the manager device that has the place unlocked, or 423."""
    manager_auth(request)
    d = _dev(request)
    if not STORE.unlocked(d):
        raise HTTPException(423, "The locked place is locked. Unlock it with your password.")
    return d


@app.get("/v1/locked/status", dependencies=[Depends(manager_auth)])
async def locked_status(request: Request) -> Any:  # noqa: ANN401
    return await asyncio.to_thread(STORE.status, _dev(request))


@app.post("/v1/locked/setup", dependencies=[Depends(manager_auth)])
async def locked_setup(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        await asyncio.to_thread(STORE.setup, str(body.get("password") or ""), _dev(request))
    except locked_store.LockedError as e:
        raise _err(e) from None
    return await locked_status(request)


@app.post("/v1/locked/unlock", dependencies=[Depends(manager_auth)])
async def locked_unlock(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        ok = await asyncio.to_thread(STORE.unlock, str(body.get("password") or ""), _dev(request))
    except locked_store.LockedError as e:
        raise _err(e) from None
    if not ok:
        await asyncio.sleep(2)           # slow down guessing
        raise HTTPException(403, "Wrong password.")
    return await locked_status(request)


@app.post("/v1/locked/lock", dependencies=[Depends(manager_auth)])
async def locked_lock(request: Request) -> Any:  # noqa: ANN401
    STORE.lock(_dev(request))
    return {"ok": True}


@app.get("/v1/locked/files", dependencies=[Depends(manager_auth)])
async def locked_files(request: Request) -> Any:  # noqa: ANN401
    try:
        return {"items": await asyncio.to_thread(STORE.list, _dev(request))}
    except locked_store.LockedError as e:
        raise _err(e) from None


def _importable() -> list[dict[str, Any]]:
    out = []
    for root in IMPORT_ROOTS[:1]:
        for p in sorted((root / "files").glob("*")) if (root / "files").is_dir() else []:
            if p.is_file() and not p.name.endswith(".part"):
                out.append({"path": str(p), "name": p.name, "size": p.stat().st_size,
                            "kind": locked_store.kind_of(p.suffix)})
    return out


@app.get("/v1/locked/importable", dependencies=[Depends(manager_auth)])
async def locked_importable() -> Any:  # noqa: ANN401
    return {"items": await asyncio.to_thread(_importable)}


@app.post("/v1/locked/import", dependencies=[Depends(manager_auth)])
async def locked_import(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    p = Path(str(body.get("path") or "")).expanduser().resolve()
    if not any(p.is_relative_to(r.resolve()) for r in IMPORT_ROOTS if r.exists()):
        raise HTTPException(400, "Only files in Downloads (and the Tor downloads) can be moved into the locked place.")
    try:
        return await asyncio.to_thread(STORE.add_file, _dev(request), p, bool(body.get("keep_original")), "import")
    except locked_store.LockedError as e:
        raise _err(e) from None


def _drop_abandoned() -> None:
    """The pieces of an upload are plain: remove what broken-off uploads (or a restart) left behind. Under _up_lock."""
    old = time.time() - UPLOAD_IDLE_S
    for k in [k for k, st in _uploads.items() if st["at"] < old]:
        Path(_uploads.pop(k)["tmp"]).unlink(missing_ok=True)
    live = {st["tmp"] for st in _uploads.values()}
    for p in STORE.root.glob("locked-*"):
        try:
            if str(p) not in live and p.stat().st_mtime < old:
                p.unlink()
        except OSError:
            pass


def _save_piece(key: str, part: int, last: bool, data: bytes) -> Path:
    with _up_lock:
        st = _uploads.get(key)
        if part == 0:
            if st:
                Path(st["tmp"]).unlink(missing_ok=True)
            _drop_abandoned()
            fd, tmp = tempfile.mkstemp(prefix="locked-", dir=str(STORE.root))
            os.close(fd)
            st = _uploads[key] = {"tmp": tmp, "next": 0}
        if not st or st["next"] != part:
            raise HTTPException(409, "Pieces arrived out of order; start again.")
        with open(st["tmp"], "ab") as f:
            f.write(data)
        st.update(next=part + 1, at=time.time())
        if last:
            _uploads.pop(key)
        return Path(st["tmp"])


@app.post("/v1/locked/upload", dependencies=[Depends(manager_auth)])
async def locked_upload(request: Request, name: str, part: int = 0, last: int = 0, up: str = "") -> Any:  # noqa: ANN401
    """Pieces in order (part 0, 1, ...). The plain pieces wait in a 0600 temp file only until the last one arrives,
    then the whole file is encrypted into the store and the temp file is removed."""
    dev = require_unlocked(request)
    tmp = await asyncio.to_thread(_save_piece, f"{dev}:{up or name}", part, bool(last), await request.body())
    if not last:
        return {"ok": True, "next": part + 1}
    try:
        return await asyncio.to_thread(STORE.add_file, dev, tmp, False, "phone", name)
    except locked_store.LockedError as e:
        raise _err(e) from None
    finally:
        tmp.unlink(missing_ok=True)


@app.post("/v1/locked/delete", dependencies=[Depends(manager_auth)])
async def locked_delete(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        await asyncio.to_thread(STORE.remove, _dev(request), str(body.get("id") or ""))
    except locked_store.LockedError as e:
        raise _err(e) from None
    return {"ok": True}


@app.post("/v1/locked/rename", dependencies=[Depends(manager_auth)])
async def locked_rename(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        await asyncio.to_thread(STORE.rename, _dev(request), str(body.get("id") or ""), str(body.get("name") or ""))
    except locked_store.LockedError as e:
        raise _err(e) from None
    return {"ok": True}


@app.get("/v1/locked/file/{fid}", dependencies=[Depends(manager_auth)])
async def locked_read(request: Request, fid: str, offset: int = 0, length: int = 4 * 1024 * 1024) -> Any:  # noqa: ANN401
    try:
        data, total = await asyncio.to_thread(STORE.read, _dev(request), fid, offset, min(int(length), 4 * 1024 * 1024))
        row = await asyncio.to_thread(STORE.info, _dev(request), fid)
    except locked_store.LockedError as e:
        raise _err(e) from None
    return Response(data, media_type="application/octet-stream",
                    headers={"x-total-size": str(total), "x-file-ext": str(row.get("ext") or ""), "cache-control": "no-store"})


def library_rows(request: Request) -> list[dict[str, Any]]:
    """The locked files as library rows, so the phone's normal video/music player can play them (kind "locked")."""
    dev = require_unlocked(request)
    return [{"id": r["id"], "title": r["name"], "folder": "Locked", "ext": r.get("ext", ""), "size": r.get("size", 0),
             "mtime": r.get("added", 0)} for r in STORE.list(dev)]


def library_piece(request: Request, fid: str, offset: int, length: int) -> Response:
    dev = require_unlocked(request)
    try:
        data, total = STORE.read(dev, fid, offset, length)
        ext = str(STORE.info(dev, fid).get("ext") or "")
    except locked_store.LockedError as e:
        raise _err(e) from None
    return Response(data, media_type="application/octet-stream",
                    headers={"x-total-size": str(total), "x-file-ext": ext, "cache-control": "no-store"})


def save_tor_download(device: str, path: Path) -> dict[str, Any] | None:
    """A finished Tor download marked "locked": encrypted at once when the place is unlocked, else left for Import."""
    if STORE.unlocked(device):
        return STORE.add_file(device, path, False, "tor")
    return None
