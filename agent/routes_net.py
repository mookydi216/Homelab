"""Every way the apps can reach this server, best first, so a phone can pick the right path for big files.

  GET /v1/net    (any paired device)
  {lan:       {ip, url}                                     home network - fastest, only at home
   tailscale: {running, state, ip, ip6, name, url, login_url}  private VPN - full speed away from home (phone has the
                                                            Tailscale app signed in to the same account); url "" when off
   tunnel:    {url}                                         Cloudflare tunnel (https://example.com) - always works, but slow
                                                            and size-limited: keep it for API calls and small files
   prefer_big: ["lan", "tailscale", "tunnel"]               order to try for movies / music / photos / Jellyfin / Immich
   services:  {agent|jellyfin|immich|radarr|...: {lan, tailscale}}   each app's address on the LAN and on the tailnet
  }
The phone should test reachability in that order (a GET /v1/hello or the app's own ping with a 2-3 s timeout) and keep
the first that answers; on the tailnet use `tailscale.url` (or `services.<app>.tailscale`).
Android: the Tailscale app can be switched on from another app with the broadcast intents
com.tailscale.ipn.CONNECT_VPN / DISCONNECT_VPN to com.tailscale.ipn/.IPNReceiver.

2026-12-07 (owner: "connect server to a different wifi through the phone app so I don't have to fool around in the
files"; "stop all agent downloads until I tell you to resume"). Managers only:
  GET    /v1/manager/wifi              {installed, iface, ssid, state, saved: [ssid]}
  GET    /v1/manager/wifi/scan         {networks: [{ssid, signal, secure, saved}]}
  POST   /v1/manager/wifi {ssid, password}   save + switch (the old settings come back by themselves if the server
                                             loses its connection); other saved networks are kept
  DELETE /v1/manager/wifi/{ssid}       forget a saved network
  GET/POST /v1/manager/net/hold {on}   the download hold (net_hold.py); never ends by itself
  POST   /v1/manager/net/resume {apps}  (2026-12-17) lift the hold; apps=true also starts the stopped download apps
                                      (VPN, qBittorrent, *arr, Stacks) - only ever from the owner's tap - and puts the
                                      newest unfinished downloads first once qBittorrent answers
  POST   /v1/network/{mac}/name {name}  tap a device in Server > Network and name it (kept in network.json)
The Wi-Fi calls run the root helper /usr/local/sbin/homelab-wifi (tools/wifi/install.sh installs it once with sudo).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
from typing import Any

from fastapi import Depends, HTTPException, Request

import net_hold

import tailscale as tailscale_mod
from host_monitor import network, network_identity
from server_app import app, auth, manager_auth, security, tunnel
from server_config import PORT
from smart import integrations

PORTS = {"jellyfin": 8096, "immich": 2283, "qbittorrent": 8085, "radarr": 7878, "sonarr": 8989, "lidarr": 8686,
         "prowlarr": 9696, "paperless": 8000, "hass": 8123, "forgejo": 3005}


def _port(kind: str) -> int:
    c = integrations.get(kind) or {}
    try:
        return urllib.parse.urlparse(str(c.get("url") or "")).port or PORTS[kind]
    except ValueError:
        return PORTS[kind]


def build(lan_ip: str, ts: dict[str, Any], tunnel_url: str, port: int) -> dict[str, Any]:
    services = {"agent": {"lan": f"http://{lan_ip}:{port}" if lan_ip else "", "tailscale": tailscale_mod.service_url(ts, port)}}
    for kind in PORTS:
        p = _port(kind)
        services[kind] = {"lan": f"http://{lan_ip}:{p}" if lan_ip else "", "tailscale": tailscale_mod.service_url(ts, p)}
    return {"lan": {"ip": lan_ip, "url": services["agent"]["lan"]},
            "tailscale": {**ts, "url": services["agent"]["tailscale"]},
            "tunnel": {"url": tunnel_url or ""},
            "prefer_big": ["lan", "tailscale", "tunnel"],
            "services": services}


@app.get("/v1/net", dependencies=[Depends(auth)])
async def net_paths() -> Any:  # noqa: ANN401
    ts = await asyncio.to_thread(tailscale_mod.info)
    return build(network_identity().get("ip", ""), ts, str(tunnel.url or ""), PORT)


# ---------------------------------------------------------------- server Wi-Fi from the app (2026-12-07)
WIFI_HELPER = "/usr/local/sbin/homelab-wifi"


def _wifi(*args: str, stdin: str = "", timeout: int = 150) -> dict[str, Any]:
    if not os.path.exists(WIFI_HELPER):
        raise HTTPException(409, "The Wi-Fi helper isn't installed yet. On the server run once: "
                                 "sudo sh ~/homelab/tools/wifi/install.sh")
    try:
        r = subprocess.run(["sudo", "-n", WIFI_HELPER, *args], input=stdin, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "the Wi-Fi change took too long; check again in a minute") from None
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise HTTPException(502, (r.stderr or "the Wi-Fi helper gave no answer").strip()[:200]) from None
    if out.get("error"):
        raise HTTPException(400, out["error"])
    return out


@app.get("/v1/manager/wifi", dependencies=[Depends(manager_auth)])
async def wifi_status() -> Any:  # noqa: ANN401
    if not os.path.exists(WIFI_HELPER):
        return {"installed": False, "install": "sudo sh ~/homelab/tools/wifi/install.sh"}
    return {"installed": True, **await asyncio.to_thread(_wifi, "status")}


@app.get("/v1/manager/wifi/scan", dependencies=[Depends(manager_auth)])
async def wifi_scan() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(_wifi, "scan")


@app.post("/v1/manager/wifi", dependencies=[Depends(manager_auth)])
async def wifi_add(body: dict[str, Any], request: Request) -> Any:  # noqa: ANN401
    ssid = str(body.get("ssid") or "").strip()
    pw = str(body.get("password") or "")
    if not ssid or "\n" in ssid or "\n" in pw:
        raise HTTPException(400, "give the network name")
    out = await asyncio.to_thread(_wifi, "add", ssid, stdin=pw + "\n")
    security.log("wifi", f"server Wi-Fi added: {ssid}", request.headers.get("x-device-id", ""))
    return out


@app.delete("/v1/manager/wifi/{ssid:path}", dependencies=[Depends(manager_auth)])
async def wifi_forget(ssid: str, request: Request) -> Any:  # noqa: ANN401
    out = await asyncio.to_thread(_wifi, "forget", ssid)
    security.log("wifi", f"server Wi-Fi forgotten: {ssid}", request.headers.get("x-device-id", ""))
    return out


DOWNLOAD_APPS = ("vpn", "qbittorrent", "arr", "stacks")
SERVICES = os.path.expanduser("~/services")


def _apps_stopped() -> list[str]:
    return [n for n in DOWNLOAD_APPS if os.path.exists(os.path.join(SERVICES, n, ".no-autostart"))]


@app.get("/v1/manager/net/hold", dependencies=[Depends(manager_auth)])
async def hold_get() -> Any:  # noqa: ANN401
    return {**net_hold.state(), "apps_stopped": _apps_stopped(), "apps_starting": _resume["running"]}


_resume: dict[str, Any] = {"running": False, "log": ""}


def _start_download_apps() -> None:
    """Start the VPN and the apps behind it (the same steps as reinstall-wsl/3-resume-downloads.sh), then newest first."""
    try:
        for n in DOWNLOAD_APPS:
            try:
                os.remove(os.path.join(SERVICES, n, ".no-autostart"))
            except FileNotFoundError:
                pass
        steps = [["bash", os.path.join(SERVICES, "vpn", "start-vpn-apps.sh")],
                 ["docker", "compose", "--project-directory", os.path.join(SERVICES, "stacks"), "up", "-d"]]
        for argv in steps:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=900, check=False)
            _resume["log"] = (p.stdout + p.stderr)[-400:]
        import routes_torrents
        for _ in range(36):   # qBittorrent needs a moment behind the VPN
            try:
                n = routes_torrents.client().newest_first()
                _resume["log"] = f"started; {n} downloads put newest first"
                break
            except Exception:  # noqa: BLE001
                time.sleep(10)
    except (OSError, subprocess.SubprocessError) as e:
        _resume["log"] = f"could not start: {e}"[-400:]
    finally:
        _resume["running"] = False


@app.post("/v1/manager/net/resume", dependencies=[Depends(manager_auth)])
async def net_resume(body: dict[str, Any], request: Request) -> Any:  # noqa: ANN401
    out = net_hold.set_hold(False, "resumed from the app")
    start = bool(body.get("apps")) and bool(_apps_stopped()) and not _resume["running"]
    security.log("net", "downloads resumed" + (" + download apps started" if start else ""), request.headers.get("x-device-id", ""))
    if start:
        _resume.update(running=True, log="starting")   # here, not in the thread: a second tap must not start a second one
        threading.Thread(target=_start_download_apps, daemon=True, name="resume-downloads").start()
    elif body.get("apps"):   # already running: just reorder
        await asyncio.to_thread(_newest_first_quiet)
    return {**out, "apps_stopped": _apps_stopped(), "apps_starting": _resume["running"]}


def _newest_first_quiet() -> None:
    try:
        import routes_torrents
        routes_torrents.client().newest_first()
    except Exception:  # noqa: BLE001
        pass


@app.post("/v1/manager/net/hold", dependencies=[Depends(manager_auth)])
async def hold_set(body: dict[str, Any], request: Request) -> Any:  # noqa: ANN401
    out = net_hold.set_hold(bool(body.get("on")), str(body.get("note") or "set from the app"),
                           float(body.get("minutes") or 0))
    security.log("net", "downloads held" if out["on"] else "downloads resumed", request.headers.get("x-device-id", ""))
    return out


@app.post("/v1/network/{mac}/name", dependencies=[Depends(manager_auth)])
async def network_name(mac: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Owner 2026-12-07: "just click on a device I see and name it"."""
    mac = mac.strip().lower().replace("-", ":")
    if not re.fullmatch(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", mac):
        raise HTTPException(400, "not a device address")
    name = " ".join(str(body.get("name") or "").split())[:60]
    entry = network.known.setdefault(mac, {"first": int(time.time())})
    entry["n"] = name
    entry["u"] = 1   # named by the owner
    for d in network.devices:
        if d["mac"] == mac:
            d["n"] = name
    await asyncio.to_thread(network.save)
    return {"ok": True, "mac": mac, "n": name}
