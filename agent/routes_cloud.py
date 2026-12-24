"""Account sign-in and each account's private cloud: files, trash, zip, the photo editor and
converter, auto-sync from the phone and the gallery.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from fastapi import Depends, HTTPException, Request

import cloud as cloud_mod
import jsonfile
import library as library_mod
import media as media_mod
import profiles as profiles_mod
import video as video_mod
import security as security_mod

from server_config import CFG, CONFIG_PATH, HERE
import host_monitor
from host_monitor import run
from server_app import (
    CLOUD_ROOT, PROFILE_SESSION_TTL, _DRIVE_MOUNTS, _profile_challenges, _profile_sessions, app, auth,
    cloud, manager_auth, profiles, scanner, security, seen,
)


# --------------------------------------------------------------------------- profile login + cloud (Pillars 2/3)


def _writes_frozen(path: str | os.PathLike[str]) -> bool:
    return bool(host_monitor.drive_guard.frozen) and host_monitor.drive_guard.frozen_mount(path, _DRIVE_MOUNTS)


def profile_session(request: Request) -> str:
    """Resolve the ephemeral profile session from the X-Profile-Session header. No cookies."""
    now = time.time()
    for k in [k for k, v in _profile_sessions.items() if v["expires"] < now]:
        _profile_sessions.pop(k, None)
    token = request.headers.get("x-profile-session", "")
    s = _profile_sessions.get(token)
    if not s:
        # a phone's background-sync key acts as a login to its own profile's cloud
        bound = sync_keys.resolve(token)
        if bound and profiles.exists(bound):
            return bound
        raise HTTPException(401, "log in to this profile")
    if s.get("decoy"):  # a duress sign-in: the account looks signed in but nothing answers
        raise HTTPException(503, "temporarily unavailable")
    s["expires"] = now + PROFILE_SESSION_TTL
    return s["name"]


# Folders shared between accounts ("Shared with me/<owner>/<folder>"): shared_grants.py
import shared_grants as grants_mod
grants = grants_mod.Grants(CONFIG_PATH.parent / "cloud-grants.json")


def _cloud_target(name: str, path: str, write: bool = False) -> tuple[str, str]:
    """(account, path) a cloud call really acts on: the signed-in account's own, or a folder shared with it."""
    try:
        hit = grants.resolve(name, path)
    except grants_mod.GrantError as e:
        raise HTTPException(404, str(e)) from None
    if hit is None:
        return name, path
    owner, rel, mode = hit
    if write and mode != "rw":
        raise HTTPException(403, "this folder is shared with you read-only")
    if not profiles.exists(owner):
        raise HTTPException(404, "the account that shared this folder is gone")
    return owner, rel


async def _store(fn: Callable[..., Any], *a: Any, **kw: Any) -> Any:  # noqa: ANN401
    """Run cloud disk work off the event loop; the store's errors become their HTTP status."""
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except cloud_mod.QuotaExceeded:
        raise HTTPException(413, "over your cloud quota") from None
    except cloud_mod.PathUnsafe as e:
        raise HTTPException(400, str(e)) from None
    except cloud_mod.CloudError as e:
        raise HTTPException(404, str(e)) from None
    except zipfile.BadZipFile:
        raise HTTPException(400, "not a zip file") from None


def _recount(name: str) -> int:
    """Count what the account stores again (a walk over its whole cloud: call it off the event loop)."""
    cloud.forget_used(name)
    used = cloud.used_bytes(name)
    profiles.set_cloud_used(name, used)
    return used


def _quota(name: str) -> int:
    return next((p["quota"] for p in profiles.list() if p["name"] == name), 0)


def _needs(name: str, perm: str) -> None:
    if not profiles.has_perm(name, perm):
        raise HTTPException(403, f"this profile lacks the '{perm}' permission")


@app.post("/v1/profile/challenge", dependencies=[Depends(auth)])
async def profile_challenge(request: Request) -> Any:  # noqa: ANN401
    name = str((await request.json()).get("name", ""))
    now = time.time()
    for k in [k for k, v in _profile_challenges.items() if v[1] < now]:
        _profile_challenges.pop(k, None)
    cid = secrets.token_hex(8)
    challenge = os.urandom(32)
    _profile_challenges[cid] = (challenge, now + 90)
    # Return a real salt for a known profile, else a random one (don't reveal who exists).
    salt = profiles.login_salt(name)["salt"] if profiles.exists(name) else os.urandom(16).hex()
    return {"cid": cid, "challenge": challenge.hex(), "salt": salt,
            "iterations": profiles_mod.PBKDF2_ITERATIONS}


