"""Small formatting helpers shared by the phone / watch / WebUI so every screen shows the same words.

No dependencies, no I/O: pure functions, so they are easy to test and safe to call from a route.
Run: python test_improvements_batch3.py
"""

from __future__ import annotations

import re
import time
from typing import Any

import textfmt


def size(n: Any) -> str:
    """Bytes -> "840 B", "1.4 MB", "2.0 GB" (base 1024). Bad / negative input -> "0 B"."""
    try:
        v = float(n)
    except (TypeError, ValueError):
        return "0 B"
    if v != v or v <= 0:  # NaN or nonsense
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if v < 1024 or unit == "PB":
            return f"{int(v)} B" if unit == "B" else (f"{v:.0f} {unit}" if v >= 100 else f"{v:.1f} {unit}")
        v /= 1024
    return f"{v:.1f} PB"


def duration(seconds: Any) -> str:
    """Seconds -> "45 s", "7 min", "2 h 5 min", "1 d 3 h". Used for audio/audiobook lengths."""
    try:
        s = max(0, int(float(seconds)))
    except (TypeError, ValueError):
        return "0 s"
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        h, m = divmod(s, 3600)
        return f"{h} h" + (f" {m // 60} min" if m >= 60 else "")
    d, rest = divmod(s, 86400)
    h = rest // 3600
    return f"{d} d" + (f" {h} h" if h else "")


def ago(ts: Any, now: float | None = None) -> str:
    """An epoch timestamp -> "just now", "4 min ago", "3 h ago", "2 days ago", or a date for old items."""
    try:
        t = float(ts)
    except (TypeError, ValueError):
        return "unknown"
    if t <= 0:
        return "never"
    delta = max(0, (time.time() if now is None else now) - t)
    if delta < 60:
        return "just now"
    if delta < 3600:
        return f"{int(delta // 60)} min ago"
    if delta < 86400:
        return f"{int(delta // 3600)} h ago"
    if delta < 7 * 86400:
        d = int(delta // 86400)
        return f"{d} day{'s' if d != 1 else ''} ago"
    return time.strftime("%d %b %Y", time.localtime(t))


def number(n: Any) -> str:
    """1234567 -> "1,234,567"; floats keep up to one decimal. Comparable across apps."""
    try:
        v = float(n)
    except (TypeError, ValueError):
        return "0"
    if v == int(v):
        return f"{int(v):,}"
    return f"{v:,.1f}"


def initials(name: Any) -> str:
    """A person / server name -> up to two initials for an avatar ("Ada Lovelace" -> "AL").

    One implementation: `textfmt.initials` handles the general case; the one-word and empty cases keep the
    older avatar look ("Ada" -> "AD", unknown -> "?").
    """
    words = [w for w in re.findall(r"\w+", str(name or ""))]
    if not words:
        return "?"
    if len(words) == 1:
        return words[0][:2].upper()
    return textfmt.initials(name, 2)
