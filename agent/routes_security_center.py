"""Security center (security_center.py): one screen with everything about the server's safety. Manager devices only.

  GET    /v1/security/center?fresh=1    {t, worst, counts: {ok, info, warn, bad}, items: [ITEM], devices: {known, unknown,
                                         dns_only}, settings, reports: [{t, day, problems, worst, text}], clam: <last scan>,
                                         scanning}
            ITEM = {id, area, sev: ok|info|warn|bad, text, action: {label, to} | null}  (see security_center.py for `to`)
            Gathered in the background and cached for 2 minutes; fresh=1 gathers again now.
  POST   /v1/security/devices/{mac}/known {name?}   mark a network device as known (its alert goes away)
  DELETE /v1/security/devices/{mac}/known           unmark
  POST   /v1/security/devices/known-all             mark every device seen so far as known
  GET    /v1/security/arrivals   -> {armed: {mac: true/false}}
  POST   /v1/security/devices/{mac}/arrival {on: true/false}   warn the phone/watch when this device connects at home
  GET    /v1/security/settings   POST /v1/security/settings {report_on, report_day (0 = Monday .. 6 = Sunday), report_hour,
                                         clam_on, clam_day, clam_hour, clam_paths: [...], tls_hosts: ["host[:port]"], ssh_warn_24h}
  POST   /v1/security/report         make the weekly report now (it goes out like any new alert: push, watch, email/Telegram)
  POST   /v1/security/scan           start a ClamAV scan of clam_paths now -> {started}
Alerts: "sec:dev:<mac>" an unknown device joined the network (7 days or until marked known), "sec:arrive:<mac>:<t>" an
armed device got home and connected to Wi-Fi, "sec:weekly:<day>" the weekly report (Sunday 09:00 by default, 12 h),
"sec:clam:<t>" the last virus scan found something.
"""

from __future__ import annotations

import asyncio
import importlib
import threading

import background
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request

import security_center as sc
from server_app import ALERT_SOURCES, CFG, CONFIG_PATH, app, backup_runner, manager_auth, security
from host_monitor import backup_status, disks, network, network_identity

center = sc.Center(CONFIG_PATH.parent / "security-center.json")
_cache: dict[str, Any] = {"t": 0.0, "data": None}
_gather_lock = threading.Lock()
CACHE_S = 120


def _safe(name: str, fn: Any) -> list[dict[str, Any]]:  # noqa: ANN401
    try:
        return fn()
    except Exception as e:  # noqa: BLE001 - one broken check must not hide the others
        return [sc.item(f"err:{name}", name, "info", f"{name}: could not check ({type(e).__name__}: {str(e)[:100]})")]


# --------------------------------------------------------------------------- the checks

def _adguard() -> Any:  # noqa: ANN401
    from smart import integrations
    import dns_dash
    c = integrations.get("dns")
    return dns_dash.make(c) if c and c.get("flavor") == "adguard" else None


def _adguard_clients() -> list[dict[str, Any]]:
    ag = _adguard()
    if ag is None:
        return []
    try:
        return ag.clients().get("auto", [])
    except Exception:  # noqa: BLE001
        return []


def _dhcp_leases() -> dict[str, dict[str, Any]]:
    """AdGuard's own DHCP leases (only when its DHCP server is on - usually the router hands out addresses)."""
    ag = _adguard()
    if ag is None:
        return {}
    try:
        st = ag.http.call("/control/dhcp/status") or {}
    except Exception:  # noqa: BLE001
        return {}
    if not st.get("enabled"):
        return {}
    now = int(time.time())
    seen = center.state.setdefault("lease_seen", {})
    before = len(seen)
    out = {}
    for le in (st.get("leases") or []) + (st.get("static_leases") or []):
        mac = str(le.get("mac", "")).lower()
        if mac:
            first = seen.setdefault(mac, now)
            out[mac] = {"n": le.get("hostname", ""), "ip": le.get("ip", ""), "first": first, "last": now}
    if len(seen) != before:   # or every restart would make them all "new" again
        center._save()
    return out


