"""Cross-device playback progress for movies and TV episodes (2026-11-20).

A phone, watch or WebUI reports where it stopped; the server keeps one small JSON file per account with the
newest place for each film or episode. A place is only wound forwards - a device that was offline cannot put
another device back where it was an hour ago. This is separate from Jellyfin's own resume data: it also covers
the library files the homelab serves itself.

Pure helpers live here so they can be tested without FastAPI; routes_media_progress.py does the I/O.
"""

from __future__ import annotations

import re
import time
from typing import Any

STATE_MAX = 512 * 1024
KEEP = 1000
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def account_name(who: str) -> str:
    """A safe folder name for one account's progress file."""
    return _SAFE.sub("_", str(who or "_owner"))[:64] or "_owner"


def movie_key(iid: str) -> str:
    """The progress key of one film in the local library."""
    return "m:" + str(iid or "").strip()[:200]


def episode_key(series: str, season: Any, episode: Any) -> str:
    """The progress key of one series episode. Series name + numbers, never a full path."""
    try:
        s, e = max(0, int(season)), max(0, int(episode))
    except (TypeError, ValueError):
        s = e = 0
    return "e:" + _SAFE.sub("-", str(series or "").lower()).strip("-")[:120] + f":s{s}e{e}"


def parse_key(key: str) -> dict[str, Any]:
    """Split a progress key for a card: {kind, id} for a film, or {kind, series, season, episode}."""
    k = str(key or "")
    if k.startswith("m:"):
        return {"kind": "movie", "id": k[2:]}
    if k.startswith("e:"):
        bits = k[2:].rsplit(":", 1)
        series = bits[0]
        se = bits[1] if len(bits) > 1 else ""
        m = re.fullmatch(r"s(\d+)e(\d+)", se)
        return {"kind": "episode", "series": series.replace("-", " ").strip(),
                "season": int(m.group(1)) if m else 0, "episode": int(m.group(2)) if m else 0}
    return {"kind": "other", "id": k}


def clean_entry(body: dict[str, Any], old: dict[str, Any] | None = None, now: float | None = None) -> dict[str, Any]:
    """Turn a device report into one stored entry. `event` is start / progress / stop / finished.

    The newest report wins. A stop near the end (or an explicit finished flag) marks the film as watched, so it
    drops out of 'continue watching' but stays recorded as finished.
    """
    old = old if isinstance(old, dict) else {}
    b = body if isinstance(body, dict) else {}
    try:
        pos = max(0.0, float(b.get("pos_s", b.get("position_s", 0)) or 0))
    except (TypeError, ValueError):
        pos = 0.0
    try:
        dur = max(0.0, float(b.get("dur_s", b.get("duration_s", old.get("dur_s", 0))) or 0))
    except (TypeError, ValueError):
        dur = 0.0
    at = b.get("at") if b.get("at") is not None else (time.time() if now is None else now) * 1000
    try:
        at = int(float(at))
    except (TypeError, ValueError):
        at = int((time.time() if now is None else now) * 1000)
    if int(old.get("at") or 0) > at:
        return dict(old)  # a device catching up from offline must not wind the place back
    event = str(b.get("event") or "progress").lower()
    finished = bool(b.get("finished")) or event in ("finished", "done") or (
        event in ("stop", "stopped", "end") and dur > 0 and pos >= dur - 10)
    pct = round(100 * pos / dur, 1) if dur > 0 else 0.0
    return {"pos_s": round(pos, 1), "dur_s": round(dur, 1), "pct": min(100.0, pct),
            "at": at, "event": event, "finished": finished}


def apply(state: dict[str, Any], key: str, body: dict[str, Any], now: float | None = None) -> bool:
    """Apply one report to `state` (in place). Return True if anything changed."""
    progress = state.setdefault("progress", {})
    if not isinstance(progress, dict):
        progress = state["progress"] = {}
    before = progress.get(key)
    entry = clean_entry(body, before, now)
    if before == entry:
        return False
    progress[key] = entry
    return True


def apply_many(state: dict[str, Any], rows: list[dict[str, Any]], now: float | None = None) -> dict[str, int]:
    """Apply a batch of reports (a phone going online after a flight). Older rows never win."""
    got = {"applied": 0, "kept": 0, "bad": 0}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            got["bad"] += 1
            continue
        key = str(row.get("key") or "")
        if not key:
            got["bad"] += 1
            continue
        if apply(state, key, row, now):
            got["applied"] += 1
        else:
            got["kept"] += 1
    prune(state)
    return got


def prune(state: dict[str, Any], keep: int = KEEP) -> None:
    """Keep the store bounded: newest places first, then drop the tail."""
    progress = state.get("progress")
    if not isinstance(progress, dict) or len(progress) <= keep:
        return
    items = sorted(progress.items(), key=lambda kv: int((kv[1] or {}).get("at") or 0), reverse=True)
    state["progress"] = dict(items[:keep])


def resume(state: dict[str, Any], limit: int = 20) -> list[dict[str, Any]]:
    """Continue-watching list: unfinished places with a real position, newest first."""
    progress = state.get("progress") if isinstance(state, dict) else {}
    out = []
    for key, entry in (progress or {}).items():
        if not isinstance(entry, dict) or entry.get("finished") or float(entry.get("pos_s") or 0) < 5:
            continue
        info = parse_key(key)
        out.append({"key": key, **info, "pct": float(entry.get("pct") or 0),
                    "pos_s": float(entry.get("pos_s") or 0), "at": int(entry.get("at") or 0)})
    out.sort(key=lambda r: r["at"], reverse=True)
    return out[: max(0, int(limit))]


def title_of(key: str) -> str:
    """A short title for a progress card, from the key alone."""
    info = parse_key(key)
    if info["kind"] == "movie":
        return str(info["id"]).replace("_", " ")[:80] or "Film"
    if info["kind"] == "episode":
        return f'{info["series"] or "Series"} S{info["season"]:02d}E{info["episode"]:02d}'
    return str(key)[:80]


def progress_line(key: str, entry: dict[str, Any]) -> str:
    """One line for a watch glance or notification."""
    e = entry or {}
    if e.get("finished"):
        return f"{title_of(key)} - watched"
    return f'{title_of(key)} - {int(e.get("pct") or 0)}%'


def summary(state: dict[str, Any]) -> dict[str, Any]:
    """Counts for a home card: films, episodes, in progress and finished."""
    progress = state.get("progress") if isinstance(state, dict) else {}
    out = {"movies": 0, "episodes": 0, "active": 0, "finished": 0, "total": 0}
    for key, entry in (progress or {}).items():
        info, entry = parse_key(key), entry if isinstance(entry, dict) else {}
        out["total"] += 1
        bucket = {"movie": "movies", "episode": "episodes"}.get(info["kind"], "movies")
        out[bucket] += 1
        out["finished" if entry.get("finished") else "active"] += 1
    return out
