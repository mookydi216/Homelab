"""Questarr-style modern PC games section (separate from retro ROMs).

This is a lightweight local catalog/state, not a duplicate downloader. Actual file transfer uses
existing download/PC file routes; saves use game_save_bridge/retro_sync slots.
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Any

import jsonfile


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return s[:80] or f"game-{int(time.time())}"


class GameStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()       # the games list is read and marked from worker threads too
        self.state: dict[str, Any] = {"games": {}, "wanted": []}
        self._load()

    def _load(self) -> None:
        data = jsonfile.load(self.path, self.state)
        if isinstance(data, dict):
            self.state.update({k: v for k, v in data.items() if k in ("games", "wanted")})
        self.state.setdefault("games", {})
        self.state.setdefault("wanted", [])

    def _save(self) -> None:
        jsonfile.save(self.path, self.state)

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = []
            for gid, g in (self.state.get("games") or {}).items():
                if isinstance(g, dict):
                    row = {"id": gid, **g}
                    rows.append(row)
            rows.sort(key=lambda r: (str(r.get("status") or ""), str(r.get("title") or "").lower()))
            return rows

    def get(self, gid: str) -> dict[str, Any] | None:
        g = (self.state.get("games") or {}).get(gid)
        return {"id": gid, **g} if isinstance(g, dict) else None

    def upsert(self, title: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            gid = str(fields.pop("id", "") or slug(title))
            games = self.state.setdefault("games", {})
            cur = games.get(gid) if isinstance(games.get(gid), dict) else {}
            new = title.strip()
            row = {**cur, **{k: v for k, v in fields.items() if v is not None}}
            row["title"] = new if new and (new != gid or not cur) else cur.get("title") or gid   # sent with only an id: keep the name
            row.setdefault("status", "wanted")  # wanted|downloading|ready|installed
            row.setdefault("platform", "pc")
            row.setdefault("save_slot", f"pc/{gid}")
            row.setdefault("notes", "")
            row.setdefault("added", cur.get("added") or _now())
            row["updated"] = _now()
            games[gid] = row
            self._save()
            return {"id": gid, **row}

    def remove(self, gid: str) -> bool:
        with self._lock:
            games = self.state.setdefault("games", {})
            if gid not in games:
                return False
            del games[gid]
            self._save()
            return True

    def mark(self, gid: str, status: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            row = self.get(gid)
            if not row:
                raise KeyError(gid)
            row.update({k: v for k, v in fields.items() if v is not None})
            row["status"] = status
            row["updated"] = _now()
            self.state.setdefault("games", {})[gid] = {k: v for k, v in row.items() if k != "id"}
            self._save()
            return row
