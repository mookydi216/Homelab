"""A small, dependency-free health snapshot of the server for the phone / WebUI.

No psutil, no external commands: disk space from shutil, memory from /proc/meminfo when present, and a
short loopback TCP connect for each interesting port. Everything returned is JSON-safe and read-only.

Run: python test_improvements_batch2.py
"""

from __future__ import annotations

import shutil
import socket
import time
from pathlib import Path
from typing import Any


def disk(path: str | Path = ".") -> dict[str, Any]:
    try:
        u = shutil.disk_usage(str(path))
    except OSError as e:
        return {"ok": False, "error": str(e)[:160]}
    used = u.total - u.free
    return {"ok": True, "total": u.total, "free": u.free, "used": used,
            "percent": round(100 * used / u.total, 1) if u.total else 0}


def memory() -> dict[str, Any]:
    """Linux memory from /proc/meminfo; {} on Windows / macOS (the apps just show disk and ports there)."""
    try:
        lines = Path("/proc/meminfo").read_text(encoding="ascii").splitlines()
    except OSError:
        return {}
    vals = {}
    for line in lines:
        parts = line.split()
        if len(parts) >= 2 and parts[0].rstrip(":") in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
            vals[parts[0].rstrip(":")] = int(parts[1]) * 1024
    total, avail = vals.get("MemTotal", 0), vals.get("MemAvailable", 0)
    return {"total": total, "available": avail, "used": max(0, total - avail),
            "percent": round(100 * (total - avail) / total, 1) if total else 0,
            "swap_total": vals.get("SwapTotal", 0), "swap_free": vals.get("SwapFree", 0)}


def uptime() -> dict[str, Any]:
    """How long the server has been on, from /proc/uptime ({} where that file doesn't exist)."""
    try:
        secs = float(Path("/proc/uptime").read_text(encoding="ascii").split()[0])
    except (OSError, ValueError, IndexError):
        return {}
    days, rest = divmod(int(secs), 86400)
    hours, rest = divmod(rest, 3600)
    mins = rest // 60
    return {"seconds": int(secs), "text": (f"{days} d " if days else "") + f"{hours} h {mins} min"}


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def snapshot(paths: Any = None, ports: Any = None, warn_disk: float = 90, warn_mem: float = 90) -> dict[str, Any]:
    """{ok, disk, memory, ports, warnings, checked}. `paths` / `ports` can be overridden by callers and tests."""
    roots = list(paths) if paths is not None else [Path.home()]
    disks = {str(p): disk(p) for p in roots}
    mem = memory()
    checked_ports = {str(p): port_open(int(p)) for p in (ports if ports is not None else ())}
    warnings: list[str] = []
    for name, d in disks.items():
        if d.get("percent", 0) >= warn_disk:
            warnings.append(f"The disk at {name} is {d['percent']}% full")
    if mem and mem.get("percent", 0) >= warn_mem:
        warnings.append(f"Memory is {mem['percent']}% used")
    return {"ok": not warnings, "disk": disks, "memory": mem, "ports": checked_ports,
            "warnings": warnings, "checked": int(time.time())}
