"""Pure helpers for the text that passes through the clipboard tunnel: what kind of thing was copied,
its links / addresses, a short preview and a redacted form safe for logs.

No I/O, no dependencies, so they are safe to call from a route and easy to test.
Run: python test_improvements_batch6.py
"""

from __future__ import annotations

import re
from typing import Any

URL = re.compile(r"https?://[^\s<>'\"]+", re.I)
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
PHONE = re.compile(r"(?<!\w)\+?\d[\d ()\-]{7,}\d(?!\w)")
CODE = re.compile(r"(^\s*(def |class |function |const |let |var |import |from |#include|public |private ))|[{}=;]{2,}|^\s*</?[a-z]+", re.I | re.M)


def classify(text: Any) -> str:
    """'url' | 'email' | 'phone' | 'code' | 'text' - the dominant kind of a clipboard item, for an icon."""
    s = str(text or "").strip()
    if not s:
        return "text"
    if URL.fullmatch(s):
        return "url"
    if EMAIL.fullmatch(s):
        return "email"
    if PHONE.fullmatch(s):
        return "phone"
    if CODE.search(s) and len(s) > 20:
        return "code"
    return "text"


def urls(text: Any) -> list[str]:
    """Every http(s) address in a piece of text, in order, without duplicates."""
    return list(dict.fromkeys(m.group(0).rstrip(".,;)") for m in URL.finditer(str(text or ""))))


def emails(text: Any) -> list[str]:
    """Every email address in a piece of text, in order, without duplicates."""
    return list(dict.fromkeys(m.group(0) for m in EMAIL.finditer(str(text or ""))))


def word_count(text: Any) -> int:
    """How many words a clipboard item holds (for a 'long note' hint)."""
    return len(str(text or "").split())


def preview(text: Any, width: int = 80) -> str:
    """One-line, width-limited preview of a copied item."""
    s = " ".join(str(text or "").split())
    return s if len(s) <= width else s[: max(1, width - 1)].rstrip() + "…"


def redact(text: Any) -> str:
    """Replace emails and phone numbers with markers, so a clipboard item can go in a log."""
    s = EMAIL.sub("[email]", str(text or ""))
    return PHONE.sub("[phone]", s)


def is_code(text: Any) -> bool:
    """Does this look like a snippet of source code?"""
    return classify(text) == "code"


def summary(text: Any, width: int = 80) -> dict[str, Any]:
    """One uniform view of a clipboard item for a list row: kind, words, preview and link / address counts."""
    return {"kind": classify(text), "words": word_count(text), "preview": preview(text, width),
            "urls": len(urls(text)), "emails": len(emails(text))}


def hosts(text: Any) -> list[str]:
    """Distinct host names in a clipboard item - from links and email addresses - for a 'from where' hint."""
    out: list[str] = []
    for u in urls(text):
        h = re.sub(r"^https?://", "", u, flags=re.I).split("/")[0].split("@")[-1].split(":")[0].lower()
        if h and h not in out:
            out.append(h)
    for e in emails(text):
        h = e.rsplit("@", 1)[-1].lower()
        if h and h not in out:
            out.append(h)
    return out
