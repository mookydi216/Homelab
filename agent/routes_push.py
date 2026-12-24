"""Push routes (F1): a phone or watch hands the agent its UnifiedPush endpoint, and can see where this
agent's own push server answers (to set up the distributor app)."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException, Request

from server_app import app, auth, manager_auth, push_devices, security, seen, _push_bases


def _devices() -> Any:  # noqa: ANN401
    if push_devices is None:
        raise HTTPException(404, "push is off on this server (push = false in config.toml)")
    return push_devices


@app.get("/v1/push", dependencies=[Depends(auth)])
async def push_state(request: Request) -> Any:  # noqa: ANN401
    """Whether push is on, the address to give the distributor app, and whether this device is registered."""
    if push_devices is None:
        return {"on": False}
    did = request.headers.get("x-device-id", "")
    return {"on": True, "servers": _push_bases(), "registered": did in push_devices.state}


@app.post("/v1/push/register", dependencies=[Depends(auth)])
async def push_register(request: Request) -> Any:  # noqa: ANN401
    devices = _devices()
    did = request.headers.get("x-device-id", "")
    if request.headers.get("x-device-kind", "") not in ("phone", "watch", ""):
        raise HTTPException(403, "only the phone and watch apps take push alerts")
    endpoint = str((await request.json()).get("endpoint", ""))
    name = next((d.get("name", "") for d in seen.list() if d["id"] == did), "")
    try:
        kind = devices.register(did, endpoint, name)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    security.log("push", f"push alerts on ({kind} server)", did)
    return {"ok": True, "kind": kind}


@app.delete("/v1/push/register", dependencies=[Depends(auth)])
async def push_unregister(request: Request) -> Any:  # noqa: ANN401
    return {"ok": _devices().unregister(request.headers.get("x-device-id", ""))}


@app.get("/v1/manager/push", dependencies=[Depends(manager_auth)])
async def push_devices_list() -> Any:  # noqa: ANN401
    return {"devices": _devices().list(), "servers": _push_bases()}


@app.post("/v1/manager/push/test", dependencies=[Depends(manager_auth)])
async def push_test() -> Any:  # noqa: ANN401
    """Send a push to every registered device now (the Test button)."""
    devices = _devices()
    devices._last = 0  # a test always goes out
    return {"sent": devices.notify("test")}
