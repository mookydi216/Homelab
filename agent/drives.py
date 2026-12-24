"""Which drives this machine has, worked out from what is mounted right now (2026-12-19, owner: "the server should adapt to
the different PC and drives, and return to the same thing when back on the ThinkCentre").

Nothing here is saved: on the ThinkCentre /fast, /home and the USB pen show up by themselves, on the Windows laptop (WSL) the
Linux disk and the Windows drives do. Every list of drives (phone, briefing, alerts, file manager, file search) asks this file."""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path
from typing import Any

import psutil

SKIP_FS = ("squashfs", "tmpfs", "overlay", "erofs", "iso9660")
SKIP_AT = ("/snap", "/boot/efi", "/var/lib/docker", "/usr/src", "/usr/lib/", "/init", "/mnt/wslg")
LABELS = {"/": "System", "/fast": "Fast SSD", "/hdd": "Hard disk", "/home": "Home disk", "/boot": "Start-up partition"}
WIN_EVERY_S = 30.0          # the Windows drives go through a slow bridge; not on every 5-second sample
_win: dict[str, Any] = {"at": -1e9, "rows": [], "busy": False}


def is_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/sys/kernel/osrelease").read_text().lower()
    except OSError:
        return False


WSL = is_wsl()


def label(mount: str, wsl: bool | None = None) -> str:
    wsl = WSL if wsl is None else wsl
    if wsl and mount == "/":
        return "Homelab disk"
    m = re.fullmatch(r"/mnt/([a-z])", mount)
    if wsl and m:
        return f"Windows {m[1].upper()}:"
    if mount in LABELS:
        return LABELS[mount]
    name = mount.rstrip("/").rsplit("/", 1)[-1] or mount
    if mount.startswith(("/run/media/", "/media/")):
        return f"USB: {name}"
    return "Safe box" if name == "SafeBox" else name


def windows_mounts(mounts: str | None = None) -> list[str]:
    """/mnt/c, /mnt/d ... as WSL mounts them ([] on any other machine)."""
    if mounts is None:
        if not WSL:
            return []
        try:
            mounts = Path("/proc/mounts").read_text()
        except OSError:
            return []
    return sorted({f[1] for ln in mounts.splitlines() if len(f := ln.split()) > 2 and f[2] in ("9p", "drvfs", "virtiofs")
                   and re.fullmatch(r"/mnt/[a-z]", f[1])})


def _row(mount: str) -> dict[str, Any] | None:
    try:
        u = psutil.disk_usage(mount)
    except OSError:
        return None
    return {"m": mount, "p": round(u.percent), "t": u.total, "f": u.free, "n": label(mount)} if u.total else None


def _read_windows() -> None:
    try:
        _win["rows"] = [{**r, "win": 1} for r in map(_row, windows_mounts()) if r]
    finally:
        _win["busy"] = False


def _windows() -> list[dict[str, Any]]:
    """The last reading; a new one is taken next to it, so a slow Windows drive never holds up the server."""
    if WSL and not _win["busy"] and time.monotonic() - _win["at"] > WIN_EVERY_S:
        _win["at"], _win["busy"] = time.monotonic(), True
        t = threading.Thread(target=_read_windows, daemon=True, name="windows-drives")
        t.start()
        if not _win["rows"]:
            t.join(1.0)          # the very first time: the phone's first answer should already have them
    return list(_win["rows"])


def pick(parts: list[Any], row=_row) -> list[dict[str, Any]]:  # noqa: ANN001
    """One row per real disk; "/" or "/home" names a disk that is mounted in several places (2026-11-22)."""
    by_dev: dict[str, dict[str, Any]] = {}
    rank = lambda m: (m not in ("/", "/home"), m != "/", len(m))  # noqa: E731
    for p in parts:
        if not p.fstype or p.fstype in SKIP_FS or "cdrom" in p.opts or p.mountpoint.startswith(SKIP_AT):
            continue
        old = by_dev.get(p.device)
        if old is not None and rank(old["m"]) <= rank(p.mountpoint):
            continue
        r = row(p.mountpoint)
        if r:
            by_dev[p.device] = r
    return list(by_dev.values())


def current() -> list[dict[str, Any]]:
    """[{m: mount, p: percent used, t: total bytes, f: free bytes, n: name to show, win?: 1}]"""
    return pick(psutil.disk_partitions(all=False)) + _windows()


def extra_places() -> list[str]:
    """The data drives of this machine besides the home folder's (for a file search)."""
    return [d for d in ("/fast", "/hdd") if os.path.ismount(d)]


def two_disks(a: Path, b: Path) -> bool:
    """True when a and its copy b really are on different disks (the Safe box on the laptop is not)."""
    try:
        return a.stat().st_dev != b.stat().st_dev
    except OSError:
        return False


def machine() -> str:
    """A short name for this computer's hardware, so learned "normal" values of another machine aren't compared with it."""
    total = round(psutil.virtual_memory().total / 2**30)
    return f"{'wsl' if WSL else 'linux'}-{psutil.cpu_count()}c-{total}g"
