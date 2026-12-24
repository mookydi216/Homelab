"""Smart home, assistant, local AI chat and the integrations (Jellyfin, Pi-hole / AdGuard, MQTT)."""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

from fastapi import Depends, HTTPException, Request, Response

import chat_attachments
import dns_dash
import jellyfin as jf_mod
import job_journal
import jsonfile
import localai
import smart
from integrations import short_error
from routes_cloud import _needs, profile_session
from server_app import CONFIG_PATH, app, auth, manager_auth
from server_config import CFG
from smart import ai, assistant, home, integrations, voice_devices

# Large chat files live beside the config, never in a caller-chosen path. BASE is overridable in tests.
chat_attachments.BASE = CONFIG_PATH.parent / "chat-attachments"
import ai_outbox  # noqa: E402 - needs chat_attachments.BASE first
ai_outbox._STATE = CONFIG_PATH.parent / "ai-outbox.json"


def _add_outbox(job: dict[str, Any]) -> None:
    """2026-11-30: files the AI sent during this answer (send-to-phone / [[send:]]) show as Download cards in it."""
    rows = ai_outbox.since(float(job.get("started") or 0))
    if not rows:
        return
    extra = ai_outbox.as_job_fields(rows)
    for field in ("images", "files"):
        have = {str(x.get("aid") or "") for x in job.get(field) or [] if isinstance(x, dict)}
        job[field] = list(job.get(field) or []) + [r for r in extra[field] if r["aid"] not in have]


def _local_or_manager(request: Request) -> None:
    """The send-to-phone command runs ON the server (loopback + the agent token); phones must be managers."""
    host = (request.client.host if request.client else "") or ""
    tunneled = any(request.headers.get(h) for h in ("cf-connecting-ip", "x-forwarded-for", "cf-ray"))
    if host in ("127.0.0.1", "::1") and not tunneled and not request.headers.get("x-device-id"):
        auth(request)
        return
    manager_auth(request)


