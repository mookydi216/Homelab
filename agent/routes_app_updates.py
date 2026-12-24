"""App updates (phone, watch, Watch Finder, desktop app) and server updates sent from a phone.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import apps as apps_mod
import firmware_store as fw_mod
import github_release
import server_update
from version import __version__

from server_config import HERE
from host_monitor import hub
from server_app import app, app_store, auth, manager_auth, security


@app.get("/v1/app/latest", dependencies=[Depends(auth)])
async def app_latest(app: str = "phone") -> Any:  # noqa: ANN401
    """Let a client check for an app update it can install over the connection (Pillar 8)."""
    if app not in apps_mod.PACKAGES.values():
        raise HTTPException(400, "app must be phone, phone_testmode, watch, finder, books, gallery, claude, notes, localai, music, video, clawatch, tacticalface or t1000")
    return await asyncio.to_thread(app_store.latest, app)


# Card firmware (T1000-E, ...) offered like app updates: `agent.py publish-firmware <zip>`.
firmware = fw_mod.FirmwareStore(HERE / "apps" / "firmware")


@app.get("/v1/firmware/latest", dependencies=[Depends(auth)])
async def firmware_latest(board: str = "tracker-t1000-e-lp") -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(firmware.latest, board)
    except fw_mod.FirmwareError as e:
        raise HTTPException(400, str(e)) from None


@app.get("/v1/firmware/download", dependencies=[Depends(auth)])
async def firmware_download(board: str = "tracker-t1000-e-lp", offset: int = 0, length: int = fw_mod.CHUNK_MAX) -> Any:  # noqa: ANN401
    """One base64 chunk of the board's current package (the app checks the SHA-256 at the end)."""
    import base64
    try:
        data = await asyncio.to_thread(firmware.chunk, board, offset, length)
    except (FileNotFoundError, fw_mod.FirmwareError):
        raise HTTPException(404, "no firmware published for that board") from None
    return {"offset": offset, "data": base64.b64encode(data).decode()}


@app.get("/v1/app/download", dependencies=[Depends(auth)])
async def app_download(app: str = "phone", offset: int = 0, length: int = apps_mod.CHUNK_MAX,
                       fmt: str = "") -> Any:  # noqa: ANN401
    """One chunk of the newest APK (clients fetch it piece by piece and check the SHA-256).
    `fmt=b64` wraps the chunk in JSON for clients that only speak JSON over the channel."""
    from fastapi.responses import Response
    try:
        data = await asyncio.to_thread(app_store.chunk, app, offset, length)
    except FileNotFoundError:
        raise HTTPException(404, "no app package published for that app") from None
    if fmt == "b64":
        import base64
        return {"offset": offset, "data": base64.b64encode(data).decode()}
    return Response(content=data, media_type="application/octet-stream")


@app.post("/v1/manager/apps/upload", dependencies=[Depends(manager_auth)])
async def app_upload(request: Request, uid: str, offset: int, total: int) -> Any:  # noqa: ANN401
    """One piece of an app update a manager phone sends (the encrypted channel carries a few MB per call)."""
    data = await request.body()
    try:
        got = await asyncio.to_thread(app_store.upload_chunk, uid, offset, total, data)
    except apps_mod.ApkError as e:
        raise HTTPException(409, str(e)) from None
    return {"have": got}


@app.post("/v1/manager/apps/publish", dependencies=[Depends(manager_auth)])
async def app_publish(request: Request) -> Any:  # noqa: ANN401
    """Offer an uploaded app update to every device: they see "update available" on their next sync
    (at once if they are connected) and install it from here like any other update."""
    b = await request.json()
    try:
        r = await asyncio.to_thread(app_store.publish_upload, str(b.get("uid", "")), str(b.get("sha256", "")))
    except apps_mod.ApkError as e:
        raise HTTPException(400, str(e)) from None
    security.log("app update", f"{r['app']} {r['version_name']} (code {r['version_code']}) published from a phone",
                 request.headers.get("x-device-id", ""))
    await hub.bump(True)  # connected phones / watches learn about it now
    return {k: r[k] for k in ("app", "package", "version_code", "version_name")}


UPDATE_DIR = HERE  # the installed program folder a phone-sent update replaces (tests point it elsewhere)


@app.get("/v1/manager/server/update", dependencies=[Depends(manager_auth)])
async def server_update_state() -> Any:  # noqa: ANN401
    """The server's version and how the last update went (the phone shows it while it reconnects)."""
    return {"version": __version__, "status": server_update.read_status(UPDATE_DIR)}


@app.post("/v1/manager/server/update", dependencies=[Depends(manager_auth)])
async def server_update_start(request: Request) -> Any:  # noqa: ANN401
    """Update this server to a release zip a manager phone uploaded (in pieces, like an APK, via
    /v1/manager/apps/upload). The zip must pass its own SHA256SUMS and be the same or a newer version;
    settings and data are kept, and a version that doesn't start is rolled back."""
    b = await request.json()
    device_id = request.headers.get("x-device-id", "")
    part = app_store._part(str(b.get("uid", "")))
    tmp = UPDATE_DIR / "update-tmp"

    def prepare() -> Path:
        import hashlib

        if not part.exists():
            raise server_update.UpdateError("nothing was uploaded")
        if hashlib.sha256(part.read_bytes()).hexdigest() != str(b.get("sha256", "")).lower():
            raise server_update.UpdateError("the upload arrived damaged - send it again")
        src = server_update.unpack(part, tmp)
        new = server_update.read_version(src) or "?"
        if server_update.vtuple(new) < server_update.vtuple(__version__):
            raise server_update.UpdateError(f"that release is {new}, older than this server's {__version__}")
        return src

    try:
        src = await asyncio.to_thread(prepare)
    except server_update.UpdateError as e:
        raise HTTPException(400, str(e)) from None
    finally:
        part.unlink(missing_ok=True)
    return _begin_update(src, "sent from a phone", device_id)


