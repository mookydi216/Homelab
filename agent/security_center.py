"""Security center: one list of everything that matters for the server's safety, each line with a severity, a short text
and where to go about it - Ring events, devices on the network nobody confirmed, failed SSH logins, ClamAV, bit rot,
things that expire (Cloudflare tunnel, Tailscale key, TLS certificates), lockdown, drive health, backup age.

This file is the testable part: parsers, the item model, the known-devices list (first-seen tracking itself lives in
host_monitor.Network.known), the weekly report and the weekly ClamAV scan schedule. routes_security_center.py gathers the
live data and serves it.

Item: {id, area, sev: ok|info|warn|bad, text, action: {label, to} | None}
  `to` is a place in the phone app: network, status, storage, backups, sentinel, manager, homeaway, alerts, security,
  or "url:<address>".
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import ssl
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import jsonfile
import tailscale

SEV_ORDER = {"ok": 0, "info": 1, "warn": 2, "bad": 3}
NEW_DEVICE_ALERT_S = 7 * 86400     # an unconfirmed new device stays an alert this long (or until marked known)
ARRIVE_FRESH_S = 20 * 60           # a device counts as "home" only while it was seen this recently on the LAN
REPORT_ALERT_S = 12 * 3600         # the weekly report stays in the alerts list this long
DEFAULT_SETTINGS: dict[str, Any] = {
    "report_on": True, "report_day": 6, "report_hour": 9,          # Sunday 09:00 (weekday: Monday = 0)
    "clam_on": True, "clam_day": 5, "clam_hour": 3, "clam_paths": ["~/Downloads"],   # Saturday 03:00
    "tls_hosts": [],                                                 # extra host[:port] to watch (the tunnel's host always)
    "ssh_warn_24h": 10,
}


def item(iid: str, area: str, sev: str, text: str, label: str = "", to: str = "") -> dict[str, Any]:
    return {"id": iid, "area": area, "sev": sev, "text": text, "action": {"label": label, "to": to} if to else None}


def worst(items: Iterable[dict[str, Any]]) -> str:
    return max((i["sev"] for i in items), key=lambda s: SEV_ORDER.get(s, 0), default="ok")


def sort_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(items, key=lambda i: -SEV_ORDER.get(i["sev"], 0))


def ago(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 3600:
        return f"{s // 60} min"
    if s < 2 * 86400:
        return f"{s // 3600} h"
    return f"{s // 86400} days"


# --------------------------------------------------------------------------- status helpers
SEV_LABELS = {"ok": "All clear", "info": "Info", "warn": "Warning", "bad": "Problem"}
SEV_SYMBOLS = {"ok": "[OK]", "info": "[info]", "warn": "[warn]", "bad": "[BAD]"}


def sev_label(sev: str) -> str:
    """A friendly word for a security item's severity, for a chip."""
    s = str(sev or "")
    return SEV_LABELS.get(s, s.title() or "unknown")


def sev_symbol(sev: str) -> str:
    """A short ASCII marker for a severity, so rows scan at a glance."""
    return SEV_SYMBOLS.get(str(sev or ""), "[?]")


def item_line(i: dict[str, Any]) -> str:
    """One line for a security item: severity marker, area and text."""
    x = i or {}
    return f"{sev_symbol(x.get('sev'))} {x.get('area', '?')}: {x.get('text', '')}"


def summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts per severity plus the worst one and a one-liner, for a security card."""
    rows = items or []
    counts = {s: sum(1 for i in rows if i.get("sev") == s) for s in ("ok", "info", "warn", "bad")}
    problems = counts["warn"] + counts["bad"]
    w = "ok"
    for s in ("info", "warn", "bad"):
        if counts[s]:
            w = s
    return {"total": len(rows), **counts, "problems": problems, "worst": w,
            "text": f"{problems} problem{'s' if problems != 1 else ''}" if problems else "all clear"}


def by_area(items: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group security items by area, for a grouped detail screen."""
    out: dict[str, list[dict[str, Any]]] = {}
    for i in items or []:
        out.setdefault(i.get("area") or "Other", []).append(i)
    return out


