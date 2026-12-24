"""Find my phone (F6): a watch (or another phone) rings a phone through the agent. The phone hears it
on its next sync - at once with push (F1) or instant alerts, else within 15 minutes - and rings loudly
until stopped."""

from __future__ import annotations

import json
import time
from typing import Any

from fastapi import Depends, HTTPException, Request

from host_monitor import hub
from server_app import RING_S, app, auth, push_devices, rings, security, seen

_last: dict[str, float] = {}  # caller -> when it last rang


def _phones() -> list[dict[str, Any]]:
    return [{"id": d["id"], "name": d.get("name") or "Phone", "online": d.get("online", False)}
            for d in seen.list() if d.get("kind") == "phone"]


async def _ring_opts(request: Request) -> dict[str, Any]:
    """Optional JSON body for a ring: mode, flash and duration (kept out of the rate-limit window)."""
    raw = await request.body()
    if not raw:
        return {}
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, "ring options must be JSON")
    if not isinstance(body, dict):
        raise HTTPException(400, "ring options must be a JSON object")
    opts: dict[str, Any] = {}
    if "mode" in body:
        if body["mode"] not in ("normal", "escalate"):
            raise HTTPException(400, "mode must be 'normal' or 'escalate'")
        opts["mode"] = body["mode"]
    if "flash" in body:
        if not isinstance(body["flash"], bool):
            raise HTTPException(400, "flash must be true or false")
        opts["flash"] = body["flash"]
    if "duration" in body:
        v = body["duration"]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise HTTPException(400, "duration must be a number of seconds")
        opts["duration"] = int(max(10, min(300, v)))
    return opts


@app.get("/v1/ring", dependencies=[Depends(auth)])
async def ring_targets() -> Any:  # noqa: ANN401
    """The phones paired with this server, to pick which one to ring."""
    return {"phones": _phones()}


@app.post("/v1/ring/{device}", dependencies=[Depends(auth)])
async def ring(device: str, request: Request) -> Any:  # noqa: ANN401
    caller = request.headers.get("x-device-id", "")
    if request.headers.get("x-device-kind", "") not in ("phone", "watch"):
        raise HTTPException(403, "only the phone and watch apps can ring a phone")
    if device not in {p["id"] for p in _phones()}:
        raise HTTPException(404, "no such phone")
    opts = await _ring_opts(request)
    if time.time() - _last.get(caller, 0) < 10:
        raise HTTPException(429, "it's already ringing - wait a few seconds")
    _last[caller] = time.time()
    name = next((d.get("name", "") for d in seen.list() if d["id"] == caller), "") or "your watch"
    return {"ok": True, "pushed": await start_ring(device, name, caller, opts=opts)}


async def start_ring(device: str, name: str, caller: str = "", reason: str = "ring",
                     opts: dict[str, Any] | None = None) -> bool:
    """Make a phone ring (also used by lost mode). Returns whether a push could wake it at once."""
    opts = opts or {}
    mode = opts.get("mode", "normal")
    if mode not in ("normal", "escalate"):
        mode = "normal"
    flash = bool(opts.get("flash", False))
    duration = opts.get("duration", RING_S)
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        duration = RING_S
    duration = int(max(10, min(300, duration)))  # 10 s .. 5 min
    rings[device] = {"from": name, "t": int(time.time()), "until": time.time() + duration,
                     "mode": mode, "flash": flash, "duration": duration}
    await hub.bump(True)  # phones long-polling hear it now
    if push_devices is not None:
        push_devices._last = 0
        push_devices.notify(reason)
    security.log("ring", f"{name} rang a phone", caller)
    return push_devices is not None and device in push_devices.state


@app.delete("/v1/ring/{device}", dependencies=[Depends(auth)])
async def ring_cancel(device: str) -> Any:  # noqa: ANN401
    """Found it before the phone heard: stop the ring that's still waiting."""
    return {"ok": rings.pop(device, None) is not None}
