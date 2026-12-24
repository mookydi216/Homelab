"""Tiny pure helpers for the status / overview cards shown on the phone, watch and WebUI.

No I/O and no dependencies, so they are safe to call from a route and easy to test.
Run: python test_improvements_batch5.py
"""

from __future__ import annotations

from typing import Any, Iterable


def bar(pct: Any, width: int = 10) -> str:
    """A text progress bar, e.g. bar(60, 5) -> '███░░'. Clamps to 0-100."""
    try:
        v = max(0.0, min(100.0, float(pct)))
    except (TypeError, ValueError):
        v = 0.0
    w = max(1, min(int(width), 40))
    filled = int(round(w * v / 100))
    return "█" * filled + "░" * (w - filled)


def progress(done: Any, total: Any, width: int = 10) -> dict[str, Any]:
    """A uniform progress result for any counter: {done, total, pct, bar, text}."""
    try:
        d, t = max(0.0, float(done)), max(0.0, float(total))
    except (TypeError, ValueError):
        d = t = 0.0
    pct = round(100 * d / t, 1) if t else 0.0
    return {"done": done, "total": total, "pct": pct, "bar": bar(pct, width), "text": f"{pct:g}%"}


def trend(now: Any, before: Any) -> str:
    """A short change indicator: 'up 12%', 'down 4%', 'flat' or 'new'."""
    try:
        n, b = float(now), float(before)
    except (TypeError, ValueError):
        return "flat"
    if b == 0:
        return "new" if n else "flat"
    change = (n - b) / abs(b) * 100
    if abs(change) < 1:
        return "flat"
    return f"up {abs(change):.0f}%" if change > 0 else f"down {abs(change):.0f}%"


def per_hour(count: Any, seconds: Any) -> float:
    """A count over an interval -> events per hour (0.0 when the interval is missing)."""
    try:
        c, s = float(count), max(1.0, float(seconds))
    except (TypeError, ValueError):
        return 0.0
    return round(c * 3600 / s, 1)


def label(on: Any, yes: str = "on", no: str = "off") -> str:
    """A consistent on/off word for settings cards."""
    return yes if on else no


def count_word(n: Any, singular: str, plural: str | None = None) -> str:
    """'1 photo' / '12 photos', with thousands separators."""
    try:
        v = int(n)
    except (TypeError, ValueError):
        v = 0
    return f"{v:,} {singular if v == 1 else (plural or singular + 's')}"


def unique(items: Iterable[Any]) -> list[Any]:
    """Order-preserving de-duplication (works for unhashable rows too)."""
    out: list[Any] = []
    for x in items:
        if x not in out:
            out.append(x)
    return out


def eta(done: Any, total: Any, elapsed: Any) -> str:
    """Estimated time left from a done/total ratio and elapsed seconds: '2 min left' / 'done' / ''."""
    try:
        d, t, e = float(done), float(total), float(elapsed)
    except (TypeError, ValueError):
        return ""
    if t <= 0 or d >= t:
        return "done" if t > 0 else ""
    left = e * (t - d) / d if d > 0 else 0
    if left < 60:
        return f"{max(1, int(left))} s left"
    if left < 3600:
        return f"{int(left / 60)} min left"
    return f"{left / 3600:.1f} h left"
