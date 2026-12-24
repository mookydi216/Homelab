"""Home Assistant behind the Lights and scenes screen (the "hass" integration: Home Assistant's address and a long-lived
access token). Without it, /v1/home works as before. Owner devices and accounts with the "home" switch; a few service
domains (anything that is not plain switching) are for manager devices only.

  GET  /v1/home/entities?domain=light,switch,...   {configured, entities: [{id, name, domain, state, unit, can: toggle|run|"",
                                                   on, brightness_pct?, color?, attributes: {...short}}]}
  POST /v1/home/call {domain, service, entity_id, data?}    run a service -> {ok, state: <the entity after it> | null}
  POST /v1/home/ha/{entity_id}/{op}                op = on | off | toggle | run   (for server-driven screens) -> the same
/v1/home also lists Home Assistant's lights and switches in `devices` (id "ha:<entity_id>", type "ha", on, state) and its
scenes and scripts in `ha_scenes` ([{id, name}]); POST /v1/home/ha:<entity_id>/set {on} switches one.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from fastapi import Depends, HTTPException, Request

import homeassistant as ha
from routes_cloud import _needs, profile_session
from server_app import app, auth, security
from smart import integrations

SHOWN = ("light", "switch", "fan", "cover", "scene", "script", "button", "sensor", "binary_sensor", "input_boolean", "climate", "media_player", "lock")
EVERYONE = {"light", "switch", "fan", "cover", "scene", "script", "button", "input_boolean", "media_player"}  # plain switching
ENTITY = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
SERVICE = re.compile(r"^[a-z_]+$")
ATTRS = ("brightness", "color_mode", "rgb_color", "color_temp_kelvin", "device_class", "current_temperature", "temperature",
         "hvac_action", "media_title", "volume_level", "current_position")


def cfg() -> dict[str, Any] | None:
    return integrations.get("hass")


def _perm(request: Request) -> bool:
    """True for a manager device. An account needs the home switch."""
    if request.headers.get("x-profile-session"):
        _needs(profile_session(request), "home")
        return False
    did, kind = request.headers.get("x-device-id", ""), request.headers.get("x-device-kind", "")
    return kind in ("phone", "watch", "") and (not security.devices() or security.is_manager(did))


def entity(s: dict[str, Any]) -> dict[str, Any]:
    b = ha._brief(s)
    a = s.get("attributes") or {}
    out = {**b, "domain": b["id"].split(".", 1)[0], "on": b["state"] in ("on", "open", "playing", "unlocked"),
           "attributes": {k: a[k] for k in ATTRS if k in a}}
    if a.get("brightness") is not None:
        out["brightness_pct"] = round(int(a["brightness"]) * 100 / 255)
    if isinstance(a.get("rgb_color"), (list, tuple)) and len(a["rgb_color"]) == 3:
        out["color"] = "#%02x%02x%02x" % tuple(int(x) for x in a["rgb_color"])
    return out


def entities(c: dict[str, Any], domains: list[str] | None = None) -> list[dict[str, Any]]:
    want = set(domains or SHOWN) & set(SHOWN)
    rows = [entity(s) for s in ha.states(c) if str(s["entity_id"]).split(".", 1)[0] in want]
    return sorted(rows, key=lambda e: (e["domain"], e["name"].lower()))


def home_extra(c: dict[str, Any]) -> dict[str, Any]:
    """What /v1/home adds when Home Assistant is connected."""
    rows = entities(c, ["light", "switch", "fan", "input_boolean", "scene", "script"])
    devices = [{"id": f"ha:{e['id']}", "name": e["name"], "room": "Home Assistant", "type": "ha", "on": e["on"], "state": e["state"],
                "bri": e.get("brightness_pct"), "color": e.get("color")} for e in rows if e["domain"] not in ("scene", "script")]
    scenes = [{"id": e["id"], "name": e["name"]} for e in rows if e["domain"] in ("scene", "script")]
    return {"devices": devices, "ha_scenes": scenes}


def run(c: dict[str, Any], domain: str, service: str, entity_id: str, data: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if not SERVICE.match(domain) or not SERVICE.match(service) or (entity_id and not ENTITY.match(entity_id)):
        raise HTTPException(400, "not a Home Assistant domain / service / entity")
    body = {k: v for k, v in (data or {}).items() if k != "entity_id"}
    if entity_id:
        body["entity_id"] = entity_id
    ha.call(c, domain, service, body)
    if not entity_id:
        return None
    try:
        return entity(ha.state(c, entity_id))
    except ha.HAError:
        return None


def op_service(entity_id: str, op: str, current: str = "") -> tuple[str, str]:
    try:
        return ha.service_for(entity_id, op, current)
    except ha.HAError as e:
        raise HTTPException(400, str(e)) from None


async def _call(fn: Any, *a: Any) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(fn, *a)
    except HTTPException:
        raise
    except ha.HAError as e:
        raise HTTPException(e.status, str(e)) from None


def _need_cfg() -> dict[str, Any]:
    c = cfg()
    if not c:
        raise HTTPException(409, "Home Assistant is not connected yet (Server > Integrations)")
    return c


@app.get("/v1/home/entities", dependencies=[Depends(auth)])
async def ha_entities(request: Request, domain: str = "") -> Any:  # noqa: ANN401
    _perm(request)
    c = cfg()
    if not c:
        return {"configured": False, "entities": []}
    return {"configured": True, "entities": await _call(entities, c, [d for d in domain.split(",") if d] or None)}


@app.post("/v1/home/call", dependencies=[Depends(auth)])
async def ha_call(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    manager = _perm(request)
    domain, service = str(body.get("domain", "")), str(body.get("service", ""))
    if domain not in EVERYONE and not manager:
        raise HTTPException(403, f"only a manager device may call {domain} services")
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    return {"ok": True, "state": await _call(run, _need_cfg(), domain, service, str(body.get("entity_id", "")), data)}


@app.post("/v1/home/ha/{entity_id}/{op}", dependencies=[Depends(auth)])
async def ha_op(request: Request, entity_id: str, op: str) -> Any:  # noqa: ANN401
    _perm(request)
    if not ENTITY.match(entity_id) or entity_id.split(".", 1)[0] not in EVERYONE:
        raise HTTPException(400, "not an entity that can be switched here")
    c = _need_cfg()
    current = (await _call(ha.state, c, entity_id)).get("state", "") if op == "toggle" and entity_id.startswith("cover.") else ""
    domain, service = op_service(entity_id, op, current)
    return {"ok": True, "state": await _call(run, c, domain, service, entity_id)}