# --------------------------------------------------------------------------- failed SSH logins

SSH_INVALID = re.compile(r"Invalid user (\S*) from (\S+)")
SSH_FAILED = re.compile(r"Failed (?:password|keyboard-interactive/pam|publickey) for (?!invalid user )(\S+) from (\S+)")


def parse_ssh(text: str, now: Optional[float] = None) -> dict[str, Any]:
    """journalctl -o short-unix output of sshd -> {d1, d7, ips: {ip: n}, users: {user: n}, last}. One attempt per line."""
    now = time.time() if now is None else now
    out: dict[str, Any] = {"d1": 0, "d7": 0, "ips": {}, "users": {}, "last": 0}
    for ln in text.splitlines():
        m = SSH_INVALID.search(ln) or SSH_FAILED.search(ln)
        if not m:
            continue
        try:
            t = float(ln.split(" ", 1)[0])
        except ValueError:
            continue
        if now - t > 7 * 86400:
            continue
        out["d7"] += 1
        if now - t <= 86400:
            out["d1"] += 1
        user, ip = m.group(1) or "?", m.group(2)
        out["ips"][ip] = out["ips"].get(ip, 0) + 1
        out["users"][user] = out["users"].get(user, 0) + 1
        out["last"] = max(out["last"], t)
    return out


