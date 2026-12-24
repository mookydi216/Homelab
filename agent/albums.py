"""Shared albums (F4): one account shares a folder of its cloud with other accounts, read-only or
read-write ("can add photos").

The files stay in the owner's cloud and count against the owner's storage limit. Members reach them
only through the album routes, which check membership on every request and never leave the album's
folder. Members can view, download and (with write) add files - never delete or overwrite them.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

import jsonfile

ROLES = ("read", "write")


class AlbumError(ValueError):
    pass


class Albums:
    """The albums, kept in albums.json beside config.toml."""

    def __init__(self, path: str | os.PathLike[str], protect: Callable[[Path], None] = lambda p: None) -> None:
        self.path = Path(path)
        self.protect = protect
        self._lock = threading.Lock()
        self._mtime = -1.0
        self.state: dict[str, Any] = {}
        self._fresh()

    def _fresh(self) -> None:
        """Read the file again when something else (`agent.py account delete`) changed it."""
        try:
            m = self.path.stat().st_mtime
        except OSError:
            m = 0.0
        if m != self._mtime:
            try:
                self.state = json.loads(self.path.read_text())
            except (OSError, ValueError):
                self.state = {}
            self.state.setdefault("albums", {})
            self._mtime = m

    def _save(self) -> None:
        jsonfile.save(self.path, self.state, indent=1, private=False)
        self.protect(self.path)
        self._mtime = self.path.stat().st_mtime

    @property
    def all(self) -> dict[str, dict[str, Any]]:
        self._fresh()
        return self.state["albums"]

    def create(self, owner: str, path: str, name: str = "") -> dict[str, Any]:
        path = path.strip("/")
        name = (name or path.rsplit("/", 1)[-1] or "Album").strip()[:60]
        if not path:
            raise AlbumError("pick a folder, not the whole cloud")
        if any(a["owner"] == owner and a["path"] == path for a in self.all.values()):
            raise AlbumError("that folder is already an album")
        aid = secrets.token_hex(6)
        with self._lock:
            self.all[aid] = {"owner": owner, "path": path, "name": name, "members": {}, "created": int(time.time())}
            self._save()
        return self.public(aid, owner)

    def public(self, aid: str, viewer: str | None = None) -> dict[str, Any]:
        a = self.all[aid]
        return {"id": aid, "name": a["name"], "owner": a["owner"], "path": a["path"] if viewer in (None, a["owner"]) else "",
                "role": self.role(aid, viewer) if viewer else "",
                "members": [{"name": m, "role": r} for m, r in sorted(a["members"].items())]
                if viewer in (None, a["owner"]) else [], "count": len(a["members"])}

    def role(self, aid: str, name: str | None) -> str:
        """"owner", "write", "read" or "" (not in it)."""
        a = self.all.get(aid)
        if not a or not name:
            return ""
        return "owner" if a["owner"] == name else a["members"].get(name, "")

    def for_account(self, name: str) -> list[dict[str, Any]]:
        mine = [aid for aid in self.all if self.role(aid, name)]
        return sorted((self.public(aid, name) for aid in mine), key=lambda a: (a["role"] != "owner", a["name"].lower()))

    def list(self) -> list[dict[str, Any]]:
        return sorted((self.public(aid) for aid in self.all), key=lambda a: (a["owner"], a["name"].lower()))

    def _owned(self, aid: str, by: str) -> dict[str, Any]:
        a = self.all.get(aid)
        if not a or a["owner"] != by:
            raise KeyError(aid)
        return a

    def set_member(self, aid: str, by: str, member: str, role: str) -> None:
        a = self._owned(aid, by)
        if role not in ROLES:
            raise AlbumError("role is read or write")
        if member == by:
            raise AlbumError("you already own this album")
        with self._lock:
            a["members"][member] = role
            self._save()

    def remove_member(self, aid: str, by: str, member: str) -> bool:
        """The owner removes someone, or a member leaves."""
        a = self.all.get(aid)
        if not a or (by != a["owner"] and by != member) or member not in a["members"]:
            return False
        with self._lock:
            del a["members"][member]
            self._save()
        return True

    def rename(self, aid: str, by: str, name: str) -> None:
        a = self._owned(aid, by)
        if not name.strip():
            raise AlbumError("give it a name")
        with self._lock:
            a["name"] = name.strip()[:60]
            self._save()

    def delete(self, aid: str, by: str | None = None) -> bool:
        """Stop sharing (the owner, or a manager with by=None). The folder and its files stay."""
        a = self.all.get(aid)
        if not a or (by is not None and a["owner"] != by):
            return False
        with self._lock:
            del self.all[aid]
            self._save()
        return True

    def forget_account(self, name: str) -> None:
        """An account was deleted: its albums go, and it leaves everyone else's."""
        with self._lock:
            for aid in [aid for aid, a in self.all.items() if a["owner"] == name]:
                del self.all[aid]
            for a in self.all.values():
                a["members"].pop(name, None)
            self._save()


    def for_owner(self, owner: str) -> list[dict[str, Any]]:
        """Albums one account owns, newest first (for an owner's settings list)."""
        rows = [aid for aid, a in self.all.items() if a["owner"] == owner]
        return sorted((self.public(aid, owner) for aid in rows), key=lambda a: -self.all[a["id"]].get("created", 0))

    def memberships(self, name: str) -> list[dict[str, Any]]:
        """Albums shared with an account (not the ones it owns), with its role."""
        return [a for a in self.for_account(name) if a["role"] != "owner"]

    def can(self, aid: str, name: str | None, level: str = "read") -> bool:
        """Does `name` have at least `level` access ('read', 'write', 'owner')? Never raises."""
        role = self.role(aid, name)
        order = {"read": 1, "write": 2, "owner": 3}
        return order.get(role, 0) >= order.get(level, 1)

    def search(self, q: str, viewer: str | None = None) -> list[dict[str, Any]]:
        """Find albums by name or folder path (and owner for a manager), for a settings search box."""
        words = [w for w in str(q or "").lower().split() if w]
        if not words:
            return self.list() if viewer is None else self.for_account(viewer)
        rows = self.list() if viewer is None else self.for_account(viewer)
        return [a for a in rows if all(w in f"{a['name']} {a['path']} {a['owner']}".lower() for w in words)]

    def summary(self, owner: str | None = None) -> dict[str, Any]:
        """One status card: album count, member count and read / write splits (optionally for one owner)."""
        rows = [a for a in self.all.values() if owner is None or a["owner"] == owner]
        members = [m for a in rows for m in a["members"].values()]
        return {"albums": len(rows), "members": len(members),
                "read": sum(1 for r in members if r == "read"), "write": sum(1 for r in members if r == "write"),
                "owners": len({a["owner"] for a in rows})}


def inside(root: Path, rel: str) -> Path:
    """`rel` inside the album folder `root`, refusing `..`, hidden names and links that lead outside."""
    base = root.resolve()
    rel = rel.replace("\\", "/").strip("/")
    if any(p.startswith(".") for p in rel.split("/") if p):
        raise AlbumError("not in the album")
    p = (base / rel).resolve() if rel else base
    if p != base and base not in p.parents:
        raise AlbumError("not in the album")
    return p


def free_name(folder: Path, name: str) -> Path:
    """A new file name in `folder`: never over an existing file."""
    name = os.path.basename(name.replace("\\", "/")).strip()
    if not name or name.startswith(".") or name.endswith(".part") or re.search(r"[\x00-\x1f]", name):
        raise AlbumError("bad file name")
    dst, n = folder / name, 2
    while dst.exists():
        dst = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
        n += 1
    return dst