@app.post("/v1/ai/outbox", dependencies=[Depends(_local_or_manager)])
async def ai_outbox_send(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{path, caption?}: send one server file to the owner's phone (it appears in the running AI answer and in
    GET /v1/ai/outbox). Used by the `send-to-phone` command the agents are told about."""
    try:
        return {"ok": True, "file": await asyncio.to_thread(ai_outbox.send, str((body or {}).get("path") or ""),
                                                            str((body or {}).get("caption") or ""),
                                                            str((body or {}).get("chat") or ""))}
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.get("/v1/ai/outbox", dependencies=[Depends(manager_auth)])
async def ai_outbox_list(limit: int = 50) -> Any:  # noqa: ANN401
    """Files the AI sent, newest first: [{aid, name, size, mime, at, caption}] (download: /v1/ai/chat/attachment/{aid}/download)."""
    return {"items": await asyncio.to_thread(ai_outbox.recent, limit)}


def _device(request: Request) -> str:
    """Trusted device id set by secure.py after it decrypts the envelope (never a client header)."""
    return request.headers.get("x-device-id", "")


def _perm(request: Request, perm: str) -> None:
    if request.headers.get("x-profile-session"):
        _needs(profile_session(request), perm)


def _wrap(e: Exception) -> HTTPException:
    if isinstance(e, localai.Disabled):
        return HTTPException(403, str(e))
    if isinstance(e, KeyError):
        return HTTPException(404, "not found")
    if isinstance(e, ValueError):
        return HTTPException(400, str(e))
    return HTTPException(502, short_error(e))


# --------------------------------------------------------------------------- saved connections
@app.get("/v1/integrations", dependencies=[Depends(manager_auth)])
async def integrations_view() -> Any:  # noqa: ANN401
    m = smart.mqtt()
    return {"saved": integrations.public(), "mqtt": {"connected": bool(m and m.connected), "error": m.error if m else ""},
            "voice_devices": voice_devices.public()}


@app.post("/v1/integrations/{kind}", dependencies=[Depends(manager_auth)])
async def integrations_save(kind: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        out = integrations.save(kind, body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if kind == "mqtt":
        smart.mqtt()
    return {"saved": out}


@app.delete("/v1/integrations/{kind}", dependencies=[Depends(manager_auth)])
async def integrations_remove(kind: str) -> Any:  # noqa: ANN401
    if not integrations.remove(kind):
        raise HTTPException(404, "not set up")
    return {"ok": True}


# --------------------------------------------------------------------------- Jellyfin
def _jf() -> jf_mod.Jellyfin:
    c = integrations.get("jellyfin")
    if not c:
        raise HTTPException(409, "Jellyfin is not connected yet (Settings > Connections)")
    return jf_mod.Jellyfin(c["url"], c.get("api_key", ""))


@app.get("/v1/jellyfin", dependencies=[Depends(auth)])
async def jellyfin_view(request: Request) -> Any:  # noqa: ANN401
    _perm(request, "stream")
    try:
        return await asyncio.to_thread(_jf().overview)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None


@app.get("/v1/jellyfin/search", dependencies=[Depends(auth)])
async def jellyfin_search(request: Request, q: str = "") -> Any:  # noqa: ANN401
    _perm(request, "stream")
    try:
        return {"results": await asyncio.to_thread(_jf().search, q)} if len(q.strip()) >= 2 else {"results": []}
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None


@app.post("/v1/jellyfin/scan", dependencies=[Depends(manager_auth)])
async def jellyfin_scan() -> Any:  # noqa: ANN401
    try:
        await asyncio.to_thread(_jf().scan)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None
    return {"ok": True}


# --------------------------------------------------------------------------- DNS ad blocker dashboard
_dns_cache: dict[str, Any] = {"t": 0.0, "obj": None, "sig": ""}


def _dns() -> Any:  # noqa: ANN401
    c = integrations.get("dns")
    if not c:
        raise HTTPException(409, "Pi-hole / AdGuard Home is not connected yet (Settings > Connections)")
    sig = repr(sorted(c.items()))
    if _dns_cache["sig"] != sig:  # keeps the Pi-hole session between calls, drops it when the settings change
        _dns_cache.update(obj=dns_dash.make(c), sig=sig)
    return _dns_cache["obj"]


@app.get("/v1/dns/stats", dependencies=[Depends(auth)])
async def dns_stats(request: Request) -> Any:  # noqa: ANN401
    _perm(request, "dns")
    try:
        return await asyncio.to_thread(_dns().overview)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None


@app.post("/v1/dns/blocking", dependencies=[Depends(manager_auth)])
async def dns_blocking(body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        await asyncio.to_thread(_dns().set_blocking, bool(body.get("on")), int(body.get("minutes") or 0))
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None
    return {"ok": True}


# --------------------------------------------------------------------------- lights and scenes
@app.get("/v1/home", dependencies=[Depends(auth)])
async def home_list(request: Request) -> Any:  # noqa: ANN401
    _perm(request, "home")
    smart.mqtt()
    out = await asyncio.to_thread(home.list)
    import routes_hass  # Home Assistant's lights, switches and scenes join the list when it is connected
    c = routes_hass.cfg()
    if c:
        try:
            extra = await asyncio.to_thread(routes_hass.home_extra, c)
            out = {**out, "devices": list(out.get("devices") or []) + extra["devices"], "ha_scenes": extra["ha_scenes"]}
        except Exception as e:  # noqa: BLE001 - Home Assistant down: the rest of the list still shows
            out = {**out, "ha_error": str(e)[:120]}
    return out


@app.post("/v1/home/{did}/set", dependencies=[Depends(auth)])
async def home_set(request: Request, did: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    _perm(request, "home")
    if did.startswith("ha:"):
        import routes_hass
        eid = did[3:]
        if body.get("bri") is not None or body.get("color"):
            data: dict[str, Any] = {}
            if body.get("bri") is not None:
                data["brightness_pct"] = int(body["bri"])
            if body.get("color"):
                from home import hex_rgb
                data["rgb_color"] = list(hex_rgb(str(body["color"])))
            return await routes_hass.ha_call(request, {"domain": eid.split(".", 1)[0], "service": "turn_on", "entity_id": eid, "data": data})
        return await routes_hass.ha_op(request, eid, "toggle" if body.get("on") is None else ("on" if body.get("on") else "off"))
    try:
        await asyncio.to_thread(home.set, did, body.get("on"), body.get("bri"), body.get("color"))
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None
    return {"ok": True}


@app.post("/v1/home/room/{room}/set", dependencies=[Depends(auth)])
async def home_room_set(request: Request, room: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    _perm(request, "home")
    try:
        n = await asyncio.to_thread(lambda: home.set_room(room, on=body.get("on"), bri=body.get("bri"), color=body.get("color")))
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None
    return {"changed": n}


@app.post("/v1/home/scene/{name}", dependencies=[Depends(auth)])
async def home_scene_apply(request: Request, name: str) -> Any:  # noqa: ANN401
    _perm(request, "home")
    try:
        return {"changed": await asyncio.to_thread(home.apply_scene, name)}
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None


@app.get("/v1/home/discover", dependencies=[Depends(manager_auth)])
async def home_discover() -> Any:  # noqa: ANN401
    """2026-12-07 (owner: "connect my own smart lights"): WiZ, Yeelight and Shelly lights answering on this network,
    each ready to add with POST /v1/home/devices {name, type, config}. Ones already added are marked."""
    import home as home_mod
    found = await asyncio.to_thread(home_mod.discover)
    have = {str((d.get("config") or {}).get("ip")) for d in home.state["devices"].values()}
    mqtt = (await asyncio.to_thread(_mqtt_found))["found"]   # 2026-12-19: was a second route on this address, never reached
    return {"lights": [{**f, "added": f["ip"] in have} for f in found], "found": mqtt}


@app.post("/v1/home/devices", dependencies=[Depends(manager_auth)])
async def home_device_save(body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        d = home.save_device(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    smart.mqtt()
    return {"device": d}


@app.delete("/v1/home/devices/{did}", dependencies=[Depends(manager_auth)])
async def home_device_delete(did: str) -> Any:  # noqa: ANN401
    if not home.remove_device(did):
        raise HTTPException(404, "no such device")
    return {"ok": True}


@app.post("/v1/home/scenes", dependencies=[Depends(manager_auth)])
async def home_scene_save(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{name, items:[{dev,on,bri,color}]}  or  {name, capture:true} to save how everything is now."""
    try:
        if body.get("capture"):
            await asyncio.to_thread(home.capture_scene, str(body.get("name", "")))
        else:
            home.save_scene(str(body.get("name", "")), list(body.get("items", [])))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"scenes": sorted(home.state["scenes"])}


