"""2026-12-08 (owner pick, improvement 20 "plain-language weekly report"): every Sunday evening, five short lines - what was
downloaded, read and watched, how much power the server used, whether the backups ran, and anything that failed. It goes
out like the morning briefing: as an alert ("brief:week-<YYYY-Www>", shown 12 hours), so the phone's push, Telegram,
WhatsApp and email deliver it the usual way. Pure functions here; routes_weekly.py gathers the facts.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import jsonfile

SHOW_HOURS = 12


def _n(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def text(f: dict[str, Any]) -> list[str]:
    """The report's lines from the week's facts (every key optional)."""
    lines = []
    dl = f.get("downloads") or []
    if dl:
        first = ", ".join(str(x) for x in dl[:3]) + (f" and {len(dl) - 3} more" if len(dl) > 3 else "")
        lines.append(f"Downloaded: {_n(len(dl), 'item', 'items')} ({first}).")
    else:
        lines.append("Downloaded: nothing new this week.")
    ch, bk = int(f.get("chapters_read") or 0), int(f.get("books_read") or 0)
    lines.append(f"Read: {_n(ch, 'manga chapter', 'manga chapters')} and {_n(bk, 'book', 'books')} opened." if ch or bk else "Read: nothing this week.")
    if f.get("kwh") is not None:
        eur = f" (about €{f['eur']:.2f})" if f.get("eur") else ""
        lines.append(f"Power: {f['kwh']:.1f} kWh{eur}.")
    bad = [b for b in (f.get("backups") or []) if not b.get("ok")]
    if f.get("backups"):
        lines.append("Backups: all ran fine." if not bad else "Backups: " + ", ".join(b["name"] for b in bad) + " did not run or failed.")
    t = f.get("tests")
    if t and t.get("files"):
        lines.append(f"Self-test: {t['files']} test files" + (", all passing." if not t.get("failing") else
                     f", {t['failing']} failing" + (f" (new: {', '.join(t['new'][:3])})." if t.get("new") else " (known).")))
    lines += [str(x) for x in (f.get("upkeep") or [])]
    al = f.get("alerts") or []
    lines.append("Problems: none open." if not al else f"Problems: {_n(len(al), 'thing needs', 'things need')} you - " + "; ".join(al[:2]) + ".")
    return lines


class Weekly:
    def __init__(self, path: str | Path, settings: dict[str, Any] | None = None) -> None:
        self.path = Path(path)
        self.s = {"enabled": True, "day": 6, "time": "19:00", "tz": "Europe/Lisbon", "last": None}
        self.s.update(jsonfile.load(self.path, {}) or {})
        self.s.update({k: v for k, v in (settings or {}).items() if k in ("enabled", "day", "time", "tz")})

    def _save(self) -> None:
        jsonfile.save(self.path, self.s)

    def due(self, now: float | None = None) -> str:
        """The ISO week ("2026-W49") when the report should go out now, else ""."""
        if not self.s.get("enabled"):
            return ""
        local = datetime.fromtimestamp(now or time.time(), ZoneInfo(self.s.get("tz") or "Europe/Lisbon"))
        hh, mm = (int(x) for x in str(self.s.get("time", "19:00")).split(":"))
        y, w, wd = local.isocalendar()
        week = f"{y}-W{w:02d}"
        at = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if wd - 1 == int(self.s.get("day", 6)) and at <= local < at + timedelta(hours=4) and (self.s.get("last") or {}).get("week") != week:
            return week
        return ""

    def record(self, week: str, lines: list[str], now: float | None = None) -> None:
        self.s["last"] = {"week": week, "t": int(now or time.time()), "lines": lines}
        self._save()

    def last(self) -> dict[str, Any]:
        return dict(self.s.get("last") or {})

    def alerts(self, now: float | None = None) -> list[dict[str, Any]]:
        last = self.s.get("last") or {}
        if last and (now or time.time()) - last.get("t", 0) < SHOW_HOURS * 3600:
            return [{"id": f"brief:week-{last['week']}", "x": "This week - " + " ".join(last.get("lines") or []), "kind": "briefing"}]
        return []
