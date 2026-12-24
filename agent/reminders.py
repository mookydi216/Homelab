"""Simple reminders kept on the server, so a phone, watch or WebUI can all see the same list.

Due times can be an ISO date/time ("2026-11-21", "2026-11-21 09:30") or a short offset from now
("10m", "2h", "1d"). Everything is stored in one small JSON file with an atomic replace.
Run: python test_improvements_batch2.py
"""

from __future__ import annotations

import datetime as dt
import json
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import jsonfile


class ReminderError(ValueError):
    pass


class NotFound(ReminderError):
    pass


def _clean(value: Any, limit: int = 500) -> str:
    return str(value or "").replace("\x00", "").strip()[:limit]


def parse_due(value: Any, now: float | None = None) -> float:
    """epoch seconds, or 0 for 'no due date'. Accepts ISO dates (this server's local time) and short offsets from now."""
    s = _clean(value, 40)
    if not s or s.lower() in ("none", "never", "0"):
        return 0.0
    now = time.time() if now is None else now
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([mhdw])", s.lower())
    if m:
        mult = {"m": 60, "h": 3600, "d": 86400, "w": 604800}[m.group(2)]
        return round(now + float(m.group(1)) * mult, 3)
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(s, fmt).timestamp()
        except ValueError:
            continue
    raise ReminderError("use a date like 2026-11-21 09:30 or a short time like 10m / 2h / 1d")


def due_text(r: dict[str, Any], now: float | None = None) -> str:
    """Plain-language due time for a reminder row: 'overdue', 'due today', 'tomorrow', 'in 3 h' or 'no date'."""
    due = float(r.get("due") or 0)
    if r.get("done"):
        return "done"
    if not due:
        return "no date"
    now = time.time() if now is None else now
    left = due - now
    if left <= 0:
        return "overdue"
    if left < 3600:
        return f"in {max(1, int(left / 60))} min"
    if left < 86400:
        return f"in {int(left / 3600)} h"
    day = dt.datetime.fromtimestamp(due).date()
    today = dt.datetime.fromtimestamp(now).date()
    if day == today:
        return "due today"
    if day == today + dt.timedelta(days=1):
        return "tomorrow"
    return day.isoformat()


def _tag_list(tags: Any) -> list[str]:
    return [x.strip().lower() for x in str(tags or "").split(",") if x.strip()][:8]


