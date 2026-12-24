"""Bulk listening-place sync for the watch (2026-11-20).

The watch downloads audiobooks so it can listen with no server in reach. When Wi-Fi comes back it sends all the
places it holds in one small request instead of waiting for each book to be played again. This module holds the
pure merge rule; routes_library.py does the key lookup and the file write.
"""

from __future__ import annotations

import time
from typing import Any, Callable


def normalize(row: dict[str, Any], key: str, now: float | None = None) -> dict[str, Any] | None:
    """One watch place -> a book-state entry. Bad rows are ignored, not fatal for the whole batch."""
    if not isinstance(row, dict) or not key:
        return None
    try:
        ms = max(0, int(row.get("ms", 0)))
        dur = max(0, int(row.get("dur", 0)))
    except (TypeError, ValueError):
        return None
    at = row.get("at")
    try:
        at = int(float(at)) if at is not None else int((time.time() if now is None else now) * 1000)
    except (TypeError, ValueError):
        at = int((time.time() if now is None else now) * 1000)
    return {"i": -1, "f": round(ms / dur, 4) if dur else 0.0, "at": at, "ms": ms}


def merge(pos: dict[str, Any], rows: list[dict[str, Any]], resolve: Callable[[str], str],
          now: float | None = None) -> dict[str, int]:
    """Merge a batch of {aid, ms, dur, at} into `pos` in place.

    `resolve(aid)` maps an audiobook id to the book-state key the phone uses. The newer `at` always wins, so a
    watch that was offline for days cannot wind a book back. A missing/deleted audiobook is counted as skipped.
    """
    got = {"applied": 0, "kept": 0, "skipped": 0}
    for row in rows if isinstance(rows, list) else []:
        aid = str((row or {}).get("aid") or "") if isinstance(row, dict) else ""
        try:
            key = resolve(aid) if aid else ""
        except Exception:  # noqa: BLE001 - a deleted audiobook must not stop the other places
            key = ""
        if not key:
            got["skipped"] += 1
            continue
        entry = normalize(row, key, now)
        if entry is None:
            got["skipped"] += 1
            continue
        if int((pos.get(key) or {}).get("at") or 0) > entry["at"]:
            got["kept"] += 1
            continue
        pos[key] = entry
        got["applied"] += 1
    return got


def pending(state: dict[str, Any], rows: list[dict[str, Any]], resolve: Callable[[str], str]) -> list[dict[str, Any]]:
    """The rows this batch would actually change - used for a 'sync places' preview message."""
    pos = (state or {}).get("pos") or {}
    out = []
    for row in rows or []:
        aid = str((row or {}).get("aid") or "") if isinstance(row, dict) else ""
        try:
            key = resolve(aid) if aid else ""
        except Exception:  # noqa: BLE001
            continue
        if key and int((pos.get(key) or {}).get("at") or 0) <= int((row or {}).get("at") or 0):
            out.append(row)
    return out
