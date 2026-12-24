"""Home & away (presence.py): the phones say where they are, the agent decides home / away and runs the owner's rules.

  POST   /v1/presence/report {lat?, lon?, acc?, ssid?, name?}   (any paired phone that switched Home & away on)
            -> {state, since, device_state, event, device_event, why, recheck_s, sync_now}
            The agent adds "came over the home LAN" itself. recheck_s > 0: a change waits for a second reading - send
            one again after that many seconds. sync_now: this phone just arrived and the full-speed rule is on - start
            the photo sync now.
  GET    /v1/presence                       {home, state, since, armed, devices, rules, history, hass, ring, gaming_pc}
  POST   /v1/presence/home {lat?, lon?, radius_m?, ssids?, add_ssid?}    set the home point / radius / home Wi-Fi names
  DELETE /v1/presence/home                  forget it
  POST   /v1/presence/rules/{rid} {on?, entities?, after_sunset?}
  POST   /v1/presence/arm {on}              arm / disarm by hand (arriving home always disarms)
  POST   /v1/presence/run/{arrive|leave}    run that event's rules now (to try them)
  DELETE /v1/presence/devices/{device_id}   stop counting a phone
Everything but /report is for manager devices. Alerts while armed: "Armed: motion at <cam> (HH:MM)", id "armed:<event>".

The gaming PC: when routes_gamingpc (gaming_pc.py) is loaded and the PC's helper is set up, the leave rule asks it to sleep
(skipped when the PC is already off or busy making subtitles); without it the rule is skipped with "no gaming PC set up".
"""

from __future__ import annotations

import asyncio
import importlib
import ipaddress
import threading
import time
from typing import Any

from fastapi import Depends, HTTPException, Request

import homeassistant as ha
import presence as presence_mod
from server_app import ALERT_SOURCES, CONFIG_PATH, app, auth, manager_auth, seen
from smart import integrations

presence = presence_mod.Presence(CONFIG_PATH.parent / "presence.json")
HISTORY_PREFIX = {"arrive": "On arrival", "leave": "On leaving"}


# --------------------------------------------------------------------------- the pieces the rules drive

def _hass() -> dict[str, Any] | None:
    return integrations.get("hass")


def _ring() -> Any:  # noqa: ANN401
    try:
        return importlib.import_module("routes_ringcam").cams
    except Exception:  # noqa: BLE001 - no MQTT / ring-mqtt on this server
        return None


def gaming_pc() -> Any:  # noqa: ANN401
    """The gaming PC (routes_gamingpc.pc, gaming_pc.GamingPC) once its helper is paired, else None."""
    try:
        m = importlib.import_module("routes_gamingpc")
    except Exception:  # noqa: BLE001 - that feature is not on this server
        return None
    pc = getattr(m, "pc", None)
    return pc if pc is not None and (pc.cfg.get("token") or pc.cfg.get("host")) else None


def _gaming_pc_sleep() -> tuple[bool | None, str]:
    pc = gaming_pc()
    if pc is None:
        return None, "no gaming PC set up in the agent"
    if not pc.online():
        return None, "the gaming PC is already off"
    subs = getattr(importlib.import_module("routes_gamingpc"), "autosubs", None)
    if getattr(subs, "running", None) is not None:
        return None, "the gaming PC is busy making subtitles - left on"
    pc.sleep("left home")
    return True, "asked the gaming PC to sleep"


def _lights(c: dict[str, Any], wanted: list[str]) -> list[str]:
    if wanted:
        return wanted
    return [str(s["entity_id"]) for s in ha.states(c) if str(s["entity_id"]).startswith("light.")]


def _dark(c: dict[str, Any]) -> bool:
    try:
        sun = ha.state(c, "sun.sun")
        if sun.get("state") in ("below_horizon", "above_horizon"):
            return sun["state"] == "below_horizon"
    except ha.HAError:
        pass
    h = presence.home
    if "lat" in h:
        return presence_mod.is_dark(h["lat"], h["lon"])
    hour = time.localtime().tm_hour
    return hour >= 18 or hour < 7


def _backups_now() -> str:
    from server_app import backup_runner
    started = []
    soon = time.time() + 6 * 3600
    for p in backup_runner.plans.public():
        nxt = p.get("next")
        if nxt is not None and nxt <= soon and backup_runner.start(p["id"]):
            started.append(p["name"])
    return ("started backup " + ", ".join(started)) if started else "no backup due today"


def run_action(rule: dict[str, Any], event: str) -> tuple[bool | None, str]:
    """Do what one rule says. (ok, text); ok None = skipped (nothing to do / condition not met)."""
    what = rule["what"]
    if what in ("lights_on", "lights_off"):
        c = _hass()
        if not c:
            return None, "Home Assistant is not connected"
        if what == "lights_on" and rule.get("after_sunset") and not _dark(c):
            return None, "it is still daylight"
        ids = _lights(c, rule.get("entities") or [])
        if not ids:
            return None, "no lights in Home Assistant"
        ha.call(c, "light", "turn_on" if what == "lights_on" else "turn_off", {"entity_id": ids})
        return True, f"{len(ids)} light{'s' if len(ids) != 1 else ''} {'on' if what == 'lights_on' else 'off'}"
    if what in ("ring_mute", "ring_on"):
        cams = _ring()
        if cams is None:
            return None, "Ring is not set up"
        cams.update_settings({"motion_alerts": what == "ring_on"})
        return True, "motion alerts " + ("on" if what == "ring_on" else "muted")
    if what == "full_speed":
        return True, _backups_now()
    if what == "gaming_pc_sleep":
        return _gaming_pc_sleep()
    if what == "arm":
        presence.set_armed(True, "left home")
        return True, "armed"
    return None, f"unknown action {what}"