@app.post("/v1/profile/login", dependencies=[Depends(auth)])
async def profile_login(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    cid, name, proof = str(b.get("cid", "")), str(b.get("name", "")), str(b.get("proof", ""))
    device_id = request.headers.get("x-device-id", "")
    security.check_blocked(device_id)  # 423, even with the right password (I4)
    item = _profile_challenges.pop(cid, None)
    if not item or item[1] < time.time():
        raise HTTPException(400, "challenge expired — try again")
    if not profiles.verify_proof(name, proof, item[0]):
        if profiles.verify_duress_proof(name, proof, item[0]):
            from server_app import duress_triggered
            duress_triggered(name, request.client.host if request.client else "?")
            token = secrets.token_urlsafe(24)
            _profile_sessions[token] = {"name": name, "expires": time.time() + PROFILE_SESSION_TTL, "decoy": True}
            return {"session": token, "name": name, "perms": ["cloud"]}
        who = next((d.get("name", "") for d in seen.list() if d["id"] == device_id), "")
        if security.record_failure(device_id, "signin", who):
            raise security_mod.Blocked()
        raise HTTPException(401, "wrong profile or password")
    security.record_success(device_id, "signin")
    token = secrets.token_urlsafe(24)
    _profile_sessions[token] = {"name": name, "expires": time.time() + PROFILE_SESSION_TTL}
    return {"session": token, "name": name, "perms": profiles.effective_perms(name)}


@app.post("/v1/profile/{name}/duress", dependencies=[Depends(manager_auth)])
async def profile_set_duress(name: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Set (or, with an empty passcode, clear) the duress passcode of an account. Managers only."""
    if not profiles.exists(name):
        raise HTTPException(404, "no such account")
    pw = str(body.get("passcode", ""))
    try:
        profiles.set_duress(name, pw) if pw else profiles.clear_duress(name)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"duress": profiles.has_duress(name)}


@app.get("/v1/security/events", dependencies=[Depends(manager_auth)])
async def security_events() -> Any:  # noqa: ANN401
    """Recent emergency events: duress sign-ins and web sessions cut for looking stolen."""
    from server_app import emergency_events, web_ui
    return {"events": [{"t": int(e["t"]), "x": e["x"]} for e in emergency_events],
            "cut": web_ui.guard.recent(86400) if web_ui is not None and web_ui.guard else []}


@app.get("/v1/cloud/list", dependencies=[Depends(auth)])
async def cloud_list(request: Request, path: str = "") -> Any:  # noqa: ANN401
    name = profile_session(request); _needs(name, "cloud")
    quota = _quota(name)
    try:
        virtual = grants.virtual_list(name, path)
    except grants_mod.GrantError as e:
        raise HTTPException(400, str(e)) from None
    if virtual is not None:
        return {"path": path, "entries": virtual, "used": await asyncio.to_thread(cloud.used_bytes, name), "quota": quota, "shared": True}
    acct, rel = _cloud_target(name, path)
    entries = await _store(cloud.list, acct, rel)
    if not path.strip("/") and grants.received(name):   # the made-up "Shared with me" folder, first
        entries = [{"name": grants_mod.SHARED, "dir": True, "size": 0, "mtime": 0, "shared": True}] + entries
    out = {"path": path, "entries": entries, "used": await asyncio.to_thread(cloud.used_bytes, name), "quota": quota}
    if acct != name:
        out["shared"] = {"owner": acct, "mode": next((g["mode"] for g in grants.received(name) if g["owner"] == acct), "r")}
    return out


@app.post("/v1/cloud/write", dependencies=[Depends(auth)])
async def cloud_write(request: Request, path: str) -> Any:  # noqa: ANN401
    name = profile_session(request); _needs(name, "cloud")
    if _writes_frozen(CLOUD_ROOT):
        raise HTTPException(423, "a drive is failing — writes are frozen")
    data = await request.body()
    name, path = _cloud_target(name, path, write=True)   # a read-write shared folder writes into the owner's cloud (their quota)
    r = await _store(cloud.write, name, path, data, quota=_quota(name))
    # Optional antivirus scan of the new file (ClamAV if installed; a no-op otherwise). An infected
    # file is moved straight to trash and refused, so it never lands in the cloud tree.
    if scanner.available:
        verdict = await scanner.scan_file(cloud.abspath(name, path), run)
        if verdict["ok"] is False:
            await _store(cloud.delete, name, path)
            await asyncio.to_thread(_recount, name)
            raise HTTPException(422, f"file rejected by virus scan: {verdict['infected']}")
    await asyncio.to_thread(_recount, name)
    media_library.invalidate(cloud.profile_root(name))   # the gallery list and its filter counts must show it at once
    return r


READ_PIECE_MAX = 4 * 1024 * 1024


@app.get("/v1/cloud/read", dependencies=[Depends(auth)])
async def cloud_read(request: Request, path: str, offset: int = -1, length: int = READ_PIECE_MAX) -> Any:  # noqa: ANN401
    """A whole file, or with `offset` one piece of it (at most 4 MB) - how the phone fetches big files
    such as videos without holding them in memory (I13)."""
    from fastapi.responses import Response
    name = profile_session(request); _needs(name, "cloud")
    name, path = _cloud_target(name, path)

    def read() -> bytes:
        if offset < 0:
            return cloud.read(name, path)
        with open(cloud.abspath(name, path), "rb") as f:
            f.seek(offset)
            return f.read(max(1, min(length, READ_PIECE_MAX)))
    try:
        return Response(content=await asyncio.to_thread(read), media_type="application/octet-stream")
    except (cloud_mod.CloudError, OSError):
        raise HTTPException(404, "no such file") from None


@app.post("/v1/cloud/mkdir", dependencies=[Depends(auth)])
async def cloud_mkdir(request: Request) -> Any:  # noqa: ANN401
    name = profile_session(request); _needs(name, "cloud")
    acct, rel = _cloud_target(name, str((await request.json()).get("path", "")), write=True)
    await _store(cloud.mkdir, acct, rel)
    return {"ok": True}


@app.post("/v1/cloud/move", dependencies=[Depends(auth)])
async def cloud_move(request: Request) -> Any:  # noqa: ANN401
    name = profile_session(request); _needs(name, "cloud")
    b = await request.json()
    a1, src = _cloud_target(name, str(b.get("src", "")), write=True)
    a2, dst = _cloud_target(name, str(b.get("dst", "")), write=True)
    if a1 != a2:
        raise HTTPException(400, "copy it instead: files can't be moved between your cloud and a shared folder")
    await _store(cloud.move, a1, src, dst)
    media_library.invalidate(cloud.profile_root(a1))
    return {"ok": True}


@app.delete("/v1/cloud", dependencies=[Depends(auth)])
async def cloud_delete(request: Request, path: str) -> Any:  # noqa: ANN401
    name = profile_session(request); _needs(name, "cloud")
    name, path = _cloud_target(name, path, write=True)   # into the owner's trash
    token = await _store(cloud.delete, name, path)
    await asyncio.to_thread(_recount, name)
    media_library.invalidate(cloud.profile_root(name))   # a deleted photo must leave the gallery and its counts now, not after the cache expires
    return {"token": token}


@app.get("/v1/cloud/trash", dependencies=[Depends(auth)])
async def cloud_trash(request: Request) -> Any:  # noqa: ANN401
    name = profile_session(request); _needs(name, "cloud")
    return {"trash": await _store(cloud.trash, name), "bytes": await _store(cloud.trash_bytes, name)}


@app.post("/v1/cloud/trash/empty", dependencies=[Depends(auth)])
async def cloud_trash_empty(request: Request) -> Any:  # noqa: ANN401
    """Delete this account's trash for good, freeing its space at once (I11)."""
    name = profile_session(request); _needs(name, "cloud")
    return await _store(_empty_trash, name)


@app.post("/v1/manager/profiles/{name}/trash/empty", dependencies=[Depends(manager_auth)])
async def manager_trash_empty(name: str, request: Request) -> Any:  # noqa: ANN401
    """A manager empties any account's trash (e.g. it is full and the owner is away)."""
    if not profiles.exists(name):
        raise HTTPException(404, "no such profile")
    out = await _store(_empty_trash, name)
    security.log("cloud", f"emptied the trash of '{name}' ({out['freed']} bytes)", request.headers.get("x-device-id", ""))
    return out


def _empty_trash(name: str) -> dict[str, Any]:
    return {"ok": True, "freed": cloud.empty_trash(name), "used": _recount(name)}


@app.post("/v1/cloud/restore", dependencies=[Depends(auth)])
async def cloud_restore(request: Request) -> Any:  # noqa: ANN401
    name = profile_session(request); _needs(name, "cloud")
    await _store(cloud.restore, name, str((await request.json()).get("token", "")))
    await asyncio.to_thread(_recount, name)
    media_library.invalidate(cloud.profile_root(name))
    return {"ok": True}


@app.get("/v1/cloud/zip", dependencies=[Depends(auth)])
async def cloud_zip(request: Request, path: str = "") -> Any:  # noqa: ANN401
    from fastapi.responses import Response
    name = profile_session(request); _needs(name, "cloud")
    return Response(content=await _store(cloud.zip_folder, name, path), media_type="application/zip")


@app.post("/v1/cloud/unzip", dependencies=[Depends(auth)])
async def cloud_unzip(request: Request, path: str = "") -> Any:  # noqa: ANN401
    name = profile_session(request); _needs(name, "cloud")
    if _writes_frozen(CLOUD_ROOT):
        raise HTTPException(423, "a drive is failing — writes are frozen")
    out = await _store(cloud.unzip_into, name, path, await request.body(), quota=_quota(name))
    await asyncio.to_thread(_recount, name)
    media_library.invalidate(cloud.profile_root(name))
    return out


@app.get("/v1/manager/cloud/list", dependencies=[Depends(manager_auth)])
async def manager_cloud_list(profile: str, path: str = "") -> Any:  # noqa: ANN401
    """The manager may view ANY profile's cloud (read-only), switching between them by `profile`."""
    if not profiles.exists(profile):
        raise HTTPException(404, "no such profile")
    return {"profile": profile, "path": path, "entries": await _store(cloud.list, profile, path),
            "used": await asyncio.to_thread(cloud.used_bytes, profile), "quota": _quota(profile)}


@app.get("/v1/manager/cloud/read", dependencies=[Depends(manager_auth)])
async def manager_cloud_read(profile: str, path: str) -> Any:  # noqa: ANN401
    from fastapi.responses import Response
    if not profiles.exists(profile):
        raise HTTPException(404, "no such profile")
    try:
        return Response(content=await asyncio.to_thread(cloud.read, profile, path), media_type="application/octet-stream")
    except cloud_mod.CloudError:
        raise HTTPException(404, "no such file") from None


# --------------------------------------------------------------------------- media (Pillar 4)

@app.get("/v1/media/info", dependencies=[Depends(auth)])
async def media_info(request: Request, path: str) -> Any:  # noqa: ANN401
    name = profile_session(request); _needs(name, "media")
    try:
        return await asyncio.to_thread(media_mod.info, cloud.abspath(name, path))
    except media_mod.MediaUnavailable as e:
        raise HTTPException(503, str(e)) from None
    except cloud_mod.CloudError:
        raise HTTPException(404, "no such file") from None
    except OSError:  # not an image Pillow can read (e.g. a .txt)
        raise HTTPException(415, "not a picture") from None


@app.post("/v1/media/preview", dependencies=[Depends(auth)])
async def media_preview(request: Request) -> Any:  # noqa: ANN401
    """The editor's live preview: a small JPEG of the picture with the edits applied (nothing saved)."""
    from fastapi.responses import Response

    name = profile_session(request); _needs(name, "media")
    b = await request.json()
    try:
        data = await asyncio.to_thread(media_mod.preview, cloud.abspath(name, str(b.get("path", ""))),
                                       dict(b.get("ops", {})), max(128, min(int(b.get("size", 1024)), 2048)))
    except media_mod.MediaUnavailable as e:
        raise HTTPException(503, str(e)) from None
    except (ValueError, cloud_mod.PathUnsafe) as e:
        raise HTTPException(400, str(e)) from None
    except (OSError, cloud_mod.CloudError):
        raise HTTPException(415, "not a picture") from None
    return Response(data, media_type="image/jpeg")


@app.post("/v1/media/edit", dependencies=[Depends(auth)])
async def media_edit(request: Request) -> Any:  # noqa: ANN401
    name = profile_session(request); _needs(name, "media")
    if _writes_frozen(CLOUD_ROOT):
        raise HTTPException(423, "a drive is failing — writes are frozen")
    b = await request.json()
    src_rel = str(b.get("path", ""))
    ops = media_mod.default_format(src_rel, dict(b.get("ops", {})))
    try:
        media_mod.normalize_ops(ops)
        dst_rel = str(b.get("dst", "") or media_mod.suggest_name(src_rel, ops.get("format")))
        dst = media_mod.unique_path(Path(cloud.abspath(name, dst_rel)))  # never overwrite an earlier copy
        r = await asyncio.to_thread(media_mod.edit_copy, cloud.abspath(name, src_rel), str(dst), ops)
    except media_mod.MediaUnavailable as e:
        raise HTTPException(503, str(e)) from None
    except (ValueError, cloud_mod.PathUnsafe) as e:
        raise HTTPException(400, str(e)) from None
    except (OSError, cloud_mod.CloudError):
        raise HTTPException(415, "that file isn't a picture this server can read") from None
    await asyncio.to_thread(_media_write_done, name, [dst])
    return {"dst": str(PurePosixPath(dst_rel).parent / dst.name), **{k: v for k, v in r.items() if k != "path"}}


def _media_write_done(name: str, new_files: list[Path]) -> None:
    """After writing new files into a profile's cloud: account the space, undo if over quota."""
    _recount(name)
    if not profiles.within_quota(name, 0):
        for f in new_files:
            f.unlink(missing_ok=True)
        _recount(name)
        raise HTTPException(413, "not enough space left in your cloud")


@app.post("/v1/media/convert", dependencies=[Depends(auth)])
async def media_convert(request: Request) -> Any:  # noqa: ANN401
    """The same edits for several photos (convert, resize, quality, colour…), each a NEW file beside its original."""
    name = profile_session(request); _needs(name, "media")
    if _writes_frozen(CLOUD_ROOT):
        raise HTTPException(423, "a drive is failing — writes are frozen")
    b = await request.json()
    paths = [str(p) for p in b.get("paths") or []]
    if not 1 <= len(paths) <= 200:
        raise HTTPException(400, "pick 1–200 photos")
    # The same edits for every photo: `ops` (anything the editor takes), or the older flat fields.
    raw = dict(b.get("ops") or {"format": b.get("format"), "quality": b.get("quality"), "max_dim": b.get("max_dim")})
    try:
        ops = media_mod.normalize_ops(raw)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if not ops:
        raise HTTPException(400, "choose what to change (format, size, quality, colour…)")
    done, failed, written = [], [], []
    for rel in paths:
        try:
            one = media_mod.default_format(rel, ops)
            new = (media_mod.convert_name(rel, one["format"]) if "format" in one and set(one) <= {"format", "quality"}
                   else media_mod.suggest_name(rel, one.get("format")))
            dst = media_mod.unique_path(Path(cloud.abspath(name, new)))
            await asyncio.to_thread(media_mod.edit_copy, cloud.abspath(name, rel), str(dst), one)
            written.append(dst)
            done.append({"src": rel, "dst": str(PurePosixPath(rel).parent / dst.name)})
        except media_mod.MediaUnavailable as e:
            raise HTTPException(503, str(e)) from None
        except (ValueError, OSError, cloud_mod.CloudError) as e:
            failed.append({"src": rel, "error": str(e) or "not a picture"})
    await asyncio.to_thread(_media_write_done, name, written)
    return {"done": done, "failed": failed}


@app.post("/v1/media/stack", dependencies=[Depends(auth)])
async def media_stack(request: Request) -> Any:  # noqa: ANN401
    """Stack 2–32 photos of the same scene into ONE new picture (mean / median / lighten / darken)."""
    name = profile_session(request); _needs(name, "media")
    if _writes_frozen(CLOUD_ROOT):
        raise HTTPException(423, "a drive is failing — writes are frozen")
    b = await request.json()
    try:
        req = media_mod.normalize_stack(b)
        dst_rel = str(b.get("dst", "") or media_mod.stack_name(req["paths"][0], req["mode"], req["format"]))
        dst = media_mod.unique_path(Path(cloud.abspath(name, dst_rel)))
        srcs = [str(cloud.abspath(name, p)) for p in req["paths"]]
        r = await asyncio.to_thread(media_mod.stack, srcs, str(dst), req)
    except media_mod.MediaUnavailable as e:
        raise HTTPException(503, str(e)) from None
    except (ValueError, cloud_mod.PathUnsafe) as e:
        raise HTTPException(400, str(e)) from None
    except (OSError, cloud_mod.CloudError):
        raise HTTPException(415, "one of those isn't a picture this server can read") from None
    await asyncio.to_thread(_media_write_done, name, [dst])
    return {"dst": str(PurePosixPath(dst_rel).parent / dst.name), **{k: v for k, v in r.items() if k != "path"}}


# --------------------------------------------------------------------------- auto-sync + gallery (Pillars 3/4)
# The phone binds a long-lived per-device sync key to its profile, asks which files the server lacks,
# and uploads them in <=3 MB chunks (the sealed channel caps a request at 4 MB). The gallery reads a
# newest-first index and small cached thumbnails instead of full originals.

sync_keys = library_mod.SyncKeys(CONFIG_PATH.parent / "sync-keys.json")
SYNC_MIN_FREE = int(float(CFG.get("sync_min_free_gb", 3)) * 2**30)
media_library = library_mod.Library(CONFIG_PATH.parent / "thumbs")
# ffmpeg is optional (I13): videos get thumbnails and can be converted only when it is installed.
FFMPEG = video_mod.tool("ffmpeg", HERE)
FFPROBE = video_mod.tool("ffprobe", HERE)
video_jobs = video_mod.Jobs()


@app.post("/v1/sync/bind", dependencies=[Depends(auth)])
async def sync_bind(request: Request) -> Any:  # noqa: ANN401
    name = profile_session(request); _needs(name, "cloud")
    if request.headers.get("x-profile-session", "").startswith("sk_"):
        raise HTTPException(403, "sign in with the profile password to set up sync")
    b = await request.json()
    return {"key": sync_keys.bind(name, request.headers.get("x-device-id", ""), str(b.get("device", ""))),
            "profile": name}


@app.get("/v1/sync/keys", dependencies=[Depends(auth)])
async def sync_keys_mine(request: Request) -> Any:  # noqa: ANN401
    name = profile_session(request)
    return {"keys": sync_keys.list(name)}


@app.delete("/v1/sync/keys/{kid}", dependencies=[Depends(auth)])
async def sync_key_revoke(kid: str, request: Request) -> Any:  # noqa: ANN401
    name = profile_session(request)
    if not any(k["id"] == kid for k in sync_keys.list(name)):
        raise HTTPException(404, "no such key")
    sync_keys.revoke(kid)
    return {"ok": True}


@app.post("/v1/sync/check", dependencies=[Depends(auth)])
async def sync_check(request: Request) -> Any:  # noqa: ANN401
    name = profile_session(request); _needs(name, "cloud")
    items = list((await request.json()).get("items", []))
    return {"missing": await asyncio.to_thread(library_mod.missing, lambda r: Path(cloud.abspath(name, r)), items)}


@app.post("/v1/sync/chunk", dependencies=[Depends(auth)])
async def sync_chunk(request: Request, path: str, offset: int, total: int, mtime: float = 0) -> Any:  # noqa: ANN401
    name = profile_session(request); _needs(name, "cloud")
    if _writes_frozen(CLOUD_ROOT):
        raise HTTPException(423, "a drive is failing — writes are frozen")
    if offset == 0:
        # Never let sync fill the drive the cloud lives on (often the system drive).
        where = cloud.profile_root(name)
        while not where.exists() and where != where.parent:  # the account's folder may not exist yet: ask its nearest existing parent's drive
            where = where.parent
        free = shutil.disk_usage(where).free
        if free - total < SYNC_MIN_FREE:
            raise HTTPException(507, f"the PC's disk is nearly full ({free // 2**30} GB free) - sync paused")
        # the stored usage (kept up to date below and by the periodic recount), not a walk of the whole cloud per file
        if not profiles.within_quota(name, total):
            raise HTTPException(413, "over your cloud quota")
    try:
        dst = Path(cloud.abspath(name, path))
        data = await request.body()
        old = dst.stat().st_size if offset + len(data) == total and dst.exists() else 0  # what the finished file replaces
        r = await asyncio.to_thread(library_mod.write_chunk, dst, offset, data, total, mtime or None)
    except cloud_mod.PathUnsafe as e:
        raise HTTPException(400, str(e)) from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if r["done"]:
        profiles.add_cloud_used(name, total - old)
        media_library.invalidate(cloud.profile_root(name))
        if scanner.available:
            # scanning one file starts a Defender/ClamAV process (seconds): do it after the reply so the phone
            # moves on to the next photo; a file that fails the scan is deleted a moment later
            task = asyncio.create_task(_scan_after_upload(name, path, str(dst), total))
            _scans.add(task)
            task.add_done_callback(_scans.discard)
    return r


_scans: set[asyncio.Task[None]] = set()


async def _scan_after_upload(name: str, path: str, dst: str, size: int) -> None:
    try:
        verdict = await scanner.scan_file(dst, run)
        if verdict["ok"] is False:
            await asyncio.to_thread(cloud.delete, name, path)
            profiles.add_cloud_used(name, -size)
            media_library.invalidate(cloud.profile_root(name))
            print(f"synced file {path} removed by the virus scan: {verdict['infected']}", flush=True)
    except Exception as e:  # noqa: BLE001 - a failed scan must not take the agent down
        print(f"scan of {path} failed: {e}", flush=True)


@app.get("/v1/media/library", dependencies=[Depends(auth)])
async def media_library_list(request: Request, offset: int = 0, limit: int = 200, kind: str = "", cat: str = "") -> Any:  # noqa: ANN401
    """Newest-first photos and videos. `kind` image|video (older apps), `cat` photo|video|screenshot; `counts` = how many of each (all, unfiltered)."""
    name = profile_session(request); _needs(name, "cloud")
    root = cloud.profile_root(name)
    items = await asyncio.to_thread(media_library.index, root, kind, 30.0, cat)
    return {"total": len(items), "items": items[offset:offset + max(1, min(limit, 1000))],
            "counts": await asyncio.to_thread(media_library.counts, root)}


@app.get("/v1/media/thumb", dependencies=[Depends(auth)])
async def media_thumb(request: Request, path: str, size: int = 320) -> Any:  # noqa: ANN401
    from fastapi.responses import Response
    name = profile_session(request); _needs(name, "cloud")
    try:
        data = await asyncio.to_thread(media_library.thumbnail, Path(cloud.abspath(name, path)), size, FFMPEG, FFPROBE)
    except video_mod.VideoError as e:
        raise HTTPException(415 if FFMPEG else 503, str(e)) from None
    except ImportError:
        raise HTTPException(503, "thumbnails need Pillow on the server (pip install Pillow)") from None
    except (OSError, cloud_mod.PathUnsafe):
        raise HTTPException(404, "no thumbnail for that file") from None
    except Exception:  # noqa: BLE001 - not an image Pillow can read (video, raw, …)
        raise HTTPException(415, "no thumbnail for this kind of file") from None
    return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=604800"})


@app.post("/v1/media/video/convert", dependencies=[Depends(auth)])
async def video_convert(request: Request) -> Any:  # noqa: ANN401
    """Start converting a video to H.264 MP4 no taller than `max_height` (default 1080) as a NEW file
    next to it (I13). Returns a job id; GET /v1/media/video/jobs/{id} follows its progress."""
    name = profile_session(request); _needs(name, "media")
    if not FFMPEG:
        raise HTTPException(503, "converting videos needs ffmpeg on the server (the installer can add it)")
    if _writes_frozen(CLOUD_ROOT):
        raise HTTPException(423, "a drive is failing — writes are frozen")
    b = await request.json()
    rel = str(b.get("path", ""))
    max_h = int(b.get("max_height", 1080) or 1080)
    if max_h not in (360, 480, 720, 1080, 1440, 2160):
        raise HTTPException(400, "max_height must be 360, 480, 720, 1080, 1440 or 2160")
    try:
        src = Path(cloud.abspath(name, rel))
    except cloud_mod.PathUnsafe:
        raise HTTPException(400, "bad path") from None
    if library_mod.kind_of(src.name) != "video" or not src.is_file():
        raise HTTPException(415, "that isn't a video")
    if not profiles.within_quota(name, src.stat().st_size):  # the copy is usually smaller, never much bigger
        raise HTTPException(413, "not enough space left in your cloud")
    try:
        duration = (await asyncio.to_thread(video_mod.probe, src, FFPROBE))["duration"] if FFPROBE else 0.0
    except video_mod.VideoError as e:
        raise HTTPException(415, str(e)) from None

    def work(progress: Any) -> str:  # noqa: ANN401
        dst = video_mod.output_name(src, max_h)
        video_mod.convert(src, dst, max_h, FFMPEG, duration, progress)
        try:
            _media_write_done(name, [dst])
        except HTTPException as e:
            raise video_mod.VideoError(str(e.detail)) from None
        media_library.invalidate(cloud.profile_root(name))
        return str(PurePosixPath(rel).parent / dst.name)

    return {"job": video_jobs.start(name, work), "duration": duration}


@app.get("/v1/media/video/jobs/{jid}", dependencies=[Depends(auth)])
async def video_job(jid: str, request: Request) -> Any:  # noqa: ANN401
    name = profile_session(request)
    job = video_jobs.get(jid, name)
    if job is None:
        raise HTTPException(404, "no such job")
    return job


# --------------------------------------------------------------------------- sharing folders between accounts
@app.get("/v1/cloud/grants", dependencies=[Depends(auth)])
async def cloud_grants(request: Request) -> Any:  # noqa: ANN401
    """What this account shares with others, and what others share with it."""
    name = profile_session(request); _needs(name, "cloud")
    return {"given": grants.given(name), "received": grants.received(name),
            "accounts": [p["name"] for p in profiles.list() if p["name"] != name]}


@app.post("/v1/cloud/grants", dependencies=[Depends(auth)])
async def cloud_grant_add(request: Request) -> Any:  # noqa: ANN401
    """Share one of your folders with another account: {path, to, mode: "r" | "rw"} (same folder again = new mode)."""
    name = profile_session(request); _needs(name, "cloud")
    b = await request.json()
    path, to, mode = str(b.get("path", "")), str(b.get("to", "")), str(b.get("mode", "r"))
    if not profiles.exists(to):
        raise HTTPException(404, "no such account")
    if grants.is_shared_path(path) or not Path(cloud.abspath(name, path)).is_dir():
        raise HTTPException(400, "share a folder of your own cloud")
    try:
        g = grants.add(name, path, to, mode)
    except grants_mod.GrantError as e:
        raise HTTPException(400, str(e)) from None
    security.log("cloud", f"{name} shared '{path or '/'}' with {to} ({'read and write' if mode == 'rw' else 'read-only'})",
                 request.headers.get("x-device-id", ""))
    return g


@app.delete("/v1/cloud/grants/{gid}", dependencies=[Depends(auth)])
async def cloud_grant_remove(request: Request, gid: str) -> Any:  # noqa: ANN401
    name = profile_session(request); _needs(name, "cloud")
    if not grants.remove(gid, name):
        raise HTTPException(404, "no such share of yours")
    security.log("cloud", f"{name} stopped sharing a folder ({gid})", request.headers.get("x-device-id", ""))
    return {"ok": True}


# --------------------------------------------------------------------------- manager account (2026-11-23)
# The owner picks one account the MANAGER phone acts as (its reading places, likes, notes, photos, Watched list),
# so the manager phone and the mini apps on it need no separate sign-in. Only a manager device can ask for it.
_MGR_ACCOUNT = CONFIG_PATH.parent / "manager-account.json"


def manager_account() -> str:
    try:
        name = str(json.loads(_MGR_ACCOUNT.read_text()).get("name") or "")
    except (OSError, ValueError):
        return ""
    return name if name and profiles.exists(name) else ""


@app.get("/v1/manager/account", dependencies=[Depends(manager_auth)])
async def manager_account_get() -> Any:  # noqa: ANN401
    return {"name": manager_account(), "accounts": [p.get("name") for p in profiles.list()]}


@app.post("/v1/manager/account", dependencies=[Depends(manager_auth)])
async def manager_account_set(request: Request) -> Any:  # noqa: ANN401
    """{name} - the account the manager phone uses; "" = none (the manager phone keeps its own data)."""
    name = str((await request.json()).get("name") or "").strip()
    if name and not profiles.exists(name):
        raise HTTPException(404, "no such account")
    jsonfile.save(_MGR_ACCOUNT, {"name": name}, indent=None)
    return {"name": name}


@app.post("/v1/manager/account/session", dependencies=[Depends(manager_auth)])
async def manager_account_session() -> Any:  # noqa: ANN401
    """A session for the manager account, for the manager phone only - no password, because only a manager device
    gets here. 404 when no account is set."""
    name = manager_account()
    if not name:
        raise HTTPException(404, "no manager account set")
    token = secrets.token_urlsafe(24)
    _profile_sessions[token] = {"name": name, "expires": time.time() + PROFILE_SESSION_TTL}
    return {"session": token, "name": name, "perms": profiles.effective_perms(name)}
