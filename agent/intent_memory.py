"""Round 4 #2 intent memory across days: "I want to look for a new GPU" is remembered and picked up again later with fresh results.

`extract(text)` finds an intention in a plain sentence ("I should look into X", "I want to buy X", "remind me to research X"); `due(rows, now)` says which
remembered intentions are old enough (2 days) and not yet followed up. Pure logic; routes_assistant_tools.py stores them, writes a research note
when one is due and raises an alert with a Done button.
"""

from __future__ import annotations

import re
import time
from typing import Any

_PAT = re.compile(r"\b(?:i (?:want|need|should|have|plan|am going|'m going|wanna|gotta)(?: to)?|remind me to|i'?d like to|let'?s)\s+"
                  r"(?:look(?:ing)? (?:for|into|up|at)|research|find(?: out)?|buy|get|check out|try|learn(?: about)?|compare|read about)\s+(?P<what>[^.!?\n]{3,80})", re.I)


def extract(text: str) -> str:
    m = _PAT.search(text or "")
    return re.sub(r"\s+", " ", m.group("what")).strip(" ,;") if m else ""


def due(rows: list[dict[str, Any]], now: float | None = None, after_s: float = 2 * 86400) -> list[dict[str, Any]]:
    now = time.time() if now is None else now
    return [r for r in rows if not r.get("done") and not r.get("followed") and now - float(r.get("at") or 0) >= after_s]
