"""Server copy of the Local AI conversations.

The full Homelab app and the Local AI mini app are different Android packages, so their
SharedPreferences are private to each one. This store is the common home for those chats:
every client pulls the list on open and pushes a conversation whenever it changes. The
phone keeps its local copy for offline use; the server is what makes the two apps agree.

One JSON file per conversation under <config dir>/aichats/<who>/<cid>.json. `who` is
`_owner` for the manager/owner and the account name for a profile session, so accounts
stay separate. No chat text is logged.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

import jsonfile
from server_config import CONFIG_PATH

BASE = CONFIG_PATH.parent / "aichats"
MAX_BYTES = 32 * 1024 * 1024
MAX_CHATS = 200
_META_FIELDS = ("id", "title", "at", "model", "mode", "pin")


def _who_dir(who: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", str(who))[:64] or "_"
    d = BASE / safe
    d.mkdir(parents=True, exist_ok=True)
    return d


def _file(who: str, cid: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", str(cid))[:80]
    if not safe:
        raise ValueError("no conversation id")
    return _who_dir(who) / f"{safe}.json"


def _meta_of(p: Path) -> Path:
    """API-09: a tiny sidecar with just the list fields, so listing does not parse every conversation."""
    return p.with_suffix(".meta")


def _meta_row(c: dict[str, Any]) -> dict[str, Any]:
    row = {k: c.get(k) for k in _META_FIELDS}
    row["id"] = str(row.get("id") or "")
    return row


def _write_meta(p: Path, row: dict[str, Any]) -> None:
    jsonfile.save(_meta_of(p), _meta_row(row))


def _backfill_meta(p: Path, row: dict[str, Any]) -> None:
    """Only while there is still no sidecar: a chat saved since the list was read already wrote a newer one."""
    with jsonfile._lock_for(p):
        if p.exists() and not _meta_of(p).exists():
            _write_meta(p, row)


def list_chats(who: str, full: bool = False) -> list[dict[str, Any]]:
    """List chats. `full=1` also sends the messages, so a client can sync in one call.

    API-09: the normal list path reads small `.meta` sidecars. Old chats without one are parsed once and
    backfilled; a missing/corrupt sidecar always falls back to the authoritative conversation file.
    """
    out: list[dict[str, Any]] = []
    backfill: list[tuple[Path, dict[str, Any]]] = []
    for p in _who_dir(who).glob("*.json"):
        row: dict[str, Any] | None = None
        if not full:
            try:
                meta = json.loads(_meta_of(p).read_text(encoding="utf-8"))
                if isinstance(meta, dict) and meta.get("id"):
                    row = {k: meta.get(k) for k in _META_FIELDS}
            except (OSError, ValueError):
                pass
        if row is None:
            try:
                c = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(c, dict) or not c.get("id"):
                continue
            if full:
                row = c
            else:
                row = _meta_row(c)
                backfill.append((p, row))
        out.append(row)
    for p, row in backfill:
        try:
            _backfill_meta(p, row)
        except (OSError, ValueError, TypeError):
            pass
    out.sort(key=lambda c: int(c.get("at") or 0), reverse=True)
    return out[:MAX_CHATS]


def get_chat(who: str, cid: str) -> dict[str, Any] | None:
    try:
        c = json.loads(_file(who, cid).read_text(encoding="utf-8"))
        return c if isinstance(c, dict) else None
    except (OSError, ValueError):
        return None


def save_chat(who: str, body: dict[str, Any]) -> dict[str, Any]:
    cid = str(body.get("id") or "").strip()
    if not cid or len(cid) > 80:
        raise ValueError("a conversation id is needed")
    record = dict(body)
    record["id"] = cid
    p = _file(who, cid)
    # API-BUG-02: the timestamp check and the atomic replace must be one operation per chat; otherwise two apps
    # can both pass the check and the later file write wins even when it carries the older snapshot.
    with jsonfile._lock_for(p):
        old = get_chat(who, cid) or {}
        # Last write wins. A locally saved chat and a server chat that both changed use the
        # newer `at` (the phone already keeps "(other copy)" for notes; chats are append-only
        # streams where losing the older snapshot would break an in-flight answer).
        if int(record.get("at") or 0) < int(old.get("at") or 0):
            return old
        record["at"] = int(record.get("at") or time.time() * 1000)
        raw = json.dumps(record, ensure_ascii=False).encode("utf-8")
        if len(raw) > MAX_BYTES:
            raise ValueError("this conversation is too big to sync (remove some attached files)")
        # Drop the old list sidecar before the swap: a crash in between leaves no sidecar, and the next
        # list safely falls back to parsing the authoritative conversation file (API-09).
        try:
            _meta_of(p).unlink(missing_ok=True)
        except OSError:
            pass
        fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".chat-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
            os.replace(tmp, p)
            _write_meta(p, record)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return record


def delete_chat(who: str, cid: str) -> None:
    try:
        p = _file(who, cid)
    except ValueError:
        return
    with jsonfile._lock_for(p):
        p.unlink(missing_ok=True)
        try:
            _meta_of(p).unlink(missing_ok=True)
        except OSError:
            pass