@app.delete("/v1/home/scenes/{name}", dependencies=[Depends(manager_auth)])
async def home_scene_delete(name: str) -> Any:  # noqa: ANN401
    if not home.delete_scene(name):
        raise HTTPException(404, "no such scene")
    return {"ok": True}


def _mqtt_found() -> Any:  # noqa: ANN401
    """Devices the MQTT broker already knows about (Zigbee2MQTT list, Tasmota last-will messages), to add with one tap."""
    m = smart.mqtt()
    found: list[dict[str, Any]] = []
    if m is None:
        return {"found": found}
    z = m.get("zigbee2mqtt/bridge/devices").get("zigbee2mqtt/bridge/devices")
    try:
        for d in json.loads(z or "[]"):
            if d.get("type") != "Coordinator" and (d.get("definition") or {}).get("exposes"):
                if any(e.get("type") == "light" or e.get("type") == "switch" for e in d["definition"]["exposes"]):
                    found.append({"type": "zigbee2mqtt", "name": d.get("friendly_name", ""), "config": {"name": d.get("friendly_name", "")}})
    except ValueError:
        pass
    for t in m.get("tele/+/LWT"):
        topic = t.split("/")[1]
        found.append({"type": "tasmota", "name": topic, "config": {"topic": topic}})
    have = {(d["type"], tuple(sorted(d["config"].items()))) for d in home.state["devices"].values()}
    return {"found": [f for f in found if (f["type"], tuple(sorted(f["config"].items()))) not in have]}


