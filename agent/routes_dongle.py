"""LilyGO T-Dongle-C5 (2026-11-22). The server talks TO the dongle (its own little web API on the home network,
protected by a key), like it talks to the gaming PC's helper - nothing on this server is opened for the dongle.
The dongle only has power while it is plugged into USB, so it is often simply offline.

  GET  /v1/dongle                     {found, online, ip, status, key, sync_folder, firmware}
  POST /v1/dongle/find                look for it on the home network (it answers /api/hello)
  POST /v1/dongle/sync                copy ~/Dongle to the SD card's /sync (only new or changed files)
  POST /v1/dongle/command {kind: wol|reboot|update|led, mac?, value?}
  POST /v1/dongle/key                 a new key (sent to the dongle first, while the old one still works)
Background: every minute, if it is plugged in and asked for a sync (long press), the sync runs by itself.
Manager devices only.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import ipaddress
import json
import re
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException

import background
import jsonfile
from server_app import CONFIG_PATH, app, auth, manager_auth

STATE = CONFIG_PATH.parent / "dongle.json"
KEY = CONFIG_PATH.parent / "dongle-key.txt"
SYNC = Path.home() / "Dongle"
FIRMWARE = CONFIG_PATH.parent / "apps" / "dongle-c5.bin"
_state: dict[str, Any] = jsonfile.load(STATE, {}) or {}
_sync = {"running": False, "done": 0, "total": 0, "error": "", "at": 0}


def _save() -> None:
    jsonfile.save(STATE, _state, indent=None)


def _key() -> str:
    if not KEY.exists():
        jsonfile.write(KEY, secrets.token_urlsafe(18))
    return KEY.read_text().strip()


def _call(path: str, method: str = "GET", body: bytes | None = None, timeout: float = 8, key: str | None = None) -> bytes:
    ip = _state.get("ip")
    if not ip:
        raise HTTPException(404, "the dongle has not been found yet - plug it in and tap Find")
    req = urllib.request.Request(f"http://{ip}{path}", data=body, method=method,
                                 headers={"X-Dongle-Token": key or _key(), "Content-Type": "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise HTTPException(502, f"dongle said {e.code}: {e.read()[:120].decode(errors='replace')}") from None
    except OSError as e:
        raise HTTPException(504, f"the dongle is not answering (unplugged?): {e}") from None


def _hello(ip: str) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(f"http://{ip}/api/hello", timeout=0.8) as r:
            j = json.loads(r.read())
            return j if j.get("product") == "homelab-dongle" else None
    except Exception:  # noqa: BLE001
        return None


def _my_lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.1.1", 80))       # UDP: nothing is sent, it only picks the network card
        return s.getsockname()[0]
    finally:
        s.close()


def find() -> str | None:
    """Ask every address of the home network for /api/hello (the dongle answers on port 80)."""
    net = ipaddress.ip_network(_my_lan_ip() + "/24", strict=False)
    if _state.get("ip") and _hello(_state["ip"]):
        return _state["ip"]
    with concurrent.futures.ThreadPoolExecutor(64) as ex:
        for ip, hit in zip(net.hosts(), ex.map(lambda a: _hello(str(a)), net.hosts())):
            if hit:
                _state["ip"] = str(ip)
                _state["fw"] = hit.get("fw")
                _save()
                return str(ip)
    return None


def status() -> dict[str, Any] | None:
    try:
        st = json.loads(_call("/api/status", timeout=3))
        _state["seen"] = int(time.time())
        _state["last"] = st
        _save()
        return st
    except (HTTPException, ValueError):      # not there, or something else answers on its address now
        return None


def sync() -> dict[str, Any]:
    """Only new or changed files go over (size compared); bigger chunks thanks to the dongle's PSRAM."""
    if _sync["running"]:
        return _sync
    SYNC.mkdir(exist_ok=True)
    _sync.update(running=True, done=0, total=0, error="")
    try:
        def remote(folder: str) -> dict[str, int]:
            out: dict[str, int] = {}
            try:
                rows = json.loads(_call("/api/ls?path=" + urllib.parse.quote("/sync" + folder)))
            except HTTPException:
                return out
            for r in rows:
                if r["name"] in (".", ".."):
                    continue
                if r["dir"]:
                    out.update(remote(folder + "/" + r["name"]))
                else:
                    out[(folder + "/" + r["name"]).lstrip("/")] = int(r["size"])
            return out
        have = remote("")
        todo = [f for f in sorted(SYNC.rglob("*")) if f.is_file() and not f.name.startswith(".")
                and have.get(f.relative_to(SYNC).as_posix()) != f.stat().st_size]
        _sync["total"] = len(todo)
        for f in todo:
            rel = f.relative_to(SYNC).as_posix()
            _call("/api/put?path=" + urllib.parse.quote("/sync/" + rel), "POST", f.read_bytes(), timeout=600)
            _sync["done"] += 1
        _call("/api/synced", "POST", b"")
    except HTTPException as e:
        _sync["error"] = str(e.detail)
    except (OSError, ValueError, KeyError) as e:
        _sync["error"] = str(e)[:200]
    finally:
        _sync["running"] = False
        _sync["at"] = int(time.time())
    return _sync


