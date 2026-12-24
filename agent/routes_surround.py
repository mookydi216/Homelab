"""Surround sound from the phone (owner request, 2026-11-21).

The phone drives a 3-D room of speakers (known positions/distance), objects, and an auto-calibration you perform
by walking around with the phone microphone (it plays a chirp through a speaker, records it, and measures arrival
time + level). Music is sent to MORE THAN ONE output at once - a Google Home / Chromecast *and* a connected
Bluetooth speaker - so sound no longer comes from just one side.

  GET  /v1/surround                         full state (room, speakers, objects, metrics, dsp, devices, history)
  GET/POST /v1/surround/settings            live [surround] config
  POST /v1/surround/layout {layout}         seed speaker positions from a named layout
  POST /v1/surround/speaker {id?,role,position,enabled?,label?}   add / move / toggle / remove a speaker
  POST /v1/surround/room {width,depth,height,listener,facing}     room size + listening position
  POST /v1/surround/object {id?,position,size,absorption,label?}  add / move / remove a room object
  POST /v1/surround/calibrate {measurements} apply phone-mic measurements -> corrections
  POST /v1/surround/calibrate/clear         clear measurements
  GET  /v1/surround/plan                    distance/delay/gain per speaker + the ffmpeg DSP filter
  GET  /v1/surround/devices                 real Jellyfin audio devices + server audio outputs + capabilities
  POST /v1/surround/play {item,title?,devices?}  play one Jellyfin song on many devices at once
  POST /v1/surround/control {command,value?,device?}  Pause|Resume|Stop|Volume|Mute|Next|Previous on all/one
  POST /v1/surround/off                     stop everywhere and clear now-playing
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from fastapi import Depends, HTTPException

import jsonfile
import routes_jellyfin
import routes_status
import surround_link as link
from server_app import CFG, CONFIG_PATH, app, manager_auth
from smart import integrations

STATE = CONFIG_PATH.parent / "surround.json"
_st: dict[str, Any] = jsonfile.load(STATE, {}) or {}
_st.setdefault("now_playing", {})
_st.setdefault("history", [])

SETTABLE = ("layout", "room", "speakers", "objects", "measurements", "calibrated", "volume", "auto_gain", "auto_delay")


class SurroundError(HTTPException):
    def __init__(self, detail: str) -> None:
        super().__init__(400, detail)


def _save() -> None:
    try:
        jsonfile.save(STATE, _st, indent=1)
    except OSError:
        pass


def _decode(key: str, value: Any, default: Any) -> Any:  # noqa: ANN401
    """App audit 2026-11-29: _persist() writes lists/dicts into config.toml as JSON text and booleans as
    "True"/"False", so after an agent restart `speakers` came back as a string and /v1/surround answered 500
    ('str' object has no attribute 'get'). Decode them back to what the page expects."""
    if isinstance(value, str) and isinstance(default, (list, dict)):
        try:
            got = json.loads(value)
            return got if isinstance(got, type(default)) else default
        except ValueError:
            return default
    if isinstance(value, str) and isinstance(default, bool):
        return value.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(value, str) and isinstance(default, (int, float)) and not isinstance(default, bool):
        try:
            return type(default)(float(value))
        except ValueError:
            return default
    return value


def _cfg_state() -> dict[str, Any]:
    """Live config, kept in sync with the in-memory edits this page makes."""
    st = link.default_state()
    cfg = CFG.get("surround") or {}
    for k in SETTABLE:
        if k in cfg:
            st[k] = _decode(k, cfg[k], st.get(k))
    return st


def _persist(table_key: str, value: Any) -> None:
    from server_config import set_config_table_value
    set_config_table_value("surround", table_key, json.dumps(value) if isinstance(value, (dict, list)) else str(value))
    CFG.setdefault("surround", {})[table_key] = value


def _metrics_and_plan(st: dict[str, Any]) -> dict[str, Any]:
    listener = st["room"].get("listener", [0, 0, 1.2]) if isinstance(st.get("room"), dict) else [0, 0, 1.2]
    metrics = link.speaker_metrics(listener, st.get("speakers") or [], st.get("objects") or [])
    plan = link.dsp_filter(metrics)
    return {"metrics": metrics, "plan": plan}


def _devices() -> tuple[list[dict[str, Any]], bool]:
    """Real Jellyfin client sessions that can render audio (Google Home shows up as Chromecast)."""
    if not integrations.get("jellyfin"):
        return [], False
    try:
        all_devs = routes_jellyfin.client().devices()
    except Exception:  # noqa: BLE001
        return [], True
    audio = [d for d in all_devs if d.get("id")]
    for d in audio:
        label = f"{d.get('name', '')} {d.get('client', '')}".lower()
        if "cast" in label or "google" in label or "home" in label:
            d["audio_kind"] = "google_home"
        elif any(k in label for k in ("bt", "bluetooth", "speaker", "soundbar", "echo", "sonos")):
            d["audio_kind"] = "speaker"
        else:
            d["audio_kind"] = d.get("kind", "other")
    return audio, True


async def _jf() -> Any:  # noqa: ANN401
    if not integrations.get("jellyfin"):
        raise HTTPException(409, "Jellyfin is not connected yet (Server > Integrations)")
    return routes_jellyfin.client()


async def _on_all(devices: list[str], fn: Any, *a: Any) -> list[dict[str, Any]]:  # noqa: ANN401
    """fn(device, ...) on every device at once; one that does not answer never holds up the others."""
    async def one(did: str) -> dict[str, Any]:
        try:
            await _call(fn, did, *a)
            return {"id": did, "ok": True}
        except HTTPException as e:
            return {"id": did, "ok": False, "error": str(e.detail)[:120]}
    return list(await asyncio.gather(*(one(d) for d in devices)))


async def _call(fn: Any, *a: Any, **kw: Any) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except HTTPException:
        raise
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e)) from None
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "Jellyfin: " + str(e)[:160]) from None


@app.get("/v1/surround", dependencies=[Depends(manager_auth)])
async def surround_state() -> Any:  # noqa: ANN401
    st = _cfg_state()
    (devs, jf), caps = await asyncio.gather(asyncio.to_thread(_devices), asyncio.to_thread(link.capabilities))
    return {
        **st,
        **_metrics_and_plan(st),
        "devices": devs, "jellyfin": jf,
        "capabilities": caps,
        "now_playing": _st["now_playing"], "history": _st["history"][:20],
        "layouts": list(link.LAYOUTS),
        "hint": ("Music plays on every device you tick. Google Home/Chromecast and a Bluetooth speaker can both "
                 "receive the same song at once. Per-speaker delay/gain is a plan until a multichannel DAC drives each speaker."),
    }


@app.get("/v1/surround/settings", dependencies=[Depends(manager_auth)])
async def surround_settings() -> Any:  # noqa: ANN401
    return _cfg_state()


@app.post("/v1/surround/settings", dependencies=[Depends(manager_auth)])
async def surround_settings_save(body: dict[str, Any]) -> Any:  # noqa: ANN401
    for k, v in body.items():
        if k in SETTABLE:
            _persist(k, v)
    return _cfg_state()


@app.post("/v1/surround/layout", dependencies=[Depends(manager_auth)])
async def surround_layout(body: dict[str, Any]) -> Any:  # noqa: ANN401
    layout = str(body.get("layout") or "")
    try:
        speakers = link.layout_positions(layout, _num(body.get("radius"), 2.2), _num(body.get("height"), 1.1))
    except link.SurroundError as e:
        raise SurroundError(str(e)) from None
    _persist("layout", layout)
    _persist("speakers", speakers)
    st = _cfg_state()
    return {"layout": layout, "speakers": speakers, **_metrics_and_plan(st)}


def _num(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


@app.post("/v1/surround/speaker", dependencies=[Depends(manager_auth)])
async def surround_speaker(body: dict[str, Any]) -> Any:  # noqa: ANN401
    st = _cfg_state()
    speakers = list(st.get("speakers") or [])
    sid = str(body.get("id") or "").strip()
    action = str(body.get("action") or "save").lower()
    item: dict[str, Any] | None = None
    if action == "remove":
        speakers = [s for s in speakers if s.get("id") != sid]
    else:
        role = str(body.get("role") or "").upper()
        role = next((r for r in link.ROLE_INFO if r.upper() == role), role)      # "Lh" and "Rh" are not all capitals
        if not sid:
            sid = role.lower() or f"sp{len(speakers) + 1}"
        pos = body.get("position")
        item = next((s for s in speakers if s.get("id") == sid), None)
        if item is None:
            if not pos:
                raise SurroundError("position is required for a new speaker (x,y,z in metres)")
            item = {"id": sid, "role": role, "label": body.get("label") or link.ROLE_INFO.get(role, {}).get("label", sid)}
            speakers.append(item)
        if pos is not None:
            item["position"] = [round(_num(p), 3) for p in link.vec(pos)]
        if role:
            item["role"] = role
        if "label" in body:
            item["label"] = str(body["label"])[:80]
        if "enabled" in body:
            item["enabled"] = bool(body["enabled"])
    for s in speakers:
        s["_order"] = link.ROLE_INFO.get(s.get("role", ""), {}).get("order", 99)
    speakers.sort(key=lambda s: s.get("_order", 99))
    for s in speakers:
        s.pop("_order", None)
    _persist("speakers", speakers)
    st = _cfg_state()
    return {"speakers": speakers, **_metrics_and_plan(st)}


@app.post("/v1/surround/room", dependencies=[Depends(manager_auth)])
async def surround_room(body: dict[str, Any]) -> Any:  # noqa: ANN401
    room = dict(_cfg_state().get("room") or {})
    for k in ("width", "depth", "height", "listener", "facing"):
        if k in body:
            room[k] = body[k]
    _persist("room", room)
    st = _cfg_state()
    return {"room": room, **_metrics_and_plan(st)}


@app.post("/v1/surround/object", dependencies=[Depends(manager_auth)])
async def surround_object(body: dict[str, Any]) -> Any:  # noqa: ANN401
    st = _cfg_state()
    objects = list(st.get("objects") or [])
    oid = str(body.get("id") or "").strip()
    if str(body.get("action") or "").lower() == "remove":
        objects = [o for o in objects if o.get("id") != oid]
    else:
        if not body.get("position"):
            raise SurroundError("object needs a position")
        item = next((o for o in objects if o.get("id") == oid), None)
        if item is None:
            oid = oid or f"obj{len(objects) + 1}"
            item = {"id": oid}
            objects.append(item)
        item.update({"id": oid, "label": str(body.get("label") or item.get("label") or "Object")[:80],
                     "position": [round(_num(p), 3) for p in link.vec(body.get("position"))],
                     "size": [round(abs(_num(p)), 3) for p in link.vec(body.get("size"))],
                     "absorption": round(max(0, min(24, _num(body.get("absorption")))), 1)})
    _persist("objects", objects)
    st = _cfg_state()
    return {"objects": objects, **_metrics_and_plan(st)}


@app.post("/v1/surround/calibrate", dependencies=[Depends(manager_auth)])
async def surround_calibrate(body: dict[str, Any]) -> Any:  # noqa: ANN401
    st = _cfg_state()
    measurements = list(body.get("measurements") or [])
    if not measurements and body.get("speaker"):
        measurements = [body]
    result = link.fit_from_measurements(measurements, st["room"].get("listener", [0, 0, 1.2]), st.get("speakers") or [])
    _persist("measurements", result["measurements"])
    _persist("calibrated", True)
    await routes_status.hub.bump(True)
    return {"ok": True, "count": result["count"], "metrics": result["metrics"],
            "plan": link.dsp_filter(result["metrics"]), "hint": result["hint"]}


@app.post("/v1/surround/calibrate/clear", dependencies=[Depends(manager_auth)])
async def surround_calibrate_clear() -> Any:  # noqa: ANN401
    _persist("measurements", [])
    _persist("calibrated", False)
    st = _cfg_state()
    return {"ok": True, **_metrics_and_plan(st)}


@app.get("/v1/surround/plan", dependencies=[Depends(manager_auth)])
async def surround_plan() -> Any:  # noqa: ANN401
    return _metrics_and_plan(_cfg_state())


@app.get("/v1/surround/devices", dependencies=[Depends(manager_auth)])
async def surround_devices() -> Any:  # noqa: ANN401
    devs, jf = await asyncio.to_thread(_devices)
    return {"devices": devs, "jellyfin": jf, "capabilities": await asyncio.to_thread(link.capabilities)}


@app.post("/v1/surround/play", dependencies=[Depends(manager_auth)])
async def surround_play(body: dict[str, Any]) -> Any:  # noqa: ANN401
    jf = await _jf()
    item = str(body.get("item") or "").strip()
    if not item:
        raise SurroundError("pick a song first")
    chosen = [str(x) for x in (body.get("devices") or []) if x]
    if not chosen:
        # default: every real audio device, so sound comes from more than one side
        devs, _ = await asyncio.to_thread(_devices)
        chosen = [d["id"] for d in devs]
    if not chosen:
        raise SurroundError("no audio device is online - open Jellyfin on the Google Home / speaker once")
    played = await _on_all(chosen, jf.play_on, item, int(body.get("start_s") or 0))      # together, so they start together
    _st["now_playing"] = {"item": item, "title": str(body.get("title") or "")[:120],
                          "devices": chosen, "results": played, "at": time.time()}
    _st["history"] = ([_st["now_playing"]] + _st["history"])[:20]
    _save()
    await routes_status.hub.bump(True)
    return {"showing": _st["now_playing"], "played": played,
            "hint": "The same song is sent to every chosen device. Google Home + Bluetooth together widen the sound."}


@app.post("/v1/surround/control", dependencies=[Depends(manager_auth)])
async def surround_control(body: dict[str, Any]) -> Any:  # noqa: ANN401
    jf = await _jf()
    cmd = str(body.get("command") or "")
    mapping = {"resume": "Unpause", "pause": "Pause", "stop": "Stop", "next": "NextTrack",
               "previous": "PreviousTrack", "mute": "Mute", "unmute": "Unmute"}
    cmd = mapping.get(cmd.lower(), cmd)
    did = str(body.get("device") or "")
    if cmd.lower() == "volume":
        what = (jf.set_volume, int(50 if body.get("value") in (None, "") else body["value"]))
    else:
        what = (jf.command, cmd)
    if did:
        await _call(what[0], did, what[1])
        results = [{"id": did, "ok": True}]
    else:
        results = await _on_all([str(d["id"]) for d in (await asyncio.to_thread(_devices))[0]], *what)
    await routes_status.hub.bump(True)
    return {"results": results}


@app.post("/v1/surround/off", dependencies=[Depends(manager_auth)])
async def surround_off() -> Any:  # noqa: ANN401
    devs, _ = await asyncio.to_thread(_devices)
    if integrations.get("jellyfin"):
        await _on_all([d["id"] for d in devs], routes_jellyfin.client().command, "Stop")
    _st["now_playing"] = {}
    _save()
    await routes_status.hub.bump(True)
    return {"ok": True}
