"""Shared-album routes (F4): an account turns one of its cloud folders into an album and adds other
accounts as viewers ("read") or contributors ("write"). Every request checks the caller's role in that
album and stays inside the album's folder; the files remain the owner's (and count against the owner's
storage limit)."""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response

import albums as albums_mod
import cloud as cloud_mod
import video as video_mod
from host_monitor import run
from routes_cloud import FFMPEG, FFPROBE, READ_PIECE_MAX, _needs, _writes_frozen, media_library, profile_session
from server_app import CLOUD_ROOT, albums, app, auth, cloud, manager_auth, profiles, scanner, security


def _album(request: Request, aid: str, need: str = "read") -> tuple[str, dict[str, Any], Path]:
    """(caller, album, its folder on disk) - or 404 when the caller isn't in it (the same answer as
    for an album that doesn't exist), 403 when they may only look."""
    name = profile_session(request); _needs(name, "cloud")
    role = albums.role(aid, name)
    if not role or not profiles.exists(albums.all[aid]["owner"]):
        raise HTTPException(404, "no such album")
    if need == "write" and role not in ("owner", "write"):
        raise HTTPException(403, "you can look at this album, not add to it")
    if need == "owner" and role != "owner":
        raise HTTPException(403, "only the album's owner can do that")
    a = albums.all[aid]
    try:
        root = Path(cloud.abspath(a["owner"], a["path"]))
    except cloud_mod.CloudError:
        raise HTTPException(404, "the album's folder is gone") from None
    return name, a, root


def _file(root: Path, rel: str) -> Path:
    try:
        return albums_mod.inside(root, rel)
    except albums_mod.AlbumError:
        raise HTTPException(404, "no such file in the album") from None


@app.post("/v1/albums", dependencies=[Depends(auth)])
async def album_create(request: Request) -> Any:  # noqa: ANN401
    """{path, name?}: make one of your folders an album (nobody else is in it yet)."""
    name = profile_session(request); _needs(name, "cloud")
    b = await request.json()
    path = str(b.get("path", "")).strip("/")
    try:
        if not Path(cloud.abspath(name, path)).is_dir():
            raise HTTPException(404, "no such folder")
        return albums.create(name, path, str(b.get("name", "")))
    except (cloud_mod.CloudError, albums_mod.AlbumError) as e:
        raise HTTPException(400, str(e)) from None


@app.get("/v1/albums", dependencies=[Depends(auth)])
async def album_list(request: Request) -> Any:  # noqa: ANN401
    """Your albums and the ones shared with you, with your role in each."""
    name = profile_session(request); _needs(name, "cloud")
    return {"albums": albums.for_account(name)}


@app.get("/v1/albums/summary", dependencies=[Depends(auth)])
async def album_summary(request: Request) -> Any:  # noqa: ANN401
    """A status card for this account: albums, member counts and read / write splits."""
    name = profile_session(request); _needs(name, "cloud")
    return albums.summary(name)


@app.patch("/v1/albums/{aid}", dependencies=[Depends(auth)])
async def album_rename(request: Request, aid: str) -> Any:  # noqa: ANN401
    name, _, _ = _album(request, aid, "owner")
    try:
        albums.rename(aid, name, str((await request.json()).get("name", "")))
    except albums_mod.AlbumError as e:
        raise HTTPException(400, str(e)) from None
    return albums.public(aid, name)


@app.delete("/v1/albums/{aid}", dependencies=[Depends(auth)])
async def album_delete(request: Request, aid: str) -> Any:  # noqa: ANN401
    """The owner stops sharing (the folder and its files stay); a member leaves."""
    name, _, _ = _album(request, aid)
    if albums.role(aid, name) == "owner":
        albums.delete(aid, name)
    else:
        albums.remove_member(aid, name, name)
    return {"ok": True}


