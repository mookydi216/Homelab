"""Module tiles for other projects (weather, cameras, alarms...): the agent fetches them, so their
addresses and keys never leave the PC.
"""

from __future__ import annotations

import asyncio
import json
import time
import urllib.error
import urllib.request
from typing import Any

from fastapi import Depends, HTTPException, Request

import homeassistant as ha
import modules as modules_mod

from server_app import _profile_sessions, app, auth, manager_auth, modules, security
from routes_cloud import _needs


# --------------------------------------------------------------------------- modules + app updates (Pillar 8)

def _caller_profile(request: Request) -> str | None:
    s = _profile_sessions.get(request.headers.get("x-profile-session", ""))
    return s["name"] if s and s["expires"] > time.time() else None


@app.get("/v1/modules", dependencies=[Depends(auth)])
async def modules_visible(request: Request) -> Any:  # noqa: ANN401
    is_mgr = security.is_manager(request.headers.get("x-device-id", ""))
    return {"modules": modules.visible_to(_caller_profile(request), is_manager=is_mgr)}


_module_cache: dict[str, tuple[float, Any]] = {}
MODULE_FETCH_MAX = 3 * 1024 * 1024


def _module_for(request: Request, mid: str) -> dict[str, Any]:
    m = modules.get_visible(mid, _caller_profile(request), security.is_manager(request.headers.get("x-device-id", "")))
    if m is None:
        raise HTTPException(404, "no such module")
    return m


def _module_fetch(m: dict[str, Any], url: str, method: str = "GET", body: Any = None) -> tuple[str, bytes]:
    """One request to a module's own URL (configured by the manager). Returns (content type, bytes)."""
    if not url.startswith(("http://", "https://")):
        raise HTTPException(400, "this module has no http(s) address set")
    data = json.dumps(body).encode() if body is not None else None
    headers = {str(k): str(v) for k, v in (m["config"].get("headers") or {}).items()}
    if data is not None:
        headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method.upper(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=6) as r:
            return r.headers.get("Content-Type", ""), r.read(MODULE_FETCH_MAX + 1)[:MODULE_FETCH_MAX]
    except urllib.error.HTTPError as e:
        raise HTTPException(502, f"{m['name']} answered {e.code}") from None
    except (OSError, ValueError) as e:
        raise HTTPException(504, f"{m['name']} isn't answering ({type(e).__name__})") from None


@app.get("/v1/modules/{mid}", dependencies=[Depends(auth)])
async def module_tile(mid: str, request: Request) -> Any:  # noqa: ANN401
    """A module's tile: its current reading (fetched by the agent, cached ~15 s)."""
    m = _module_for(request, mid)
    base = {"id": mid, **modules_mod.public_view(m)}
    if m["kind"] == "link":
        return base
    if m["kind"] == "camera":
        return {**base, "image": True}
    if m["kind"] == "homeassistant":
        hit = _module_cache.get(mid)
        if hit is None or time.time() - hit[0] > 5:
            _module_cache[mid] = hit = (time.time(), await asyncio.to_thread(_ha, ha.states, m["config"]))
        return {**base, "entities": ha.tile_entities(m["config"], hit[1]), "age": int(time.time() - hit[0])}
    hit = _module_cache.get(mid)
    if hit is None or time.time() - hit[0] > 15:
        _, raw = await asyncio.to_thread(_module_fetch, m, str(m["config"].get("url", "")))
        try:
            data = json.loads(raw)
        except ValueError:
            data = {"value": raw[:200].decode("utf-8", "replace").strip()}
        _module_cache[mid] = hit = (time.time(), data)
    return {**base, **modules_mod.tile(m, hit[1]), "age": int(time.time() - hit[0])}


def _ha(fn: Any, *args: Any) -> Any:  # noqa: ANN401
    try:
        return fn(*args)
    except ha.HAError as e:
        raise HTTPException(e.status, str(e)) from None


@app.post("/v1/modules/{mid}/ha", dependencies=[Depends(auth)])
async def module_ha(mid: str, request: Request) -> Any:  # noqa: ANN401
    """{entity, op}: switch a light / run a scene on a Home Assistant tile - only an entity the manager
    put on it. Profiles need 'actions'."""
    m = _module_for(request, mid)
    if m["kind"] != "homeassistant":
        raise HTTPException(404, "not a Home Assistant module")
    name = _caller_profile(request)
    if name:
        _needs(name, "actions")
    b = await request.json()
    entity, op = str(b.get("entity", "")), str(b.get("op", "toggle"))
    entities = await asyncio.to_thread(_ha, ha.act, m["config"], entity, op)
    _module_cache.pop(mid, None)
    security.log("module", f"{m['name']}: {entity} {op}", request.headers.get("x-device-id", ""))
    return {"ok": True, "entities": entities}