@app.get("/v1/dongle", dependencies=[Depends(manager_auth)])
async def dongle_get() -> Any:  # noqa: ANN401
    st = await asyncio.to_thread(status) if _state.get("ip") else None
    online = st is not None
    s = st or _state.get("last") or {}
    return {"found": bool(_state.get("ip")), "online": online, "ip": _state.get("ip", ""), "status": s, "key": _key(),
            "line": ("plugged in" if online else "not plugged in (it only runs on USB power)") +
                    (f" · {s.get('ssid')} {s.get('band', '')} · SD {s.get('sd_free_mb', 0) // 1024}/{s.get('sd_total_mb', 0) // 1024} GB free"
                     if online else ""),
            "sync": dict(_sync), "sync_folder": str(SYNC),
            "firmware": {"published": FIRMWARE.exists(), "on_dongle": s.get("fw", "")},
            "setup": "First time: plug it in, join the Wi-Fi 'Homelab-Dongle-Setup' (password on its screen), open 192.168.4.1 "
                     "and enter your home Wi-Fi and this key."}


@app.post("/v1/dongle/find", dependencies=[Depends(manager_auth)])
async def dongle_find() -> Any:  # noqa: ANN401
    ip = await asyncio.to_thread(find)
    if not ip:
        raise HTTPException(404, "not found on the home network - is it plugged in and set up?")
    return {"ok": True, "ip": ip, "message": f"Found the dongle at {ip}"}


@app.post("/v1/dongle/sync", dependencies=[Depends(manager_auth)])
async def dongle_sync() -> Any:  # noqa: ANN401
    threading.Thread(target=sync, name="dongle-sync", daemon=True).start()
    return {"ok": True, "message": f"Copying {SYNC} to the dongle's SD card (only new or changed files)"}


@app.post("/v1/dongle/command", dependencies=[Depends(manager_auth)])
async def dongle_command(body: dict[str, Any]) -> Any:  # noqa: ANN401
    kind = str(body.get("kind") or "")
    if kind == "wol":
        mac = str(body.get("mac") or "").strip()
        await asyncio.to_thread(_call, "/api/wol?mac=" + urllib.parse.quote(mac), "POST", b"")
        return {"ok": True, "message": f"The dongle sent a wake packet to {mac}"}
    if kind == "reboot":
        await asyncio.to_thread(_call, "/api/reboot", "POST", b"")
        return {"ok": True, "message": "Restarting the dongle"}
    if kind == "led":
        on = str(body.get("value") or "off") in ("on", "1", "true")
        await asyncio.to_thread(_call, "/api/config", "POST", json.dumps({"led": 1 if on else 0}).encode())
        return {"ok": True, "message": "Status light " + ("on" if on else "off (dark mode)")}
    if kind == "update":
        if not FIRMWARE.exists():
            raise HTTPException(404, "no dongle firmware published on this server")
        await asyncio.to_thread(_call, "/api/update", "POST", FIRMWARE.read_bytes(), 300)
        return {"ok": True, "message": "Firmware sent - the dongle restarts, and goes back by itself if the new one fails"}
    raise HTTPException(400, "kind: wol | reboot | led | update")