class Reminders:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()
        self._lock = threading.Lock()

    def _load(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            raise ReminderError("the reminder list is unreadable") from None
        return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []

    def _save(self, rows: list[dict[str, Any]]) -> None:
        jsonfile.write(self.path, json.dumps(rows, ensure_ascii=False, indent=2))

    @contextmanager
    def _change(self) -> Iterator[list[dict[str, Any]]]:
        """The rows to change in place, saved at the end; one change at a time (add runs in threads too)."""
        with self._lock:
            rows = self._load()
            yield rows
            self._save(rows)

    @contextmanager
    def _row(self, rid: str) -> Iterator[dict[str, Any]]:
        with self._change() as rows:
            yield self._find(rid, rows)

    def add(self, text: str, due: Any = "", tags: Any = "") -> dict[str, Any]:
        t = _clean(text)
        if not t:
            raise ReminderError("write what to remind you about")
        now = time.time()
        row = {"id": f"{int(now * 1000):012x}{int(time.time_ns() % 0xFFFFF):05x}", "text": t,
               "due": parse_due(due, now), "tags": _tag_list(tags),
               "done": False, "created": now, "snoozed": 0}
        with self._change() as rows:
            rows.append(row)
        return row

    def _find(self, rid: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
        row = next((r for r in rows if r.get("id") == rid), None)
        if row is None:
            raise NotFound("no such reminder")
        return row

    def edit(self, rid: str, *, text: Any = None, due: Any = None, tags: Any = None) -> dict[str, Any]:
        with self._row(rid) as row:
            if text is not None:
                row["text"] = _clean(text)
            if due is not None:
                row["due"] = parse_due(due)
            if tags is not None:
                row["tags"] = _tag_list(tags)
        return row

    def complete(self, rid: str) -> dict[str, Any]:
        with self._row(rid) as row:
            row.update(done=True, completed=time.time())
        return row

    def snooze(self, rid: str, minutes: float = 10) -> dict[str, Any]:
        with self._row(rid) as row:
            row.update(due=time.time() + max(1, min(float(minutes), 60 * 24 * 30)) * 60,
                       snoozed=int(row.get("snoozed") or 0) + 1, done=False)
        return row

    def delete(self, rid: str) -> dict[str, Any]:
        with self._change() as rows:
            rows.remove(self._find(rid, rows))
        return {"deleted": rid}

    def list(self, include_done: bool = False, tag: str = "", limit: int = 200) -> dict[str, Any]:
        rows = self._load()
        if not include_done:
            rows = [r for r in rows if not r.get("done")]
        if tag:
            rows = [r for r in rows if tag.lower() in r.get("tags", [])]
        rows.sort(key=lambda r: (r.get("due") or 0, r.get("created") or 0))
        return {"reminders": rows[:max(1, min(int(limit), 500))], "count": len(rows)}

    def due(self, now: float | None = None) -> list[dict[str, Any]]:
        now = time.time() if now is None else now
        return [r for r in self._load() if not r.get("done") and r.get("due") and r["due"] <= now]

    def summary(self) -> dict[str, Any]:
        rows = self._load()
        return {"open": sum(1 for r in rows if not r.get("done")), "done": sum(1 for r in rows if r.get("done")),
                "due_now": len(self.due()), "total": len(rows)}

    def clear_done(self) -> dict[str, Any]:
        """Remove finished reminders (a tidy-up button); deleted ones are gone for good."""
        with self._change() as rows:
            before = len(rows)
            rows[:] = [r for r in rows if not r.get("done")]
            return {"removed": before - len(rows), "left": len(rows)}

    def upcoming(self, minutes: float = 60, now: float | None = None) -> list[dict[str, Any]]:
        """What is due between now and the next `minutes` (for a phone notification / watch glance)."""
        now = time.time() if now is None else now
        until = now + max(0, min(float(minutes), 60 * 24 * 30)) * 60
        rows = [r for r in self._load() if not r.get("done") and r.get("due") and now <= r["due"] <= until]
        return sorted(rows, key=lambda r: r["due"])

    def tags(self) -> list[dict[str, Any]]:
        counts: dict[str, int] = {}
        for r in self._load():
            for t in r.get("tags", []):
                counts[t] = counts.get(t, 0) + 1
        return [{"tag": k, "count": v} for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]

    def next(self, now: float | None = None) -> dict[str, Any] | None:
        """The next open reminder with a date (for a watch glance / 'next up' card), or None."""
        now = time.time() if now is None else now
        rows = [r for r in self._load() if not r.get("done") and r.get("due") and r["due"] >= now]
        return min(rows, key=lambda r: r["due"]) if rows else None

    def search(self, query: str, include_done: bool = False) -> list[dict[str, Any]]:
        """Reminders whose text or tags hold every word of `query`, soonest first."""
        words = [w for w in str(query or "").lower().split() if w]
        if not words:
            return self.list(include_done)["reminders"]
        hay = lambda r: f"{r.get('text', '')} {' '.join(r.get('tags', []))}".lower()  # noqa: E731
        rows = [r for r in self._load() if (include_done or not r.get("done")) and all(w in hay(r) for w in words)]
        return sorted(rows, key=lambda r: (r.get("due") or 0, r.get("created") or 0))

    def export_text(self) -> str:
        """All reminders as JSON text, for a settings backup."""
        return json.dumps(self._load(), indent=1, sort_keys=True, ensure_ascii=False)

    def import_text(self, data: str, replace: bool = False) -> dict[str, Any]:
        """Restore reminders saved by `export_text()` (add or replace), skipping bad rows."""
        try:
            rows = json.loads(data)
        except (TypeError, ValueError):
            raise ReminderError("not a reminders backup") from None
        if not isinstance(rows, list):
            raise ReminderError("not a reminders backup")
        clean: list[dict[str, Any]] = []
        for r in rows:
            if isinstance(r, dict) and _clean(r.get("text")):
                clean.append({**r, "text": _clean(r["text"]), "tags": [str(t)[:40] for t in r.get("tags", [])][:8]})
        with self._change() as current:
            if replace:
                current.clear()
            seen = {r.get("id") for r in current}
            added = 0
            for r in clean:
                if r.get("id") in seen:
                    continue
                current.append(r)
                seen.add(r.get("id"))
                added += 1
            return {"added": added, "total": len(current)}
