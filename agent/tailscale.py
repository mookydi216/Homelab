"""Tailscale as a second way back to this PC (next to the Cloudflare tunnel): the private tailnet address the phone tries
after the home Wi-Fi and before the tunnel.  `tailscale_url` in config.toml is either a fixed address
(`http://pc.your-tailnet.ts.net:8791` or an https `tailscale serve` address) or "auto" (ask the local `tailscale` for this
machine's MagicDNS name, falling back to its stable tailnet IP when reverse DNS has no name).  Empty = off.  Nothing here
ever turns Funnel (public exposure) on."""

from __future__ import annotations

import ipaddress
import socket
import subprocess
import threading
import time
from typing import Any, Callable

_CACHE: dict[str, tuple[float, str]] = {}
TTL = 60.0
TAILNETS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
_refreshing: set[str] = set()


def _in_background(what: str, fn: Callable[[], None]) -> None:
    """Refresh a cached answer without making anyone wait: asking a Docker-run tailscaled can take many seconds."""
    if what in _refreshing:
        return
    _refreshing.add(what)

    def work() -> None:
        try:
            fn()
        finally:
            _refreshing.discard(what)

    threading.Thread(target=work, daemon=True, name=f"tailscale-{what}").start()


def _status_json() -> dict[str, Any]:
    """Shaped like `tailscale status --json`, but built from `tailscale ip` (fast). The real --json call takes ~15 s or
    more against the Docker-run tailscaled when the disk is busy, which timed out and read as "NotInstalled"."""
    def run(*a: str) -> str:
        r = subprocess.run(["tailscale", *a], capture_output=True, text=True, timeout=10, check=False)  # noqa: S603, S607
        return r.stdout.strip() if r.returncode == 0 else ""
    v4, v6 = run("ip", "-4"), run("ip", "-6")
    if not v4 and not v6:
        return {}
    name = ""
    try:
        name = socket.getfqdn(v4) if v4 else ""
        name = name if name.endswith(".ts.net") else ""
    except OSError:
        pass
    return {"BackendState": "Running", "TailscaleIPs": [x for x in (v4.splitlines()[:1] + v6.splitlines()[:1]) if x],
            "Self": {"DNSName": name}}


def _auto_host(st: dict[str, Any]) -> str:
    """MagicDNS name when there is one, otherwise this node's stable tailnet IP. Several nodes are joined with
    --accept-dns=false, so reverse DNS often has no *.ts.net name even while Tailscale is running."""
    me = st.get("Self") or {}
    name = str(me.get("DNSName", "")).rstrip(".")
    if name:
        return name
    ips = [str(a) for a in (st.get("TailscaleIPs") or me.get("TailscaleIPs") or [])]
    v4 = next((a for a in ips if ":" not in a), "")
    if v4:
        return v4
    v6 = next((a for a in ips if ":" in a), "")
    return f"[{v6}]" if v6 else ""


def resolve(value: str, port: int, status: Callable[[], dict[str, Any]] = _status_json, now: Callable[[], float] = time.time) -> str:
    """The address to hand to apps, or "" when Tailscale is off / not connected."""
    v = str(value or "").strip().rstrip("/")
    if not v or v.lower() in ("none", "off", "false"):
        return ""
    if v.lower() != "auto":
        return v if v.startswith(("http://", "https://")) else f"http://{v}"
    hit = _CACHE.get("auto")
    if hit and now() - hit[0] < TTL:
        return hit[1]
    if hit and status is _status_json:   # also asked for on the event loop (pairing, /v1/tunnel): never block it
        _in_background("address", lambda: _CACHE.update(auto=(time.time(), _auto_url(port, status))))
        return hit[1]
    url = _auto_url(port, status)
    _CACHE["auto"] = (now(), url)
    return url


def _auto_url(port: int, status: Callable[[], dict[str, Any]]) -> str:
    try:
        st = status()
        if st.get("BackendState") == "Running":
            host = _auto_host(st)
            if host:
                return f"http://{host}:{int(port)}"
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return ""


