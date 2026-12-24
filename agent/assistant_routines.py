"""M2 #4 routine discovery, #5 idle task queue rules, #18 weekly plan - pure logic (routes in routes_assistant_more.py).

`discover_routines(events, now)`: things the owner does at about the same weekday and hour at least 3 times in 4 weeks
("On Tuesdays around 21:00 you usually watch Frieren") -> suggestion cards; a one-tap routine is only ever a suggestion.
`QUEUE_SAFE`: the only task names the idle queue may run (harmless refreshes and checks, never deletes or spends).
`week_plan(...)`: one list for Sunday: dated calendar items, open to-dos, the routines, what is queued.
"""

from __future__ import annotations

import datetime as dt
import re
import time
from collections import Counter
from typing import Any

# the kinds the activity log writes (assistant_core, the phone), and the older names some rows still have
_VERBS = {"watch": "watch", "read_book": "read", "read_manga": "read", "listen": "listen to", "music": "listen to",
          "place_enter": "arrive at", "place_leave": "leave",
          "watched": "watch", "played": "watch", "play": "watch", "read": "read", "listened": "listen to", "audiobook": "listen to",
          "place_arrive": "arrive at"}
_DAYS = ["Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays"]

# names the owner's idle queue may run: harmless refreshes/checks only (the route maps each name to a function)
QUEUE_SAFE = ("season_refresh", "dub_radar", "scan_notes", "restore_drill", "config_snapshot", "logs_compact", "code_check")


def discover_routines(events: list[dict[str, Any]], now: float | None = None, min_count: int = 3, limit: int = 8) -> list[dict[str, Any]]:
    now = time.time() if now is None else now
    c: Counter[tuple[str, str, int, int]] = Counter()
    for e in events:
        verb = _VERBS.get(str(e.get("kind")))
        subj = str(e.get("subject") or "").strip()
        ts = float(e.get("ts") or 0)
        if not verb or not subj or ts < now - 28 * 86400 or ts > now or re.fullmatch(r"[0-9a-f]{10,}", subj):   # a bare file id says nothing
            continue
        t = time.localtime(ts)
        c[(str(e["kind"]), subj[:60], t.tm_wday, t.tm_hour)] += 1
    merged: dict[tuple[str, str, int], dict[str, Any]] = {}
    for (kind, subj, wd, hr), n in c.items():          # neighbouring hours of the same habit count together
        total = n + c.get((kind, subj, wd, hr + 1), 0)
        key = (kind, subj, wd)
        if total >= min_count and (key not in merged or total > merged[key]["count"]):
            merged[key] = {"kind": kind, "subject": subj, "weekday": wd, "hour": hr, "count": total}
    out = []
    for r in sorted(merged.values(), key=lambda r: (-r["count"], r["subject"])):
        verb = _VERBS[r["kind"]]
        out.append({**r, "text": f"On {_DAYS[r['weekday']]} around {r['hour']:02d}:00 you usually {verb} {r['subject']} ({r['count']} times in 4 weeks)."})
    return out[:limit]


def week_plan(calendar: list[dict[str, Any]], todos: list[dict[str, Any]], routines: list[dict[str, Any]], queued: list[dict[str, Any]],
              today: dt.date | None = None) -> dict[str, Any]:
    today = today or dt.date.today()
    end = (today + dt.timedelta(days=7)).isoformat()
    cal = sorted((e for e in calendar if today.isoformat() <= str(e.get("date")) <= end), key=lambda e: e["date"])
    lines = [f"{e['date']}: {e.get('why')} - {str(e.get('text'))[:70]}" for e in cal]
    lines += [f"To do: {t.get('task')}" for t in todos if not t.get("done")][:8]
    lines += [r["text"] for r in routines[:3]]
    if queued:
        lines.append(f"{len(queued)} task(s) waiting for a quiet moment: " + ", ".join(sorted({str(q.get('task')) for q in queued})))
    return {"lines": lines, "calendar": len(cal), "todos": len([t for t in todos if not t.get("done")])}
