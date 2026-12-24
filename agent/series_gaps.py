"""Manga series gap finder (task C4): which chapter numbers are missing or doubled in a saved series.

Half chapters (82.5, extras) never count as missing; a gap is a whole number between 1 and the highest whole chapter
that no file carries. Pure; route: GET /v1/manga/gaps. Tests: test_series_gaps.py.
"""

from __future__ import annotations

import re
from typing import Any

_WHOLE = re.compile(r"^\d+$")


def ranges(nums: list[int]) -> list[str]:
    out, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(str(nums[i]) if i == j else f"{nums[i]}-{nums[j]}")
        i = j + 1
    return out


def gaps(chapters: list[str]) -> dict[str, Any]:
    whole = sorted(int(c) for c in chapters if _WHOLE.match(str(c)))
    missing, missing_n, last = [], 0, 0
    for n in whole:              # gap by gap: a chapter "named" 20251203 would otherwise be counted up to one by one
        if n > last + 1:
            missing.append(str(n - 1) if n == last + 2 else f"{last + 1}-{n - 1}")
            missing_n += n - last - 1
        last = max(last, n)
    seen, dup = set(), set()
    for c in filter(str.strip, map(str, chapters)):
        (dup if c in seen else seen).add(c)
    return {"highest": last, "count": len(chapters), "missing": missing, "missing_n": missing_n,
            "duplicates": sorted(dup), "unnumbered": sum(1 for c in chapters if not str(c).strip())}


def report(series: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Only the series that have something wrong, worst first."""
    rows = []
    for s in series:
        g = gaps([str(c.get("chapter") or "") for c in s.get("items") or []])
        if g["missing_n"] or g["duplicates"] or g["unnumbered"]:
            rows.append({"title": s.get("title"), "mid": s.get("mid") or "", **g})
    return sorted(rows, key=lambda r: -r["missing_n"])