def _all_seen() -> dict[str, dict[str, Any]]:
    seen = {**_dhcp_leases(), **network.known}
    me = network_identity().get("mac", "")
    return {m: d for m, d in seen.items() if m != me}


def devices_items(dev: dict[str, Any]) -> list[dict[str, Any]]:
    new = [d for d in dev["unknown"] if d["new"]]
    old = [d for d in dev["unknown"] if not d["new"]]
    out = [sc.item(f"dev:{d['mac']}", "Network", "warn", f"New unknown device: {d['name'] or d['ip']} ({d['mac']}), first seen "
                   + time.strftime("%a %d %b %H:%M", time.localtime(d["first"])), "Mark as known", f"security:known:{d['mac']}") for d in new[:10]]
    if old:
        out.append(sc.item("dev:unconfirmed", "Network", "info", f"{len(old)} device(s) were already on the network when the "
                           "security center started - mark the ones you know", "See devices", "security:devices"))
    if not new and not old:
        out.append(sc.item("dev:ok", "Network", "ok", f"All {len(dev['known'])} devices on the network are known", "See devices", "security:devices"))
    return out


def ring_items() -> list[dict[str, Any]]:
    try:
        cams = importlib.import_module("routes_ringcam").cams
    except Exception:  # noqa: BLE001
        return [sc.item("ring", "Ring", "info", "Ring is not set up (MQTT / ring-mqtt)")]
    if cams.last_seen <= 0:
        lan = network_identity().get("ip", "") or "127.0.0.1"
        return [sc.item("ring", "Ring", "info", "Ring is not linked yet", "Log in to Ring", f"url:http://{lan}:55123")]
    week = [e for e in cams.recent(400) if time.time() - e["t"] < 7 * 86400]
    dings = [e for e in week if e["kind"] == "ding"]
    motion = [e for e in week if e["kind"] == "motion"]
    day = [e for e in week if time.time() - e["t"] < 86400]
    muted = "" if cams.settings.get("motion_alerts", True) else " (motion alerts muted)"
    text = f"Ring: {len(motion)} motion, {len(dings)} doorbell in 7 days, {len(day)} today{muted}"
    if week:
        e = max(week, key=lambda x: x["t"])
        text += f"; last {('doorbell' if e['kind'] == 'ding' else 'motion')} at {e['name']} " + time.strftime("%a %H:%M", time.localtime(e["t"]))
    return [sc.item("ring", "Ring", "info" if week else "ok", text)]


def ssh_check() -> list[dict[str, Any]]:
    text, err = sc.read_ssh_journal()
    lan = ".".join(network_identity().get("ip", "").split(".")[:3])
    return sc.ssh_items(sc.parse_ssh(text), err, center.settings["ssh_warn_24h"], lan + "." if lan else "")


def clam_check() -> list[dict[str, Any]]:
    import shutil
    return sc.clam_items(center.last_scan, bool(shutil.which("clamdscan") or shutil.which("clamscan")), center.settings["clam_on"])


def sentinel_items() -> list[dict[str, Any]]:
    import extras
    st = extras.sentinel.status()
    if not st["roots"]:
        return [sc.item("rot", "Bit rot", "info", "Sentinel (bit-rot check) watches no folders", "Set up", "sentinel")]
    out = []
    for i in extras.sentinel.issues()[:5]:
        out.append(sc.item(f"rot:{i['path'][-40:]}", "Bit rot", "bad" if i["kind"] == "corrupt" else "warn",
                           ("Possible bit rot: " if i["kind"] == "corrupt" else "File missing: ") + i["path"], "Options", "sentinel"))
    if st["issues"] > 5:
        out.append(sc.item("rot:more", "Bit rot", "warn", f"…and {st['issues'] - 5} more Sentinel findings", "Open", "sentinel"))
    if not out:
        last = st["last_audit"]
        sev = "ok" if last and time.time() - last < 3 * 86400 else "warn" if last else "info"
        out.append(sc.item("rot", "Bit rot", sev, f"Sentinel: {st['files']} files, no damage found"
                           + (f" (last check {sc.ago(time.time() - last)} ago)" if last else " (first check not done yet)"), "Open", "sentinel"))
    return out


