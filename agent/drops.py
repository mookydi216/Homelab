"""Receive links (R6): people who have your link can send you files, and nothing else.

A receive link is a share link of kind "drop" (shares.py): it shows an upload box, never a file list, and
cannot download anything. Every file goes through the same steps before it reaches the owner's cloud:

1. it is written to a hidden `.incoming/` folder, never straight into the cloud tree;
2. it is virus-scanned (ClamAV or Windows Defender, see scan.py); an infected file is deleted and refused;
3. simple types (documents, text, pictures, audio, video, books) are filed into the chosen folder;
   anything else - programs, scripts, archives, unknown types - and anything that could not be scanned
   waits for a manager's Approve on the phone/watch, which shows the file name, its type and size.

The file type is judged by the name AND the first bytes, so `invoice.pdf` that is really a program is
treated as a program. Pure logic plus a small JSON state file, so it is unit-testable.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

import jsonfile

INCOMING = ".incoming"
HOLD_DAYS = 7  # a file nobody approves is deleted after this long

# Simple types that go straight to the owner once they pass the virus scan.
SAFE = {
    "documents": {"pdf", "doc", "docx", "odt", "rtf", "txt", "md", "csv", "tsv", "xls", "xlsx", "ods", "ppt", "pptx", "odp"},
    "pictures": {"jpg", "jpeg", "png", "gif", "webp", "heic", "heif", "bmp", "tif", "tiff"},
    "audio": {"mp3", "wav", "flac", "m4a", "m4b", "ogg", "opus", "aac"},
    "video": {"mp4", "mov", "mkv", "webm", "avi", "m4v"},
    "books": {"epub", "mobi", "azw3", "azw", "fb2", "djvu"},
}
SAFE_EXTS = frozenset().union(*SAFE.values())

# What a few risky types are called, for the approval message.
LABELS = {
    "exe": "Windows program", "msi": "Windows installer", "bat": "Windows script", "cmd": "Windows script",
    "ps1": "PowerShell script", "vbs": "VBScript", "js": "JavaScript", "jar": "Java program", "apk": "Android app",
    "sh": "shell script", "py": "Python script", "dll": "Windows library", "scr": "Windows screensaver program",
    "lnk": "Windows shortcut", "iso": "disk image", "dmg": "Mac disk image", "html": "web page", "htm": "web page",
    "svg": "vector image (can hold scripts)", "zip": "zip archive", "rar": "rar archive", "7z": "7-zip archive",
    "tar": "tar archive", "gz": "compressed archive", "docm": "Word file with macros", "xlsm": "Excel file with macros",
    "pptm": "PowerPoint file with macros",
}

# First bytes of programs and scripts, whatever the file is called.
MAGIC = ((b"MZ", "Windows program"), (b"\x7fELF", "Linux program"), (b"#!", "script"),
         (b"\xcf\xfa\xed\xfe", "Mac program"), (b"\xce\xfa\xed\xfe", "Mac program"), (b"\xca\xfe\xba\xbe", "Java/Mac program"),
         (b"<?php", "PHP script"), (b"<script", "web page with script"), (b"<!doc", "web page"), (b"<html", "web page"))


def extension(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def sniff(head: bytes) -> str:
    """What the first bytes say it is ("" = nothing risky)."""
    start = head[:32].lstrip().lower()
    if head[:2] == b"MZ" and not (32 <= head[2:3][0] < 127 if head[2:3] else True):
        return "Windows program"  # "MZ" then a binary byte; plain text that starts with MZ is not
    for magic, label in MAGIC:
        if magic != b"MZ" and start.startswith(magic.lower()):
            return label
    return ""


def classify(name: str, head: bytes = b"") -> tuple[bool, str]:
    """(simple, what it is). `simple` = may be filed without asking, once it is virus-free."""
    ext = extension(name)
    seen = sniff(head)
    if seen and not (ext in ("txt", "md", "csv", "tsv") and seen == "script"):  # a text file may start with "#!"
        return False, f"{seen}, named .{ext}" if ext in SAFE_EXTS else LABELS.get(ext, seen)
    if ext in SAFE_EXTS:
        group = next(g for g, s in SAFE.items() if ext in s)
        return True, f"{group.rstrip('s') if group != 'audio' else group} (.{ext})"
    return False, LABELS.get(ext) or (f"unknown file type (.{ext})" if ext else "file without a type")


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def human_age(created: int | float, now: float | None = None) -> str:
    """Plain age for an approval row: 'just now', '12 min ago', '3 h ago', '2 days ago'."""
    s = max(0, int((time.time() if now is None else now) - float(created or 0)))
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} h ago"
    return f"{s // 86400} days ago"


class Drops:
    """Files received and the ones waiting for a manager. `scan` is an async (path) -> verdict dict (scan.py)."""

    def __init__(self, path: str | os.PathLike[str], root_of: Callable[[str], Path],
                 scan: Callable[[str], Awaitable[dict[str, Any]]], *, log: Callable[[str, str], None] = lambda k, m: None,
                 on_change: Callable[[], None] = lambda: None, after_store: Callable[[str, Path], None] = lambda o, p: None) -> None:
        self.path = Path(path)
        self.root_of, self.scan, self.log, self.on_change, self.after_store = root_of, scan, log, on_change, after_store
        self._lock = threading.Lock()
        try:
            self.held: dict[str, dict[str, Any]] = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.held = {}

    def _save(self) -> None:
        jsonfile.save(self.path, self.held, indent=1, private=False)

    # ---------------------------------------------------------------- folders
    def incoming_dir(self, owner: str) -> Path:
        d = self.root_of(owner) / INCOMING
        d.mkdir(parents=True, exist_ok=True)
        return d

    @staticmethod
    def _unique(folder: Path, name: str) -> Path:
        dst, n = folder / name, 2
        while dst.exists():
            dst = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
            n += 1
        return dst

    def _file_into(self, owner: str, tmp: Path, folder: str, name: str) -> Path:
        dest_dir = (self.root_of(owner) / folder).resolve()
        base = self.root_of(owner).resolve()
        if dest_dir != base and base not in dest_dir.parents:
            raise ValueError("outside the cloud")
        dest_dir.mkdir(parents=True, exist_ok=True)
        dst = self._unique(dest_dir, name)
        os.replace(tmp, dst)
        self.after_store(owner, dst)
        return dst

    # ---------------------------------------------------------------- receiving
    async def receive(self, owner: str, token: str, folder: str, name: str, tmp: Path, ip: str) -> dict[str, Any]:
        """`tmp` is the finished upload inside `.incoming/`. Returns {"state": "stored"|"held"|"rejected", ...}."""
        with open(tmp, "rb") as fh:
            head = fh.read(64)
        simple, label = classify(name, head)
        size = tmp.stat().st_size
        verdict = await self.scan(str(tmp))
        if verdict.get("ok") is False:
            tmp.unlink(missing_ok=True)
            self.log("drop", f"VIRUS: {name} sent by {ip} to {owner}'s receive link was deleted ({verdict.get('infected')})")
            return {"state": "rejected", "detail": "the file was rejected by the virus scan"}
        scanned = verdict.get("ok") is True
        if simple and scanned:
            dst = self._file_into(owner, tmp, folder, name)
            self.log("drop", f"{dst.name} ({label}, {human_size(size)}) received from {ip} for {owner}")
            return {"state": "stored", "name": dst.name}
        did = secrets.token_urlsafe(9)
        why = ("it is not a simple file type" if not simple else "") + (
            " and " if not simple and not scanned else "") + ("it could not be virus-scanned" if not scanned else "")
        with self._lock:
            self.held[did] = {"id": did, "owner": owner, "token": token, "folder": folder, "name": name, "label": label,
                              "size": size, "ip": ip, "scanned": scanned, "why": why, "tmp": tmp.name, "created": int(time.time())}
            self._save()
        self.log("drop", f"{name} ({label}, {human_size(size)}) from {ip} waits for approval: {why}")
        self.on_change()
        return {"state": "held", "detail": "the owner has to approve this file first"}

    # ---------------------------------------------------------------- approvals
    def alerts(self) -> list[dict[str, str]]:
        """Waiting files, shaped like the pen's approval requests so the phone/watch show Approve / Deny."""
        self._expire()
        return [{"id": f"access:drop:{d['id']}", "aid": f"drop:{d['id']}",
                 "x": f"File for {d['owner']}: {d['name']} - {d['label']}, {human_size(d['size'])}, from {d['ip']}"
                      + ("" if d["scanned"] else " (NOT virus-scanned)") + " - allow it?"}
                for d in list(self.held.values())]

    def pending(self, owner: str | None = None) -> list[dict[str, Any]]:
        return [d for d in list(self.held.values()) if owner is None or d["owner"] == owner]

    def summary(self, owner: str | None = None) -> dict[str, Any]:
        """A status card: waiting files, total size, how many were not scanned and the oldest age."""
        rows = self.pending(owner)
        now = time.time()
        return {"waiting": len(rows), "bytes": sum(int(d.get("size") or 0) for d in rows),
                "unscanned": sum(1 for d in rows if not d.get("scanned")),
                "oldest": max((human_age(d.get("created", now), now) for d in rows), default=""),
                "owners": len({d["owner"] for d in rows})}

    def sorted(self, owner: str | None = None, newest: bool = False) -> list[dict[str, Any]]:
        """Pending files in a stable order (oldest first by default - those expire soonest)."""
        return sorted(self.pending(owner), key=lambda d: int(d.get("created") or 0), reverse=bool(newest))

    def by_type(self, owner: str | None = None) -> list[dict[str, Any]]:
        """Pending files grouped by what they are ('Windows program', 'zip archive', ...), with counts."""
        groups: dict[str, list[dict[str, Any]]] = {}
        for d in self.pending(owner):
            groups.setdefault(d.get("label", "unknown"), []).append(d)
        return [{"label": k, "count": len(v), "bytes": sum(int(d.get("size") or 0) for d in v)}
                for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))]

    def describe(self, d: dict[str, Any], now: float | None = None) -> str:
        """One-line text for an approval row: name, type, size, sender and age."""
        return (f"{d.get('name', 'file')} - {d.get('label', 'unknown')}, {human_size(int(d.get('size') or 0))}, "
                f"from {d.get('ip', '?')}, {human_age(d.get('created', 0), now)}"
                + ("" if d.get("scanned") else " (NOT virus-scanned)"))

    def needs_attention(self, owner: str | None = None) -> list[dict[str, Any]]:
        """Waiting files a manager should look at first: those that were not virus-scanned."""
        return sorted((d for d in self.pending(owner) if not d.get("scanned")),
                      key=lambda d: int(d.get("created") or 0))

    def resolve(self, did: str, ok: bool) -> bool:
        with self._lock:
            d = self.held.pop(did, None)
            if d is None:
                return False
            self._save()
        tmp = self.root_of(d["owner"]) / INCOMING / d["tmp"]
        if not ok or not tmp.exists():
            tmp.unlink(missing_ok=True)
            self.log("drop", f"{d['name']} from {d['ip']} was " + ("denied and deleted" if not ok else "already gone"))
        else:
            dst = self._file_into(d["owner"], tmp, d["folder"], d["name"])
            self.log("drop", f"{dst.name} from {d['ip']} approved and filed for {d['owner']}")
        self.on_change()
        return True

    def _expire(self) -> None:
        old = [i for i, d in list(self.held.items()) if d["created"] < time.time() - HOLD_DAYS * 86400]
        for i in old:
            self.resolve(i, False)
