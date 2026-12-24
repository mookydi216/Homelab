"""2026-11-30 (owner): prefer/find English-dub anime releases without touching any existing file.

Pure helpers, so they can be unit-tested. The regular expression is deliberately narrow: "English subtitles"
must not be mistaken for a dub, but [EngDub], "English Dub", "Dual Audio" and plain "Dubbed" all count.
"""
from __future__ import annotations

import re

_DUB = re.compile(r"(?i)(?:eng(?:lish)?[\s._-]*(?:dub|audio)|dub(?:bed)?(?:[\s._-]*english)?|dual[\s._-]*audio|multi(?:ple)?[\s._-]*audio)")


def is_english_dub(title: object) -> bool:
    return bool(_DUB.search(str(title or "")))


def dubbed_first(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """Show dubbed releases first, but never hide the subbed ones when dub filtering is off."""
    return sorted(rows, key=lambda r: (not is_english_dub(r.get("title")), -(int(r.get("seeders") or 0))))
