"""Folders one account shares with another (owner request, 2026-11-16: "file/folder sharing between web accounts,
read-only or read-write").

A grant: owner + a folder in the owner's cloud + the account it is shared with + mode ("r" or "rw"). The other account
sees it in its own cloud as  "Shared with me/<owner>/<folder name>/...", which `resolve` maps back to the owner's real
folder - never above it. Only the owner adds or removes grants. Writes need "rw" and count against the owner's quota.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any

import jsonfile

SHARED = "Shared with me"


class GrantError(ValueError):
    pass


def _clean(rel: str) -> str:
    parts = [p for p in str(rel or "").replace("\\", "/").split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts) or any("\x00" in p for p in parts):
        raise GrantError("bad path")
    return "/".join(parts)


class Grants:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        try:
            self.items: list[dict[str, Any]] = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.items = []

    def _save(self) -> None:
        jsonfile.save(self.path, self.items)

    @staticmethod
    def label(g: dict[str, Any]) -> str:
        return PurePosixPath(g["path"]).name or "Cloud"

    def add(self, owner: str, rel: str, to: str, mode: str) -> dict[str, Any]:
        rel = _clean(rel)
        if mode not in ("r", "rw"):
            raise GrantError("mode must be r (read-only) or rw (read and write)")
        if not to or to == owner:
            raise GrantError("share with another account")
        if rel.split("/")[0] == SHARED:
            raise GrantError("a folder shared with you can't be shared on")
        with self._lock:
            for g in self.items:   # same folder to the same account: just change the mode
                if g["owner"] == owner and g["path"] == rel and g["to"] == to:
                    g["mode"] = mode
                    self._save()
                    return g
            if any(g["owner"] == owner and g["to"] == to and self.label(g) == (PurePosixPath(rel).name or "Cloud") for g in self.items):
                raise GrantError("you already share a folder with that name with this account - rename one first")
            g = {"id": secrets.token_hex(6), "owner": owner, "path": rel, "to": to, "mode": mode, "t": int(time.time())}
            self.items.append(g)
            self._save()
            return g

    def remove(self, gid: str, owner: str) -> bool:
        with self._lock:
            n = len(self.items)
            self.items = [g for g in self.items if not (g["id"] == gid and g["owner"] == owner)]
            if len(self.items) != n:
                self._save()
                return True
            return False

    def drop_account(self, name: str) -> None:
        """An account was deleted: its grants (given and received) go with it."""
        with self._lock:
            self.items = [g for g in self.items if g["owner"] != name and g["to"] != name]
            self._save()

    def given(self, owner: str) -> list[dict[str, Any]]:
        return [dict(g) for g in self.items if g["owner"] == owner]

    def received(self, to: str) -> list[dict[str, Any]]:
        return [dict(g) for g in self.items if g["to"] == to]

    def is_shared_path(self, rel: str) -> bool:
        return (str(rel or "").replace("\\", "/").strip("/").split("/") or [""])[0] == SHARED

    def resolve(self, viewer: str, rel: str) -> tuple[str, str, str] | None:
        """'Shared with me/<owner>/<label>/rest' -> (owner, owner's path, mode); None if `rel` is the viewer's own.
        Raises GrantError for a shared path that isn't (or is no longer) shared with the viewer."""
        rel = _clean(rel)
        parts = rel.split("/") if rel else []
        if not parts or parts[0] != SHARED:
            return None
        if len(parts) < 3:
            raise GrantError("open a shared folder")
        owner, label, rest = parts[1], parts[2], parts[3:]
        for g in self.items:
            if g["to"] == viewer and g["owner"] == owner and self.label(g) == label:
                return owner, "/".join([p for p in [g["path"], *rest] if p]), g["mode"]
        raise GrantError("this folder isn't shared with you (any more)")

    def virtual_list(self, viewer: str, rel: str) -> list[dict[str, Any]] | None:
        """The two made-up folder levels: 'Shared with me' (one folder per owner) and 'Shared with me/<owner>'."""
        parts = [p for p in _clean(rel).split("/") if p]
        mine = self.received(viewer)
        if parts == [SHARED]:
            return [{"name": o, "dir": True, "size": 0, "mtime": max(g["t"] for g in mine if g["owner"] == o)}
                    for o in sorted({g["owner"] for g in mine})]
        if len(parts) == 2 and parts[0] == SHARED:
            return [{"name": self.label(g), "dir": True, "size": 0, "mtime": g["t"], "shared": True, "mode": g["mode"]}
                    for g in mine if g["owner"] == parts[1]]
        return None


# --------------------------------------------------------------------------- status helpers
def mode_word(mode: str) -> str:
    """A plain word for a share's access mode."""
    return "read and write" if str(mode) == "rw" else "read only"


def grant_line(g: dict[str, Any]) -> str:
    """One line for a shared folder: name, who it is shared with and the mode."""
    grant = g or {}
    label = PurePosixPath(str(grant.get("path") or "")).name or "Cloud"
    return f"{label} → {grant.get('to') or '?'} - {mode_word(grant.get('mode'))}"


def given_summary(given: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for folders an account shares out."""
    rows = given or []
    rw = sum(1 for g in rows if g.get("mode") == "rw")
    return {"given": len(rows), "writable": rw, "read_only": len(rows) - rw,
            "text": f"{len(rows)} folder{'s' if len(rows) != 1 else ''} shared out ({rw} writable)"}


def received_summary(received: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for folders shared with an account."""
    rows = received or []
    owners = sorted({str(g.get("owner")) for g in rows if g.get("owner")})
    return {"received": len(rows), "owners": owners,
            "text": f"{len(rows)} folder{'s' if len(rows) != 1 else ''} from {len(owners)} account{'s' if len(owners) != 1 else ''}"}


def grant_age(g: dict[str, Any], now: float | None = None) -> str:
    """How long ago a folder was shared, in plain words."""
    t = float((g or {}).get("t") or 0)
    if not t:
        return "unknown"
    days = max(0, int(((time.time() if now is None else now) - t) / 86400))
    return "today" if days == 0 else f"{days} day{'s' if days != 1 else ''} ago"
