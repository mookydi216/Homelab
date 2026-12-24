"""TV / HDMI control from the phone (owner request, 2026-11-20).

One page drives what is on the living-room screen: a game stream (Gaming PC wake -> Sunshine -> Moonlight on the
TV), the computer's desktop (the existing screen server / VNC ticket), or a film / music item sent to a Jellyfin
client on the TV or console. The phone can then pause, resume, stop and change volume on that device.

The server is wired directly to the TV, so tv_link.py adds the physical side: HDMI **and** DisplayPort outputs,
HDMI-CEC (TV power / standby / input switching / volume), and DDC/CI input changes for DP displays. The page never
pretends hardware is there - `GET /v1/tv` reports the real link state and which Jellyfin devices are online.

  GET  /v1/tv                         {settings, showing, devices, jellyfin, sources, gaming_pc, history, link}
  GET/POST /v1/tv/settings            live [tv] config
  GET  /v1/tv/devices                 Jellyfin sessions: [{id, name, client, kind: tv|console|other, playing, ...}]
  GET  /v1/tv/link                    HDMI / DisplayPort ports, OS display detection, CEC adapter + ddcutil status
  POST /v1/tv/link/scan               re-detect the displays attached to the server
  POST /v1/tv/link/select {output}    hdmi1 | hdmi2 | dp1 … ; CEC wakes the TV and switches its HDMI input
  POST /v1/tv/cec {command, text?}    on | standby | active_source | volume_up | volume_down | mute | osd
  POST /v1/tv/show {source, item?, device?, title?, start_s?}   source = game|desktop|movie|music
  POST /v1/tv/control {command, device?, value?, source?}       Pause|Unpause|Stop|VolumeUp|VolumeDown|Mute|Seek
  POST /v1/tv/off                     stop playback / the game stream and clear the screen state
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import Depends, HTTPException, Request

import jsonfile
import routes_gamingpc
import routes_jellyfin
import routes_status
import screen as screen_mod
import server_app
import tv_link
import tv_stick
from host_monitor import sunshine
from routes_screen import PC_PORT
from server_app import CFG, CONFIG_PATH, app, auth, manager_auth, screen_tickets
from smart import integrations

STATE = CONFIG_PATH.parent / "tv.json"
_st: dict[str, Any] = jsonfile.load(STATE, {}) or {}
_st.setdefault("showing", {})     # {source, title, device, device_name, at, hint}
_st.setdefault("history", [])     # last 20 things put on the screen
DEFAULTS: dict[str, Any] = {
    "enabled": True, "hdmi_output": "TV (HDMI 1)", "console_name": "Console",
    "console_connection": "bluetooth",   # bluetooth | cable | none - how the console gets its music
    "console_device": "",                # Jellyfin session id of the console (filled in from Devices)
    "tv_device": "",                     # Jellyfin session id of the TV
    "auto_wake": True, "launch_moonlight": True,
    # Physical link: the server is connected straight to the TV. HDMI carries CEC; DisplayPort does not.
    "output": "hdmi1", "hdmi_ports": 2, "dp_ports": 1, "cec_enabled": True, "cec_client": "",
}


class TvError(HTTPException):
    """A friendly 400 for the phone, raised from the shared helpers below."""

    def __init__(self, detail: str) -> None:
        super().__init__(400, detail)


def settings() -> dict[str, Any]:
    cfg = CFG.get("tv") or {}
    out = {k: cfg.get(k, v) for k, v in DEFAULTS.items()}
    out["enabled"] = out["enabled"] is not False
    out["auto_wake"] = out["auto_wake"] is not False
    out["launch_moonlight"] = out["launch_moonlight"] is not False
    out["gaming_pc_host"] = str((CFG.get("gaming_pc") or {}).get("host") or "")
    return out


def _save() -> None:
    jsonfile.save(STATE, _st)


def _remember(showing: dict[str, Any]) -> dict[str, Any]:
    showing = {**showing, "at": int(time.time())}
    _st["showing"] = showing
    _st["history"] = ([showing] + [h for h in _st["history"] if h.get("source") != showing.get("source")])[:20]
    _save()
    return showing


def _devices() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:   # 2026-11-23: the Homelab TV stick (tools/tvstick) is a device of its own, first in the list
        row = tv_stick.device_row()
        if row:
            out.append(row)
    except Exception:  # noqa: BLE001
        pass
    if not integrations.get("jellyfin"):
        return out
    try:
        return out + routes_jellyfin.client().devices()
    except Exception:  # noqa: BLE001 - an offline Jellyfin must not break the whole TV page
        return out


async def _device(body: dict[str, Any], s: dict[str, Any], *, for_music: bool = False) -> tuple[str, str]:
    did = str(body.get("device") or "").strip()
    if not did:
        did = str(s.get("console_device") if for_music else s.get("tv_device") or "")
    if not did:
        raise TvError("pick the TV or console first (Devices on this page)")
    name = next((d["name"] for d in await asyncio.to_thread(_devices) if d["id"] == did), "that device")
    return did, name


async def _jf() -> Any:  # noqa: ANN401
    if not integrations.get("jellyfin"):
        raise HTTPException(409, "Jellyfin is not connected yet (Server > Integrations)")
    return routes_jellyfin.client()


async def _jf_call(fn: Any, *a: Any, **kw: Any) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e)) from None
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "Jellyfin: " + str(e)[:160]) from None


@app.get("/v1/tv", dependencies=[Depends(manager_auth)])
async def tv_state() -> Any:  # noqa: ANN401
    s = settings()

    async def gaming() -> Any:  # noqa: ANN401
        try:
            return await routes_gamingpc.gamingpc_status(0)
        except Exception:  # noqa: BLE001
            return {}
    gpc, link, devices, desktop = await asyncio.gather(
        gaming(), asyncio.to_thread(tv_link.link_state), asyncio.to_thread(_devices), asyncio.to_thread(screen_mod.port_open, PC_PORT))
    return {
        "settings": s, "showing": _st["showing"], "history": _st["history"][:20],
        "link": link, "devices": devices, "jellyfin": bool(integrations.get("jellyfin")),
        "sources": {
            "game": {"ready": bool(gpc), "hint": "Wakes the gaming PC, starts Sunshine, then Moonlight on the TV"},
            "desktop": {"ready": desktop, "hint": "Streams this computer's desktop to the TV browser / phone"},
            "movie": {"ready": bool(integrations.get("jellyfin")), "hint": "Plays a Jellyfin film on the TV device"},
            "music": {"ready": bool(integrations.get("jellyfin")), "hint": "Plays Jellyfin music on the console (Bluetooth or cable)"},
        },
        "gaming_pc": gpc,
    }


@app.get("/v1/tv/settings", dependencies=[Depends(manager_auth)])
async def tv_settings() -> Any:  # noqa: ANN401
    return settings()


@app.post("/v1/tv/settings", dependencies=[Depends(manager_auth)])
async def tv_settings_save(body: dict[str, Any]) -> Any:  # noqa: ANN401
    from server_config import set_config_table_value
    mapped = {k: body[k] for k in DEFAULTS if k in body}
    conn = str(mapped.get("console_connection", "")).lower()
    if conn and conn not in ("bluetooth", "cable", "none"):
        raise HTTPException(400, "console connection must be bluetooth, cable or none")
    if "output" in mapped:
        try:
            mapped["output"] = tv_link.normalize(mapped["output"])
        except tv_link.TvLinkError as e:
            raise HTTPException(400, str(e)) from None
    for k in ("hdmi_ports", "dp_ports"):
        if k in mapped:
            try:
                mapped[k] = int(mapped[k])
            except (TypeError, ValueError):
                raise HTTPException(400, f"{k} must be a number") from None
    if "cec_enabled" in mapped:
        mapped["cec_enabled"] = bool(mapped["cec_enabled"])
    for k, v in mapped.items():
        set_config_table_value("tv", k, v)
        CFG.setdefault("tv", {})[k] = v
    return settings()


@app.get("/v1/tv/devices", dependencies=[Depends(manager_auth)])
async def tv_devices() -> Any:  # noqa: ANN401
    return {"devices": await asyncio.to_thread(_devices)}


@app.get("/v1/tv/link", dependencies=[Depends(manager_auth)])
async def tv_link_state() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(tv_link.link_state)


@app.post("/v1/tv/link/scan", dependencies=[Depends(manager_auth)])
async def tv_link_scan() -> Any:  # noqa: ANN401
    return {"detected": await asyncio.to_thread(tv_link.detect)}


@app.post("/v1/tv/link/select", dependencies=[Depends(manager_auth)])
async def tv_link_select(body: dict[str, Any]) -> Any:  # noqa: ANN401
    from server_config import set_config_table_value
    cec = body.get("cec") if "cec" in body else None
    try:
        res = await asyncio.to_thread(tv_link.select, str(body.get("output") or ""), cec=cec)
    except tv_link.TvLinkError as e:
        raise HTTPException(400, str(e)) from None
    set_config_table_value("tv", "output", res["output"])
    CFG.setdefault("tv", {})["output"] = res["output"]
    await routes_status.hub.bump(True)
    return res


@app.post("/v1/tv/cec", dependencies=[Depends(manager_auth)])
async def tv_cec(body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(tv_link.cec_command,
                                       str(body.get("command") or ""), str(body.get("text") or ""))
    except tv_link.TvLinkError as e:
        raise HTTPException(400, str(e)) from None


@app.post("/v1/tv/show", dependencies=[Depends(manager_auth)])
async def tv_show(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    s = settings()
    if not s["enabled"]:
        raise HTTPException(409, "TV control is turned off in settings")
    src = str(body.get("source") or "").strip().lower()
    title = str(body.get("title") or "").strip()
    launch: dict[str, Any] = {}
    if src == "game":
        if not s["auto_wake"]:
            raise TvError("turn on auto-wake to start a game stream")
        await routes_gamingpc.gamingpc_play()
        launch = {"app": "moonlight" if s["launch_moonlight"] else "", "host": s["gaming_pc_host"],
                  "hint": "Open Moonlight on the TV and pick the gaming PC. The phone can also open it here."}
        showing = _remember({"source": "game", "title": title or "Game stream", "device": "gaming_pc", "device_name": "Gaming PC",
                             "hint": launch["hint"]})
    elif src == "desktop":
        if not await asyncio.to_thread(screen_mod.port_open, PC_PORT):
            raise HTTPException(409, "The computer's screen server isn't running")
        ticket = screen_tickets.issue("127.0.0.1", PC_PORT)
        launch = {"app": "screen", "ticket": ticket, "url": f"/ui/screen?ticket={ticket}",
                  "password": str((CFG.get("screen") or {}).get("vnc_password", "")),
                  "hint": "Open the screen link in the TV's browser, or view and control it right here on the phone."}
        showing = _remember({"source": "desktop", "title": title or "Computer screen", "device": "pc", "device_name": "This computer",
                             "hint": launch["hint"]})
    elif src in ("movie", "music"):
        jf = await _jf()
        did, name = await _device(body, s, for_music=src == "music")
        item = str(body.get("item") or "").strip()
        if not item:
            raise TvError("pick a film or song first")
        if not title:
            try:
                row = await _jf_call(jf.item, item)
                title = str(row.get("name") or item)
            except Exception:  # noqa: BLE001 - a title lookup is cosmetic
                title = item
        if did == tv_stick.DEVICE_ID:
            await _jf_call(tv_stick.play, item, title, int(body.get("start_s") or 0), src == "music")
        else:
            await _jf_call(jf.play_on, did, item, int(body.get("start_s") or 0))
        showing = _remember({"source": src, "title": title[:120], "device": did, "device_name": name,
                             "item": item, "hint": f"Playing on {name} — control it from this phone."})
    else:
        raise TvError("source must be game, desktop, movie or music")
    # Waking the TV and switching its input only makes sense when the server/PC is the source. Jellyfin films
    # and console music already play on the chosen device, so they don't force an HDMI input change.
    cec: dict[str, Any] | None = None
    if s.get("cec_enabled") and src in ("game", "desktop"):
        try:
            cec = await asyncio.to_thread(tv_link.select, s.get("output") or "hdmi1")
        except Exception:  # noqa: BLE001 - a missing CEC adapter must never stop a stream
            cec = None
    await routes_status.hub.bump(True)
    return {"showing": showing, "launch": launch, "cec": cec}


@app.post("/v1/tv/control", dependencies=[Depends(manager_auth)])
async def tv_control(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    s = settings()
    cmd = str(body.get("command") or "").strip()
    showing = _st["showing"] or {}
    src = str(body.get("source") or showing.get("source") or "")
    did = str(body.get("device") or showing.get("device") or "")
    if cmd.lower() == "stop" and src in ("game", "desktop"):
        try:
            await sunshine.control("stop")
        except Exception:  # noqa: BLE001 - Sunshine may not be installed on the server
            pass
        _st["showing"] = {}
        _save()
        return {"ok": True, "showing": {}}
    if not did or did in ("pc", "gaming_pc"):
        raise TvError("that source has no Jellyfin device to control")
    if did == tv_stick.DEVICE_ID:
        v = body.get("value")
        await _jf_call(tv_stick.control, cmd, v)
        if cmd.lower() == "stop":
            _st["showing"] = {}
            _save()
        return {"ok": True}
    jf = await _jf()
    if cmd.lower() in ("volume", "setvolume"):
        await _jf_call(jf.set_volume, did, int(25 if body.get("value") in (None, "") else body["value"]))
    else:
        # "Unpause" is the Jellyfin name for resume; accept both from the phone.
        await _jf_call(jf.command, did, "Unpause" if cmd.lower() in ("resume", "play") else cmd,
                       {"PositionTicks": int(body.get("value") or 0) * 10_000_000} if cmd.lower() == "seek" else None)
    return {"ok": True}


@app.get("/v1/tv/stick", dependencies=[Depends(manager_auth)])
async def tv_stick_status() -> Any:  # noqa: ANN401
    """The Homelab TV stick: configured (card made), online, what it plays."""
    return await asyncio.to_thread(tv_stick.status)


@app.post("/v1/tv/stick/find", dependencies=[Depends(manager_auth)])
async def tv_stick_find() -> Any:  # noqa: ANN401
    """Look for the stick on the home network (after it was plugged in or got a new address)."""
    try:
        return await asyncio.to_thread(tv_stick.find)
    except ValueError as e:
        raise HTTPException(404, str(e)) from None


@app.post("/v1/tv/off", dependencies=[Depends(manager_auth)])
async def tv_off() -> Any:  # noqa: ANN401
    showing = _st["showing"] or {}
    did, src = str(showing.get("device") or ""), str(showing.get("source") or "")
    if did == tv_stick.DEVICE_ID:
        try:
            await _jf_call(tv_stick.control, "stop")
        except Exception:  # noqa: BLE001 - the stick may be unplugged
            pass
    elif did and src in ("movie", "music") and integrations.get("jellyfin"):
        try:
            await _jf_call(routes_jellyfin.client().command, did, "Stop")
        except Exception:  # noqa: BLE001 - the TV may already be off
            pass
    if src in ("game", "desktop"):
        try:
            await sunshine.control("stop")
        except Exception:  # noqa: BLE001
            pass
    _st["showing"] = {}
    _save()
    return {"ok": True, "showing": {}}


# ----------------------------------------------------------------------------- the TV box (Orange Pi, 2026-12-19)


def _box_only(request: Request) -> None:
    """Only the paired box (its own device key, checked by the Gate) may browse for the TV menu."""
    did = request.headers.get("x-device-id", "")
    if not did or did != tv_stick.load().get("id"):
        raise HTTPException(403, "only the paired TV box can use this")


@app.get("/v1/tv/box/scan", dependencies=[Depends(manager_auth)])
async def tv_box_scan() -> Any:  # noqa: ANN401
    """TV boxes on the home network; `pairing` = new, waiting for the code it showed on its setup page."""
    return {"boxes": await asyncio.to_thread(tv_stick.scan)}


@app.post("/v1/tv/box/pair", dependencies=[Depends(manager_auth)])
async def tv_box_pair(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{url (from scan), code (6 digits)}."""
    remote = await asyncio.to_thread(server_app.tailscale_mod.resolve, str(CFG.get("tailscale_url", "")), server_app.PORT)
    servers = [u for u in (f"http://{tv_stick.my_ip()}:{server_app.PORT}", remote) if u]
    old = str(tv_stick.load().get("id") or "")
    try:
        out = await asyncio.to_thread(tv_stick.pair, str(body.get("url") or ""), str(body.get("code") or ""),
                                      lambda i, n: server_app.device_keys.mint(i, "retro", n), server_app.device_keys.revoke,
                                      servers, server_app.NAME)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    new = str(tv_stick.load().get("id") or "")
    if old and old != new:
        server_app.device_keys.revoke(old)          # one TV box at a time: the replaced one loses its key
    server_app.security.log("tv", f"paired the TV box {out.get('name', '')}", new)
    await routes_status.hub.bump(True)
    return out