def tunnel_items() -> list[dict[str, Any]]:
    url = str(CFG.get("public_url", "") or "")
    if not url.startswith("https://"):
        return [sc.item("tunnel", "Tunnel", "info", "No public address (Cloudflare tunnel) set")]
    code, why = 0, ""
    for attempt in range(2):  # an agent restart takes the tunnel down for a few seconds: look twice
        try:
            req = urllib.request.Request(url.rstrip("/") + "/lan/hello", headers={"User-Agent": "homelab-security-center"})
            with urllib.request.urlopen(req, timeout=10) as r:
                code = r.status
        except urllib.error.HTTPError as e:
            code = e.code
        except (OSError, ValueError) as e:
            code, why = 0, type(e).__name__
        if code == 200:
            break
        if attempt == 0:
            time.sleep(15)
    if not code:
        return [sc.item("tunnel", "Tunnel", "bad", f"Cloudflare tunnel {urlparse(url).hostname} is not answering ({why})", "Status", "status")]
    if code != 200:
        return [sc.item("tunnel", "Tunnel", "bad", f"Cloudflare tunnel {urlparse(url).hostname} answers {code} (530 = the tunnel connector is down)", "Status", "status")]
    return [sc.item("tunnel", "Tunnel", "ok", f"Cloudflare tunnel {urlparse(url).hostname} works")]


def tls_items() -> list[dict[str, Any]]:
    hosts = []
    pub = urlparse(str(CFG.get("public_url", "") or ""))
    if pub.scheme == "https" and pub.hostname:
        hosts.append((pub.hostname, pub.port or 443))
    for h in center.settings["tls_hosts"]:
        host, _, port = h.partition(":")
        hosts.append((host, int(port) if port.isdigit() else 443))
    out = []
    for host, port in dict.fromkeys(hosts):
        until, err = sc.tls_expiry(host, port)
        out.append(sc.expiry_item(f"tls:{host}", "Certificates", f"TLS certificate of {host}" + (f":{port}" if port != 443 else ""), until, err))
    return out


def tailscale_items() -> list[dict[str, Any]]:
    return sc.tailscale_items(sc.tailscale_status())


def lockdown_items() -> list[dict[str, Any]]:
    out = []
    ld = security.lockdown_info()
    if ld.get("on"):
        out.append(sc.item("lockdown", "Lockdown", "bad", f"LOCKDOWN since {time.strftime('%a %H:%M', time.localtime(ld['since']))}: "
                           f"{ld.get('reason', '')}", "Lift it", "manager"))
    for b in security.blocked():
        out.append(sc.item(f"blk:{b['id'][:12]}", "Lockdown", "warn", f"{b['name'] or 'A device'} is blocked after wrong passwords", "Unblock", "manager"))
    if not out:
        out.append(sc.item("lockdown", "Lockdown", "ok", f"No lockdown; {len(security.devices())} paired device(s) with their own keys"))
    return out


def smart_items() -> list[dict[str, Any]]:
    if not disks.drives:
        return [sc.item("smart", "Drives", "info", "No SMART readings yet (smartctl via sudo)", "Drives", "storage")]
    out = []
    for d in disks.drives:
        if not d["ok"]:
            out.append(sc.item(f"smart:{d['dev']}", "Drives", "bad", f"Drive {d['m']} FAILS its SMART check - copy your data off", "Drives", "storage"))
        elif d.get("rs"):
            out.append(sc.item(f"smart:{d['dev']}", "Drives", "warn", f"Drive {d['m']}: {d['rs']} reallocated sectors", "Drives", "storage"))
        elif (d.get("wear") or 0) >= 80:
            out.append(sc.item(f"smart:{d['dev']}", "Drives", "warn", f"SSD {d['m']} is {d['wear']}% worn", "Drives", "storage"))
        else:
            extra = f", {d['t']} °C" if d.get("t") is not None else ""
            out.append(sc.item(f"smart:{d['dev']}", "Drives", "ok", f"Drive {d['m']} healthy{extra}", "Drives", "storage"))
    return out


