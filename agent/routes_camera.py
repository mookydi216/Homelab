"""Nikon camera over Wi-Fi for the web UI and apps (R20). See camera.py."""

from __future__ import annotations

import asyncio
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any

from fastapi import Depends, HTTPException, Request, Response

import camera as camera_mod
import media as media_mod
from routes_cloud import _media_write_done, _needs, _writes_frozen, profile_session
from server_app import CLOUD_ROOT, app, auth, cloud, manager_auth, profiles, web_ui
from server_config import CFG

cam = camera_mod.Camera(str((CFG.get("camera") or {}).get("ip", "192.168.1.1")))
_lock = asyncio.Lock()  # a camera talks to one request at a time


def _who(request: Request) -> str:
    """The account the camera's pictures are saved to: the signed-in account, or the manager's own."""
    if request.headers.get("x-profile-session"):
        name = profile_session(request)
        _needs(name, "camera")
        return name
    if profiles.exists(web_ui.user):
        return web_ui.user
    raise HTTPException(409, "make a cloud account for the manager first")


async def _talk(fn: Any, *a: Any) -> Any:  # noqa: ANN401
    async with _lock:
        return await asyncio.to_thread(fn, *a)


@app.get("/v1/camera", dependencies=[Depends(auth)])
async def camera_status(request: Request) -> Any:  # noqa: ANN401
    _who(request)
    return await _talk(cam.status)


@app.get("/v1/camera/files", dependencies=[Depends(auth)])
async def camera_files(request: Request) -> Any:  # noqa: ANN401
    _who(request)
    return {"files": await _talk(cam.files)}


@app.get("/v1/camera/thumb/{n}", dependencies=[Depends(auth)])
async def camera_thumb(request: Request, n: int) -> Any:  # noqa: ANN401
    _who(request)
    data = await _talk(cam.thumbnail, n)
    if data is None:
        raise HTTPException(404, "no preview for this one")
    return Response(data, media_type="image/jpeg", headers={"cache-control": "private, max-age=3600"})


@app.get("/v1/camera/live", dependencies=[Depends(auth)])
async def camera_live(request: Request) -> Any:  # noqa: ANN401
    """One live-view frame; the page asks again for the next one."""
    _who(request)
    data = await _talk(cam.preview)
    if data is None:
        raise HTTPException(409, "no live view (camera asleep, or not in a mode that has it)")
    return Response(data, media_type="image/jpeg", headers={"cache-control": "no-store"})


@app.post("/v1/camera/shutter", dependencies=[Depends(auth)])
async def camera_shutter(request: Request) -> Any:  # noqa: ANN401
    _who(request)
    if not await _talk(cam.capture):
        raise HTTPException(409, "the camera didn't take the picture")
    return {}


