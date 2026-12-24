"""Reading for the trip to school or work (owner 2026-12-02: "make the assistants download to the phone the mangas it
thinks I would like or new chapters, then delete after reading, for reading on the trip").

The server only CHOOSES; the phone downloads (the same offline store as "Keep on this phone") and deletes each
chapter once it is read (see TripReading.kt). `pick()` is pure:

  1. continue  - series I have started: the next unread chapters after the last one I read (most recently read first)
  2. new       - chapters saved in the last 7 days that I haven't read, from series I follow / am reading
  3. liked     - series I 👍-rated (or put on my liked list) that I haven't started: their first chapters

Never offered: archived ("read") series, 👎-rated series, chapters in another language, chapters the phone already
holds (``have``), a series more than ``per_series`` times. The total is capped by chapter count and by megabytes.
Tests: test_assistant_trip.py.
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable

PER_SERIES = 4
WEEK_S = 7 * 86400


def _num(c: dict[str, Any]) -> float:
    s = str(c.get("chapter") or "")
    return float(s) if re.fullmatch(r"\d+(?:\.\d+)?", s) else 1e9


def finished(state: dict[str, Any], iid: str) -> bool:
    """Read to the end: an explicit read mark, or a saved place at 97 %+."""
    marks = ((state.get("prefs") or {}).get("read") or {})
    if marks.get(iid) is True:
        return True
    pos = (state.get("pos") or {}).get(iid)
    return isinstance(pos, dict) and float(pos.get("f") or 0) >= 0.97


def started(state: dict[str, Any], iid: str) -> bool:
    marks = ((state.get("prefs") or {}).get("read") or {})
    return marks.get(iid) is True or iid in (state.get("pos") or {})


def _last_read_at(state: dict[str, Any], chapters: list[dict[str, Any]]) -> float:
    t = 0.0
    for c in chapters:
        p = (state.get("pos") or {}).get(c.get("iid"))
        if isinstance(p, dict):
            t = max(t, float(p.get("at") or 0) / 1000.0)
    return t


def pick(series: list[dict[str, Any]], state: dict[str, Any], n: int = 12, max_bytes: int = 150 * 2**20,
         have: set[str] | None = None, liked: Callable[[dict[str, Any]], bool] | None = None,
         disliked: Callable[[dict[str, Any]], bool] | None = None, now: float | None = None,
         per_series: int = PER_SERIES) -> list[dict[str, Any]]:
    """-> [{iid, series, mid, chapter, title, size, why}] in the order they should be read."""
    now = time.time() if now is None else now
    have = have or set()
    liked = liked or (lambda s: s.get("status") in ("liked", "want"))
    disliked = disliked or (lambda s: False)
    out: list[dict[str, Any]] = []
    used: set[str] = set()
    total = 0

    def usable(s: dict[str, Any]) -> list[dict[str, Any]]:
        if s.get("status") == "read" or disliked(s):
            return []
        return [c for c in (s.get("items") or []) if c.get("iid") and str(c.get("lang") or "en").startswith("en")
                or (c.get("iid") and not c.get("lang"))]

    def add(s: dict[str, Any], c: dict[str, Any], why: str) -> bool:
        nonlocal total
        iid = str(c["iid"])
        if iid in used or iid in have or finished(state, iid) or len(out) >= n:
            return False
        size = int(c.get("size") or 0)
        if total + size > max_bytes and out:
            return False
        used.add(iid)
        total += size
        out.append({"iid": iid, "series": str(s.get("title") or ""), "mid": str(s.get("mid") or ""),
                    "chapter": str(c.get("chapter") or ""), "title": str(c.get("name") or "").removesuffix(".cbz"),
                    "size": size, "mtime": int(c.get("mtime") or 0), "why": why})
        return True

    rows = [(s, sorted(usable(s), key=_num)) for s in series]
    rows = [(s, ch) for s, ch in rows if ch]

    # 1. continue what I'm reading: chapters AFTER the furthest one I started, most recently read series first
    cont = [(s, ch) for s, ch in rows if any(started(state, c["iid"]) for c in ch)]
    cont.sort(key=lambda r: -_last_read_at(state, r[1]))
    for s, ch in cont:
        last = max((i for i, c in enumerate(ch) if started(state, c["iid"])), default=-1)
        k = 0
        for c in ch[last + 1:]:
            if k >= per_series:
                break
            if add(s, c, "next in a series you're reading"):
                k += 1

    # 2. new in the last 7 days
    fresh: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    for s, ch in rows:
        if s.get("following") or s.get("status") in ("reading", "to_read"):
            for c in ch:
                m = float(c.get("mtime") or 0)
                if now - m <= WEEK_S and not started(state, c["iid"]):
                    fresh.append((m, s, c))
    fresh.sort(key=lambda r: -r[0])
    per: dict[str, int] = {}
    for _m, s, c in fresh:
        key = str(s.get("title"))
        if per.get(key, 0) < per_series and add(s, c, "new chapter"):
            per[key] = per.get(key, 0) + 1

    # 3. series I like but haven't started
    for s, ch in rows:
        if liked(s) and not any(started(state, c["iid"]) for c in ch):
            for c in ch[:3]:
                add(s, c, "you liked this series")
    return out


def stale_trip_copies(state: dict[str, Any], trip_iids: list[str]) -> list[str]:
    """Which of the phone's trip copies to delete now: the ones read to the end."""
    return [i for i in trip_iids if finished(state, i)]
