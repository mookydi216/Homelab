"""S.M.A.R.T. trend forecasting: look at how fast the raw attributes move, not only whether they crossed a limit.

`record()` stores a few attribute values for each drive (at most one point every 6 hours, ~1 year kept).
`forecast()` turns the history into findings:
  * a damage counter (reallocated, pending, uncorrectable, media errors) that was 0 and is no longer;
  * a damage counter whose speed over the last week is more than double the week before;
  * time until a limit (reallocated sectors, SSD wear) at today's speed;
  * temperature creeping up, and CRC errors (cable) climbing.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import jsonfile

# attribute id -> (name, kind). "bad" counters should stay at 0.
ATA = {5: ("reallocated sectors", "bad"), 187: ("uncorrectable errors", "bad"), 188: ("command timeouts", "bad"),
       197: ("pending sectors", "bad"), 198: ("offline uncorrectable", "bad"), 199: ("CRC errors (cable)", "cable"),
       10: ("spin retries", "bad"), 196: ("reallocation events", "bad"), 194: ("temperature", "temp")}
NVME = {"media_errors": ("media errors", "bad"), "percentage_used": ("wear", "wear"), "available_spare": ("spare left", "spare"),
        "unsafe_shutdowns": ("unsafe shutdowns", "info"), "temperature": ("temperature", "temp")}
STEP = 6 * 3600
KEEP = 4 * 365
DAY = 86400


class History:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.data: dict[str, list[list[Any]]] = jsonfile.load(self.path, {})

    def record(self, drives: list[dict[str, Any]], now: float | None = None) -> bool:
        now = now or time.time()
        changed = False
        for d in drives:
            attrs = d.get("attrs")
            if not attrs:
                continue
            rows = self.data.setdefault(d["dev"], [])
            if rows and now - rows[-1][0] < STEP:
                continue
            rows.append([int(now), {str(k): v for k, v in attrs.items() if v is not None}])
            del rows[:-KEEP]
            changed = True
        if changed:
            jsonfile.save(self.path, self.data, indent=None, private=False)
        return changed

    def _series(self, dev: str, key: str) -> list[tuple[int, float]]:
        return [(t, float(a[key])) for t, a in self.data.get(dev, []) if key in a]

    def forecast(self, names: dict[str, str] | None = None, realloc_limit: int = 100, now: float | None = None) -> list[dict[str, Any]]:
        now = now or time.time()
        out: list[dict[str, Any]] = []
        for dev in self.data:
            label = (names or {}).get(dev, dev)
            keys = {k for _, a in self.data[dev] for k in a}
            for key in sorted(keys):
                spec = ATA.get(int(key)) if key.isdigit() else NVME.get(key)
                if not spec:
                    continue
                name, kind = spec
                ser = self._series(dev, key)
                if len(ser) < 2:
                    continue
                cur = ser[-1][1]
                f = _find(dev, label, name, kind, key, ser, cur, now, realloc_limit)
                out.extend(f)
        order = {"high": 0, "medium": 1, "low": 2}
        return sorted(out, key=lambda f: order[f["level"]])


def _at(ser: list[tuple[int, float]], t: float) -> float:
    """Value at time t (last sample at or before it, else the first)."""
    v = ser[0][1]
    for ts, val in ser:
        if ts <= t:
            v = val
    return v


def _find(dev: str, label: str, name: str, kind: str, key: str, ser: list[tuple[int, float]], cur: float, now: float, limit: int) -> list[dict[str, Any]]:
    res = []

    def add(level: str, text: str, **kw: Any) -> None:
        res.append({"dev": dev, "drive": label, "attr": name, "level": level, "x": f"{label}: {text}", "now": cur, **kw})

    week = _at(ser, now - 7 * DAY)
    prev_week = _at(ser, now - 14 * DAY)
    v1, v0 = cur - week, week - prev_week  # increase over the last week / the week before
    if kind == "bad":
        first = ser[0][1]
        if first == 0 and cur > 0:
            add("high", f"{name} went from 0 to {cur:.0f} since monitoring began")
        if v1 > 0 and v1 > 2 * max(v0, 0):
            add("high" if cur >= 5 else "medium", f"{name} is rising faster (+{v1:.0f} this week, +{max(v0, 0):.0f} the week before)")
        if key in ("5", "196") and v1 > 0 and cur < limit:
            days = (limit - cur) / (v1 / 7)
            if days < 365:
                add("medium", f"at today's speed {name} reach {limit} in about {days:.0f} days", days=round(days))
    elif kind == "cable" and v1 > 0 and v1 >= max(5, 2 * v0):
        add("medium", f"{name} keep climbing (+{v1:.0f} this week): check or replace the SATA cable")
    elif kind == "wear" and v1 > 0:
        days = (100 - cur) / (v1 / 7)
        if days < 730:
            add("high" if days < 180 else "medium", f"SSD wear is {cur:.0f} % and will reach 100 % in about {days:.0f} days", days=round(days))
    elif kind == "spare" and cur < 20:
        add("high" if cur < 10 else "medium", f"only {cur:.0f} % spare blocks left")
    elif kind == "temp":
        month = _at(ser, now - 30 * DAY)
        if cur - month >= 8 and cur >= 45:
            add("low", f"is {cur - month:.0f} °C warmer than a month ago ({cur:.0f} °C): dust or airflow?")
    return res


# --------------------------------------------------------------------------- status helpers
LEVELS = ("high", "medium", "low")


def level_counts(findings: list[dict[str, Any]]) -> dict[str, int]:
    """Counts of high / medium / low findings, for a SMART status card."""
    rows = findings or []
    return {level: sum(1 for f in rows if f.get("level") == level) for level in LEVELS}


def worst_level(findings: list[dict[str, Any]]) -> str:
    """The most serious level present ('high', 'medium', 'low') or 'none'."""
    for level in LEVELS:
        if any(f.get("level") == level for f in (findings or [])):
            return level
    return "none"


def finding_line(f: dict[str, Any]) -> str:
    """One finding as the notification line it was built from."""
    return str(f.get("x") or "")


def forecast_line(findings: list[dict[str, Any]]) -> str:
    """A one-line SMART summary for a watch glance: counts plus the worst finding."""
    c = level_counts(findings)
    if not findings:
        return "SMART: no concerns"
    bits = [f"{c[level]} {level}" for level in LEVELS if c[level]]
    line = "SMART: " + ", ".join(bits)
    top = next((f for f in findings if f.get("level") == "high"), findings[0])
    return line + " - " + finding_line(top)


def by_drive(findings: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group findings by their drive label, for a per-disk detail screen."""
    out: dict[str, list[dict[str, Any]]] = {}
    for f in findings or []:
        out.setdefault(f.get("drive") or f.get("dev") or "?", []).append(f)
    return out