def run_rules(event: str) -> list[dict[str, Any]]:
    out = []
    if event == "arrive" and presence.armed["on"]:
        presence.set_armed(False, "arrived home")
    for r in presence.rules(event):
        if not r["on"]:
            continue
        try:
            ok, text = run_action(r, event)
        except Exception as e:  # noqa: BLE001 - one failing rule must not stop the others
            ok, text = False, str(e)[:150] or type(e).__name__
        presence.log("rule", f"{HISTORY_PREFIX.get(event, event)}: {r['title']} - {text}", ok=ok)
        out.append({"id": r["id"], "ok": ok, "text": text})
    return out


def _fire(event: str) -> None:
    threading.Thread(target=run_rules, args=(event,), daemon=True, name=f"presence-{event}").start()


# --------------------------------------------------------------------------- armed alerts

def armed_alerts() -> list[dict[str, str]]:
    a = presence.armed
    if not a["on"]:
        return []
    out = []
    cams = _ring()
    if cams is not None:
        for e in cams.recent(20):
            if e["t"] >= a["since"] and time.time() - e["t"] < 3600:
                what = "doorbell" if e["kind"] == "ding" else "motion"
                out.append({"id": f"armed:{e['id']}", "x": f"Armed: {what} at {e['name']} ({time.strftime('%H:%M', time.localtime(e['t']))})"})
    try:
        from host_monitor import network
        for mac, info in list(network.known.items()):
            if info.get("first", 0) >= a["since"]:
                out.append({"id": f"armed:net:{mac}", "x": f"Armed: a new device joined the network: {info.get('n') or info.get('ip', '')} ({mac})"})
    except Exception:  # noqa: BLE001
        pass
    return out[:10]


ALERT_SOURCES.append(armed_alerts)


# --------------------------------------------------------------------------- routes

def _on_home_lan(request: Request) -> bool:
    d = seen.devices.get(request.headers.get("x-device-id", ""), {})
    if d.get("via") != "wifi":
        return False
    try:
        ip = ipaddress.ip_address(str(d.get("ip", "")))
    except ValueError:
        return False
    return ip.is_private and not ip.is_loopback and ip not in ipaddress.ip_network("100.64.0.0/10")


@app.post("/v1/presence/report", dependencies=[Depends(auth)])
async def presence_report(request: Request) -> Any:  # noqa: ANN401
    if request.headers.get("x-profile-session"):
        raise HTTPException(403, "home & away is for the server's own phones")
    did = request.headers.get("x-device-id", "")
    if not did:
        raise HTTPException(400, "no device id")
    b = await request.json()
    if not isinstance(b, dict):
        raise HTTPException(400, "send a JSON object")
    reading = {k: b.get(k) for k in ("lat", "lon", "acc", "ssid")}
    reading["lan"] = _on_home_lan(request)
    out = presence.report(did, reading, name=str(b.get("name", "")))
    if out["event"] in ("arrive", "leave"):
        _fire(out["event"])
    full = next((r for r in presence.rules("arrive") if r["what"] == "full_speed"), {})
    out["sync_now"] = out["device_event"] == "home" and bool(full.get("on")) and out["event"] != "learned"
    return out


@app.get("/v1/presence", dependencies=[Depends(manager_auth)])
async def presence_view() -> Any:  # noqa: ANN401
    v = presence.view()
    v.update(hass=_hass() is not None, ring=_ring() is not None, gaming_pc=gaming_pc() is not None)
    return v


@app.post("/v1/presence/home", dependencies=[Depends(manager_auth)])
async def presence_home(body: dict[str, Any]) -> Any:  # noqa: ANN401
    ssids = body.get("ssids")
    if ssids is not None and not isinstance(ssids, list):
        raise HTTPException(400, "ssids is a list of Wi-Fi names")
    try:
        return presence.set_home(body.get("lat"), body.get("lon"), body.get("radius_m"), ssids, body.get("add_ssid"))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.delete("/v1/presence/home", dependencies=[Depends(manager_auth)])
async def presence_home_clear() -> Any:  # noqa: ANN401
    presence.clear_home()
    return {"ok": True}


@app.post("/v1/presence/rules/{rid}", dependencies=[Depends(manager_auth)])
async def presence_rule(rid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        return presence.update_rule(rid, body)
    except KeyError:
        raise HTTPException(404, "no such rule") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.post("/v1/presence/arm", dependencies=[Depends(manager_auth)])
async def presence_arm(body: dict[str, Any]) -> Any:  # noqa: ANN401
    return presence.set_armed(bool(body.get("on")), "by hand")


@app.post("/v1/presence/run/{event}", dependencies=[Depends(manager_auth)])
async def presence_run(event: str) -> Any:  # noqa: ANN401
    if event not in ("arrive", "leave"):
        raise HTTPException(400, "arrive or leave")
    presence.log(event, f"Tried the {'arrival' if event == 'arrive' else 'leaving'} rules by hand")
    return {"results": await asyncio.to_thread(run_rules, event)}


@app.delete("/v1/presence/devices/{device_id}", dependencies=[Depends(manager_auth)])
async def presence_forget(device_id: str) -> Any:  # noqa: ANN401
    return {"ok": presence.forget_device(device_id)}
