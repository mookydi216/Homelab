"""Mesh data hub API (T1000E-homelab handoff §2.4): what the T1000 Companion app pushes about the
T1000-E card and the personal mesh - messages, positions, nodes/telemetry and GPS routes - plus what
the web UI and other devices read back. Card position/messages/nodes visibility matches the watch
locator's own rule (owner's choice): always visible to a manager phone/watch or the mesh-scoped app
key itself, otherwise only to a profile with the `mesh` permission switch.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import Depends, HTTPException, Request

from routes_cloud import _needs, profile_session
import mesh_radio as mesh_radio_mod
from server_app import _MESH_CFG, app, auth, mesh_control, mesh_hub, mesh_mqtt_bridge, mesh_radio, security


def _may_see_mesh(request: Request) -> bool:
    kind, did = request.headers.get("x-device-kind", ""), request.headers.get("x-device-id", "")
    if kind in ("mesh", "watch"):
        return True
    if kind == "phone" and (not security.devices() or security.is_manager(did)):
        return True
    if kind != "finder" and request.headers.get("x-profile-session"):
        try:
            _needs(profile_session(request), "mesh")
            return True
        except HTTPException:
            return False
    return False


def _guard(request: Request) -> None:
    if not _may_see_mesh(request):
        raise HTTPException(403, "seeing the mesh needs a manager phone, a watch, the app itself, or the 'mesh' switch")


def _device(request: Request) -> str:
    return request.headers.get("x-device-id", "")


# --------------------------------------------------------------------------- #1 positions, generic events

@app.post("/v1/mesh/ingest", dependencies=[Depends(auth)])
async def mesh_ingest(request: Request) -> Any:  # noqa: ANN401
    body = await request.json()
    n = await asyncio.to_thread(mesh_hub.ingest, _device(request), list(body.get("events", [])))
    return {"stored": n}


@app.post("/v1/mesh/positions", dependencies=[Depends(auth)])
async def mesh_positions_put(request: Request) -> Any:  # noqa: ANN401
    body = await request.json()
    n = await asyncio.to_thread(mesh_hub.add_positions, _device(request), list(body.get("points", [])))
    return {"stored": n}


@app.get("/v1/mesh/positions", dependencies=[Depends(auth)])
async def mesh_positions_get(request: Request, src: str = "", since: int = 0) -> Any:  # noqa: ANN401
    _guard(request)
    return {"points": await asyncio.to_thread(mesh_hub.positions, src, since)}


# --------------------------------------------------------------------------- #4 messages

@app.post("/v1/mesh/messages", dependencies=[Depends(auth)])
async def mesh_messages_put(request: Request) -> Any:  # noqa: ANN401
    body = await request.json()
    n = await asyncio.to_thread(mesh_hub.add_messages, _device(request), list(body.get("messages", [])))
    return {"stored": n}


@app.get("/v1/mesh/messages", dependencies=[Depends(auth)])
async def mesh_messages_get(request: Request, conv: str = "", since: int = 0, limit: int = 200) -> Any:  # noqa: ANN401
    _guard(request)
    return {"messages": await asyncio.to_thread(mesh_hub.messages, conv, since, limit)}


@app.get("/v1/mesh/convs", dependencies=[Depends(auth)])
async def mesh_convs(request: Request) -> Any:  # noqa: ANN401
    _guard(request)
    return {"convs": await asyncio.to_thread(mesh_hub.convs)}


# --------------------------------------------------------------------------- sending
# Two ways out, picked per message:
#  1. the server's own USB radio (mesh_serial_bridge.py, via mesh_radio.py) - Meshtastic channels
#     (`m:ch:N`) and DMs (`m:dm:NUM`), sent at once; the message is stored in the hub straight away;
#  2. the T1000 Companion app's queue (mesh_control.py) - the personal mesh (`p:...`), or anything when the
#     radio is down; the app drains it and sends over its Bluetooth link to the card (and uploads it itself).
# Body: {conv, text, via?: "auto"|"radio"|"phone", dry_run?: bool}. Text at most 200 bytes (UTF-8).
# dry_run checks everything up to the radio call and sends/stores/queues nothing.

def _radio_key(st: dict[str, Any]) -> str:
    return f"m:{int(st.get('num') or 0)}" if st.get("num") else ""


def _send_now(device: str, conv: str, text: str, via: str, dry: bool) -> dict[str, Any]:
    target = mesh_radio_mod.conv_target(conv)
    if target is not None and via in ("auto", "radio"):
        st = mesh_radio.status()
        if st.get("connected"):
            r = mesh_radio.send(conv, text, dry)
            if not dry:
                mesh_hub.add_messages(f"mqtt:{st.get('id') or 'usb'}", [{
                    "c": conv, "f": int(r.get("num") or st.get("num") or 0), "t": text, "ts": int(time.time() * 1000),
                    "m": True, "s": "SENT", "p": str(r.get("id", 0)), "via": "radio", "by": device}])
            return {"sent": not dry, "via": "radio", "id": r.get("id", 0), "dry_run": dry}
        if via == "radio":
            raise RuntimeError(f"the USB radio is not available ({st.get('error') or 'not connected'})")
    if via == "radio":
        raise ValueError("the USB radio only sends to Meshtastic channels (m:ch:N) or DMs (m:dm:NUM)")
    if dry:
        return {"queued": 0, "via": "phone", "dry_run": True}
    return {"queued": mesh_control.queue_send(conv, text), "via": "phone", "dry_run": False}


@app.post("/v1/mesh/send", dependencies=[Depends(auth)])
async def mesh_send(request: Request) -> Any:  # noqa: ANN401
    _guard(request)
    body = await request.json()
    conv = str(body.get("conv", "")).strip()
    via = str(body.get("via", "auto"))
    if not conv or via not in ("auto", "radio", "phone"):
        raise HTTPException(400, "conv is required (via: auto, radio or phone)")
    try:
        text = mesh_radio_mod.check_text(str(body.get("text", "")))
        out = await asyncio.to_thread(_send_now, _device(request), conv, text, via, bool(body.get("dry_run")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except RuntimeError as e:
        raise HTTPException(503, str(e)) from None
    if not out.get("dry_run"):
        security.log("mesh", f"mesh message to {conv} " + ("sent by the USB radio" if out["via"] == "radio"
                     else "queued for the card app"), _device(request))
    return out


@app.get("/v1/mesh/radio", dependencies=[Depends(auth)])
async def mesh_radio_status(request: Request) -> Any:  # noqa: ANN401
    _guard(request)
    return await asyncio.to_thread(mesh_radio.status)


@app.get("/v1/mesh/pending", dependencies=[Depends(auth)])
async def mesh_pending(request: Request) -> Any:  # noqa: ANN401
    if request.headers.get("x-device-kind", "") != "mesh":
        raise HTTPException(403, "only the T1000 Companion app's own key drains this queue")
    return {"sends": mesh_control.drain()}


# --------------------------------------------------------------------------- #5 nodes + telemetry

@app.post("/v1/mesh/nodes", dependencies=[Depends(auth)])
async def mesh_nodes_put(request: Request) -> Any:  # noqa: ANN401
    body = await request.json()
    n = await asyncio.to_thread(mesh_hub.upsert_nodes, _device(request), list(body.get("nodes", [])), body.get("telemetry") or {})
    return {"stored": n}


@app.get("/v1/mesh/nodes", dependencies=[Depends(auth)])
async def mesh_nodes_get(request: Request) -> Any:  # noqa: ANN401
    _guard(request)
    return {"nodes": await asyncio.to_thread(mesh_hub.nodes)}


# --------------------------------------------------------------------------- #2 / #3 GPS routes

MAX_ROUTE_UPLOAD = 20 * 1024 * 1024


@app.put("/v1/mesh/routes/{route_id}", dependencies=[Depends(auth)])
async def mesh_route_put(route_id: str, request: Request, name: str = "", source: str = "",
                         points: int = 0, distance_m: float = 0.0, steps: int = 0) -> Any:  # noqa: ANN401
    data = await request.body()
    if len(data) > MAX_ROUTE_UPLOAD:
        raise HTTPException(413, f"a route upload must be under {MAX_ROUTE_UPLOAD // 2**20} MB")
    row = await asyncio.to_thread(mesh_hub.put_route, route_id, data, name, source, points, distance_m, steps, _device(request))
    return row


@app.get("/v1/mesh/routes", dependencies=[Depends(auth)])
async def mesh_routes_get(request: Request) -> Any:  # noqa: ANN401
    _guard(request)
    return {"routes": await asyncio.to_thread(mesh_hub.routes)}


@app.get("/v1/mesh/routes/{route_id}/gpx", dependencies=[Depends(auth)])
async def mesh_route_gpx(route_id: str, request: Request, offset: int = 0, length: int = 1024 * 1024) -> Any:  # noqa: ANN401
    _guard(request)
    from fastapi.responses import Response
    try:
        data = await asyncio.to_thread(mesh_hub.route_gpx, route_id)
    except FileNotFoundError:
        raise HTTPException(404, "no such route") from None
    chunk = data[max(0, offset):max(0, offset) + max(1, length)]
    return Response(content=chunk, media_type="application/gpx+xml")


@app.delete("/v1/mesh/routes/{route_id}", dependencies=[Depends(auth)])
async def mesh_route_delete(route_id: str, request: Request) -> Any:  # noqa: ANN401
    _guard(request)
    try:
        await asyncio.to_thread(mesh_hub.delete_route, route_id)
    except FileNotFoundError:
        raise HTTPException(404, "no such route") from None
    return {"deleted": route_id}


# --------------------------------------------------------------------------- Meshtastic config backups

@app.post("/v1/mesh/backup", dependencies=[Depends(auth)])
async def mesh_backup(request: Request) -> Any:  # noqa: ANN401
    data = await request.body()
    name = await asyncio.to_thread(mesh_hub.save_backup, data)
    security.log("mesh", "a Meshtastic config backup was saved", _device(request))
    return {"saved": name}


# --------------------------------------------------------------------------- summary

@app.get("/v1/mesh/summary", dependencies=[Depends(auth)])
async def mesh_summary(request: Request) -> Any:  # noqa: ANN401
    _guard(request)
    radio = await asyncio.to_thread(mesh_radio.status)
    mine = [k for k in (_node_key(x) for x in _MESH_CFG.get("my_nodes") or []) if k]
    if _radio_key(radio):
        mine.append(_radio_key(radio))
    out = await asyncio.to_thread(mesh_hub.summary, mine)
    out["radio"] = {k: radio.get(k) for k in ("connected", "id", "num", "name")}
    return out


def _node_key(x: Any) -> str:  # noqa: ANN401
    """Config `[mesh] my_nodes` entries: "!a1b2c3d4", "m:2712847316" or a bare number."""
    s = str(x).strip()
    try:
        if s.startswith("!"):
            return f"m:{int(s[1:], 16)}"
        if s.startswith("m:"):
            return f"m:{int(s[2:])}"
        return f"m:{int(s)}"
    except ValueError:
        return ""


@app.get("/v1/mesh/mqtt_status", dependencies=[Depends(auth)])
async def mesh_mqtt_status(request: Request) -> Any:  # noqa: ANN401
    _guard(request)
    return mesh_mqtt_bridge.status()