@app.get("/v1/tv/box/media", dependencies=[Depends(auth), Depends(_box_only)])
async def tv_box_media(kind: str = "movie", parent: str = "", start: int = 0) -> Any:  # noqa: ANN401
    jf = await _jf()
    if kind == "resume":
        rows = await _jf_call(jf.resume, 40)
        r = {"items": rows, "total": len(rows)}
    elif kind == "children" and parent:
        r = await _jf_call(jf.items, parent, "", "", start, 200, "ParentIndexNumber,IndexNumber,SortName", False, False)
    elif kind in ("movie", "series", "album"):
        r = await _jf_call(jf.items, "", {"movie": "Movie", "series": "Series", "album": "MusicAlbum"}[kind], "", start, 200)
    else:
        raise HTTPException(400, "unknown list")
    base, _ = await _jf_call(tv_stick._jellyfin_base)
    for i in r["items"]:          # Jellyfin serves covers without a key
        i["image_url"] = f"{base}/Items/{i['id']}/Images/Primary?maxWidth=400" if i.get("image") else ""
    return r


@app.get("/v1/tv/box/stream", dependencies=[Depends(auth), Depends(_box_only)])
async def tv_box_stream(item: str, music: int = 0) -> Any:  # noqa: ANN401
    if not item.isalnum() or len(item) > 64:
        raise HTTPException(400, "bad item")
    return {"url": await _jf_call(tv_stick.stream_url, item, bool(music))}
