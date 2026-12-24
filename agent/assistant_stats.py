"""Questions about the owner's own history (E3) and "where was I?" (E1), answered from the assistant's event log.

Pure: `answer(text, events, now)` -> str | None (None = not a stats question), `where_was_i(events, now)` -> str.
Events are assistant_db rows {ts, kind, subject, value}. Windows: today, yesterday, last weekend, this/last week,
this/last month, this/last year. Tests: test_assistant_stats.py.
"""

from __future__ import annotations

import re
import time
from typing import Any

_Q = re.compile(r"^\s*(?:how many|what(?: \w+)? (?:did|have) i|which (?:\w+ )?did i|how much did i)\b", re.I)
_WHERE = re.compile(r"\bwhere was i\b|\bcatch me up\b|\bwhat was i (?:doing|watching|reading)\b", re.I)
KINDS = {"book": ("read_book",), "books": ("read_book",), "manga": ("read_manga",), "chapter": ("read_manga",), "chapters": ("read_manga",),
         "watch": ("watch",), "watched": ("watch",), "episode": ("watch",), "episodes": ("watch",), "film": ("watch",), "films": ("watch",),
         "movie": ("watch",), "movies": ("watch",), "anime": ("watch",), "show": ("watch",), "shows": ("watch",), "read": ("read_book", "read_manga"),
         "listen": ("listen", "music", "play"), "listened": ("listen", "music", "play"), "audiobook": ("listen",), "audiobooks": ("listen",),
         "music": ("music",), "song": ("music",), "songs": ("music",)}


def is_stats(text: str) -> bool:
    return bool(_Q.match(text or ""))


def is_where(text: str) -> bool:
    return bool(_WHERE.search(text or ""))


def window(text: str, now: float) -> tuple[float, float, str]:
    t = time.localtime(now)
    day0 = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
    low = text.lower()
    if "yesterday" in low:
        return day0 - 86400, day0, "yesterday"
    if "last weekend" in low:
        back = (t.tm_wday - 5) % 7 or 7
        sat = day0 - back * 86400
        return sat, sat + 2 * 86400, "last weekend"
    if "last week" in low:
        mon = day0 - t.tm_wday * 86400
        return mon - 7 * 86400, mon, "last week"
    if "this week" in low:
        return day0 - t.tm_wday * 86400, now, "this week"
    if "last month" in low:
        y, m = (t.tm_year, t.tm_mon - 1) if t.tm_mon > 1 else (t.tm_year - 1, 12)
        return time.mktime((y, m, 1, 0, 0, 0, 0, 0, -1)), time.mktime((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, -1)), "last month"
    if "this month" in low:
        return time.mktime((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, -1)), now, "this month"
    if "last year" in low:
        return time.mktime((t.tm_year - 1, 1, 1, 0, 0, 0, 0, 0, -1)), time.mktime((t.tm_year, 1, 1, 0, 0, 0, 0, 0, -1)), "last year"
    if "this year" in low:
        return time.mktime((t.tm_year, 1, 1, 0, 0, 0, 0, 0, -1)), now, "this year"
    if "today" in low:
        return day0, now, "today"
    return now - 7 * 86400, now, "in the last 7 days"


def answer(text: str, events: list[dict[str, Any]], now: float | None = None) -> str | None:
    if not is_stats(text):
        return None
    now = time.time() if now is None else now
    lo, hi, label = window(text, now)
    kinds: tuple[str, ...] = ()
    for w in re.findall(r"[a-z]+", text.lower()):
        if w in KINDS:
            kinds = KINDS[w]
            break
    if not kinds:
        return "I can count what you watched, read or listened to - say which, and when."
    subjects: dict[str, int] = {}
    for e in events:
        if e.get("kind") in kinds and lo <= float(e.get("ts") or 0) < hi and e.get("subject") and not re.fullmatch(r"[0-9a-f]{10,}", str(e["subject"])):
            subjects[str(e["subject"])] = subjects.get(str(e["subject"]), 0) + 1
    if not subjects:
        return f"I don't have anything like that {label}."
    names = sorted(subjects, key=lambda s: -subjects[s])
    shown = ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")
    if re.match(r"^\s*how many", text, re.I):
        return f"{len(names)} different ({sum(subjects.values())} times) {label}: {shown}."
    return f"{label.capitalize()}: {shown}."


def where_was_i(events: list[dict[str, Any]], now: float | None = None) -> str:
    now = time.time() if now is None else now
    names = {"watch": "Watching", "read_book": "Reading", "read_manga": "Manga", "listen": "Listening", "music": "Music", "play": "Playing",
             "app": "On the PC"}
    last: dict[str, dict[str, Any]] = {}
    for e in sorted(events, key=lambda r: float(r.get("ts") or 0)):
        if e.get("kind") in names and e.get("subject"):
            last[e["kind"]] = e
    if not last:
        return "I haven't seen anything recently - nothing to pick up."
    lines = []
    for k, e in sorted(last.items(), key=lambda kv: -float(kv[1].get("ts") or 0)):
        ago = int((now - float(e["ts"])) / 60)
        when = f"{ago} min ago" if ago < 90 else f"{ago // 60} h ago" if ago < 48 * 60 else f"{ago // 1440} days ago"
        lines.append(f"{names[k]}: {e['subject']} ({when})")
    return " · ".join(lines)