@app.put("/v1/albums/{aid}/members", dependencies=[Depends(auth)])
async def album_member(request: Request, aid: str) -> Any:  # noqa: ANN401
    """{name, role}: add an account (or change its role). Only the owner."""
    name, _, _ = _album(request, aid, "owner")
    b = await request.json()
    member, role = str(b.get("name", "")).strip(), str(b.get("role", "read"))
    if not profiles.exists(member):
        raise HTTPException(404, "no account with that name")
    try:
        albums.set_member(aid, name, member, role)
    except albums_mod.AlbumError as e:
        raise HTTPException(400, str(e)) from None
    security.log("album", f"{name} shared album '{albums.all[aid]['name']}' with {member} ({role})",
                 request.headers.get("x-device-id", ""))
    return albums.public(aid, name)


@app.delete("/v1/albums/{aid}/members/{member}", dependencies=[Depends(auth)])
async def album_member_remove(request: Request, aid: str, member: str) -> Any:  # noqa: ANN401
    name, _, _ = _album(request, aid)
    if not albums.remove_member(aid, name, member):
        raise HTTPException(404, "not a member (or not yours to remove)")
    return {"ok": True}


@app.get("/v1/albums/{aid}/media", dependencies=[Depends(auth)])
async def album_media(request: Request, aid: str, offset: int = 0, limit: int = 200, kind: str = "", cat: str = "") -> Any:  # noqa: ANN401
    """The album's photos and videos, newest first (like /v1/media/library, with the same `kind` / `cat` filters and `counts`)."""
    _, _, root = _album(request, aid)
    items = await asyncio.to_thread(media_library.index, root, kind, 30.0, cat)
    return {"total": len(items), "items": items[offset:offset + max(1, min(limit, 1000))],
            "counts": await asyncio.to_thread(media_library.counts, root)}


@app.get("/v1/albums/{aid}/thumb", dependencies=[Depends(auth)])
async def album_thumb(request: Request, aid: str, path: str, size: int = 320) -> Any:  # noqa: ANN401
    _, _, root = _album(request, aid)
    try:
        data = await asyncio.to_thread(media_library.thumbnail, _file(root, path), size, FFMPEG, FFPROBE)
    except video_mod.VideoError as e:
        raise HTTPException(415 if FFMPEG else 503, str(e)) from None
    except ImportError:
        raise HTTPException(503, "thumbnails need Pillow on the server (pip install Pillow)") from None
    except OSError:
        raise HTTPException(404, "no thumbnail for that file") from None
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - not a picture Pillow can read
        raise HTTPException(415, "no thumbnail for this kind of file") from None
    return Response(content=data, media_type="image/jpeg")


@app.get("/v1/albums/{aid}/read", dependencies=[Depends(auth)])
async def album_read(request: Request, aid: str, path: str, offset: int = -1, length: int = READ_PIECE_MAX) -> Any:  # noqa: ANN401
    """A whole file, or with `offset` one piece of it (at most 4 MB)."""
    _, _, root = _album(request, aid)
    f = _file(root, path)

    def read() -> bytes:
        if not f.is_file():
            raise HTTPException(404, "no such file in the album")
        with open(f, "rb") as fh:
            if offset < 0:
                return fh.read()
            fh.seek(offset)
            return fh.read(max(1, min(length, READ_PIECE_MAX)))
    return Response(content=await asyncio.to_thread(read), media_type="application/octet-stream")


def _album_changed(owner: str, root: Path) -> None:
    cloud.forget_used(owner)
    profiles.set_cloud_used(owner, cloud.used_bytes(owner))
    media_library.invalidate(root)
    media_library.invalidate(cloud.profile_root(owner))