def read_ssh_journal() -> tuple[str, str]:
    """(journal text, error). The agent's user reads the journal when it is in the `adm` (or systemd-journal) group."""
    if not shutil.which("journalctl"):
        return "", "journalctl is not available"
    try:
        r = subprocess.run(["journalctl", "-u", "ssh.service", "-u", "sshd.service", "--since", "-7d", "-o", "short-unix",
                            "--no-pager", "-q"], capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        return "", str(e)
    if "insufficient permissions" in (r.stderr + r.stdout) and "sshd" not in r.stdout:
        return "", "the agent's user can't read the system journal (add it to the adm group: sudo usermod -aG adm <user>)"
    return r.stdout, ""


def ssh_items(s: dict[str, Any], error: str = "", warn_24h: int = 10, lan_prefix: str = "") -> list[dict[str, Any]]:
    if error:
        return [item("ssh", "SSH logins", "info", f"Failed SSH logins: not checked - {error}")]
    if not s["d7"]:
        return [item("ssh", "SSH logins", "ok", "No failed SSH logins in 7 days")]
    outside = {ip: n for ip, n in s["ips"].items() if not _local_ip(ip, lan_prefix)}
    top = sorted(s["ips"].items(), key=lambda kv: -kv[1])[:3]
    text = (f"{s['d1']} failed SSH login{'s' if s['d1'] != 1 else ''} in 24 h, {s['d7']} in 7 days"
            f" (most from {', '.join(f'{ip} ×{n}' for ip, n in top)})")
    sev = "warn" if s["d1"] >= warn_24h or (outside and sum(outside.values()) >= warn_24h) else "info"
    return [item("ssh", "SSH logins", sev, text, "Security log", "manager")]


def _local_ip(ip: str, lan_prefix: str) -> bool:
    return ip.startswith(("127.", "::1")) or tailscale.is_tailnet_ip(ip) or (bool(lan_prefix) and ip.startswith(lan_prefix))


# --------------------------------------------------------------------------- ClamAV

CLAM_FOUND = re.compile(r"^(.*?): (.+) FOUND$")


def parse_clam(text: str) -> dict[str, Any]:
    found = [{"path": m.group(1), "sig": m.group(2)} for m in (CLAM_FOUND.match(ln.strip()) for ln in text.splitlines()) if m]
    scanned = re.search(r"Scanned files:\s*(\d+)", text)
    infected = re.search(r"Infected files:\s*(\d+)", text)
    return {"found": found[:50], "infected": int(infected.group(1)) if infected else len(found),
            "files": int(scanned.group(1)) if scanned else None}


def clam_scan(paths: list[str], timeout: float = 6 * 3600) -> dict[str, Any]:
    """One scan with clamd (clamdscan --fdpass, so clamd reads files as this user), else clamscan. Never deletes anything."""
    real = [os.path.expanduser(p) for p in paths if os.path.exists(os.path.expanduser(p))]
    t0 = time.time()
    res: dict[str, Any] = {"t": int(t0), "paths": real, "found": [], "infected": 0, "files": None, "error": "", "secs": 0}
    if not real:
        res["error"] = "none of the folders to scan exist"
        return res
    if shutil.which("clamdscan"):
        cmd = ["clamdscan", "--fdpass", "-m", "-i", *real]
    elif shutil.which("clamscan"):
        cmd = ["nice", "-n", "19", "clamscan", "-r", "-i", *real]
    else:
        res["error"] = "ClamAV is not installed"
        return res
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        res.update(parse_clam(r.stdout))
        if r.returncode == 2:
            res["error"] = (r.stderr.strip().splitlines() or ["scan error"])[-1][:200]
    except subprocess.TimeoutExpired:
        res["error"] = "the scan took too long and was stopped"
    except OSError as e:
        res["error"] = str(e)
    res["secs"] = int(time.time() - t0)
    return res


def clam_items(last: dict[str, Any] | None, installed: bool, clam_on: bool, now: Optional[float] = None) -> list[dict[str, Any]]:
    now = time.time() if now is None else now
    if not installed:
        return [item("clam", "Virus scan", "info", "ClamAV is not installed (install-everything.sh --only=clamav)")]
    if not last:
        return [item("clam", "Virus scan", "info" if clam_on else "warn",
                     "No virus scan yet" + (" - the weekly scan runs on its own" if clam_on else " and the weekly scan is off"),
                     "Scan now", "security:scan")]
    if last.get("infected"):
        names = ", ".join(f"{Path(f['path']).name} ({f['sig']})" for f in last.get("found", [])[:3])
        return [item("clam", "Virus scan", "bad", f"ClamAV found {last['infected']} infected file(s): {names}", "Scan again", "security:scan")]
    when = ago(now - last["t"])
    if last.get("error"):
        return [item("clam", "Virus scan", "warn", f"Last virus scan ({when} ago) failed: {last['error']}", "Scan now", "security:scan")]
    sev = "ok" if now - last["t"] < 8 * 86400 else "warn"
    files = f"{last['files']} files, " if last.get("files") is not None else ""
    return [item("clam", "Virus scan", sev, f"Virus scan {when} ago: {files}nothing found", "Scan now", "security:scan")]


# --------------------------------------------------------------------------- expiry: TLS, Tailscale

def tls_expiry(host: str, port: int = 443, timeout: float = 6) -> tuple[Optional[float], str]:
    """(notAfter as unix time, error)."""
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, port), timeout) as raw, ctx.wrap_socket(raw, server_hostname=host) as s:
            cert = s.getpeercert()
        return float(ssl.cert_time_to_seconds(cert["notAfter"])), ""
    except ssl.SSLCertVerificationError as e:
        return None, f"certificate not valid ({e.verify_message})"
    except (OSError, KeyError, ValueError) as e:
        return None, type(e).__name__ + (f": {e}" if str(e) else "")


def expiry_item(iid: str, area: str, what: str, until: Optional[float], error: str = "", now: Optional[float] = None,
                warn_days: int = 14, bad_days: int = 3, to: str = "") -> dict[str, Any]:
    now = time.time() if now is None else now
    if until is None:
        return item(iid, area, "warn" if error else "info", f"{what}: {error or 'unknown'}", "Open" if to else "", to)
    days = (until - now) / 86400
    date = dt.datetime.fromtimestamp(until).strftime("%Y-%m-%d")
    if days < 0:
        return item(iid, area, "bad", f"{what} EXPIRED on {date}", "Open" if to else "", to)
    sev = "bad" if days < bad_days else "warn" if days < warn_days else "ok"
    return item(iid, area, sev, f"{what} valid until {date} ({int(days)} days)", "Open" if to else "", to)


