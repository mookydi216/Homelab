"""Clipboard tunnel: text copied on one device shows up on the others. Items are kept for 7 days
(pinned ones until removed) and only ever sent over the encrypted channel; the file on disk is encrypted with a key made
from the agent's token (so the file alone is useless). One clipboard per owner / per account."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any

import jsonfile
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAX_ITEMS = 100   # 2026-12-07 (owner: "improve the clipboard way more"): longer history, kept across restarts
MAX_BYTES = 64 * 1024
TTL = 7 * 24 * 3600


class Clipboard:
    def __init__(self, path: str | os.PathLike[str], token: str) -> None:
        self.path = Path(path)
        k = hmac.new(token.encode(), b"homelab-clipboard/v1", hashlib.sha256).digest()
        self.aead = AESGCM(k)
        self.boards: dict[str, list[dict[str, Any]]] = {}
        self._load()

    # -- on disk (encrypted)
    def _load(self) -> None:
        try:
            blob = base64.b64decode(self.path.read_text())
            data = json.loads(self.aead.decrypt(blob[:12], blob[12:], b"clip"))
            now = time.time()
            self.boards = {who: [i for i in items if i.get("pin") or now - i.get("t", 0) < TTL] for who, items in data.items()}
        except Exception:  # noqa: BLE001 - missing, damaged or from another token: start empty
            self.boards = {}

    def _save(self) -> None:
        data = {who: list(items) for who, items in self.boards.items()}
        data = {w: i for w, i in data.items() if i}
        if not data:
            self.path.unlink(missing_ok=True)
            return
        nonce = os.urandom(12)
        jsonfile.write(self.path, base64.b64encode(nonce + self.aead.encrypt(nonce, json.dumps(data).encode(), b"clip")).decode())

    # -- use
    def _gc(self, who: str, now: float) -> list[dict[str, Any]]:
        items = [i for i in self.boards.get(who, []) if i.get("pin") or now - i["t"] < TTL]
        self.boards[who] = items
        return items

    def add(self, who: str, text: str, source: str = "", pin: bool = False, now: float | None = None) -> dict[str, Any]:
        now = now or time.time()
        if not text.strip():
            raise ValueError("nothing to copy")
        if len(text.encode()) > MAX_BYTES:
            raise ValueError("that is too long (64 KB at most)")
        items = self._gc(who, now)
        if items and items[0]["x"] == text:  # copying the same thing twice just refreshes it
            items[0].update(t=now, src=source or items[0]["src"], pin=pin or items[0].get("pin", False))
            item = items[0]
        else:
            item = {"id": secrets.token_hex(4), "x": text, "src": source[:30], "t": now, "pin": bool(pin)}
            items.insert(0, item)
        unpinned = [i for i in items if not i.get("pin")]
        for i in unpinned[MAX_ITEMS:]:
            items.remove(i)
        self._save()
        return item

    def list(self, who: str, now: float | None = None) -> list[dict[str, Any]]:
        now = now or time.time()
        return [{**i, "kind": kind_of(i["x"]), "ago": ago(now - i["t"]), "pinned": " · 📌 pinned" if i.get("pin") else ""}
                for i in self._gc(who, now)]

    def newest(self, who: str) -> dict[str, Any] | None:
        items = self.list(who)
        return items[0] if items else None

    def pin(self, who: str, iid: str, on: bool) -> bool:
        for i in self.boards.get(who, []):
            if i["id"] == iid:
                i["pin"] = bool(on)
                self._save()
                return True
        return False

    def delete(self, who: str, iid: str) -> bool:
        items = self.boards.get(who, [])
        for i in items:
            if i["id"] == iid:
                items.remove(i)
                self._save()
                return True
        return False

    def clear(self, who: str) -> None:
        self.boards[who] = [i for i in self.boards.get(who, []) if i.get("pin")]
        self._save()          # or the cleared text would be back after a restart

    def search(self, who: str, query: str, limit: int = 50) -> list[dict[str, Any]]:
        """Clipboard items whose text holds every word of `query`, newest first."""
        words = [w for w in str(query or "").lower().split() if w]
        if not words:
            return self.list(who)
        return [i for i in self.list(who) if all(w in i.get("x", "").lower() for w in words)][: max(1, min(int(limit), 200))]

    def stats(self, who: str) -> dict[str, Any]:
        """A small status card: how many items are held / pinned, their size and the newest time."""
        items = self.list(who)
        return {"items": len(items), "pinned": sum(1 for i in items if i.get("pin")),
                "bytes": sum(len(i.get("x", "").encode()) for i in items),
                "newest": max((i.get("t", 0) for i in items), default=0)}

    def export_text(self, who: str) -> str:
        """Pinned clipboard items as JSON text, for a backup (the others expire by themselves)."""
        return json.dumps([i for i in self.list(who) if i.get("pin")], indent=1, sort_keys=True)

    def import_text(self, who: str, data: str) -> dict[str, Any]:
        """Restore pinned items saved by `export_text()` (re-adds them without losing the current ones)."""
        try:
            rows = json.loads(data)
        except (TypeError, ValueError):
            raise ValueError("not a clipboard backup") from None
        if not isinstance(rows, list):
            raise ValueError("not a clipboard backup")
        added = 0
        for r in rows:
            if isinstance(r, dict) and str(r.get("x", "")).strip():
                self.add(who, str(r["x"]), str(r.get("src", ""))[:30], pin=True)
                added += 1
        return {"added": added, "total": len(self.list(who))}


def kind_of(text: str) -> str:
    """What a copied thing is, for the list: link, email, phone, code (one-time code), address, number or text."""
    t = text.strip()
    if re.fullmatch(r"https?://\S+", t):
        return "🔗 link"
    if re.fullmatch(r"[\w.+-]+@[\w-]+\.[\w.-]+", t):
        return "✉ email"
    if re.fullmatch(r"\+?[\d ()-]{8,18}", t):
        return "📞 phone"
    if re.fullmatch(r"\d{4,8}", t):
        return "🔑 code"
    if re.fullmatch(r"-?[\d.,]+", t):
        return "# number"
    if "\n" in t and re.search(r"[{};=()]", t):
        return "⌨ code snippet"
    return "📝 text"


def ago(seconds: float) -> str:
    s = max(0, int(seconds))
    return "now" if s < 60 else f"{s // 60} min ago" if s < 3600 else f"{s // 3600} h ago" if s < 86400 else f"{s // 86400} d ago"