def backup_items() -> list[dict[str, Any]]:
    out = []
    now = time.time()
    for p in backup_runner.plans.public():
        run = p.get("last") or {}
        if run and not run.get("ok"):
            out.append(sc.item(f"bk:{p['id']}", "Backups", "bad", f"Backup '{p['name']}' failed: {run.get('error', '')}"[:200], "Backups", "backups"))
        elif run.get("ok_t"):
            age = now - run["ok_t"]
            every = {"daily": 86400, "weekly": 7 * 86400}.get(p["schedule"], p.get("hours", 6) * 3600)
            sev = "ok" if p["schedule"] == "manual" or age < 2 * every + 3600 else "warn"
            out.append(sc.item(f"bk:{p['id']}", "Backups", sev, f"Backup '{p['name']}': last good one {sc.ago(age)} ago", "Backups", "backups"))
        else:
            out.append(sc.item(f"bk:{p['id']}", "Backups", "warn", f"Backup '{p['name']}' has never finished", "Backups", "backups"))
    for b in backup_status():
        sev = "ok" if b["ok"] else "warn"
        age = f"{b['age']:.0f} h old" if b["age"] is not None else "missing"
        out.append(sc.item(f"bkf:{b['n']}", "Backups", sev, f"Backup folder {b['n']}: {age}", "Status", "status"))
    return out or [sc.item("bk", "Backups", "warn", "No backup plan set up", "Backups", "backups")]


CHECKS = (("Network", None), ("Ring", ring_items), ("SSH logins", ssh_check), ("Virus scan", clam_check),
          ("Bit rot", sentinel_items), ("Tunnel", tunnel_items), ("Certificates", tls_items), ("Tailscale", tailscale_items),
          ("Lockdown", lockdown_items), ("Drives", smart_items), ("Backups", backup_items))


def gather() -> dict[str, Any]:
    asked = time.time()
    with _gather_lock:
        if _cache["data"] is not None and _cache["t"] > asked:   # someone else gathered while we waited (it can take 30 s)
            return _cache["data"]
        dev = center.devices(_all_seen(), _adguard_clients())
        items: list[dict[str, Any]] = []
        for name, fn in CHECKS:
            items += _safe(name, (lambda: devices_items(dev)) if fn is None else fn)
        items = sc.sort_items(items)
        counts = {k: sum(1 for i in items if i["sev"] == k) for k in sc.SEV_ORDER}
        data = {"t": int(time.time()), "worst": sc.worst(items), "counts": counts, "items": items, "devices": dev}
        _cache.update(t=time.time(), data=data)
        return data


def _view(data: dict[str, Any]) -> dict[str, Any]:
    return {**data, "settings": center.settings, "reports": list(reversed(center.state["reports"])), "clam": center.last_scan,
            "scanning": center.scanning, "arrivals": center.arrival_settings()}


# --------------------------------------------------------------------------- alerts + the background loop

def alerts() -> list[dict[str, str]]:
    seen = _seen_cheap()
    return center.arrival_alerts(seen) + center.device_alerts(seen) + center.report_alerts() + center.scan_alerts()


def _seen_cheap() -> dict[str, dict[str, Any]]:
    me = network_identity().get("mac", "")
    return {m: d for m, d in dict(network.known).items() if m != me}


ALERT_SOURCES.append(alerts)


def _loop() -> None:
    time.sleep(90)  # let the first network scan finish
    while True:
        try:
            if center.report_due():
                center.make_report(gather()["items"])
            if center.scan_due():
                center.run_scan()
        except Exception as e:  # noqa: BLE001
            print(f"security center: {e}", flush=True)
        time.sleep(60)


background.start(_loop, "security-center")  # review START-04: starts after the server listens


# --------------------------------------------------------------------------- routes

@app.get("/v1/security/center", dependencies=[Depends(manager_auth)])
async def security_center(fresh: int = 0) -> Any:  # noqa: ANN401
    data = _cache["data"]
    if fresh or data is None or time.time() - _cache["t"] > CACHE_S:
        data = await asyncio.to_thread(gather)
    return _view(data)


