"""Small, dependency-free text helpers shared by the phone / watch / WebUI screens.

Every function here is pure (no I/O, no global state) so it is safe to call from a route and easy to test.
Run: python test_improvements_batch4.py
"""

from __future__ import annotations

import re
from typing import Any, Iterable

import summary


def truncate(text: Any, width: int = 80) -> str:
    """Cut `text` to `width` characters on a word boundary, ending with an ellipsis.

    A single long word is cut hard so the result never goes over the limit.
    """
    s = " ".join(str(text or "").split())
    width = max(4, int(width))
    if len(s) <= width:
        return s
    cut = s[: width - 1].rsplit(" ", 1)[0] if " " in s[: width - 1] else s[: width - 1]
    return (cut or s[: width - 1]).rstrip(" ,;:-") + "…"


def slug(text: Any, limit: int = 60) -> str:
    """A lowercase, url-safe id from a human name ("Ada's Books!" -> "ada-s-books")."""
    s = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return s[:limit].strip("-") or "item"


def bullets(items: Iterable[Any], maximum: int = 8) -> str:
    """A compact bullet list, with a "+N more" tail when there are too many rows."""
    rows = [str(x).strip() for x in items if str(x).strip()]
    keep = rows[: max(1, int(maximum))]
    out = "\n".join("• " + r for r in keep)
    if len(rows) > len(keep):
        out += f"\n+{len(rows) - len(keep)} more"
    return out


def join_words(items: Iterable[Any]) -> str:
    """A natural-language list: "one", "one and two", "one, two and three"."""
    rows = [str(x).strip() for x in items if str(x).strip()]
    if not rows:
        return ""
    if len(rows) == 1:
        return rows[0]
    if len(rows) == 2:
        return f"{rows[0]} and {rows[1]}"
    return ", ".join(rows[:-1]) + " and " + rows[-1]


def one_line(text: Any) -> str:
    """Collapse newlines / repeated spaces into one line (for a push notification or a watch glance)."""
    return " ".join(str(text or "").split())


def join_lines(text: Any, sep: str = " · ") -> str:
    """Join a multi-line block into one line with `sep`, keeping the original paragraph breaks meaningful."""
    return sep.join(part.strip() for part in str(text or "").splitlines() if part.strip())


def mask(value: Any, keep: int = 2) -> str:
    """Hide most of a token / password for display, keeping a couple of end characters."""
    s = str(value or "")
    if len(s) <= keep * 2:
        return "•" * len(s)
    k = max(0, int(keep))
    return s[:k] + "•" * min(8, len(s) - 2 * k) + s[-k:]


def first_words(text: Any, count: int = 6) -> str:
    """The first `count` words of a piece of text, for a note / memo title."""
    return " ".join(str(text or "").split()[: max(1, int(count))])


def initials(name: Any, count: int = 2) -> str:
    """Initials for an avatar: 'Ada Lovelace' -> 'AL'."""
    parts = [w for w in re.findall(r"\w+", str(name or ""))]
    return "".join(w[0].upper() for w in parts[: max(1, int(count))])


def count_word(n: Any, singular: str, plural: str | None = None) -> str:
    """'1 file' / '3 files' for a status line. One implementation, in `summary.count_word`."""
    return summary.count_word(n, singular, plural)


def bytes_text(n: Any) -> str:
    """A size in B / KB / MB / GB / TB. The only byte formatter; other modules delegate here."""
    try:
        v = float(n or 0)
    except (TypeError, ValueError):
        v = 0.0
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if v < 1024 or unit == "TB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024
    return f"{v:.1f} TB"


def duration(seconds: Any) -> str:
    """A length of time for a status line: '1h 20m', '45m', '30s'."""
    try:
        s = max(0, int(float(seconds)))
    except (TypeError, ValueError):
        s = 0
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m {sec}s" if sec else f"{m}m"
    return f"{sec}s"


def percent(n: Any, total: Any) -> str:
    """'45%' from n of total, or '0%' when total is missing / zero."""
    try:
        t = float(total)
        return f"{round(100 * float(n) / t)}%" if t > 0 else "0%"
    except (TypeError, ValueError, ZeroDivisionError):
        return "0%"