# --------------------------------------------------------------------------- assistant + AI chat
@app.post("/v1/assistant/ask", dependencies=[Depends(auth)])
async def assistant_ask(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """One voice / text entry (2026-11-30 merge): the habit assistant's commands (send me a file, remember, pause,
    what did you do, movie night - routes_assistant.ask_intent), then lights & scenes (home assistant), then the
    local AI with what the habit assistant knows about the owner."""
    _perm(request, "voice")
    text = str(body.get("text", ""))[:1000]
    try:                                       # round 4 #2: "I want to look into X" is remembered and picked up two days later
        import intent_memory
        import routes_assistant_tools
        if (w := intent_memory.extract(text)):
            await asyncio.to_thread(routes_assistant_tools.remember_intent, w)
    except Exception:  # noqa: BLE001 - remembering is a bonus, never an error for the ask
        pass
    try:
        import routes_assistant
        from routes_find import _is_manager
        manager = _is_manager(request)
        out = await routes_assistant.ask_intent(request, text, manager)
        if out is not None:
            return out
        home_out = await asyncio.to_thread(assistant.ask, text)
        if manager and isinstance(home_out, dict) and home_out.get("by") == "rules" and not home_out.get("actions"):
            return await routes_assistant.ask_chat(text)   # the home rules didn't understand it
        return home_out
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None


@app.post("/v1/assistant/audio", dependencies=[Depends(auth)])
async def assistant_audio(request: Request) -> Any:  # noqa: ANN401
    """A WAV recording (from the phone or watch) -> what was said and the assistant's answer."""
    _perm(request, "voice")
    wav = await request.body()
    try:
        heard = (await asyncio.to_thread(smart.transcribe, wav))["text"]
        return {"text": heard, **await asyncio.to_thread(assistant.ask, heard)}
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None


@app.post("/v1/assistant/devices", dependencies=[Depends(manager_auth)])
async def assistant_device_add(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """A key for an ESP32 or wall panel. Shown once; it only opens /lan/voice on the home network."""
    try:
        did, key = voice_devices.add(str(body.get("name", "")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"id": did, "key": key, "endpoint": "/lan/voice/audio (WAV) or /lan/voice/ask (JSON)"}


@app.delete("/v1/assistant/devices/{did}", dependencies=[Depends(manager_auth)])
async def assistant_device_remove(did: str) -> Any:  # noqa: ANN401
    if not voice_devices.remove(did):
        raise HTTPException(404, "no such device")
    return {"ok": True}


def _is_cloud_model(model: str) -> bool:
    """A model picked from the OpenCode free-cloud list (an `opencode/...` id or a bare free id)."""
    m = str(model or "").strip()
    if not m:
        return False
    if "/" in m and m.split("/", 1)[0].lower() in ("opencode", "opencode-go"):
        return True
    return any(c.get("id") == m or c.get("name") == m for c in _cloud_models())


_CLOUD_LAST: list[dict[str, Any]] = []
_CLOUD_AT = 0.0
_CLOUD_BUSY = False


def _cloud_fetch() -> None:
    """Ask OpenCode for its free cloud models and keep the answer (memory + file). Runs off the request path."""
    global _CLOUD_LAST, _CLOUD_AT, _CLOUD_BUSY
    try:
        from routes_opencode import _oc, _model_items
        data = _oc("GET", "/api/model", timeout=20)
        got = [m for m in _model_items(data) if m["free"] and m["provider"] == "opencode"]
        if got:
            _CLOUD_LAST = got
            _CLOUD_AT = time.time()
            try:
                jsonfile.save(CONFIG_PATH.parent / "opencode-cloud-models.json", got)
            except OSError:
                pass
    except Exception:  # noqa: BLE001 - cloud list is a bonus; local chat must keep working
        pass
    finally:
        _CLOUD_BUSY = False


def _cloud_models() -> list[dict[str, Any]]:
    """Free cloud models advertised by OpenCode's /api/model (owner's OpenCode server, port 4096).
    2026-11-23: answers at once from the last good list (memory, then file) and refreshes it in the background at
    most every 10 min - a busy server used to make the whole model list time out, so the phone showed only
    "Automatic". Only the very first call ever (no saved list) waits for OpenCode."""
    global _CLOUD_LAST, _CLOUD_BUSY
    if not _CLOUD_LAST:
        _CLOUD_LAST = jsonfile.load(CONFIG_PATH.parent / "opencode-cloud-models.json", [])
    if not _CLOUD_LAST:
        _CLOUD_BUSY = True
        _cloud_fetch()
    elif time.time() - _CLOUD_AT > 600 and not _CLOUD_BUSY:
        _CLOUD_BUSY = True
        threading.Thread(target=_cloud_fetch, name="cloud-models", daemon=True).start()
    return _CLOUD_LAST


@app.get("/v1/ai/models", dependencies=[Depends(auth)])
async def ai_models(request: Request) -> Any:  # noqa: ANN401
    """The models the chat can use: the gaming PC's (when it is on) and this server's. {pc: [...], server: [...], pc_on}"""
    _perm(request, "ai_local")

    def tags(url: str) -> list[str]:
        try:
            with urllib.request.urlopen(url.rstrip("/") + "/api/tags", timeout=3) as r:  # noqa: S310 - the configured local machines
                return sorted(m.get("name", "") for m in (json.loads(r.read(1 << 20)) or {}).get("models", []) if "embed" not in m.get("name", ""))
        except Exception:  # noqa: BLE001
            return []
    from smart import compute
    pcs = [n.get("url", "") for n in compute.nodes().values() if n.get("url")]
    async def none() -> list[str]:
        return []
    pc, srv, cloud = await asyncio.gather(  # in parallel: the slowest one, not the sum, sets the wait
        asyncio.to_thread(tags, pcs[0]) if pcs else none(),
        asyncio.to_thread(tags, str((CFG.get("local_ai") or {}).get("url") or "http://127.0.0.1:11434")),
        asyncio.to_thread(_cloud_models))
    return {"pc": pc, "server": srv, "pc_on": bool(pc), "cloud": cloud}


# --------------------------------------------------------------------------- public model registry search
_REGISTRY_TIMEOUT = 6.0
_OLLAMA_FALLBACK: tuple[dict[str, str], ...] = (
    {"name": "llama3.2", "description": "Meta Llama 3.2 (1B/3B), a small general chat model.", "pulls": "", "updated": ""},
    {"name": "qwen2.5", "description": "Alibaba Qwen 2.5 instruct models for chat and code.", "pulls": "", "updated": ""},
    {"name": "deepseek-r1", "description": "DeepSeek R1 reasoning model, distilled sizes available.", "pulls": "", "updated": ""},
    {"name": "gemma3", "description": "Google Gemma 3, including small multimodal sizes.", "pulls": "", "updated": ""},
    {"name": "phi4", "description": "Microsoft Phi-4, a compact strong reasoning model.", "pulls": "", "updated": ""},
    {"name": "mistral", "description": "Mistral 7B instruct, a fast general model.", "pulls": "", "updated": ""},
    {"name": "codellama", "description": "Meta Code Llama for code completion and chat.", "pulls": "", "updated": ""},
    {"name": "nomic-embed-text", "description": "Nomic embedding model for document search.", "pulls": "", "updated": ""},
)


def _ollama_library_search(q: str) -> dict[str, Any]:
    """Search Ollama's public library, no key and no local model needed. A short saved list is the fallback."""
    query = str(q or "").strip()[:80]
    if not query:
        return {"items": []}
    try:
        # 2026-11-30: ollama.com has no JSON search API (that call always failed and showed the saved list); its
        # public search page is read instead (registry.parse_ollama, tested in test_registry.py).
        import registry
        page = registry._get("https://ollama.com/search?" + urllib.parse.urlencode({"q": query}), _REGISTRY_TIMEOUT)
        items = [{"name": r["name"][:120], "description": r["description"][:300], "pulls": str(r["pulls"])[:40],
                  "updated": str(r["updated"])[:80]} for r in registry.parse_ollama(page)]
        if items:
            return {"items": items}
        return {"items": [], "error": "No models matched that name."}
    except Exception:  # noqa: BLE001 - a registry outage must not block the chat picker
        needle = query.lower()
        fallback = [dict(row) for row in _OLLAMA_FALLBACK
                    if needle in (row["name"] + " " + row["description"]).lower()][:8]
        return {"items": fallback,
                "error": "Ollama's library could not be reached; showing a short saved list."}


@app.get("/v1/ai/models/search", dependencies=[Depends(auth)])
async def ai_models_search(request: Request, q: str = "") -> Any:  # noqa: ANN401
    """{items:[{name,description,pulls,updated}]} for the model picker. Owner devices only."""
    _ai_owner(request)
    return await asyncio.to_thread(_ollama_library_search, q)


# --------------------------------------------------------------------------- Ollama model management
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")


def _model_name(name: Any) -> str:  # noqa: ANN401
    """A conservative Ollama model tag: no traversal, no leading dash/slash/colon, no doubled separators."""
    n = str(name or "").strip()
    if not _MODEL_NAME_RE.fullmatch(n) or n.startswith(("-", "/", ":")) or ".." in n or "//" in n:
        raise HTTPException(400, "invalid model name")
    return n


def _model_where(where: Any) -> str:  # noqa: ANN401
    w = str(where or "")
    if w not in ("pc", "server"):
        raise HTTPException(400, "where must be 'pc' or 'server'")
    return w


def _ai_owner(request: Request) -> None:
    """Pulling and deleting models changes what the machine runs: owner only, never a profile session."""
    if request.headers.get("x-profile-session"):
        raise HTTPException(403, "model management is owner-only")
    _perm(request, "ai_local")


def _model_row(place: dict[str, Any], m: dict[str, Any]) -> dict[str, Any]:
    """One /api/tags entry with its metadata plus the place it came from."""
    d = m.get("details") if isinstance(m.get("details"), dict) else {}
    try:
        size = int(m.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return {"name": str(m.get("name") or ""), "size": size, "modified": str(m.get("modified_at") or ""),
            "digest": str(m.get("digest") or ""), "family": str(d.get("family") or ""),
            "params": str(d.get("parameter_size") or ""), "quant": str(d.get("quantization_level") or ""),
            "where": str(place.get("name") or place.get("where") or ""), "place": str(place.get("where") or "")}


@app.get("/v1/ai/models/full", dependencies=[Depends(auth)])
async def ai_models_full(request: Request) -> Any:  # noqa: ANN401
    """Full Ollama inventory: {pc: [{name,size,modified,digest,family,params,quant,where,place}], server: [...], pc_on, error}."""
    _perm(request, "ai_local")
    out: dict[str, Any] = {"pc": [], "server": [], "pc_on": False, "error": ""}
    places = localai.ollama_places()
    pairs = await asyncio.gather(*[asyncio.to_thread(localai.ollama_tags, p) for p in places])
    reasons: list[str] = []
    for p, (models, error) in zip(places, pairs):
        key = "pc" if p["where"] == "pc" else "server"
        out[key] = [_model_row(p, m) for m in models]
        if error:
            reasons.append(f"{p['name']}: {error}")
    out["pc_on"] = bool(out["pc"])
    out["error"] = " · ".join(reasons)
    return out


@app.post("/v1/ai/models/pull", dependencies=[Depends(auth)])
async def ai_model_pull(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Start an Ollama pull; poll GET /v1/ai/models/pull/{job} for progress."""
    _ai_owner(request)
    name = _model_name(body.get("name"))
    where = _model_where(body.get("where"))
    try:
        jid = await asyncio.to_thread(localai.model_pull_start, where, name)
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None
    return {"job": jid, "where": where, "name": name}


@app.get("/v1/ai/models/pull/{jid}", dependencies=[Depends(auth)])
async def ai_model_pull_poll(request: Request, jid: str) -> Any:  # noqa: ANN401
    """{id,status,progress,completed,total,done,error,model,where,ms,started} - progress while Ollama downloads."""
    _ai_owner(request)
    view = localai.model_pull_view(jid)
    if view is None:
        raise HTTPException(404, "no such model pull")
    return view


@app.post("/v1/ai/models/pull/{jid}/stop", dependencies=[Depends(auth)])
async def ai_model_pull_stop(request: Request, jid: str) -> Any:  # noqa: ANN401
    """Stop reading the pull stream. Best-effort: Ollama may keep downloading on the machine."""
    _ai_owner(request)
    if not localai.model_pull_stop(jid):
        raise HTTPException(404, "no such model pull")
    return {"ok": True}


@app.delete("/v1/ai/models", dependencies=[Depends(auth)])
async def ai_model_delete(request: Request, name: str = "", where: str = "") -> Any:  # noqa: ANN401
    """Delete one model on one place through Ollama's native /api/delete."""
    _ai_owner(request)
    n = _model_name(name)
    w = _model_where(where)
    try:
        await asyncio.to_thread(localai.ollama_delete, w, n)
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None
    return {"ok": True}


@app.post("/v1/ai/chat/attachment", dependencies=[Depends(auth)])
async def ai_chat_attachment_start(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Reserve a bounded slot for a chat file up to 1 GB. The reply carries the server-chosen id and chunk size."""
    _perm(request, "ai_local")
    try:
        out = await asyncio.to_thread(chat_attachments.start, _device(request),
                                      body.get("name", ""), body.get("size", 0), body.get("mime", ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except OSError as e:
        raise HTTPException(500, short_error(e)) from None
    return out


@app.post("/v1/ai/chat/attachment/{aid}/chunk", dependencies=[Depends(auth)])
async def ai_chat_attachment_chunk(request: Request, aid: str, offset: int, total: int,
                                   final: int = 0, sha256: str = "") -> Any:  # noqa: ANN401
    """One <=900 KiB piece of a chat file. Raw bytes travel inside the normal sealed envelope."""
    _perm(request, "ai_local")
    data = await request.body()
    try:
        return await asyncio.to_thread(chat_attachments.chunk, _device(request), aid,
                                       offset, data, total, bool(final), sha256)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except OSError as e:
        raise HTTPException(500, short_error(e)) from None


@app.get("/v1/ai/chat/attachment/{aid}", dependencies=[Depends(auth)])
async def ai_chat_attachment_info(request: Request, aid: str) -> Any:  # noqa: ANN401
    """Metadata for a chat file this device uploaded; never another device's attachment."""
    _perm(request, "ai_local")
    try:
        return await asyncio.to_thread(chat_attachments.info, _device(request), aid,
                                       not request.headers.get("x-profile-session"))
    except ValueError as e:
        raise HTTPException(404, str(e)) from None


@app.get("/v1/ai/chat/attachment/{aid}/download", dependencies=[Depends(auth)])
async def ai_chat_attachment_download(request: Request, aid: str, offset: int = -1,
                                      length: int = chat_attachments.READ_CHUNK) -> Any:  # noqa: ANN401
    """Raw bytes of a finished chat attachment. ``offset``/``length`` cap each piece; Range headers return 206."""
    _perm(request, "ai_local")
    try:
        data, headers, status = await asyncio.to_thread(
            chat_attachments.read, _device(request), aid, offset, length, request.headers.get("range", ""),
            not request.headers.get("x-profile-session"))
    except ValueError as e:
        raise HTTPException(404, str(e)) from None
    except OSError:
        raise HTTPException(500, "could not read that attachment") from None
    mime = headers.pop("x-file-mime", "") or "application/octet-stream"
    return Response(data, status_code=status, media_type=mime, headers=headers)


def _chat_messages(body: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalise a chat request. A content string is capped as before; a multimodal content array (text + image_url
    parts, built by the phone for image attachments) is passed through untouched so the model can see the pictures."""
    raw = body.get("messages") or [{"role": "user", "content": str(body.get("text", ""))[:8000]}]
    out: list[dict[str, Any]] = []
    for m in raw[-20:]:
        if not isinstance(m, dict):
            continue
        role = "assistant" if m.get("role") == "assistant" else "system" if m.get("role") == "system" else "user"
        c = m.get("content", "")
        content = c[:8000] if isinstance(c, str) else (c[:12] if isinstance(c, list) else c)
        out.append({"role": role, "content": content})
    return out


@app.post("/v1/ai/chat", dependencies=[Depends(auth)])
async def ai_chat(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Ask the local model. {messages:[{role,content}]} or {text}. Never leaves your hardware."""
    _perm(request, "ai_local")
    msgs = _chat_messages(body)
    model = str(body.get("model") or "")[:80]
    try:
        if await asyncio.to_thread(_is_cloud_model, model):
            from routes_opencode import cloud_chat
            r = await asyncio.to_thread(cloud_chat, msgs, model)
            if not r["text"] and r["error"]:
                raise HTTPException(502, r["error"])
            return {"text": r["text"], "where": r["where"], "model": model, "ms": r["ms"],
                    "tokens": 0, "cloud": True, "session": r["session"],
                    "images": r.get("images") or [], "files": r.get("files") or [],
                    "attachments": r.get("attachments") or []}
        r = await asyncio.to_thread(ai.chat, "ai_chat", msgs, int(body.get("max_tokens") or 1500), 90, model)
        return {**r, "model": model}
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None


@app.post("/v1/ai/chat/stream", dependencies=[Depends(auth)])
async def ai_chat_stream_start(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Start a local chat whose tokens are revealed through GET /v1/ai/chat/stream/{job} -> {job}."""
    _perm(request, "ai_local")
    model = str(body.get("model") or "")[:80]
    agent = bool(body.get("agent"))
    if agent:
        # Agent mode = OpenCode with every tool (shell, files, web search, subagents) on this server: the same
        # trust as "Claude (full)", so a signed-in account needs ai_full; paired manager devices have it.
        _perm(request, "ai_full")
        from routes_opencode import agent_model
        model = await asyncio.to_thread(agent_model, model)
    try:
        if agent or await asyncio.to_thread(_is_cloud_model, model):
            jid = secrets.token_hex(6)
            where = ("OpenCode agent · " + {"gamingpc": "gaming PC", "ollama": "server"}.get(model.split("/", 1)[0], "cloud")
                     if agent else "OpenCode cloud (free)")
            job = {"id": jid, "kind": "chat", "text": "", "reasoning": "", "done": False, "error": "", "model": model,
                   "where": where, "tokens": 0, "stop": threading.Event(),
                   "started": time.time(), "finished": 0.0}
            with localai._stream_lock:
                localai._stream_jobs[jid] = job
                localai._cap_jobs()
            job_journal.save("chat", jid, job)  # the phone keeps polling this id across an agent restart

            job["steps"] = []
            job["activity"] = []
            job["images"] = []
            job["files"] = []
            job["attachments"] = []

            def progress(act: dict[str, Any]) -> None:  # live text, thinking, tools and subagents while it works
                with localai._stream_lock:
                    job["text"] = act["text"]
                    job["reasoning"] = act["reasoning"] if body.get("show_thinking") else ""
                    job["steps"] = act["steps"]
                    if act.get("session"):
                        job["session"] = act["session"]
                    # Pictures/files the agent produced travel with the poll so the phone can show them inline.
                    for field in ("images", "files", "attachments"):
                        job[field] = list(act.get(field) or [])
                    _add_outbox(job)
                    # Ordered parts: each thought and each tool becomes its own message on the phone. Until the
                    # first real part arrives, keep a visible starting card so the agent never looks idle.
                    acts = act.get("activity") or []
                    job["activity"] = acts if acts else [{"kind": "tool", "id": "start", "name": "agent",
                                                          "title": "Starting the agent…", "status": "running",
                                                          "model": model}]
                    if time.time() - float(job.get("_jsave") or 0) > 3:
                        job["_jsave"] = time.time()
                        job_journal.save("chat", jid, job)

            def worker() -> None:
                try:
                    from routes_opencode import cloud_chat
                    # Publish a visible step before the first (blocking) call to OpenCode, so the phone shows
                    # something as soon as the agent starts instead of an empty bubble until it finishes.
                    progress({"text": "", "reasoning": "", "steps": [], "activity": []})
                    msgs = _chat_messages(body)
                    if agent:
                        from routes_opencode import AGENT_PROMPT
                        msgs = [{"role": "system", "content": AGENT_PROMPT + " " + ai_outbox.PROMPT}] + msgs
                    r = cloud_chat(msgs, model, timeout=1800.0 if agent else 300.0, progress=progress, stop=job["stop"])
                    with localai._stream_lock:
                        job["text"] = r["text"] or job["text"]
                        job["steps"] = r.get("steps") or job["steps"]
                        if r.get("activity"):
                            job["activity"] = r["activity"]
                        for field in ("images", "files", "attachments"):
                            if r.get(field):
                                job[field] = list(r[field])
                        # [[send: /path]] lines in the answer become files; the lines themselves are hidden
                        job["text"], _sent, _bad = ai_outbox.extract_sends(job["text"])
                        if _bad:
                            job["text"] += "\n\n(Could not send: " + "; ".join(_bad)[:300] + ")"
                        _add_outbox(job)
                        if body.get("show_thinking"):
                            job["reasoning"] = r.get("reasoning") or job["reasoning"]
                        job["error"] = "" if job["stop"].is_set() else r["error"]
                        job["where"] = where if agent else r["where"]
                        job["done"] = True
                        job["finished"] = time.time()
                    job_journal.save("chat", jid, job)
                except Exception as e:  # noqa: BLE001 - show the error in the poll result
                    with localai._stream_lock:
                        job["error"] = str(e)[:200]
                        job["done"] = True
                        job["finished"] = time.time()
                    job_journal.save("chat", jid, job)

            threading.Thread(target=worker, name=f"ai-cloud-{jid}", daemon=True).start()
            return {"job": jid}
        jid = await asyncio.to_thread(ai.chat_stream_start, "ai_chat", _chat_messages(body),
                                      int(body.get("max_tokens") or 1500), 90, model,
                                      bool(body.get("show_thinking")))
        return {"job": jid}
    except Exception as e:  # noqa: BLE001
        raise _wrap(e) from None


@app.get("/v1/ai/chat/stream/{jid}", dependencies=[Depends(auth)])
async def ai_chat_stream_poll(request: Request, jid: str) -> Any:  # noqa: ANN401
    """{text, reasoning, done, model, where, error} - text and reasoning grow as the model produces tokens."""
    _perm(request, "ai_local")
    view = localai.stream_view(jid)
    if view is None:
        raise HTTPException(404, "no such chat stream")
    with localai._stream_lock:
        job = localai._stream_jobs.get(jid)
        if job:
            for field in ("images", "files", "attachments"):
                view[field] = list(job.get(field) or [])
    return view


@app.post("/v1/ai/chat/stream/{jid}/stop", dependencies=[Depends(auth)])
async def ai_chat_stream_stop(request: Request, jid: str) -> Any:  # noqa: ANN401
    """Stop early, keeping whatever the model had already said."""
    _perm(request, "ai_local")
    if not localai.stream_stop(jid):
        raise HTTPException(404, "no such chat stream")
    return {"ok": True}