def _mac(mac: str) -> str:
    # the phone sends Uri.encode(mac) and the encrypted channel hands the path on still %-encoded ("36%3Ac9..."):
    # decode it, or every "Mark as known" / "Forget" failed with "not a MAC address" (found 2026-11-15)
    from urllib.parse import unquote
    return unquote(mac).strip().lower().replace("-", ":")


@app.post("/v1/security/devices/known-all", dependencies=[Depends(manager_auth)])
async def security_known_all(request: Request) -> Any:  # noqa: ANN401
    def mark() -> int:
        new = {m: d for m, d in _all_seen().items() if m not in center.state["known"]}
        for mac, d in new.items():
            center.mark_known(mac, d.get("n", ""))
        return len(new)

    n = await asyncio.to_thread(mark)   # asks AdGuard, then saves
    _cache["data"] = None
    security.log("security", f"marked {n} network device(s) as known", request.headers.get("x-device-id", ""))
    return {"ok": True, "marked": n}


@app.post("/v1/security/devices/{mac}/known", dependencies=[Depends(manager_auth)])
async def security_known(mac: str, request: Request) -> Any:  # noqa: ANN401
    try:
        body = await request.json()
    except ValueError:
        body = {}
    try:
        e = center.mark_known(_mac(mac), str((body or {}).get("name", "") or network.known.get(_mac(mac), {}).get("n", "")))
    except ValueError as err:
        raise HTTPException(400, str(err)) from None
    _cache["data"] = None
    security.log("security", f"network device {_mac(mac)} marked as known", request.headers.get("x-device-id", ""))
    return {"ok": True, "known": e}


@app.delete("/v1/security/devices/{mac}/known", dependencies=[Depends(manager_auth)])
async def security_unknown(mac: str) -> Any:  # noqa: ANN401
    _cache["data"] = None
    return {"ok": center.unmark(_mac(mac))}


@app.get("/v1/security/arrivals", dependencies=[Depends(manager_auth)])
async def security_arrivals() -> Any:  # noqa: ANN401
    return {"armed": center.arrival_settings()}


@app.post("/v1/security/devices/{mac}/arrival", dependencies=[Depends(manager_auth)])
async def security_arrival(mac: str, request: Request) -> Any:  # noqa: ANN401
    """Arm or disarm the 'tell me when this device gets home' alarm for one MAC address."""
    try:
        body = await request.json()
    except ValueError:
        body = {}
    target = _mac(mac)
    try:
        out = center.set_arrival(target, bool((body or {}).get("on")))
    except ValueError as err:
        raise HTTPException(400, str(err)) from None
    if out["on"] and target in await asyncio.to_thread(_all_seen):
        # Already at home when armed: remember that, otherwise the current presence looks like an arrival.
        center.arrival_seen(target, True)
    _cache["data"] = None
    security.log("security", f"arrival alarm {'on' if out['on'] else 'off'} for {target}", request.headers.get("x-device-id", ""))
    return {"ok": True, **out}


@app.get("/v1/security/settings", dependencies=[Depends(manager_auth)])
async def security_settings() -> Any:  # noqa: ANN401
    return center.settings


@app.post("/v1/security/settings", dependencies=[Depends(manager_auth)])
async def security_settings_save(body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        return center.update_settings(body)
    except (TypeError, ValueError) as e:
        raise HTTPException(400, str(e)) from None


@app.post("/v1/security/report", dependencies=[Depends(manager_auth)])
async def security_report_now() -> Any:  # noqa: ANN401
    data = await asyncio.to_thread(gather)
    return center.make_report(data["items"])


@app.post("/v1/security/scan", dependencies=[Depends(manager_auth)])
async def security_scan() -> Any:  # noqa: ANN401
    if center.scanning:
        return {"started": False}
    center.scanning = True  # at once, so a second tap can't start another
    threading.Thread(target=center.run_scan, daemon=True, name="clam-scan").start()
    return {"started": True}
