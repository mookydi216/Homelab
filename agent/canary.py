"""Tamper alarm (2026-12-20, owner's pick 28). Small hidden files nobody has a reason to touch. Something that encrypts, renames or deletes
everything touches them too; the check runs every minute and sends an alert with the folder and the time.

It only tells: it deletes nothing and stops nothing by itself. Old file versions are not cleaned up while an alarm is open."""

from __future__ import annotations

import hashlib
import os
import random
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import jsonfile
from server_config import CONFIG_PATH

STATE = CONFIG_PATH.parent / "canary.json"
NAMES = (".000-accounts-old.docx", ".zz-family-photos-list.xlsx")     # first and last in a folder: whatever order is used, one comes early
_lock = threading.RLock()


def folders() -> list[Path]:
    h = Path.home()
    out = [h, h / "Books", h / "Music", h / "projects", CONFIG_PATH.parent / "cloud"]
    for c in Path("/mnt").glob("[c-z]"):
        for d in c.glob("Users/*/Documents"):
            if (d.parent / "NTUSER.DAT").exists():
                out += [d, d.parent / "Pictures", d.parent / "Desktop"]
        if c.name != "c":
            out.append(c)
    return [d for d in out if d.is_dir() and os.access(d, os.W_OK)]


def state() -> dict[str, Any]:
    return {"on": True, "files": {}, "alarms": [], "checked": 0, **(jsonfile.load(STATE, {}) or {})}


def _sum(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _content(name: str) -> bytes:
    """Looks like a real Office file from outside (right first bytes), holds only random numbers."""
    return b"PK\x03\x04\x14\x00\x06\x00" + random.Random(name + os.urandom(8).hex()).randbytes(9000)


def place(where: list[Path] | None = None) -> dict[str, Any]:
    with _lock:
        d = state()
        for f in where if where is not None else folders():
            for n in NAMES:
                p = f / n
                if str(p) in d["files"] and p.exists():
                    continue
                if p.exists():
                    continue                                        # a file of that name that is not ours: leave it
                try:
                    p.write_bytes(_content(n))
                    if str(p).startswith("/mnt/"):
                        win = subprocess.run(["wslpath", "-w", str(p)], capture_output=True, text=True, timeout=10, check=False).stdout.strip()
                        subprocess.run(["/mnt/c/Windows/System32/attrib.exe", "+h", win], capture_output=True, timeout=10, check=False)
                    d["files"][str(p)] = {"sum": _sum(p), "size": p.stat().st_size, "t": p.stat().st_mtime}
                except (OSError, subprocess.SubprocessError):
                    pass
        jsonfile.save(STATE, d)
        return {"message": f"{len(d['files'])} bait files in {len({str(Path(x).parent) for x in d['files']})} folders."}


def check() -> dict[str, Any]:
    with _lock:
        d = state()
        if not d["on"]:
            return {"line": "off"}
        if not d["files"]:
            place()
            d = state()
        bad = []
        for name, was in d["files"].items():
            p = Path(name)
            if not p.parent.is_dir() or (name.startswith("/mnt/") and not any(p.parent.iterdir())):
                continue                                            # a drive that is unplugged is not an attack
            try:
                st = p.stat()
                if st.st_size == was["size"] and abs(st.st_mtime - was["t"]) < 2:
                    continue
                if _sum(p) == was["sum"]:
                    was["t"] = st.st_mtime                          # only its date changed (a copy, a backup tool)
                    continue
                what = "changed"
            except FileNotFoundError:
                what = "gone"
            except OSError:
                continue
            if not any(a["file"] == name and not a["ok"] for a in d["alarms"]):
                bad.append({"file": name, "what": what, "at": int(time.time()), "ok": False})
        d["alarms"] = (bad + d["alarms"])[:100]
        d["checked"] = int(time.time())
        jsonfile.save(STATE, d)
        return {"line": f"{len(d['files'])} looked at", "bad": len(bad)}


def open_alarms() -> list[dict[str, Any]]:
    return [a for a in state()["alarms"] if not a["ok"]]


def fine() -> dict[str, Any]:
    """The owner looked: close the alarms and put new bait where it is missing or changed."""
    with _lock:
        d = state()
        for a in d["alarms"]:
            if not a["ok"]:
                a["ok"] = True
                old = d["files"].pop(a["file"], None)
                p = Path(a["file"])
                if old and p.is_file() and p.name in NAMES:
                    p.unlink()
        jsonfile.save(STATE, d)
        return place()


def switch(on: bool) -> dict[str, Any]:
    with _lock:
        d = state()
        d["on"] = on
        if not on:
            for n, was in list(d["files"].items()):                 # remove only our own, unchanged files
                p = Path(n)
                try:
                    if p.name in NAMES and _sum(p) == was["sum"]:
                        p.unlink()
                except OSError:
                    pass
            d["files"] = {}
        jsonfile.save(STATE, d)
    if on:
        return place()
    return {"message": "Off. The bait files are removed."}


def alerts() -> list[dict[str, str]]:
    bad = open_alarms()
    if not bad:
        return []
    where = sorted({str(Path(a["file"]).parent) for a in bad})
    return [{"id": f"canary:{bad[0]['at']}", "x": f"Tamper alarm: {len(bad)} bait file{'s' if len(bad) > 1 else ''} {bad[0]['what']} in {', '.join(where[:3])}. "
             "Something may be changing your files. If it was not you, disconnect the computer from the network and look."}]


def page() -> dict[str, Any]:
    d = state()
    t = lambda x: time.strftime("%d %b %H:%M", time.localtime(x)) if x else "not yet"  # noqa: E731
    return {"on": "on" if d["on"] else "off", "files": len(d["files"]), "checked": t(d["checked"]), "open": len(open_alarms()) or "none",
            "alarms": [{"title": f"{Path(a['file']).parent}", "line": f"{a['what']} · {t(a['at'])} · {'closed' if a['ok'] else 'OPEN'}"} for a in d["alarms"]],
            "folders": [{"title": x} for x in sorted({str(Path(f).parent) for f in d["files"]})]}
