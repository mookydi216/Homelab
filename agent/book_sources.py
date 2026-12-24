"""L1: one resolver for "find this book / audiobook": try the sources in order until one has a matching, English result.

`resolve(title, author, kind, steps)` runs each (name, search_fn) through `assistant_lifestyle.run_chain`; a step only counts when
it returns at least one row that MATCHES (fuzzy title, author when known, same series volume number, not clearly another language).
A source that fails or finds nothing is remembered for a day so the next ask skips it. `default_steps()` builds the real chain
from the existing search functions; tests pass fake steps. Nothing is downloaded here - the caller grabs the winning row.
"""

from __future__ import annotations

import re
import time
from collections import OrderedDict
from typing import Any, Callable

import assistant_lifestyle as life

ORDER = {"ebook": ["open_books", "libgen", "prowlarr_books"], "audiobook": ["abb", "prowlarr_audio", "librivox"]}
SKIP_S = 86400
_failed: dict[str, float] = {}
_NON_EN = re.compile(r"\b(español|castellano|deutsch|français|francais|italiano|portugu[eê]s|russian|русск|中文|日本語|spanish|german|french|italian)\b", re.I)
_VOL = re.compile(r"\b(?:book|vol(?:ume)?|#)\s*\.?\s*(\d{1,3})\b", re.I)


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 1 or w.isdigit()}


def _vol(s: str) -> int | None:
    m = _VOL.search(s or "")
    return int(m.group(1)) if m else None


def matches(row: dict[str, Any], title: str, author: str = "") -> bool:
    """Does a search row look like the wanted book? Title words must (nearly) all appear; a named volume must agree; no other-language marker."""
    text = " ".join(str(row.get(k, "")) for k in ("title", "name", "author", "description"))
    want = _words(title) - {"the", "a", "an", "of", "and"}
    if not want:
        return False
    have = _words(text)
    if len(want & have) / len(want) < 0.8:
        return False
    if author and not (_words(author) & have):
        return False
    wv, hv = _vol(title), _vol(str(row.get("title") or row.get("name") or ""))
    if wv is not None and hv is not None and wv != hv:
        return False
    # "The French Lieutenant's Woman" is not a French edition
    return all(m.group().lower() in title.lower() for m in _NON_EN.finditer(text))


def _wrap(name: str, fn: Callable[[], list[dict[str, Any]]], title: str, author: str) -> Callable[[], Any]:
    def step() -> Any:  # noqa: ANN401
        if time.time() - _failed.get(name, 0) < SKIP_S:
            raise RuntimeError("skipped: failed in the last day")
        try:
            rows = [r for r in fn() or [] if matches(r, title, author)]
        except Exception:
            _failed[name] = time.time()
            raise
        return rows[:10] or None
    return step


def resolve(title: str, author: str, kind: str, steps: "OrderedDict[str, Callable[[], list[dict[str, Any]]]]") -> dict[str, Any]:
    """steps: name -> zero-arg search function (already bound to the query). Returns run_chain's dict; `result` = matching rows of the winning source."""
    names = [n for n in ORDER.get(kind, list(steps)) if n in steps] or list(steps)
    return life.run_chain([(n, _wrap(n, steps[n], title, author)) for n in names])


def forget_failures() -> None:
    _failed.clear()
