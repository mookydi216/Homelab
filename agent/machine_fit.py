"""Fits the Homelab to the computer it runs on right now (2026-12-19; see drives.py for the drives themselves).

* warnings about things that belong to the other computer are dropped or joined into one honest line
* AdGuard listens on this computer's address: it keeps crashing when that address changed (laptop 192.168.8.108 -> .106)
Everything is worked out again each time, so moving back needs no settings."""

from __future__ import annotations

import io
import ipaddress
import os
import re
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Any

import psutil

import drives


def my_addresses() -> set[str]:
    return {a.address for l in psutil.net_if_addrs().values() for a in l if ":" not in a.address or a.address.count(".") == 3}


def lan_ip() -> str:
    import host_monitor
    return host_monitor.network_identity()["ip"]


def away_drive(path: str) -> str:
    """The name of the removable drive this path needs when it is not connected here, else ""."""
    m = re.match(r"(/(?:run/)?media/[^/]+/([^/]+))", str(path or ""))
    return m[2] if m and not os.path.ismount(m[1]) else ""


def internal_device(ip: str) -> bool:
    """A container or a virtual network card of this computer, not something that joined the home network."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for name, addrs in psutil.net_if_addrs().items():
        if name.startswith(("docker", "br-", "veth", "virbr")):
            for x in addrs:
                if x.netmask and x.address.count(".") == 3 and a in ipaddress.ip_network(f"{x.address}/{x.netmask}", strict=False):
                    return True
    return False


def fit_alerts(alerts: list[dict[str, Any]], backup_places: list[str], mounts: set[str] | None = None) -> list[dict[str, Any]]:
    """Drop predictions for drives this computer does not have; say "no backup" once instead of four times."""
    mounts = {d["m"] for d in drives.current()} if mounts is None else mounts
    gone = sorted({d for d in map(away_drive, backup_places) if d})
    all_gone = bool(gone) and all(away_drive(p) for p in backup_places)
    out, joined = [], False
    for a in alerts:
        i = str(a.get("id", ""))
        if i.startswith("full:/") and i[5:] not in mounts:
            continue
        if all_gone and i.startswith(("bk:", "backup:", "sim:", "drill:")):
            joined = True
            continue
        out.append(a)
    if joined:
        out.insert(0, {"id": "backup:away:" + ",".join(gone), "x": f"No backup is being made: the {' and '.join(gone)} drive is not connected to this "
                       "computer. Connect it, or choose another place in Backups."})
    return out


# ------------------------------------------------------------------ AdGuard
CONF = "/opt/adguardhome/conf/AdGuardHome.yaml"


def new_bind(yaml: str, mine: set[str], ip: str) -> str:
    """The settings with every address in dns.bind_hosts that this computer does not have replaced by `ip` ("" = nothing to do)."""
    lines, inside, changed = yaml.splitlines(keepends=True), False, False
    for n, ln in enumerate(lines):
        if re.match(r"\s*bind_hosts:\s*$", ln):
            inside = True
            continue
        m = re.match(r"(\s*-\s*)([0-9.]+)\s*$", ln) if inside else None
        if not m:
            inside = False
            continue
        if m[2] != "0.0.0.0" and m[2] not in mine and ip:
            lines[n] = f"{m[1]}{ip}\n"
            changed = True
    return "".join(lines) if changed else ""


def fit_adguard() -> str:
    """Only touches AdGuard while it is down because its address is gone. Keeps a copy of the settings next to them."""
    d = lambda *a, **k: subprocess.run(["docker", *a], capture_output=True, timeout=60, **k)  # noqa: E731
    st = d("inspect", "adguard", "--format", "{{.State.Status}}").stdout.decode().strip()
    if st not in ("restarting", "exited") or b"cannot assign requested address" not in (lambda r: r.stdout + r.stderr)(d("logs", "--tail", "30", "adguard")):
        return ""
    raw = d("cp", f"adguard:{CONF}", "-").stdout
    try:
        with tarfile.open(fileobj=io.BytesIO(raw)) as t:
            m = t.getmembers()[0]
            old = t.extractfile(m).read()  # type: ignore[union-attr]
    except (tarfile.TarError, IndexError, AttributeError):
        return ""
    ip = lan_ip()
    new = new_bind(old.decode(), my_addresses(), ip)
    if not new:
        return ""

    def put(name: str, body: bytes) -> bool:
        b = io.BytesIO()
        with tarfile.open(fileobj=b, mode="w") as t:
            i = tarfile.TarInfo(name)
            i.size, i.mode, i.uid, i.gid, i.mtime = len(body), m.mode, m.uid, m.gid, int(time.time())
            t.addfile(i, io.BytesIO(body))
        return d("cp", "-a", "-", f"adguard:{os.path.dirname(CONF)}", input=b.getvalue()).returncode == 0
    if not put("AdGuardHome.yaml.before-address", old) or not put("AdGuardHome.yaml", new.encode()):
        return ""
    d("restart", "adguard")
    print(f"machine fit: AdGuard now listens on {ip}", file=sys.stderr)
    return f"AdGuard now listens on {ip}"


def job() -> dict[str, Any]:
    done = fit_adguard()
    return {"did": done, "ip": lan_ip(), "machine": drives.machine()}