@app.post("/v1/camera/focus", dependencies=[Depends(auth)])
async def camera_focus(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    _who(request)
    what = str(body.get("do", "auto"))
    try:
        ok = await _talk(cam.autofocus) if what == "auto" else await _talk(cam.focus, what, int(body.get("step", 2)))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if not ok:
        raise HTTPException(409, "the camera didn't focus")
    return {}


@app.post("/v1/camera/download", dependencies=[Depends(auth)])
async def camera_download(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Copy the chosen pictures from the camera into the account's cloud, folder Camera/."""
    name = _who(request)
    if _writes_frozen(CLOUD_ROOT):
        raise HTTPException(423, "a drive is failing - writes are frozen")
    names = {f["id"]: f["name"] for f in await _talk(cam.files)}
    saved, failed, written = [], [], []
    for n in [int(i) for i in body.get("ids") or []][:200]:
        fname = names.get(n)
        data = await _talk(cam.download, n) if fname else None
        if not data:
            failed.append(n)
            continue
        dst = media_mod.unique_path(Path(cloud.abspath(name, f"Camera/{PurePosixPath(fname).name}")))
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        written.append(dst)
        saved.append(f"Camera/{dst.name}")
    _media_write_done(name, written)
    return {"saved": saved, "failed": failed}


@app.post("/v1/camera/stack", dependencies=[Depends(auth)])
async def camera_stack(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Stack the chosen pictures straight from the camera; only the result is stored."""
    name = _who(request)
    if _writes_frozen(CLOUD_ROOT):
        raise HTTPException(423, "a drive is failing - writes are frozen")
    ids = [int(i) for i in body.get("ids") or []]
    try:
        req = media_mod.normalize_stack({**body, "paths": [str(i) for i in ids]})
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    names = {f["id"]: f["name"] for f in await _talk(cam.files)}
    with tempfile.TemporaryDirectory() as td:
        srcs = []
        for i in ids:
            data = await _talk(cam.download, i) if i in names else None
            if not data or not names[i].lower().endswith((".jpg", ".jpeg")):
                raise HTTPException(400, f"picture {i} can't be stacked (stacking uses the JPEG pictures)")
            f = Path(td) / f"{i}.jpg"
            f.write_bytes(data)
            srcs.append(str(f))
        stamp = time.strftime("%Y%m%d-%H%M%S")
        dst_rel = f"Camera/stack_{req['mode']}_{stamp}.{ {'jpeg': 'jpg'}.get(req['format'], req['format']) }"
        dst = media_mod.unique_path(Path(cloud.abspath(name, dst_rel)))
        try:
            r = await asyncio.to_thread(media_mod.stack, srcs, str(dst), req)
        except media_mod.MediaUnavailable as e:
            raise HTTPException(503, str(e)) from None
        except (ValueError, OSError) as e:
            raise HTTPException(400, str(e)) from None
    _media_write_done(name, [dst])
    return {"dst": f"Camera/{dst.name}", **{k: v for k, v in r.items() if k != "path"}}


# ---------------------------------------------------------------- 2026-12-07: hop onto the camera's own Wi-Fi
# The server has one Wi-Fi radio: while it is on the camera's network it
# is off the home Wi-Fi / phone hotspot (the phone reaches it by joining the camera's network too). It always comes back by
# itself after `minutes` (default 30), or right away with {on: false}.
import threading as _threading
import time as _time

_cam_wifi = {"until": 0.0, "ssid": str((CFG.get("camera") or {}).get("wifi") or ""), "timer": None}


def _wifi_back(tries: int = 10) -> None:
    """Back to the home Wi-Fi. When that fails the server is cut off from everything, so it tries again every minute."""
    import routes_net
    try:
        routes_net._wifi("release")
    except HTTPException:
        if tries > 0:
            _back_in(60, tries - 1)
        raise
    _cam_wifi["until"] = 0.0


def _back_in(seconds: float, tries: int = 10) -> None:
    def go() -> None:
        try:
            _wifi_back(tries)
        except HTTPException as e:
            print(f"camera Wi-Fi: not back on the home Wi-Fi yet ({e.detail})", flush=True)

    timer = _threading.Timer(seconds, go)
    timer.daemon = True
    _cam_wifi["until"], _cam_wifi["timer"] = _time.time() + seconds, timer
    timer.start()


@app.get("/v1/camera/wifi", dependencies=[Depends(manager_auth)])
async def camera_wifi_state() -> Any:  # noqa: ANN401
    import routes_net
    st = await asyncio.to_thread(routes_net._wifi, "status")
    return {"ssid": st.get("ssid"), "camera_ssid": _cam_wifi["ssid"], "on_camera": st.get("ssid") == _cam_wifi["ssid"],
            "back_in_s": max(0, int(_cam_wifi["until"] - _time.time())), "saved": _cam_wifi["ssid"] in (st.get("saved") or [])}


@app.post("/v1/camera/wifi", dependencies=[Depends(manager_auth)])
async def camera_wifi(body: dict[str, Any]) -> Any:  # noqa: ANN401
    import routes_net
    t = _cam_wifi.get("timer")
    if t:
        t.cancel()
    if not body.get("on"):
        await asyncio.to_thread(_wifi_back)
        return {"ok": True, "on_camera": False}
    if not (body.get("ssid") or _cam_wifi["ssid"]):
        raise HTTPException(400, "write the camera's Wi-Fi name into config.toml: [camera] wifi = \"...\"")
    minutes = max(2, min(240, int(body.get("minutes") or 30)))
    out = await asyncio.to_thread(routes_net._wifi, "use", str(body.get("ssid") or _cam_wifi["ssid"]))
    _back_in(minutes * 60)
    return {**out, "on_camera": bool(out.get("ok")), "back_in_s": minutes * 60}