@app.get("/v1/manager/modules/{mid}/ha/entities", dependencies=[Depends(manager_auth)])
async def module_ha_entities(mid: str) -> Any:  # noqa: ANN401
    """Everything the Home Assistant module could show, to pick from (also tests the address and token)."""
    m = modules.get_visible(mid, None, is_manager=True)
    if m is None or m["kind"] != "homeassistant":
        raise HTTPException(404, "no such Home Assistant module")
    return {"entities": ha.pickable(await asyncio.to_thread(_ha, ha.states, m["config"])),
            "chosen": ha.chosen(m["config"])}


@app.get("/v1/modules/{mid}/snapshot", dependencies=[Depends(auth)])
async def module_snapshot(mid: str, request: Request) -> Any:  # noqa: ANN401
    """A camera module's current still picture."""
    from fastapi.responses import Response
    m = _module_for(request, mid)
    ctype, raw = await asyncio.to_thread(_module_fetch, m, str(m["config"].get("snapshot_url") or m["config"].get("url", "")))
    if not ctype.startswith("image/"):
        raise HTTPException(502, "the camera didn't send a picture")
    return Response(content=raw, media_type=ctype)


@app.post("/v1/modules/{mid}/action/{n}", dependencies=[Depends(auth)])
async def module_action(mid: str, n: int, request: Request) -> Any:  # noqa: ANN401
    """Press one of a module's buttons (arm the alarm, open the gate…). Profiles need 'actions'."""
    m = _module_for(request, mid)
    name = _caller_profile(request)
    if name:
        _needs(name, "actions")
    acts = m["config"].get("actions") or []
    if not 0 <= n < len(acts):
        raise HTTPException(404, "no such button")
    a = acts[n]
    _, raw = await asyncio.to_thread(_module_fetch, m, str(a.get("url", "")), str(a.get("method", "POST")), a.get("body"))
    _module_cache.pop(mid, None)
    security.log("module", f"{m['name']}: {a.get('name', n)}", request.headers.get("x-device-id", ""))
    return {"ok": True, "reply": raw[:300].decode("utf-8", "replace")}


@app.get("/v1/manager/modules", dependencies=[Depends(manager_auth)])
async def modules_all() -> Any:  # noqa: ANN401
    return {"modules": modules.manager_list(), "kinds": list(modules_mod.KINDS)}


@app.post("/v1/manager/modules", dependencies=[Depends(manager_auth)])
async def modules_add(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    try:
        m = modules.add(str(b.get("id", "")), str(b.get("name", "")), str(b.get("kind", "custom")),
                        b.get("config") or {}, b.get("profiles") or [])
        return {**m, "config": modules_mod.masked(m["config"])}
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.post("/v1/manager/modules/{mid}/enable", dependencies=[Depends(manager_auth)])
async def modules_enable(mid: str, request: Request) -> Any:  # noqa: ANN401
    try:
        modules.enable(mid, bool((await request.json()).get("enabled", True)))
    except KeyError:
        raise HTTPException(404, "no such module") from None
    return {"ok": True}


@app.post("/v1/manager/modules/{mid}/profiles", dependencies=[Depends(manager_auth)])
async def modules_profiles(mid: str, request: Request) -> Any:  # noqa: ANN401
    try:
        modules.set_profiles(mid, list((await request.json()).get("profiles", [])))
    except KeyError:
        raise HTTPException(404, "no such module") from None
    return {"ok": True}


@app.post("/v1/manager/modules/{mid}/config", dependencies=[Depends(manager_auth)])
async def modules_config(mid: str, request: Request) -> Any:  # noqa: ANN401
    try:
        modules.set_config(mid, dict((await request.json()).get("config", {})))
        _module_cache.pop(mid, None)
    except KeyError:
        raise HTTPException(404, "no such module") from None
    return {"ok": True}


@app.delete("/v1/manager/modules/{mid}", dependencies=[Depends(manager_auth)])
async def modules_remove(mid: str) -> Any:  # noqa: ANN401
    modules.remove(mid)
    return {"ok": True}