def tailscale_items(st: dict[str, Any], now: Optional[float] = None) -> list[dict[str, Any]]:
    if not st:
        return [item("ts", "Tailscale", "info", "Tailscale is not installed or not answering")]
    state = st.get("BackendState", "")
    if state == "NeedsLogin":
        return [item("ts", "Tailscale", "warn", "Tailscale waits for you to sign in", "Sign in", "url:" + str(st.get("AuthURL") or ""))
                if st.get("AuthURL") else item("ts", "Tailscale", "warn", "Tailscale waits for you to sign in "
                                               "(docker exec tailscale tailscale up --hostname=homeserver --accept-dns=false)")]
    if state != "Running":
        return [item("ts", "Tailscale", "warn", f"Tailscale is {state or 'not running'}")]
    me = st.get("Self") or {}
    exp = me.get("KeyExpiry")
    if not exp:
        return [item("ts", "Tailscale", "ok", "Tailscale key never expires (expiry off)")]
    try:
        until = dt.datetime.fromisoformat(str(exp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return [item("ts", "Tailscale", "info", f"Tailscale key expiry: {exp}")]
    it = expiry_item("ts", "Tailscale", "Tailscale key", until, now=now, to="url:https://login.tailscale.com/admin/machines")
    if it["sev"] != "ok":
        it["text"] += " - turn key expiry off for this machine in the admin console"
    return [it]


def tailscale_status() -> dict[str, Any]:
    for exe in ("tailscale", os.path.expanduser("~/.local/bin/tailscale")):
        try:
            r = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=8, check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        if r.stdout.strip().startswith("{"):
            try:
                return json.loads(r.stdout)
            except ValueError:
                pass
    return {}


# --------------------------------------------------------------------------- the persistent part

class Center:
    """Known devices, settings, the last ClamAV scan and the weekly reports (security-center.json)."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.lock = threading.RLock()
        self.state: dict[str, Any] = jsonfile.load(self.path, {})
        self.state.setdefault("known", {})
        self.state.setdefault("reports", [])
        # Arrival alarms: mac -> {"on": bool}; presence is remembered so arming a device already at home
        # doesn't fire, and only the change from away -> home sends a phone/watch notification.
        self.state.setdefault("arrivals", {})
        self.state.setdefault("arrival_presence", {})
        self.state["settings"] = {**DEFAULT_SETTINGS, **(self.state.get("settings") or {})}
        self.scanning = False

    def _save(self) -> None:
        with self.lock:
            jsonfile.save(self.path, self.state)

    @property
    def settings(self) -> dict[str, Any]:
        return dict(self.state["settings"])

    def update_settings(self, new: dict[str, Any]) -> dict[str, Any]:
        s = dict(self.state["settings"])   # a wrong value further down must not leave half of the change behind
        for k in ("report_on", "clam_on"):
            if k in new:
                s[k] = bool(new[k])
        for k, hi in (("report_day", 6), ("clam_day", 6), ("report_hour", 23), ("clam_hour", 23), ("ssh_warn_24h", 10_000)):
            if k in new:
                v = int(new[k])
                if not 0 <= v <= hi:
                    raise ValueError(f"{k} must be 0..{hi}")
                s[k] = v
        for k in ("clam_paths", "tls_hosts"):
            if k in new:
                if not isinstance(new[k], list):
                    raise ValueError(f"{k} is a list")
                s[k] = [str(x).strip() for x in new[k] if str(x).strip()][:20]
        with self.lock:
            self.state["settings"] = s
            self._save()
        return dict(s)

    # -- devices
    def baseline(self, now: Optional[float] = None) -> float:
        """When the center started watching: devices first seen before it were already there (listed, no alert)."""
        if not self.state.get("baseline"):
            self.state["baseline"] = int(time.time() if now is None else now)
            self._save()
        return float(self.state["baseline"])

    def mark_known(self, mac: str, name: str = "", now: Optional[float] = None) -> dict[str, Any]:
        mac = mac.lower()
        if not re.fullmatch(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", mac):
            raise ValueError("not a MAC address")
        with self.lock:
            e = {"name": name.strip()[:60], "t": int(time.time() if now is None else now)}
            self.state["known"][mac] = e
            self._save()
            return e

    def unmark(self, mac: str) -> bool:
        with self.lock:
            gone = self.state["known"].pop(mac.lower(), None) is not None
            self._save()
            return gone

    # -- arrival alarms (owner request: warn the phone/watch when a chosen device gets home)
    def arrival_settings(self) -> dict[str, bool]:
        return {m: bool((v or {}).get("on")) for m, v in self.state["arrivals"].items()}

    def set_arrival(self, mac: str, on: bool) -> dict[str, Any]:
        mac = mac.lower()
        if not re.fullmatch(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", mac):
            raise ValueError("not a MAC address")
        with self.lock:
            e = self.state["arrivals"].setdefault(mac, {})
            e["on"] = bool(on)
            if not on:
                self.state["arrival_presence"].pop(mac, None)
            self._save()
        return {"mac": mac, "on": bool(on)}

    def arrival_seen(self, mac: str, present: bool, now: Optional[float] = None) -> None:
        """Seed presence when a device is armed, so one already at home doesn't trigger a false alarm."""
        with self.lock:
            self.state["arrival_presence"][mac.lower()] = {"home": bool(present), "t": int(time.time() if now is None else now)}
            self._save()

    def arrival_alerts(self, seen: dict[str, dict[str, Any]], now: Optional[float] = None) -> list[dict[str, str]]:
        now = time.time() if now is None else now
        armed = [m for m, v in self.state["arrivals"].items() if (v or {}).get("on")]
        if not armed:
            return []
        out: list[dict[str, str]] = []
        changed = False
        with self.lock:
            presence = self.state["arrival_presence"]
            for mac in armed:
                d = seen.get(mac) or {}
                last = float(d.get("last") or 0)
                home = bool(d) and (now - last) <= ARRIVE_FRESH_S
                was = bool((presence.get(mac) or {}).get("home"))
                if home == was:
                    continue
                presence[mac] = {"home": home, "t": int(now)}
                changed = True
                if home:
                    name = d.get("n") or (self.state["known"].get(mac) or {}).get("name") or mac
                    out.append({"id": f"sec:arrive:{mac}:{int(now)}",
                                "x": f"Arrival alarm: {name} ({mac}) connected to Wi-Fi at home"})
            if changed:
                self._save()
        return out

    def devices(self, seen: dict[str, dict[str, Any]], adguard: list[dict[str, Any]] | None = None,
                now: Optional[float] = None) -> dict[str, Any]:
        """Split the network's devices (host_monitor.Network.known: {mac: {n, first, last, ip}}) into known / unknown.
        unknown rows: {mac, ip, name, first, last, new} - new = first seen after the baseline (those alert)."""
        now = time.time() if now is None else now
        base = self.baseline(now)
        known, unknown = [], []
        names = {a.get("ip"): a.get("name") for a in adguard or [] if a.get("ip")}
        for mac, d in seen.items():
            ip = d.get("ip", "")
            row = {"mac": mac, "ip": ip, "name": d.get("n") or names.get(ip) or "", "first": d.get("first", 0), "last": d.get("last", 0)}
            k = self.state["known"].get(mac)
            if k:
                known.append({**row, "name": k.get("name") or row["name"]})
            else:
                unknown.append({**row, "new": row["first"] >= base})
        unknown.sort(key=lambda r: (not r["new"], -r["first"]))
        known.sort(key=lambda r: r["name"].lower() or r["ip"])
        macs_ips = {d.get("ip") for d in seen.values()}
        dns_only = [{"ip": a["ip"], "name": a.get("name", ""), "source": a.get("source", "")} for a in adguard or []
                    if a.get("ip") and a["ip"] not in macs_ips and not str(a["ip"]).startswith(("127.", "::1"))]
        return {"known": known, "unknown": unknown, "dns_only": dns_only[:50]}

    def device_alerts(self, seen: dict[str, dict[str, Any]], now: Optional[float] = None) -> list[dict[str, str]]:
        now = time.time() if now is None else now
        base = self.baseline(now)
        import machine_fit
        out = []
        for mac, d in seen.items():
            if machine_fit.internal_device(str(d.get("ip") or "")):
                continue
            if mac in self.state["known"] or d.get("first", 0) < base or now - d.get("first", 0) > NEW_DEVICE_ALERT_S:
                continue
            out.append({"id": f"sec:dev:{mac}", "x": f"Unknown device on the network: {d.get('n') or d.get('ip', '')} ({mac}) - "
                        "Security center > mark as known"})
        return out[:10]

    # -- weekly report
    def report_due(self, now: Optional[float] = None) -> bool:
        s = self.state["settings"]
        if not s["report_on"]:
            return False
        now = time.time() if now is None else now
        t = dt.datetime.fromtimestamp(now)
        if t.weekday() != s["report_day"] or t.hour < s["report_hour"]:
            return False
        last = (self.state["reports"] or [{}])[-1].get("t", 0)
        return dt.datetime.fromtimestamp(last).date() != t.date() if last else True

    def make_report(self, items: list[dict[str, Any]], now: Optional[float] = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        problems = [i for i in sort_items(items) if i["sev"] in ("warn", "bad")]
        if problems:
            text = (f"Weekly security check: {len(problems)} problem{'s' if len(problems) != 1 else ''} - "
                    + "; ".join(i["text"] for i in problems[:3]) + (" …" if len(problems) > 3 else ""))
        else:
            text = f"Weekly security check: everything OK ({len(items)} checks)"
        rep = {"t": int(now), "day": dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d"), "problems": len(problems),
               "worst": worst(items), "text": text[:400]}
        with self.lock:
            self.state["reports"] = (self.state["reports"] + [rep])[-12:]
            self._save()
        return rep

    def report_alerts(self, now: Optional[float] = None) -> list[dict[str, str]]:
        now = time.time() if now is None else now
        return [{"id": f"sec:weekly:{r['day']}", "x": r["text"]} for r in self.state["reports"][-1:] if now - r["t"] < REPORT_ALERT_S]

    # -- ClamAV schedule
    @property
    def last_scan(self) -> dict[str, Any] | None:
        return self.state.get("clam")

    def scan_due(self, now: Optional[float] = None) -> bool:
        s = self.state["settings"]
        if not s["clam_on"] or self.scanning:
            return False
        now = time.time() if now is None else now
        t = dt.datetime.fromtimestamp(now)
        last = (self.last_scan or {}).get("t", 0)
        if now - last < 6 * 86400:
            return False
        return (t.weekday() == s["clam_day"] and t.hour >= s["clam_hour"]) or now - last > 8 * 86400 and last > 0

    def run_scan(self, scan: Callable[[list[str]], dict[str, Any]] = clam_scan) -> dict[str, Any]:
        self.scanning = True
        try:
            res = scan(list(self.state["settings"]["clam_paths"]))
        finally:
            self.scanning = False
        with self.lock:
            self.state["clam"] = res
            self._save()
        return res

    def scan_alerts(self) -> list[dict[str, str]]:
        last = self.last_scan or {}
        if last.get("infected"):
            return [{"id": f"sec:clam:{last['t']}", "x": f"ClamAV found {last['infected']} infected file(s), e.g. "
                     + (last.get("found") or [{"path": "?"}])[0]["path"]}]
        return []
