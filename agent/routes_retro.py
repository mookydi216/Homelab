"""Retro handheld / console support: ROM library, pushed scripts/configs, cross-device save sync,
server time (the R36H and similar boards have no battery-backed RTC), and PC-streaming discovery
(Sunshine host info for a Moonshine/Moonlight client running on the device).

Every route here is reached only through the encrypted "retro" device key (Gate / DeviceKeys in
secure.py) - a handheld pairs once (POST /lan/pair, scope "full", device kind "retro") and gets its
own key, the same way a phone or watch does.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response

import host_monitor
import retro_catalog as retro_catalog_mod
import retro_startup as retro_startup_mod
import retro_sync as retro_sync_mod
import tailscale as tailscale_mod

from server_app import CFG, app, auth, device_keys, manager_auth, retro_library, security
from server_config import CONFIG_PATH, NAME
from host_monitor import network_identity

# The browsable catalogue behind the phone app's "Retro games" screen (systems, paged games, box art, BIOS
# status, saves per game, devices, activity). Box art is cached next to config.toml, not inside retro/, so
# the ROM folder (and its bit-rot watch) only ever holds the owner's own files.
catalog = retro_catalog_mod.RetroCatalog(
    retro_library, CONFIG_PATH.parent / "retro-art-cache",
    portmaster=str(CFG.get("retro_portmaster", "")) or retro_library.root / "portmaster")


def _device_id(request: Request) -> str:
    return request.headers.get("x-device-id", "")


# ----------------------------------------------------------------------------- clock (no RTC fix)


@app.get("/v1/retro/time", dependencies=[Depends(auth)])
async def retro_time(request: Request) -> Any:  # noqa: ANN401
    """The server's clock, for a handheld with no battery-backed RTC to set its own clock from on
    every sync (R36H and most budget Anbernic-family boards have none - power off and the clock
    resets). Ordering of saves never relies on this; see /v1/retro/saves."""
    await asyncio.to_thread(catalog.seen, _device_id(request), request.headers.get("x-device-name", ""), "sync")
    return {"epoch_ms": int(time.time() * 1000)}


# ----------------------------------------------------------------------------- ROM library


@app.get("/v1/retro/roms", dependencies=[Depends(auth)])
async def retro_roms() -> Any:  # noqa: ANN401
    return {"roms": await asyncio.to_thread(retro_library.list_roms),
            "free_bytes": await asyncio.to_thread(retro_library.free_bytes)}


@app.get("/v1/retro/roms/sha256", dependencies=[Depends(auth)])
async def retro_rom_sha256(system: str, name: str) -> Any:  # noqa: ANN401
    try:
        return {"sha256": await asyncio.to_thread(retro_library.rom_sha256, system, name)}
    except FileNotFoundError:
        raise HTTPException(404, "no such rom") from None


@app.get("/v1/retro/roms/download", dependencies=[Depends(auth)])
async def retro_rom_download(system: str, name: str, offset: int = 0,
                             length: int = retro_sync_mod.ROM_CHUNK_MAX) -> Any:  # noqa: ANN401
    try:
        data = await asyncio.to_thread(retro_library.rom_chunk, system, name, offset, length)
    except FileNotFoundError:
        raise HTTPException(404, "no such rom") from None
    return Response(content=data, media_type="application/octet-stream")


@app.post("/v1/retro/roms/upload", dependencies=[Depends(auth)])
async def retro_rom_upload(request: Request, system: str, name: str, offset: int, total: int) -> Any:  # noqa: ANN401
    """One piece of a ROM - from the web UI's library management, or a handheld pushing its own
    dumps up with `upload-roms` (LAN/Tailscale only - the tunnel refuses this path outright, see
    secure.py `_call_app`). `name` may contain "/" for a file inside a folder-based game."""
    data = await request.body()
    try:
        have = await asyncio.to_thread(retro_library.rom_upload_chunk, system, name, offset, total, data)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if have >= total:
        security.log("retro library", f"added rom {system}/{name}", _device_id(request))
        catalog.invalidate()
        await asyncio.to_thread(catalog.log, "add", f"{system}/{name} ({retro_catalog_mod.size_label(total)})", _device_id(request))
    return {"have": have}


@app.get("/v1/retro/roms/upload/status", dependencies=[Depends(auth)])
async def retro_rom_upload_status(system: str, name: str) -> Any:  # noqa: ANN401
    """Where a resumed upload should continue from - the real size of this (system, name)'s
    `.part` file, never a client's own guess (see `rom_upload_chunk`'s docstring)."""
    return {"have": await asyncio.to_thread(retro_library.rom_upload_status, system, name)}


@app.delete("/v1/retro/roms", dependencies=[Depends(auth)])
async def retro_rom_delete(request: Request, system: str, name: str) -> Any:  # noqa: ANN401
    try:
        await asyncio.to_thread(retro_library.rom_delete, system, name)
    except FileNotFoundError:
        raise HTTPException(404, "no such rom") from None
    security.log("retro library", f"removed rom {system}/{name}", _device_id(request))
    catalog.invalidate()
    await asyncio.to_thread(catalog.log, "delete", f"{system}/{name}", _device_id(request))
    return {"ok": True}


# ----------------------------------------------------------------------------- pushed scripts/configs


@app.get("/v1/retro/pushed/manifest", dependencies=[Depends(auth)])
async def retro_pushed_manifest() -> Any:  # noqa: ANN401
    return {"files": await asyncio.to_thread(retro_library.pushed_manifest)}


@app.get("/v1/retro/pushed/file", dependencies=[Depends(auth)])
async def retro_pushed_file(name: str) -> Any:  # noqa: ANN401
    try:
        data = await asyncio.to_thread(retro_library.pushed_read, name)
    except FileNotFoundError:
        raise HTTPException(404, "no such file") from None
    return Response(content=data, media_type="application/octet-stream")


# ----------------------------------------------------------------------------- BIOS library


@app.get("/v1/retro/bios/manifest", dependencies=[Depends(auth)])
async def retro_bios_manifest() -> Any:  # noqa: ANN401
    return {"files": await asyncio.to_thread(retro_library.bios_manifest)}


@app.get("/v1/retro/bios/download", dependencies=[Depends(auth)])
async def retro_bios_download(name: str, offset: int = 0, length: int = retro_sync_mod.CHUNK_MAX) -> Any:  # noqa: ANN401
    try:
        data = await asyncio.to_thread(retro_library.bios_chunk, name, offset, length)
    except FileNotFoundError:
        raise HTTPException(404, "no such bios file") from None
    return Response(content=data, media_type="application/octet-stream")


@app.post("/v1/retro/bios/upload", dependencies=[Depends(auth)])
async def retro_bios_upload(request: Request, name: str, offset: int, total: int) -> Any:  # noqa: ANN401
    data = await request.body()
    try:
        have = await asyncio.to_thread(retro_library.bios_upload_chunk, name, offset, total, data)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if have >= total:
        security.log("retro library", f"added bios {name}", _device_id(request))
        await asyncio.to_thread(catalog.log, "bios", f"added {name}", _device_id(request))
    return {"have": have}


@app.delete("/v1/retro/bios", dependencies=[Depends(auth)])
async def retro_bios_delete(request: Request, name: str) -> Any:  # noqa: ANN401
    try:
        await asyncio.to_thread(retro_library.bios_delete, name)
    except FileNotFoundError:
        raise HTTPException(404, "no such bios file") from None
    security.log("retro library", f"removed bios {name}", _device_id(request))
    return {"ok": True}


# ----------------------------------------------------------------------------- save sync


@app.get("/v1/retro/saves/manifest", dependencies=[Depends(auth)])
async def retro_saves_manifest() -> Any:  # noqa: ANN401
    """{slot: {version, updated_ts, updated_by, size, sha256}} - a device compares this against the
    versions it last pulled to find out what changed, without downloading every save."""
    return {"slots": await asyncio.to_thread(retro_library.save_manifest)}


@app.get("/v1/retro/saves/latest", dependencies=[Depends(auth)])
async def retro_save_latest() -> Any:  # noqa: ANN401
    """The most recently-updated save slot - a "last played" tile for a dashboard."""
    return await asyncio.to_thread(retro_library.save_latest)


@app.get("/v1/retro/activity", dependencies=[Depends(auth)])
async def retro_activity(days: int = 371) -> Any:  # noqa: ANN401
    """{"YYYY-MM-DD": count} of save pushes per day - the play-day heatmap (D) and the weekly
    digest (M) both read this."""
    return {"days": await asyncio.to_thread(retro_library.activity, days)}


@app.get("/v1/retro/saves/get", dependencies=[Depends(auth)])
async def retro_save_get(slot: str) -> Any:  # noqa: ANN401
    try:
        data, meta = await asyncio.to_thread(retro_library.save_get, slot)
    except FileNotFoundError:
        raise HTTPException(404, "no such save slot") from None
    return Response(content=data, media_type="application/octet-stream",
                    headers={"x-retro-meta": json.dumps(meta)})


@app.post("/v1/retro/saves/put", dependencies=[Depends(auth)])
async def retro_save_put(request: Request, slot: str) -> Any:  # noqa: ANN401
    """Always accepted - the version counter only ever increases. The device that pushed gets back
    the resulting version; if its next /saves/manifest shows a version it didn't expect (another
    device pushed in between), it should keep its own copy as a `.conflict` backup before pulling."""
    data = await request.body()
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(413, "a save file is at most 8 MB")
    device_id = _device_id(request)
    label = request.headers.get("x-device-name", "") or device_id
    meta = await asyncio.to_thread(retro_library.save_put, slot, data, device_id, label)
    await asyncio.to_thread(catalog.seen, device_id, label, "save")
    await asyncio.to_thread(catalog.log, "save", f"{slot} v{meta['version']}", label or device_id)
    return meta


@app.get("/v1/retro/saves/history", dependencies=[Depends(auth)])
async def retro_save_history(slot: str) -> Any:  # noqa: ANN401
    """Past version numbers still recoverable for this slot (current one excluded) - lets a device
    offer "restore an earlier save" instead of only ever seeing the newest."""
    try:
        return {"versions": await asyncio.to_thread(retro_library.save_history, slot)}
    except FileNotFoundError:
        raise HTTPException(404, "no such save slot") from None


@app.get("/v1/retro/saves/get_version", dependencies=[Depends(auth)])
async def retro_save_get_version(slot: str, version: int) -> Any:  # noqa: ANN401
    try:
        data = await asyncio.to_thread(retro_library.save_get_version, slot, version)
    except FileNotFoundError:
        raise HTTPException(404, "that version is not kept any more") from None
    return Response(content=data, media_type="application/octet-stream")


# ----------------------------------------------------------------------------- PC streaming (Sunshine)


@app.get("/v1/retro/streaming", dependencies=[Depends(auth)])
async def retro_streaming() -> Any:  # noqa: ANN401
    """Where a Moonshine/Moonlight client on the device should connect to reach this PC's Sunshine
    host. LAN is the normal case; Tailscale (already used for the phone/watch, see tailscale.py) is
    the one path that actually carries Moonlight's raw UDP streaming end to end when away from home
    - Cloudflare's quick/HTTP tunnel does not, so it is not offered here for the stream itself (the
    Homelab tunnel is still how the device reaches THIS api, just not the Sunshine video stream)."""
    host_ip = network_identity().get("ip", "")
    ts_url = tailscale_mod.resolve(str(CFG.get("tailscale_url", "")), 47989)
    ts_host = urlparse(ts_url).hostname if ts_url else ""
    return {
        "enabled": bool(host_monitor.sunshine.enabled),
        "state": host_monitor.sunshine.status.get("st", "unknown"),
        "host_name": NAME,
        "lan_host": host_ip,
        "tailscale_host": ts_host,
        # Sunshine's fixed port block (47984-48010 TCP+UDP): https://docs.lizardbyte.dev
        "ports": {"https": 47984, "http": 47989, "rtsp": 48010, "video_udp": 47998, "control_udp": 47999,
                 "audio_udp": 48000, "mic_udp": 48002},
    }


# ----------------------------------------------------------------------------- catalogue (phone app "Retro games")
# The ROM is named `rom` here, never `name`/`path`: these answers are small JSON / a thumbnail, so they work
# through the tunnel (its guard classifies a `name=Foo.zip` query as an archive transfer and refuses it).
# Moving the ROM bytes themselves stays /roms/upload + /roms/download, LAN/Tailscale only.


def _body_str(body: dict[str, Any], key: str) -> str:
    v = body.get(key, "")
    if not isinstance(v, str):
        raise HTTPException(400, f"{key} must be text")
    return v.strip()


@app.get("/v1/retro/systems", dependencies=[Depends(auth)])
async def retro_systems() -> Any:  # noqa: ANN401
    """Every system folder: {id, name, maker, color, kind (games|apps), count, size, newest, folders, bios}."""
    systems = await asyncio.to_thread(catalog.systems)
    return {"systems": systems, "total": sum(s["count"] for s in systems), "size": sum(s["size"] for s in systems),
            "free_bytes": await asyncio.to_thread(retro_library.free_bytes)}


@app.get("/v1/retro/games", dependencies=[Depends(auth)])
async def retro_games(system: str = "", q: str = "", folder: str | None = None, sort: str = "name",
                      offset: int = 0, limit: int = 60) -> Any:  # noqa: ANN401
    """One page of games (real game files only, no hidden config folders), `q` = words that must all appear,
    `sort` name|size|recent, `folder` = a collection sub-folder ("" = only the top of the system folder)."""
    return await asyncio.to_thread(catalog.games, system, q, folder, sort, offset, limit)


@app.get("/v1/retro/game", dependencies=[Depends(auth)])
async def retro_game(system: str, rom: str) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(catalog.game, system, rom)
    except FileNotFoundError:
        raise HTTPException(404, "no such game") from None


@app.get("/v1/retro/art", dependencies=[Depends(auth)])
async def retro_art(system: str, rom: str, wait: float = 8.0) -> Any:  # noqa: ANN401
    """Box art (JPEG, ~320 px wide) from libretro-thumbnails, fetched on first ask and cached. 404 = none
    exists (remembered), 202 = still being fetched on the low-priority worker - ask again shortly."""
    got = await asyncio.to_thread(catalog.art, system, rom, max(0.0, min(wait, 15.0)))
    if got == "pending":
        return Response(status_code=202, content=b'{"pending":true}', media_type="application/json")
    if not got:
        raise HTTPException(404, "no box art")
    return Response(content=got, media_type="image/jpeg", headers={"cache-control": "private, max-age=2592000"})


@app.post("/v1/retro/game/move", dependencies=[Depends(auth)])
async def retro_game_move(request: Request) -> Any:  # noqa: ANN401
    """Rename and/or move a game to another system / collection: {system, rom, to_system, to_rom}."""
    b = await request.json()
    try:
        return await asyncio.to_thread(catalog.move, _body_str(b, "system"), _body_str(b, "rom"),
                                       _body_str(b, "to_system"), _body_str(b, "to_rom"))
    except FileNotFoundError:
        raise HTTPException(404, "no such game") from None
    except FileExistsError:
        raise HTTPException(409, "a game with that name is already there") from None
    except ValueError as e:
        raise HTTPException(400, str(e) or "bad name") from None


@app.post("/v1/retro/game/delete", dependencies=[Depends(auth)])
async def retro_game_delete(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    system, rom = _body_str(b, "system"), _body_str(b, "rom")
    try:
        await asyncio.to_thread(catalog.delete, system, rom)
    except FileNotFoundError:
        raise HTTPException(404, "no such game") from None
    security.log("retro library", f"removed rom {system}/{rom}", _device_id(request))
    return {"ok": True}


@app.get("/v1/retro/bios/status", dependencies=[Depends(auth)])
async def retro_bios_status() -> Any:  # noqa: ANN401
    """Per system the library has: each known BIOS file ok / other (different MD5) / missing."""
    return await asyncio.to_thread(catalog.bios_all)


@app.get("/v1/retro/saves/list", dependencies=[Depends(auth)])
async def retro_saves_list(q: str = "") -> Any:  # noqa: ANN401
    """Save slots, newest first, each with the game it belongs to (when one matches) and its kept versions."""
    return {"slots": await asyncio.to_thread(catalog.saves_list, q)}


@app.get("/v1/retro/saves/games", dependencies=[Depends(auth)])
async def retro_saves_games(q: str = "") -> Any:  # noqa: ANN401
    """2026-12-18: saves grouped per game, with a picture (the phone's Saves tab)."""
    return {"games": await asyncio.to_thread(catalog.saves_games, q)}


@app.get("/v1/retro/saves/versions", dependencies=[Depends(auth)])
async def retro_saves_versions(slot: str) -> Any:  # noqa: ANN401
    return {"versions": await asyncio.to_thread(catalog._versions, slot)}


@app.post("/v1/retro/saves/restore", dependencies=[Depends(auth)])
async def retro_saves_restore(request: Request) -> Any:  # noqa: ANN401
    """{slot, version}: that kept version becomes the newest (a new version number), so devices pull it."""
    b = await request.json()
    try:
        return await asyncio.to_thread(catalog.restore, _body_str(b, "slot"), int(b.get("version", 0)))
    except (FileNotFoundError, ValueError, TypeError):
        raise HTTPException(404, "that version is not kept any more") from None


@app.get("/v1/retro/devices", dependencies=[Depends(auth)])
async def retro_devices() -> Any:  # noqa: ANN401
    """Paired retro handhelds with last sync / last save / queued games, plus the PortMaster staging folder."""
    from routes_terminal import consoles
    r = await asyncio.to_thread(catalog.devices, device_keys.list())
    for d in r["devices"]:
        d["shell"] = bool(consoles.user(d["id"]))     # waiting for "Control from the phone"
    return r


@app.post("/v1/retro/queue/add", dependencies=[Depends(auth)])
async def retro_queue_add(request: Request) -> Any:  # noqa: ANN401
    """Send a game to a handheld: {device, system, rom}; it downloads it on its next sync (home Wi-Fi/Tailscale)."""
    b = await request.json()
    device = _body_str(b, "device")
    if not any(k.get("id") == device and k.get("kind") == "retro" for k in device_keys.list()):
        raise HTTPException(404, "no such handheld")
    try:
        return {"queue": await asyncio.to_thread(catalog.queue_add, device, _body_str(b, "system"), _body_str(b, "rom"))}
    except FileNotFoundError:
        raise HTTPException(404, "no such game") from None


@app.post("/v1/retro/queue/remove", dependencies=[Depends(auth)])
async def retro_queue_remove(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    return {"queue": await asyncio.to_thread(catalog.queue_remove, _body_str(b, "device"), _body_str(b, "system"),
                                             _body_str(b, "rom"))}


@app.get("/v1/retro/queue", dependencies=[Depends(auth)])
async def retro_queue(request: Request) -> Any:  # noqa: ANN401
    """The calling handheld's own "send to device" list (retro-sync-client.py sync installs each one)."""
    return {"items": await asyncio.to_thread(catalog.queue_for, _device_id(request))}


@app.post("/v1/retro/queue/done", dependencies=[Depends(auth)])
async def retro_queue_done(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    device = _device_id(request)
    return {"items": await asyncio.to_thread(catalog.queue_remove, device, _body_str(b, "system"),
                                             _body_str(b, "rom"), True)}


@app.post("/v1/retro/report", dependencies=[Depends(auth)])
async def retro_report(request: Request) -> Any:  # noqa: ANN401
    """A handheld's own report on each sync: {battery, charging, free, total, app, platform, clock_ok, games}."""
    b = await request.json()
    await asyncio.to_thread(catalog.report, _device_id(request), b if isinstance(b, dict) else {})
    return {"ok": True}


@app.post("/v1/retro/playtime", dependencies=[Depends(auth)])
async def retro_playtime(request: Request) -> Any:  # noqa: ANN401
    """{minutes: {"<system>/<rom>": n}} - play time since the handheld's last sync."""
    b = await request.json()
    await asyncio.to_thread(catalog.add_playtime, _device_id(request), (b or {}).get("minutes") or {})
    return {"ok": True}



# ---- 2026-12-17 (owner picks: phone remote, game notes, Wi-Fi speed test, recently played)
@app.post("/v1/retro/remote/send", dependencies=[Depends(manager_auth)])
async def retro_remote_send(request: Request) -> Any:  # noqa: ANN401
    """Phone -> handheld: {device, action, arg}. The handheld takes it within a couple of minutes (its watcher checks)."""
    b = await request.json()
    device = _body_str(b, "device")
    if not any(k.get("id") == device and k.get("kind") == "retro" for k in device_keys.list()):
        raise HTTPException(404, "no such handheld")
    try:
        return {"remote": await asyncio.to_thread(catalog.remote_add, device, _body_str(b, "action"), str(b.get("arg") or ""))}
    except ValueError:
        raise HTTPException(400, "unknown action") from None


@app.get("/v1/retro/remote", dependencies=[Depends(auth)])
async def retro_remote_take(request: Request) -> Any:  # noqa: ANN401
    """The calling handheld's waiting commands (taken = removed)."""
    return {"items": await asyncio.to_thread(catalog.remote_take, _device_id(request))}


@app.post("/v1/retro/remote/result", dependencies=[Depends(auth)])
async def retro_remote_result(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    await asyncio.to_thread(catalog.remote_result, _device_id(request), _body_str(b, "action"), str(b.get("text") or ""))
    return {"ok": True}


@app.get("/v1/retro/notes", dependencies=[Depends(auth)])
async def retro_notes() -> Any:  # noqa: ANN401
    return {"notes": await asyncio.to_thread(catalog.notes)}


@app.post("/v1/retro/notes", dependencies=[Depends(auth)])
async def retro_note_set(request: Request) -> Any:  # noqa: ANN401
    """{game: "<system>/<rom>", text}. Empty text removes the note."""
    b = await request.json()
    try:
        return {"notes": await asyncio.to_thread(catalog.note_set, _body_str(b, "game"), str(b.get("text") or ""),
                                                 _device_id(request) or "phone")}
    except ValueError:
        raise HTTPException(400, "which game?") from None


@app.get("/v1/retro/played", dependencies=[Depends(auth)])
async def retro_played(limit: int = 30) -> Any:  # noqa: ANN401
    return {"items": await asyncio.to_thread(catalog.played, max(1, min(limit, 200)))}


@app.get("/v1/retro/speedtest", dependencies=[Depends(auth)])
async def retro_speedtest_down(kb: int = 512) -> Any:  # noqa: ANN401
    """Random bytes for the handheld's Wi-Fi speed test (at most 4 MB; random so nothing compresses it)."""
    import os as _os
    return Response(_os.urandom(max(16, min(kb, 4096)) * 1024), media_type="application/octet-stream")


@app.post("/v1/retro/speedtest", dependencies=[Depends(auth)])
async def retro_speedtest_up(request: Request) -> Any:  # noqa: ANN401
    body = await request.body()
    return {"bytes": len(body)}

def _pm_root() -> Any:  # noqa: ANN401
    from pathlib import Path
    root = catalog.portmaster
    if root is None or not Path(root).is_dir():
        raise HTTPException(404, "no PortMaster folder on the server (put ports in Games/Retro/portmaster/ports)")
    return Path(root).resolve()


@app.get("/v1/retro/portmaster/files", dependencies=[Depends(auth)])
async def retro_pm_files() -> Any:  # noqa: ANN401
    """2026-12-17 (retro idea 16): every file of the staged ports (portmaster/ports/...), for a handheld to copy."""
    root = _pm_root()

    def walk() -> list[dict[str, Any]]:
        out = []
        for f in sorted((root / "ports").rglob("*")):
            if f.is_file() and len(out) < 20000:
                st = f.stat()
                out.append({"path": f.relative_to(root / "ports").as_posix(), "size": st.st_size, "mtime": int(st.st_mtime)})
        return out
    return {"files": await asyncio.to_thread(walk)}


@app.get("/v1/retro/portmaster/file", dependencies=[Depends(auth)])
async def retro_pm_file(path: str, offset: int = 0, length: int = retro_sync_mod.ROM_CHUNK_MAX) -> Any:  # noqa: ANN401
    root = _pm_root() / "ports"
    f = (root / path).resolve()
    if root not in f.parents or not f.is_file():
        raise HTTPException(404, "no such file")

    def read() -> bytes:
        with open(f, "rb") as fh:
            fh.seek(max(0, offset))
            return fh.read(max(0, min(length, retro_sync_mod.ROM_CHUNK_MAX)))
    return Response(content=await asyncio.to_thread(read), media_type="application/octet-stream")


# 2026-12-18 (owner: "make the download way faster" - copying 4 734 port files to the R36H took a round trip each over weak
# Wi-Fi): many small files in one request, as a gzip'd tar. The handheld asks for up to ~4 MB / 400 files at a time.
BUNDLE_MAX_BYTES = 6 * 1024 * 1024
BUNDLE_MAX_FILES = 600


def _bundle(root: Any, paths: list[str]) -> bytes:  # noqa: ANN401
    import io
    import tarfile
    buf = io.BytesIO()
    total = 0
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=1) as tar:
        for rel in paths[:BUNDLE_MAX_FILES]:
            f = (root / rel).resolve()
            if root.resolve() not in f.parents or not f.is_file():
                continue
            size = f.stat().st_size
            if total and total + size > BUNDLE_MAX_BYTES:
                break
            tar.add(str(f), arcname=rel, recursive=False)
            total += size
    return buf.getvalue()


@app.post("/v1/retro/portmaster/bundle", dependencies=[Depends(auth)])
async def retro_pm_bundle(request: Request) -> Any:  # noqa: ANN401
    paths = [str(p) for p in ((await request.json()).get("paths") or [])]
    return Response(content=await asyncio.to_thread(_bundle, _pm_root() / "ports", paths), media_type="application/gzip")


@app.post("/v1/retro/pcgame/bundle", dependencies=[Depends(auth)])
async def retro_pcgame_bundle(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    games_dir = _pc_paths()[0]
    root = (games_dir / str(b.get("folder") or "")).resolve()
    if games_dir.resolve() not in root.parents:
        raise HTTPException(404, "no such game")
    return Response(content=await asyncio.to_thread(_bundle, root, [str(p) for p in (b.get("paths") or [])]),
                    media_type="application/gzip")


@app.get("/v1/retro/log", dependencies=[Depends(auth)])
async def retro_log(limit: int = 100) -> Any:  # noqa: ANN401
    """Recent library events, newest first: add / delete / move / save / restore / send / installed / bios."""
    return {"events": await asyncio.to_thread(catalog.log_tail, limit)}


# ---------------------------------------------------------------- 2026-12-17: PC games -> handhelds via PortMaster (pc_ports.py)
def _pc_paths() -> tuple[Any, Any, Any]:
    from pathlib import Path
    pm = Path(catalog.portmaster or (retro_library.root / "portmaster"))
    pm.mkdir(parents=True, exist_ok=True)
    return Path(str(CFG.get("games_dir", "")) or Path.home() / "Games" / "PC"), pm, CONFIG_PATH.parent / "portmaster-catalog.json"


@app.get("/v1/retro/pc-ports", dependencies=[Depends(manager_auth)])
async def retro_pc_ports() -> Any:  # noqa: ANN401
    """Each game in ~/Games/PC: is there a PortMaster port (then it can go to the handhelds), and is it staged."""
    import pc_ports
    return {"games": await asyncio.to_thread(pc_ports.status, *_pc_paths())}


@app.post("/v1/retro/pc-ports/stage", dependencies=[Depends(manager_auth)])
async def retro_pc_ports_stage(request: Request) -> Any:  # noqa: ANN401
    """Download the port + unpack the game into its gamedata, in the background; handhelds copy it with "Get PortMaster ports"."""
    import pc_ports
    game = str((await request.json()).get("game") or "")
    if not game or "/" in game or game.startswith("."):
        raise HTTPException(400, "game: a folder name from /v1/retro/pc-ports")
    return pc_ports.start(game, *_pc_paths(), CFG.get("port_agent"))


# 2026-12-21 (owner: "download the PortMaster version of games like Celeste / Binding of Isaac to the R36H"):
# browse PortMaster's whole catalogue and pull a ready-to-run port straight to the handhelds, no owned
# copy needed. Ports that DO need your own game data (Celeste full, Isaac Rebirth) stay on the ~/Games/PC
# flow above - this path never downloads commercial game assets.
@app.get("/v1/retro/portmaster/catalog", dependencies=[Depends(auth)])
async def retro_portmaster_catalog(q: str = "", ready_only: bool = False, limit: int = 300) -> Any:  # noqa: ANN401
    """Browse PortMaster's catalogue. ready_only=1 -> only self-contained ports you can download now."""
    import pc_ports
    _, pm, cache = _pc_paths()
    rows = await asyncio.to_thread(pc_ports.catalog_list, cache, pm, q, ready_only, max(1, min(limit, 1000)))
    return {"ports": rows}


@app.post("/v1/retro/portmaster/get", dependencies=[Depends(auth)])
async def retro_portmaster_get(request: Request) -> Any:  # noqa: ANN401
    """Download a ready-to-run port by its zip name (from the catalogue) to the server; the R36H then
    copies it with "Get PortMaster ports". A port that needs your own game copy is refused with why."""
    import pc_ports
    port = str((await request.json()).get("port") or "")
    if not port.endswith(".zip") or "/" in port or port.startswith("."):
        raise HTTPException(400, "port: a .zip name from /v1/retro/portmaster/catalog")
    _, pm, cache = _pc_paths()
    return pc_ports.start_ready(port, pm, cache)



# ---------------------------------------------------------------- 2026-12-18 (owner: "a section for PC games, for downloading
# and playing through Steam on the R6, or adding with PortMaster files on the R36H automatically")
def _pc_rows() -> list[dict[str, Any]]:
    import pc_ports
    import json as _j
    from pathlib import Path
    games_dir, pm, cache = _pc_paths()
    ports = {r["game"].lower(): r for r in pc_ports.status(games_dir, pm, cache)}
    try:
        store = (_j.loads((CONFIG_PATH.parent / "pc-games.json").read_text()).get("games") or {})
    except (OSError, ValueError):
        store = {}
    out, seen = [], set()
    for gid, g in store.items():
        folder = Path(str(g.get("path") or "")).name if g.get("path") else ""
        if not folder:   # a game with no path yet: its folder by name (e.g. OMORI installed by hand)
            import re as _re
            t = _re.sub(r"[^a-z0-9]", "", str(g.get("title") or gid).lower())
            folder = next((prow["game"] for k, prow in ports.items() if t and _re.sub(r"[^a-z0-9]", "", k) == t), "")
        prow = ports.get(folder.lower(), {}) if folder else {}
        seen.add(folder.lower())
        out.append({"id": gid, "title": g.get("title") or gid, "status": g.get("status") or "", "appid": g.get("appid") or 0,
                    "header": g.get("header") or "", "folder": folder, "size": prow.get("size") or 0,
                    "port": prow.get("port") or "", "staged": bool(prow.get("staged")), "job": prow.get("job") or {}})
    for name, prow in ports.items():   # folders in ~/Games/PC that were never added as a wanted game
        if name not in seen:
            out.append({"id": prow["game"], "title": prow.get("title") or prow["game"], "status": "ready", "appid": 0,
                        "header": "", "folder": prow["game"], "size": prow.get("size") or 0, "port": prow.get("port") or "",
                        "staged": bool(prow.get("staged")), "job": prow.get("job") or {}})
    return sorted(out, key=lambda r: (r["status"] != "ready", r["title"].lower()))


@app.get("/v1/retro/pc-games", dependencies=[Depends(auth)])
async def retro_pc_games() -> Any:  # noqa: ANN401
    """For the handheld app's PC tab: every PC game (Steam app id for the R6, PortMaster port for the R36H)."""
    return {"games": await asyncio.to_thread(_pc_rows)}


@app.post("/v1/retro/pc-games/port", dependencies=[Depends(auth)])
async def retro_pc_games_port(request: Request) -> Any:  # noqa: ANN401
    """A handheld asks for a game's PortMaster port to be prepared (same as the phone's "Prepare")."""
    import pc_ports
    game = str((await request.json()).get("folder") or "")
    if not game or "/" in game or game.startswith("."):
        raise HTTPException(400, "folder: a game folder from /v1/retro/pc-games")
    return pc_ports.start(game, *_pc_paths(), CFG.get("port_agent"))


# ---------------------------------------------------------------- 2026-12-24: the PC page of the console's menu (steam_library.py)
def _pc_library() -> list[dict[str, Any]]:
    import steam_library
    from host_monitor import steam
    _, pm, cache = _pc_paths()
    return steam_library.library(steam, _pc_rows(), pm, cache)


@app.get("/v1/retro/pc-library", dependencies=[Depends(auth)])
async def retro_pc_library(id: str = "") -> Any:  # noqa: ANN401, A002
    """The PC's Steam games and the Homelab's own downloads, each with its PortMaster port. `id`: only that game."""
    rows = await asyncio.to_thread(_pc_library)
    return {"games": [r for r in rows if not id or r["id"] == id]}


@app.post("/v1/retro/pc-library/take", dependencies=[Depends(auth)])
async def retro_pc_library_take(request: Request) -> Any:  # noqa: ANN401
    """Get one game ready for the handhelds; the answer and later pc-library say how far it is."""
    import steam_library
    from host_monitor import steam
    gid = str((await request.json()).get("id") or "")
    return await asyncio.to_thread(lambda: steam_library.take(steam, gid, _pc_library(), *_pc_paths(), CFG.get("port_agent")))


@app.post("/v1/retro/pc-library/{what}", dependencies=[Depends(auth)])
async def retro_pc_library_open(what: str, request: Request) -> Any:  # noqa: ANN401
    """play: start a Steam game on the PC (to stream it, or to play there). install: ask Steam to install it."""
    from host_monitor import steam
    appid = str((await request.json()).get("appid") or "")
    if what not in ("play", "install"):
        raise HTTPException(404)
    await (steam.launch(appid) if what == "play" else steam.install(appid))
    return {"ok": True}


@app.get("/v1/retro/pc-library/picture", dependencies=[Depends(auth)])
async def retro_pc_library_picture(appid: int, kind: str = "cover") -> Any:  # noqa: ANN401
    import steam_library
    from host_monitor import steam
    if kind not in steam_library.PICTURES:
        raise HTTPException(400, "kind: cover or wide")
    data = await asyncio.to_thread(steam_library.picture, steam, appid, kind)
    if data is None:
        raise HTTPException(404, "no picture")
    return Response(content=data, media_type="image/jpeg")


def _pc_folder(folder: str) -> Any:  # noqa: ANN401
    games_dir = _pc_paths()[0].resolve()
    d = (games_dir / folder).resolve()
    if not folder or games_dir not in d.parents or not d.is_dir():
        raise HTTPException(404, "no such game folder")
    return d


@app.get("/v1/retro/pcgame/files", dependencies=[Depends(auth)])
async def retro_pcgame_files(folder: str) -> Any:  # noqa: ANN401
    """Every file of one PC game folder, for a handheld with Steam/Proton (R6) to copy."""
    d = _pc_folder(folder)

    def walk() -> list[dict[str, Any]]:
        return [{"path": f.relative_to(d).as_posix(), "size": f.stat().st_size}
                for f in sorted(d.rglob("*")) if f.is_file() and not f.is_symlink()][:50000]
    return {"files": await asyncio.to_thread(walk)}


@app.get("/v1/retro/pcgame/file", dependencies=[Depends(auth)])
async def retro_pcgame_file(folder: str, path: str, offset: int = 0, length: int = retro_sync_mod.ROM_CHUNK_MAX) -> Any:  # noqa: ANN401
    d = _pc_folder(folder)
    f = (d / path).resolve()
    if d not in f.parents or not f.is_file():
        raise HTTPException(404, "no such file")

    def read() -> bytes:
        with open(f, "rb") as fh:
            fh.seek(max(0, offset))
            return fh.read(max(0, min(length, retro_sync_mod.ROM_CHUNK_MAX)))
    return Response(content=await asyncio.to_thread(read), media_type="application/octet-stream")


def _auto_ports_loop() -> None:
    """Every hour: a finished PC game that PortMaster has a port for gets its port prepared by itself, so the
    R36H copies it on its next home-Wi-Fi sync (owner: "automatically")."""
    import time as _time
    import pc_ports
    pc_ports.tidy(_pc_paths()[1])
    _time.sleep(300)
    while True:
        try:
            for r in _pc_rows():
                if r["status"] == "ready" and r["port"] and not r["staged"] and r["folder"] \
                        and (r.get("job") or {}).get("state") not in ("working", "error"):
                    pc_ports.start(r["folder"], *_pc_paths(), CFG.get("port_agent"))
                    _time.sleep(60)
        except Exception as e:  # noqa: BLE001
            print(f"auto ports: {e}")
        _time.sleep(3600)


import threading as _thr_pc
_thr_pc.Thread(target=_auto_ports_loop, name="auto-pc-ports", daemon=True).start()


# 2026-12-18 (owner pick I4: "compare two save versions side by side with screenshots"): RetroArch writes a picture next
# to each save state (<slot>.png), which syncs as its own slot with its own versions. For one state version this returns
# the picture whose time is closest to it (version 0 = the current one).
@app.get("/v1/retro/saves/shot", dependencies=[Depends(auth)])
async def retro_saves_shot(slot: str, version: int = 0) -> Any:  # noqa: ANN401
    def pick() -> bytes | None:
        try:
            sd = retro_library._slot_dir(slot)
            pd = retro_library._slot_dir(slot + ".png")
        except FileNotFoundError:
            return None
        src = sd / ("current.bin" if version <= 0 else f"v{int(version)}.bin")
        if not src.is_file() or not pd.is_dir():
            return None
        when = src.stat().st_mtime
        pics = [p for p in pd.glob("*.bin") if p.is_file()]
        if not pics:
            return None
        best = min(pics, key=lambda p: abs(p.stat().st_mtime - when))
        if abs(best.stat().st_mtime - when) > 6 * 3600:   # no picture from around that time
            return None
        data = best.read_bytes()
        return data if data.startswith(b"\x89PNG") else None
    data = await asyncio.to_thread(pick)
    if data is None:
        raise HTTPException(404, "no picture for that version")
    return Response(content=data, media_type="image/png")


# ----------------------------------------------------------------------------- startup pictures

startup = retro_startup_mod.StartupPictures(retro_library.root)


@app.get("/v1/retro/startup", dependencies=[Depends(auth)])
async def retro_startup_list() -> Any:  # noqa: ANN401
    return {"pictures": await asyncio.to_thread(startup.list)}


@app.get("/v1/retro/startup/picture", dependencies=[Depends(auth)])
async def retro_startup_picture(id: str) -> Any:  # noqa: ANN401, A002
    got = await asyncio.to_thread(startup.read, id)
    if got is None:
        raise HTTPException(404, "no such picture")
    return Response(content=got, media_type="image/jpeg", headers={"cache-control": "private, max-age=2592000"})


@app.post("/v1/retro/startup/add", dependencies=[Depends(manager_auth)])
async def retro_startup_add(request: Request, name: str = "") -> Any:  # noqa: ANN401
    """The picture itself is the body."""
    try:
        return await asyncio.to_thread(startup.add, await request.body(), name)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.post("/v1/retro/startup/remove", dependencies=[Depends(manager_auth)])
async def retro_startup_remove(request: Request) -> Any:  # noqa: ANN401
    if not await asyncio.to_thread(startup.remove, _body_str(await request.json(), "id")):
        raise HTTPException(404, "no such picture")
    return {"ok": True}
