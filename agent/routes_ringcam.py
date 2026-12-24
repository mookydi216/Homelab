"""Ring doorbell / cameras (ringcam.py, through ring-mqtt and the MQTT broker). Manager devices only.
Needs Integrations "mqtt" (the broker ring-mqtt publishes to) and "ringmqtt" (its RTSP address + login) - both come from
`agent.py integrations-import ~/services/integrations.env`. (/v1/ring is "find my phone"; cameras live under /v1/ringcam.)

  GET    /v1/ringcam                       {mqtt: {connected, error}, linked, login_url, settings, cameras: [CAM]}
            linked = ring-mqtt is logged in to Ring and talking (any ring/... message seen); until then login_url is the
            one-time Ring login page (http://<server>:55123).
            CAM = {id, name, model, location, doorbell, motion, ding, last_motion, last_ding (unix s or null), battery, wifi,
                   recording, has_snapshot, snapshot ("/v1/ringcam/<id>/snapshot" or null),
                   live: {lan, tailscale} (rtsp:// URLs with the login inside, for ExoPlayer's RTSP source; tailscale "" when off)}
  GET    /v1/ringcam/events?n=50&cam=      {events: [{id, cam, name, kind (motion|ding), t, clip ("<cam>/<file>.mp4" or null), url}]}
  GET    /v1/ringcam/clips?cam=&n=         {clips: [{clip, cam, size, t, url}]}
  GET    /v1/ringcam/clip/{cam}/{file}     the MP4 (Range requests work - seekable in a player)
  DELETE /v1/ringcam/clip/{cam}/{file}     {ok}
  GET    /v1/ringcam/{cam}/snapshot        latest JPEG ring-mqtt sent (404 if none yet)
  POST   /v1/ringcam/{cam}/record {seconds?}   {clip}  record the live stream now (409 while it is already recording)
  GET    /v1/ringcam/settings              {motion_alerts, ding_alerts, record, record_s, keep_days, no_record: [cam ids]}
  POST   /v1/ringcam/settings {...}        same, changed fields only
Alerts: "Doorbell: someone rang at <cam> (HH:MM)" for 30 min, "Motion at <cam> (HH:MM)" for 10 min (id "ring:<event id>").
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse

import background
import ringcam as ringcam_mod
import smart
import tailscale as tailscale_mod
from host_monitor import network_identity
from server_app import ALERT_SOURCES, CONFIG_PATH, app, manager_auth
from smart import integrations

ROOT = CONFIG_PATH.parent / "ring-clips"


def _rtsp() -> dict[str, Any]:
    return integrations.get("ringmqtt") or {}


_r = _rtsp()
cams = ringcam_mod.RingCams(ROOT, str(_r.get("rtsp") or "rtsp://127.0.0.1:8554"), str(_r.get("user") or ""), str(_r.get("password") or ""))
ALERT_SOURCES.append(cams.alerts)
_attached: dict[str, Any] = {"client": None}


def _attach() -> Any:  # noqa: ANN401
    """Hook into the shared MQTT link (smart.mqtt), again whenever it is re-made after a settings change."""
    c = smart.mqtt()
    r = _rtsp()  # the RTSP login may have been imported after start
    cams.rtsp_base = str(r.get("rtsp") or cams.rtsp_base).rstrip("/")
    cams.rtsp_user, cams.rtsp_pass = str(r.get("user") or ""), str(r.get("password") or "")
    if c is not None and _attached["client"] is not c:
        c.listeners.append(cams.on_message)
        c.raw_listeners.append(cams.on_raw)
        c.subscribe("ring/#")
        c.subscribe("homeassistant/+/+/+/config")
        _attached["client"] = c
    return c


def _keep_attached() -> None:
    while True:
        try:
            _attach()
        except Exception:  # noqa: BLE001 - try again next round
            pass
        time.sleep(30)


background.start(_keep_attached, "ringcam-mqtt")  # review START-04: starts after the server listens


def _cam_row(c: dict[str, Any], lan: str, ts_host: str) -> dict[str, Any]:
    return {**c, "snapshot": f"/v1/ringcam/{c['id']}/snapshot" if c["has_snapshot"] else None,
            "live": {"lan": cams.live_url(c["id"], lan) if lan else cams.live_url(c["id"]),
                     "tailscale": cams.live_url(c["id"], ts_host) if ts_host else ""}}


@app.get("/v1/ringcam", dependencies=[Depends(manager_auth)])
async def ringcam_overview() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(_overview)       # the first Tailscale answer can take 15 s


def _overview() -> dict[str, Any]:
    c = _attach()
    lan = network_identity().get("ip", "")
    ts = tailscale_mod.info()
    ts_host = (ts.get("name") or ts.get("ip")) if ts.get("running") else ""
    linked = cams.last_seen > 0
    return {"mqtt": {"connected": bool(c and c.connected), "error": (c.error if c else "MQTT is not set up in Integrations")},
            "linked": linked, "login_url": "" if linked else f"http://{lan or '127.0.0.1'}:55123",
            "settings": cams.settings, "cameras": [_cam_row(x, lan, ts_host) for x in cams.cameras()]}


def _clip_url(rel: str | None) -> str | None:
    return f"/v1/ringcam/clip/{rel}" if rel else None


@app.get("/v1/ringcam/events", dependencies=[Depends(manager_auth)])
async def ringcam_events(n: int = 50, cam: str = "") -> Any:  # noqa: ANN401
    return {"events": [{**e, "url": _clip_url(e.get("clip"))} for e in cams.recent(max(1, min(n, 400)), cam)]}


@app.get("/v1/ringcam/clips", dependencies=[Depends(manager_auth)])
async def ringcam_clips(cam: str = "", n: int = 100) -> Any:  # noqa: ANN401
    return {"clips": [{**c, "url": _clip_url(c["clip"])} for c in await asyncio.to_thread(cams.clips, cam, max(1, min(n, 1000)))]}


@app.get("/v1/ringcam/clip/{cam}/{name}", dependencies=[Depends(manager_auth)])
async def ringcam_clip(cam: str, name: str) -> Any:  # noqa: ANN401
    p = cams.clip_path(f"{cam}/{name}")
    if p is None:
        raise HTTPException(404, "no such clip")
    return FileResponse(p, media_type="video/mp4", filename=name)


@app.delete("/v1/ringcam/clip/{cam}/{name}", dependencies=[Depends(manager_auth)])
async def ringcam_clip_delete(cam: str, name: str) -> Any:  # noqa: ANN401
    if not cams.delete_clip(f"{cam}/{name}"):
        raise HTTPException(404, "no such clip")
    return {"ok": True}


@app.get("/v1/ringcam/settings", dependencies=[Depends(manager_auth)])
async def ringcam_settings() -> Any:  # noqa: ANN401
    return cams.settings


@app.post("/v1/ringcam/settings", dependencies=[Depends(manager_auth)])
async def ringcam_settings_save(request: Request) -> Any:  # noqa: ANN401
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "send a JSON object")
    try:
        return cams.update_settings(body)
    except (TypeError, ValueError) as e:
        raise HTTPException(400, str(e)) from None


@app.get("/v1/ringcam/{cam}/snapshot", dependencies=[Depends(manager_auth)])
async def ringcam_snapshot(cam: str) -> Any:  # noqa: ANN401
    if not ringcam_mod.SAFE.match(cam):
        raise HTTPException(404)
    p = ROOT / "snapshots" / f"{cam}.jpg"
    if not p.is_file():
        raise HTTPException(404, "no snapshot from this camera yet")
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/v1/ringcam/{cam}/record", dependencies=[Depends(manager_auth)])
async def ringcam_record(cam: str, request: Request) -> Any:  # noqa: ANN401
    try:
        body = await request.json()
    except ValueError:
        body = {}
    if cam not in cams.cams:
        raise HTTPException(404, "no such camera")
    try:
        rel = cams.record(cam, seconds=int((body if isinstance(body, dict) else {}).get("seconds") or 0) or None)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if not rel:
        raise HTTPException(409, "already recording")
    return {"clip": rel, "url": _clip_url(rel)}