releases = github_release.Releases(HERE / "github.json")


@app.get("/v1/manager/server/github", dependencies=[Depends(manager_auth)])
async def server_github(fresh: bool = False) -> Any:  # noqa: ANN401
    """Which GitHub project updates come from, and whether it has a newer version."""
    return await asyncio.to_thread(releases.state, fresh)


@app.post("/v1/manager/server/github", dependencies=[Depends(manager_auth)])
async def server_github_set(request: Request) -> Any:  # noqa: ANN401
    try:
        repo = await asyncio.to_thread(releases.set_repo, str((await request.json()).get("repo") or ""))
    except github_release.GithubError as e:
        raise HTTPException(400, str(e)) from None
    security.log("server update", f"updates come from {repo or 'nowhere'}", request.headers.get("x-device-id", ""))
    return await asyncio.to_thread(releases.state, True)


_fetching = asyncio.Lock()


@app.post("/v1/manager/server/github/update", dependencies=[Depends(manager_auth)])
async def server_github_update(request: Request) -> Any:  # noqa: ANN401
    """Download the newest release and update this server and the apps it offers. A version that doesn't start is rolled back."""
    def prepare() -> Path:
        package = UPDATE_DIR / "update-github.zip"
        try:
            src = server_update.unpack(releases.fetch(package), UPDATE_DIR / "update-tmp")
        finally:
            package.unlink(missing_ok=True)
        new = server_update.read_version(src)
        if server_update.vtuple(new) <= server_update.vtuple(__version__):
            raise server_update.UpdateError(f"the newest release is {new}, this server already runs {__version__}")
        return src

    if _fetching.locked():
        raise HTTPException(409, "an update is already being fetched")
    async with _fetching:
        try:
            src = await asyncio.to_thread(prepare)
        except (server_update.UpdateError, github_release.GithubError) as e:
            raise HTTPException(400, str(e)) from None
        return _begin_update(src, f"from GitHub ({releases.repo})", request.headers.get("x-device-id", ""))


def _begin_update(src: Path, how: str, device_id: str) -> dict[str, Any]:
    new = server_update.read_version(src)
    security.log("server update", f"{__version__} -> {new} {how}", device_id)
    server_update.write_status(UPDATE_DIR, "installing", f"{__version__} -> {new}", frm=__version__, to=new)
    import service

    if os.name == "nt":
        # A detached helper stops this agent, swaps the files, starts the new one and checks it.
        service.spawn_detached([sys.executable, str(src / "server_update.py"), "--from", str(src), "--to", str(UPDATE_DIR)], UPDATE_DIR)
    else:
        def go() -> None:
            time.sleep(1)  # let this reply reach the phone first
            try:
                server_update.install(src, UPDATE_DIR)
            except server_update.UpdateError as e:
                security.log("server update", f"failed: {e}")
                return
            # systemd starts the new version; boot_guard + _confirm_update finish (or roll back) the update
            if service.under_systemd():
                os._exit(75)
            os.execv(sys.executable, [sys.executable, *sys.argv])

        import threading

        threading.Thread(target=go, daemon=True, name="server-update").start()
    return {"ok": True, "from": __version__, "to": new}


desktop_bundle = apps_mod.DesktopBundle(app_store.folder / "desktop")


@app.get("/v1/app/desktop", dependencies=[Depends(auth)])
async def app_desktop_manifest() -> Any:  # noqa: ANN401
    """The newest desktop app, file by file (hash + size), so it can update just what changed."""
    return {"files": await asyncio.to_thread(desktop_bundle.manifest)}


@app.get("/v1/app/desktop/file", dependencies=[Depends(auth)])
async def app_desktop_file(name: str) -> Any:  # noqa: ANN401
    import base64
    try:
        data = await asyncio.to_thread(desktop_bundle.read, name)
    except FileNotFoundError:
        raise HTTPException(404, "no such file in the desktop app") from None
    return {"name": name, "data": base64.b64encode(data).decode()}


@app.get("/v1/app/desktop/zip", dependencies=[Depends(auth)])
async def app_desktop_zip() -> Any:  # noqa: ANN401
    """The whole desktop app bundle as a .zip, for a first install (after that it self-updates
    file by file via /v1/app/desktop + /v1/app/desktop/file)."""
    from fastapi.responses import Response

    def build() -> bytes:
        import io
        import zipfile

        names = desktop_bundle.manifest()
        if not names:
            return b""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for rel in names:
                zf.writestr(f"homelab-desktop/{rel}", desktop_bundle.read(rel))
        return buf.getvalue()

    data = await asyncio.to_thread(build)
    if not data:
        raise HTTPException(404, "no desktop app bundle published on this server")
    return Response(content=data, media_type="application/zip",
                     headers={"Content-Disposition": 'attachment; filename="homelab-desktop.zip"'})
