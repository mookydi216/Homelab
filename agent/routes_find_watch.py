"""Find my watch / find my phone: watches and (consenting) phones report where they are; a finder reads it.
Phones are only shown to manager phones, watches and accounts with the `phones` switch - never to the Watch
Finder key. Lost mode and "locate now" for a phone are per phone.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import Depends, HTTPException, Request

from host_monitor import hub
from routes_cloud import _needs, profile_session
from routes_ring import start_ring
from server_app import app, auth, locator, security, seen


def _may_see_phones(request: Request) -> bool:
    kind, did = request.headers.get("x-device-kind", ""), request.headers.get("x-device-id", "")
    if kind == "watch":
        return True
    if kind == "phone" and (not security.devices() or security.is_manager(did)):
        return True
    if kind != "finder" and request.headers.get("x-profile-session"):
        try:
            _needs(profile_session(request), "phones")
            return True
        except HTTPException:
            return False
    return False


def _phone_guard(request: Request, device_id: str) -> str:
    if not _may_see_phones(request):
        raise HTTPException(403, "finding phones needs a manager phone, a watch, or the 'phones' switch")
    if not locator.is_phone(device_id):
        raise HTTPException(404, "that phone isn't sharing its location")
    who = request.headers.get("x-device-id", "")
    return next((d.get("name", "") for d in seen.list() if d["id"] == who), "") or request.headers.get("x-device-kind", "") or "someone"


# --------------------------------------------------------------------------- find-my-watch (Pillar 9)
#
# The watch POSTs its position + battery to /v1/locator/report and gets back directives (how often to
# report, the move threshold, whether a finder is watching, and any boost). A finder phone — a totally
# separate connection, not the watch's own paired phone — GETs /v1/locator to see the last position on
# a map. Between reports the watch long-polls /v1/locator/wait so "locate now" reaches it at once.

@app.post("/v1/locator/report", dependencies=[Depends(auth)])
async def locator_report(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    device_id = request.headers.get("x-device-id", "") or str(b.get("device_id", ""))
    kind = "phone" if request.headers.get("x-device-kind", "") == "phone" else "watch"
    seen.label(request.headers.get("x-device-id", ""), kind)
    try:
        out = locator.report(device_id, b, name=str(b.get("name", "")), kind=kind)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if kind == "watch":
        await asyncio.to_thread(_mirror_watch_sample, b)
    return out


def _mirror_watch_sample(b: dict[str, Any]) -> None:
    """2026-12-02 (N3): the watch's position / battery (and steps / heart rate when it sends them) are also kept as the assistant's
    "watch" sample, next to the phone's. Never raises: the assistant is optional."""
    try:
        import assistant_sensors
        import routes_assistant
        sample = assistant_sensors.clean_sample({**b, "net": b.get("net")})
        if len(sample) > 1:
            old = routes_assistant._sensor_latest_watch()
            routes_assistant.db.set_setting("sensor_latest_watch", {
                **old, **sample, "fix_ts": sample["ts"] if "lat" in sample else old.get("fix_ts", 0)})
    except Exception:  # noqa: BLE001
        pass


@app.get("/v1/locator", dependencies=[Depends(auth)])
async def locator_view(request: Request, name: str = "") -> Any:  # noqa: ANN401
    # Fetching the position registers this device as a viewer, so the watch can warn its wearer.
    viewer = request.headers.get("x-device-id", "")
    name = seen.name_of(viewer, name) or name  # the manager's label for this phone wins over what it calls itself
    before = locator.state["check_seq"]
    out = locator.view(viewer_id=viewer, viewer_name=name, with_phones=_may_see_phones(request))
    if locator.state["check_seq"] != before:
        _kick_locator()  # a new look: wake the watch's long-poll so it reports (and notifies its wearer) at once
    return out


@app.get("/v1/locator/summary", dependencies=[Depends(auth)])
async def locator_summary() -> Any:  # noqa: ANN401
    """One status card: watch / phone counts, stale fixes, boost, silence and viewer state."""
    return locator.summary()


@app.get("/v1/locator/battery", dependencies=[Depends(auth)])
async def locator_battery(device: str = "") -> Any:  # noqa: ANN401
    """Battery card for one reporting device (id), or 404 when it is not sharing."""
    try:
        return locator.battery(device)
    except KeyError:
        raise HTTPException(404, "that device isn't sharing its battery") from None


@app.get("/v1/locator/low-battery", dependencies=[Depends(auth)])
async def locator_low_battery(below: int = 20) -> Any:  # noqa: ANN401
    """Devices under `below` percent and not charging, for a 'needs a charge' card."""
    return {"devices": locator.low_battery(below)}


@app.get("/v1/locator/distance", dependencies=[Depends(auth)])
async def locator_distance(lat: float, lon: float, kind: str = "watch") -> Any:  # noqa: ANN401
    """How far a map point is from the newest fix of a watch / phone."""
    return {"distance": locator.distance_from(lat, lon, kind)}