@app.post("/v1/dongle/key", dependencies=[Depends(manager_auth)])
async def dongle_new_key() -> Any:  # noqa: ANN401
    new = secrets.token_urlsafe(18)
    if _state.get("ip"):   # tell the dongle first, with the key it still knows
        await asyncio.to_thread(_call, "/api/setup", "POST", json.dumps({"token": new}).encode())
    jsonfile.write(KEY, new)
    return {"ok": True, "key": new, "message": "New key set (the dongle restarts with it)"}


# --------------------------------------------------------------------------- 2026-11-22: the tunnel (firmware 1.1.0)
# The server side is set up once by tools/dongle-wireguard-setup.sh (root): interface wg-dongle, 10.77.0.1, UDP 51820.
# The agent never needs root: it makes the DONGLE's key pair, hands the private half to the dongle once (home network,
# dongle key), and writes only the public half to dongle-wg-peer.pub, which a root path unit sets as the peer.
SERVER_PUB = CONFIG_PATH.parent / "dongle-wg-server.pub"
PEER_PUB = CONFIG_PATH.parent / "dongle-wg-peer.pub"
WG_PORT = 51820


def _wg_keypair() -> tuple[str, str]:
    import base64
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    k = X25519PrivateKey.generate()
    priv = k.private_bytes(ser.Encoding.Raw, ser.PrivateFormat.Raw, ser.NoEncryption())
    pub = k.public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)
    return base64.b64encode(priv).decode(), base64.b64encode(pub).decode()


def _public_ip() -> str:
    try:
        with urllib.request.urlopen("https://api.ipify.org", timeout=8) as r:
            ip = r.read().decode().strip()
            ipaddress.ip_address(ip)
            return ip
    except Exception:  # noqa: BLE001
        return ""


def _host() -> str:
    """The address the dongle uses away from home: a name you set (e.g. a DDNS name), or the current public IP."""
    if _state.get("wg_host_set"):
        return _state["wg_host_set"]
    if not _state.get("wg_host_auto") or time.time() - _state.get("wg_host_at", 0) > 3600:
        ip = _public_ip()
        if ip:
            _state.update(wg_host_auto=ip, wg_host_at=int(time.time()))
            _save()
    return _state.get("wg_host_auto", "")


def _server_ready() -> bool:
    return SERVER_PUB.exists() and Path("/sys/class/net/wg-dongle").exists()


@app.get("/v1/dongle/vpn", dependencies=[Depends(manager_auth)])
async def dongle_vpn() -> Any:  # noqa: ANN401
    st = await asyncio.to_thread(status) if _state.get("ip") else None
    s = st or _state.get("last") or {}
    ready = _server_ready()
    host, lan = await asyncio.to_thread(_host), await asyncio.to_thread(_my_lan_ip)
    if not ready:
        line = "Server not set up yet: run  sudo bash tools/dongle-wireguard-setup.sh  once"
    elif not s.get("wg_on"):
        line = "Ready - turn the tunnel on (with the dongle plugged in at home)"
    elif s.get("wg_up"):
        line = f"Connected through {s.get('net') or 'Wi-Fi'} - the server is 10.77.0.1"
    else:
        line = "On, not connected" + (" (away: check the router forwards UDP 51820)" if s.get("away") else "")
    return {"server_ready": ready, "line": line, "host": host, "host_set": _state.get("wg_host_set", ""),
            "port": WG_PORT, "lan": lan, "dongle_fw": s.get("fw", ""),
            "on": bool(s.get("wg_on")), "up": bool(s.get("wg_up")), "away": bool(s.get("away")), "net": s.get("net", ""),
            "networks": [{"slot": i, "ssid": n} for i, n in enumerate(s.get("nets") or []) if n],
            "router": f"Forward UDP {WG_PORT} on your router to {lan}",
            "use": "On the dongle's Wi-Fi, open http://10.77.0.1:8791 (Homelab) - or any server service at 10.77.0.1"}