@app.post("/v1/albums/{aid}/add", dependencies=[Depends(auth)])
async def album_add(request: Request, aid: str, name: str) -> Any:  # noqa: ANN401
    """Add one file (the body) to the album, under `name` - never over an existing one. It counts against
    the owner's storage limit and is virus-scanned when ClamAV is installed."""
    who, a, root = _album(request, aid, "write")
    if _writes_frozen(CLOUD_ROOT):
        raise HTTPException(423, "a drive is failing — writes are frozen")
    data = await request.body()
    owner = a["owner"]
    if not profiles.within_quota(owner, len(data)):
        raise HTTPException(413, f"{owner}'s cloud is full")

    def store() -> Path:
        dst = albums_mod.free_name(root, name)
        root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".", suffix=".part", dir=dst.parent)   # its own name: two phones may add "IMG_1.jpg" at once
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.chmod(tmp, 0o644)
            while True:
                try:
                    os.link(tmp, dst)          # unlike a rename, never over a file that appeared meanwhile
                    return dst
                except FileExistsError:
                    dst = albums_mod.free_name(root, name)
                except OSError:                # a disk without hard links
                    os.replace(tmp, dst)
                    return dst
        finally:
            Path(tmp).unlink(missing_ok=True)
    try:
        dst = await asyncio.to_thread(store)
    except albums_mod.AlbumError as e:
        raise HTTPException(400, str(e)) from None
    if scanner.available:
        verdict = await scanner.scan_file(str(dst), run)
        if verdict["ok"] is False:
            dst.unlink(missing_ok=True)
            raise HTTPException(422, f"file rejected by virus scan: {verdict['infected']}")
    await asyncio.to_thread(_album_changed, owner, root)
    if who != owner:
        security.log("album", f"{who} added {dst.name} to {owner}'s album '{a['name']}'", request.headers.get("x-device-id", ""))
    return {"name": dst.name, "size": len(data)}


@app.post("/v1/albums/{aid}/add-from-cloud", dependencies=[Depends(auth)])
async def album_add_from_cloud(request: Request, aid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Photos already in the caller's own cloud (the gallery's selection), added to the album without a
    round trip through the phone (owner 2026-11-29: "Add to album" in the gallery). A hard link when both are
    on one disk (no extra space), else a copy; never over an existing name."""
    who, a, root = _album(request, aid, "write")
    if _writes_frozen(CLOUD_ROOT):
        raise HTTPException(423, "a drive is failing — writes are frozen")
    paths = [str(p) for p in (body.get("paths") or []) if str(p).strip()][:500]
    if not paths:
        raise HTTPException(400, "send {paths: [...]} from the gallery")
    owner = a["owner"]

    def add() -> tuple[list[str], list[dict[str, str]]]:
        root.mkdir(parents=True, exist_ok=True)
        added, failed = [], []
        for rel in paths:
            try:
                src = Path(cloud.abspath(who, rel))
                if not src.is_file():
                    raise FileNotFoundError(rel)
                if root in src.parents:
                    continue                       # already in this album
                dst = albums_mod.free_name(root, src.name)
                try:
                    os.link(src, dst)
                except OSError:
                    if not profiles.within_quota(owner, src.stat().st_size):
                        raise HTTPException(413, f"{owner}'s cloud is full") from None
                    try:
                        shutil.copy2(src, dst)
                    except OSError:
                        dst.unlink(missing_ok=True)    # no half photo in the album
                        raise
                added.append(dst.name)
            except (OSError, cloud_mod.CloudError, albums_mod.AlbumError) as e:
                failed.append({"path": rel, "error": str(e)[:120]})
        return added, failed
    try:
        added, failed = await asyncio.to_thread(add)
    finally:                                       # also when the cloud got full half way: some are in
        await asyncio.to_thread(_album_changed, owner, root)
    if who != owner and added:
        security.log("album", f"{who} added {len(added)} photo(s) to {owner}'s album '{a['name']}'", request.headers.get("x-device-id", ""))
    return {"added": added, "failed": failed}


@app.get("/v1/manager/albums", dependencies=[Depends(manager_auth)])
async def album_list_all() -> Any:  # noqa: ANN401
    return {"albums": albums.list()}


@app.delete("/v1/manager/albums/{aid}", dependencies=[Depends(manager_auth)])
async def album_delete_any(aid: str) -> Any:  # noqa: ANN401
    if not albums.delete(aid):
        raise HTTPException(404, "no such album")
    return {"ok": True}