@app.post("/v1/locator/viewers/clear", dependencies=[Depends(auth)])
async def locator_viewers_clear() -> Any:  # noqa: ANN401
    """Forget who is watching right now (the watch stops warning the wearer until a new look)."""
    return locator.clear_viewers()


@app.get("/v1/locator/checks", dependencies=[Depends(auth)])
async def locator_checks(request: Request, after: int = 0, limit: int = 50) -> Any:  # noqa: ANN401
    """Who looked at the watch's position and when. Only the watch itself or a manager phone may read it."""
    did = request.headers.get("x-device-id", "")
    if request.headers.get("x-device-kind", "") != "watch" and not (security.is_manager(did) or not security.devices()):
        raise HTTPException(403, "only the watch or a manager phone can see who looked")
    out = locator.checks(after=after, limit=limit)
    for c in out["checks"]:
        c["name"] = seen.name_of(c["id"], c["name"])  # show the manager's current label, not the name it had then
    return out


@app.delete("/v1/locator/checks", dependencies=[Depends(auth)])
async def locator_checks_clear(request: Request) -> Any:  # noqa: ANN401
    did = request.headers.get("x-device-id", "")
    if request.headers.get("x-device-kind", "") != "watch" and not security.is_manager(did):
        raise HTTPException(403, "only the watch or a manager phone can clear the history")
    locator.clear_checks()
    return {"ok": True}


@app.post("/v1/locator/settings", dependencies=[Depends(auth)])
async def locator_settings(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    def _num(k: str):  # noqa: ANN202
        return b[k] if k in b and b[k] is not None else None
    r = locator.set_settings(interval_s=_num("interval_s"), min_move_m=_num("min_move_m"),
                             silenced=(bool(b["silenced"]) if "silenced" in b else None))
    _kick_locator()
    return r


@app.post("/v1/locator/boost", dependencies=[Depends(auth)])
async def locator_boost(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    until = locator.boost(float(b.get("seconds", 120)))
    _kick_locator()
    return {"boost": max(0, int(until - time.time()))}


# Wakes watches parked in /v1/locator/wait the moment a finder asks for something (locate/boost/silence).
_locator_kick = asyncio.Event()


def _kick_locator() -> None:
    global _locator_kick
    _locator_kick.set()
    _locator_kick = asyncio.Event()


@app.post("/v1/locator/locate", dependencies=[Depends(auth)])
async def locator_locate() -> Any:  # noqa: ANN401
    """Ask the watch for one fresh high-accuracy fix right now."""
    locator.request_locate()
    _kick_locator()
    return {"ok": True}


@app.get("/v1/locator/wait", dependencies=[Depends(auth)])
async def locator_wait(request: Request, timeout: int = 90) -> Any:  # noqa: ANN401
    """The watch parks here between reports, so a finder's request reaches it in seconds instead of at
    the next report. Capped at 90 s to stay under the tunnel's request timeout."""
    device_id = request.headers.get("x-device-id", "")
    phone = request.headers.get("x-device-kind", "") == "phone"
    pending = (lambda: (d := locator.phone_directives(device_id))["locate"] or bool(d["lost"])) if phone else locator.locate_pending
    if not pending():
        try:
            await asyncio.wait_for(_locator_kick.wait(), timeout=max(1, min(timeout, 90)))
        except asyncio.TimeoutError:
            pass
    return locator.phone_directives(device_id) if phone else locator.directives(exclude_viewer=device_id)


@app.post("/v1/locator/phones/{device_id}/lost", dependencies=[Depends(auth)])
async def phone_lost(request: Request, device_id: str) -> Any:  # noqa: ANN401
    """{on, message?, ring?}: lost mode for a phone - it shows the message, reports every few seconds, and rings if asked."""
    who = _phone_guard(request, device_id)
    b = await request.json()
    lost = locator.set_lost(device_id, bool(b.get("on", True)), str(b.get("message", "")), who)
    security.log("locate", f"{who} turned lost mode {'on' if lost else 'off'} for a phone", request.headers.get("x-device-id", ""))
    _kick_locator()
    await hub.bump(True)  # the phone app hears it on its next sync too (lost screen), not only the location service
    pushed = await start_ring(device_id, who, request.headers.get("x-device-id", ""), "lost") if lost and b.get("ring") else False
    return {"lost": lost, "pushed": pushed}


@app.post("/v1/locator/phones/{device_id}/locate", dependencies=[Depends(auth)])
async def phone_locate(request: Request, device_id: str) -> Any:  # noqa: ANN401
    """Ask one phone for a fresh fix now."""
    who = _phone_guard(request, device_id)
    locator.request_phone_locate(device_id)
    security.log("locate", f"{who} asked where a phone is", request.headers.get("x-device-id", ""))
    _kick_locator()
    return {"ok": True}


@app.delete("/v1/locator/{device_id}", dependencies=[Depends(auth)])
async def locator_forget(request: Request, device_id: str) -> Any:  # noqa: ANN401
    if locator.is_phone(device_id) and request.headers.get("x-device-id", "") != device_id:
        _phone_guard(request, device_id)  # a phone's entry: only the phone itself or someone allowed to find phones
    locator.forget(device_id)
    return {"ok": True}