def is_tailnet_ip(ip: str) -> bool:
    """100.64.0.0/10 (Tailscale's CGNAT range) or a Tailscale IPv6 (fd7a:115c:a1e0::/48)."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(a in net for net in TAILNETS)


_INFO: dict[str, tuple[float, dict[str, Any]]] = {}


def _compute(status: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"running": False, "state": "NotInstalled", "ip": "", "ip6": "", "name": "", "login_url": ""}
    try:
        st = status()
        if st:
            me = st.get("Self") or {}
            ips = [str(a) for a in (st.get("TailscaleIPs") or me.get("TailscaleIPs") or [])]
            out.update(state=str(st.get("BackendState") or "Unknown"),
                       ip=next((a for a in ips if ":" not in a), ""), ip6=next((a for a in ips if ":" in a), ""),
                       name=str(me.get("DNSName", "")).rstrip("."),
                       login_url=str(st.get("AuthURL") or "") if st.get("BackendState") == "NeedsLogin" else "")
            out["running"] = out["state"] == "Running" and bool(out["ip"])
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return out


def info(status: Callable[[], dict[str, Any]] = _status_json, now: Callable[[], float] = time.time, ttl: float = 300.0) -> dict[str, Any]:
    """This machine on the tailnet, for the apps: {running, state, ip, ip6, name, login_url}.
    `name` is the MagicDNS name (homeserver.tailXXXX.ts.net); `login_url` is set only while it waits for the owner to sign
    in. Cached for `ttl` seconds; a missing `tailscale` command reads as {running: False, state: "NotInstalled"}.
    Once there is a cached answer, a stale one is returned at once and refreshed in the background: the status call
    takes ~15 s against the Docker-run tailscaled, and blocking on it starved the agent's worker threads (2026-11-15)."""
    hit = _INFO.get("i")
    if hit and now() - hit[0] < ttl:
        return hit[1]
    if hit and status is _status_json:
        _in_background("info", lambda: _INFO.update(i=(time.time(), _compute(status))))
        return hit[1]
    out = _compute(status)
    _INFO["i"] = (now(), out)
    return out


def service_url(i: dict[str, Any], port: int, scheme: str = "http") -> str:
    """http://<100.x>:<port> on the tailnet (MagicDNS name only when the IP is unknown), or "" when Tailscale is
    not up. The IP, because devices joined with `--accept-dns=false` (the Retroid) can't resolve *.ts.net names;
    a node's Tailscale IP is stable."""
    if not i.get("running"):
        return ""
    return f"{scheme}://{i.get('ip') or i.get('name')}:{int(port)}"


# --------------------------------------------------------------------------- status helpers
def connection_label(i: dict[str, Any] | None) -> str:
    """A plain word for the Tailscale connection state, for a settings card."""
    s = i or {}
    if s.get("running"):
        return "connected"
    state = str(s.get("state") or "")
    if state == "NeedsLogin":
        return "needs sign-in"
    if state in ("NotInstalled", ""):
        return "not installed"
    return state.lower() or "unknown"


def connection_line(i: dict[str, Any] | None) -> str:
    """One-line Tailscale status for a watch glance: state and address / name."""
    s = i or {}
    label = connection_label(s)
    where = s.get("ip") or s.get("name") or ""
    return f"Tailscale: {label}" + (f" ({where})" if where and s.get("running") else "")


def needs_login(i: dict[str, Any] | None) -> bool:
    """Whether Tailscale is waiting for the owner to sign in."""
    return str((i or {}).get("state") or "") == "NeedsLogin"


def setup_summary(i: dict[str, Any] | None, port: int) -> dict[str, Any]:
    """A setup card: connected state, the address apps would use and any sign-in link."""
    s = i or {}
    return {"connected": bool(s.get("running")), "label": connection_label(s),
            "url": service_url(s, port), "login_url": str(s.get("login_url") or ""),
            "line": connection_line(s)}


def mode_text(value: str) -> str:
    """Plain language for the configured Tailscale mode value."""
    v = str(value or "").strip().rstrip("/")
    if not v or v.lower() in ("none", "off", "false"):
        return "off"
    if v.lower() == "auto":
        return "automatic (this machine's Tailnet name)"
    return f"fixed address ({v})"