def _push_vpn(body: dict[str, Any]) -> None:
    if not str((_state.get("last") or {}).get("fw", "")).startswith(("1.1", "1.2", "1.3", "2.")):
        raise HTTPException(409, "the dongle needs firmware 1.1.0 or newer first (Update its firmware)")
    _call("/api/vpn", "POST", json.dumps(body).encode())


@app.post("/v1/dongle/vpn", dependencies=[Depends(manager_auth)])
async def dongle_vpn_set(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{on: bool, host?: "name or IP" ("" = automatic public IP), new_key?: bool}"""
    if not _server_ready():
        raise HTTPException(409, "run  sudo bash tools/dongle-wireguard-setup.sh  on the server first")
    st = await asyncio.to_thread(status)
    if st is None:
        raise HTTPException(504, "plug the dongle in at home first")
    if "host" in body:
        h = str(body.get("host") or "").strip()
        if h and not re.fullmatch(r"[A-Za-z0-9.-]{1,63}", h):
            raise HTTPException(400, "host: a name like home.example.com or an IP address")
        _state["wg_host_set"] = h
        _save()
    on = bool(body.get("on", True))
    out: dict[str, Any] = {"wg_on": 1 if on else 0, "wg_peer": SERVER_PUB.read_text().strip(),
                           "wg_host": await asyncio.to_thread(_host), "wg_lan": await asyncio.to_thread(_my_lan_ip),
                           "wg_port": WG_PORT}
    if on and (body.get("new_key") or not PEER_PUB.exists()):
        if st.get("away"):
            raise HTTPException(409, "the dongle takes a new key only on the home network")
        priv, pub = _wg_keypair()
        out["wg_key"] = priv           # goes to the dongle only; not kept here
        await asyncio.to_thread(_push_vpn, out)
        PEER_PUB.write_text(pub + "\n")
        PEER_PUB.chmod(0o644)
    else:
        await asyncio.to_thread(_push_vpn, out)
    return {"ok": True, "message": ("Tunnel on" if on else "Tunnel off") + " - the dongle restarts with it"}


@app.post("/v1/dongle/networks", dependencies=[Depends(manager_auth)])
async def dongle_networks(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{ssid, pass} adds an away network in the first free slot (3 slots); {slot, ssid: ""} removes one."""
    st = await asyncio.to_thread(status)
    if st is None:
        raise HTTPException(504, "plug the dongle in first")
    nets = list(st.get("nets") or ["", "", ""])
    ssid, pw = str(body.get("ssid") or "").strip(), str(body.get("pass") or "")
    if len(ssid) > 32 or len(pw) > 63 or any(c in ssid + pw for c in '"\\'):
        raise HTTPException(400, "name up to 32, password up to 63 characters, no quotes or backslashes")
    if "slot" in body and not ssid:
        slot = int(body["slot"])
    elif ssid in nets:
        slot = nets.index(ssid)
    else:
        slot = next((i for i, n in enumerate(nets) if not n), -1)
        if slot < 0:
            raise HTTPException(409, "three networks already - remove one first")
    if not 0 <= slot < 3:
        raise HTTPException(400, "slot 0-2")
    await asyncio.to_thread(_push_vpn, {f"ns{slot}": ssid, f"np{slot}": pw})
    return {"ok": True, "message": (f"Added {ssid}" if ssid else "Removed") + " - the dongle restarts"}


@app.post("/v1/dongle/networks/{slot}/remove", dependencies=[Depends(manager_auth)])
async def dongle_network_remove(slot: int) -> Any:  # noqa: ANN401
    return await dongle_networks({"slot": slot, "ssid": ""})


# --------------------------------------------------------------------------- 2026-11-22: the USB key (firmware 1.2.0)
# On any computer, Chrome/Edge opens https://<your tunnel>/ui/key, talks to the dongle over USB (Web Serial), and runs
# the web app from the dongle's SD card; the dongle seals every request with its OWN device key (like a phone), so
# the computer and its network only carry ciphertext. Here: give the dongle that key + a PIN, and copy the web app.
USBKEY_DEVICE = "tdongle-usbkey"
_APP_DIR = Path(__file__).resolve().parent


def _app_files() -> list[tuple[Path, str]]:
    out = [(f, f.name[len("webui_"):]) for f in sorted(_APP_DIR.glob("webui_*.html")) if f.name != "webui_key.html"]
    out += [(f, "lib/" + f.name[len("vendor_"):]) for f in sorted(_APP_DIR.glob("vendor_*")) if f.is_file()]
    return out


def _copy_app() -> int:
    n = 0
    for f, rel in _app_files():
        _call("/api/put?path=" + urllib.parse.quote("/www/app/" + rel), "POST", f.read_bytes(), timeout=300)
        n += 1
    return n


@app.post("/v1/dongle/usbkey", dependencies=[Depends(manager_auth)])
async def dongle_usbkey(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{pin}: a new device key for the dongle (the old one stops working), its PIN, and a fresh copy of the web app."""
    import server_app
    pin = str(body.get("pin") or "")
    if not re.fullmatch(r"[0-9A-Za-z]{4,32}", pin):
        raise HTTPException(400, "PIN: 4 to 32 letters or digits")
    st = await asyncio.to_thread(status)
    if st is None:
        raise HTTPException(504, "plug the dongle in at home first")
    if st.get("away"):
        raise HTTPException(409, "the dongle takes a new key only on the home network")
    if not str(st.get("fw", "")).startswith(("1.2", "1.3", "2.")):
        raise HTTPException(409, "the dongle needs firmware 1.2.0 or newer first (Update its firmware)")
    token = server_app.device_keys.mint(USBKEY_DEVICE, "phone", "T-Dongle USB key")
    try:
        await asyncio.to_thread(_call, "/api/usbkey", "POST", json.dumps({"token": token, "pin": pin}).encode())
    except HTTPException:
        server_app.device_keys.revoke(USBKEY_DEVICE)
        raise
    del token
    n = await asyncio.to_thread(_copy_app)
    return {"ok": True, "message": f"USB key ready ({n} app files on the dongle). On a computer, open your Homelab address "
                                   "+ /ui/key in Chrome or Edge, connect the dongle and type the PIN."}


@app.delete("/v1/dongle/usbkey", dependencies=[Depends(manager_auth)])
async def dongle_usbkey_remove() -> Any:  # noqa: ANN401
    """Stop the USB key: the server forgets its device key at once (works even if the dongle is lost)."""
    import server_app
    gone = server_app.device_keys.revoke(USBKEY_DEVICE)
    try:
        await asyncio.to_thread(_call, "/api/usbkey", "POST", json.dumps({"token": ""}).encode())
    except HTTPException:
        pass
    return {"ok": True, "message": "USB key switched off" if gone else "There was no USB key"}


@app.post("/v1/dongle/usbkey/remove", dependencies=[Depends(manager_auth)])
async def dongle_usbkey_remove_post() -> Any:  # noqa: ANN401
    return await dongle_usbkey_remove()


@app.get("/v1/dongle/usbkey/caps", dependencies=[Depends(auth)])
async def dongle_usbkey_caps() -> Any:  # noqa: ANN401
    """What /ui/caps tells a signed-in browser, for the web app running from the USB key."""
    import server_app
    return {"name": server_app.NAME, **server_app.web_ui.caps()} if server_app.web_ui is not None else {"name": server_app.NAME}


def _look() -> None:
    if not _state.get("ip"):
        return
    st = status()
    if not st:
        return
    if st.get("sync_requested"):
        sync()
    # the home's public address changed: tell the dongle while it is at home (it cannot learn it while away)
    if st.get("wg_on") and not st.get("away") and not _state.get("wg_host_set"):
        h = _host()
        if h and h != st.get("wg_host"):
            try:
                _push_vpn({"wg_host": h})
            except HTTPException:
                pass


def _watch() -> None:
    while True:
        time.sleep(60)
        try:
            _look()
        except Exception as e:  # noqa: BLE001 - one odd answer must not end the watch until the next restart
            print(f"dongle: {e}", file=sys.stderr)


background.start(_watch, "dongle-watch")  # review START-04: starts after the server listens
