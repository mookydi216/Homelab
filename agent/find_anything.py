"""Find anything (phone 2.69): one search box over every place the owner keeps things - files, photos, books, notes,
Paperless documents, mesh messages and Claude conversations. This module is the engine and knows nothing about the
sources: `routes_find.py` hands it one function per source.

Each source runs in its own thread with its own time limit, all at once. A source that is not done in time is reported
as `slow` and keeps running; its answer is kept for a minute (`Inflight`), so the phone's second, longer call for the
same words (or the next keystroke that ends on the same words) gets it at once instead of starting again. This is what
keeps the first answer under a second while a cold Immich (its CLIP model takes ~60 s to load on this CPU) still turns
up a little later.

Results are scored here (`score`): the whole query as the title > title starts with it > every word in the title >
words in the snippet, plus a small bonus for something recent and the source's own weight. Groups come back best
first; each group keeps its own order of best hits.

A result: {kind, id, title, snippet, thumb, open, time, score}
  thumb = an agent route the phone loads with its own session ("" = an icon), open = {screen, ...} the phone routes to
  its existing screen (see routes_find.py for every screen).
"""

from __future__ import annotations

import asyncio
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable

LABELS = {"file": "Files", "photo": "Photos", "book": "Books", "note": "Notes", "doc": "Documents", "mesh": "Mesh messages",
          "claude": "Claude conversations"}
ORDER = tuple(LABELS)
KEEP_S = 120.0          # how long a finished (or still running) source answer is kept for the same words
_POOLS: dict[str, ThreadPoolExecutor] = {}
_POOLS_LOCK = threading.Lock()


def _pool(kind: str) -> ThreadPoolExecutor:
    """Two threads per kind: a hanging source (a busy Claude bridge) queues its own calls and never starves the others."""
    with _POOLS_LOCK:
        if kind not in _POOLS:
            _POOLS[kind] = ThreadPoolExecutor(max_workers=2, thread_name_prefix=f"find-{kind}")
        return _POOLS[kind]


def words_of(q: str) -> list[str]:
    return [w for w in re.findall(r"\w[\w'.-]*", q.lower()) if w]


def score(q: str, title: str, text: str = "", when: float = 0, weight: float = 1.0, now: float | None = None) -> float:
    """0 = no match at all. Up to ~100 for an exact title."""
    ql, tl, xl = " ".join(words_of(q)), " ".join(words_of(title)), (text or "").lower()
    ws = words_of(q)
    if not ws:
        return 0.0
    if tl == ql:
        s = 100.0
    elif tl.startswith(ql):
        s = 80.0
    elif ql in tl:
        s = 65.0
    else:
        in_title = sum(1 for w in ws if w in tl)
        in_text = sum(1 for w in ws if w in xl)
        if in_title == len(ws):
            s = 55.0
        elif in_title + in_text >= len(ws) or in_text == len(ws):
            s = 30.0 + 15.0 * in_title / len(ws)
        elif in_title or in_text:
            s = 10.0 * (in_title + in_text) / len(ws)
        else:
            s = 5.0  # the source found it (full text / smart search) though the words don't show
    if when:
        age_days = max(0.0, ((now or time.time()) - when) / 86400)
        s += 6.0 if age_days < 7 else 3.0 if age_days < 90 else 0.0
    return round(s * weight, 2)


@dataclass
class Source:
    kind: str                                   # one of LABELS
    fn: Callable[[str, int], list[dict[str, Any]]]   # (q, limit) -> results (without score / kind)
    timeout: float = 0.8                        # seconds this call waits for it
    weight: float = 1.0
    name: str = ""                              # several sources may feed one kind (photos: index + Immich)

    @property
    def key(self) -> str:
        return self.name or self.kind


class Inflight:
    """(source, q, limit) -> a Future, kept KEEP_S seconds: a slow source started by one call answers the next one."""

    def __init__(self, keep: float = KEEP_S) -> None:
        self.keep = keep
        self._lock = threading.Lock()
        self._m: dict[tuple[str, str, int], tuple[float, Future]] = {}

    def get(self, src: Source, q: str, limit: int) -> Future:
        now = time.monotonic()
        k = (src.key, " ".join(words_of(q)), limit)
        with self._lock:
            for kk in [kk for kk, (t, f) in self._m.items() if now - t > self.keep and f.done()]:
                del self._m[kk]
            hit = self._m.get(k)
            if hit and not (hit[1].done() and hit[1].exception() is not None):  # a failure is tried again
                return hit[1]
            f = _pool(src.key.split(":", 1)[0]).submit(src.fn, q, limit)
            self._m[k] = (now, f)
            return f


def _err(e: BaseException) -> str:
    detail = getattr(e, "detail", None)
    return str(detail or e or type(e).__name__)[:200]


# --------------------------------------------------------------------------- status helpers
def kind_label(kind: str) -> str:
    """A friendly group name for a result kind."""
    return LABELS.get(str(kind), str(kind or "other").title())


def result_line(row: dict[str, Any]) -> str:
    """One line for a search result: group, title and a short snippet."""
    r = row or {}
    snip = str(r.get("snippet") or "")[:60]
    return f"{kind_label(r.get('kind'))}: {str(r.get('title') or '?')[:60]}" + (f" - {snip}" if snip else "")


def groups_summary(groups: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for grouped search results: total hits and groups."""
    rows = groups or []
    hits = sum(len(g.get("items") or g.get("results") or []) for g in rows)
    return {"groups": len(rows), "hits": hits,
            "text": f"{hits} result{'s' if hits != 1 else ''} in {len(rows)} group{'s' if len(rows) != 1 else ''}"}


def ordered_kinds(kinds: list[str]) -> list[str]:
    """Search-result kinds in the app's natural order, for a stable display."""
    want = set(kinds or [])
    return [k for k in ORDER if k in want] + sorted(want - set(ORDER))


def score_text(score: float) -> str:
    """A short match-strength word from a result's score."""
    s = float(score or 0)
    return "exact" if s >= 80 else "strong" if s >= 50 else "partial" if s >= 20 else "weak"


async def run(q: str, sources: list[Source], limit: int = 8, budget: float | None = None, cache: Inflight | None = None,
              now: float | None = None) -> dict[str, Any]:
    """Ask every source at once. `budget` caps every source's wait (the phone's quick first call). Returns
    {q, took_ms, groups: [{kind, label, results}], status: {source: {state, ms, n, error?}}, pending: bool}.
    state: ok | slow (still working; ask again) | error | off (not set up / not allowed)."""
    t0 = time.monotonic()
    cache = cache or Inflight()
    status: dict[str, dict[str, Any]] = {}
    got: dict[str, list[dict[str, Any]]] = {}
    if not words_of(q):
        return {"q": q, "took_ms": 0, "groups": [], "status": {}, "pending": False}

    async def one(src: Source) -> None:
        s0 = time.monotonic()
        wait = src.timeout if budget is None else min(src.timeout, budget)
        try:
            fut = cache.get(src, q, limit)
            rows = await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(fut)), timeout=wait)
        except asyncio.TimeoutError:
            status[src.key] = {"state": "slow", "ms": int((time.monotonic() - s0) * 1000), "n": 0}
            return
        except Exception as e:  # noqa: BLE001 - one source failing never fails the search
            off = getattr(e, "status_code", 0) in (401, 403, 409) or isinstance(e, (PermissionError, LookupError))
            status[src.key] = {"state": "off" if off else "error", "ms": int((time.monotonic() - s0) * 1000), "n": 0, "error": _err(e)}
            return
        out = []
        for r in rows or []:
            r = {"kind": src.kind, "id": "", "title": "", "snippet": "", "thumb": "", "open": {}, "time": 0, **r}
            r["score"] = r.get("score") or score(q, r["title"], r["snippet"] + " " + str(r.pop("match", "")), float(r["time"] or 0), src.weight, now)
            r.pop("match", None)
            out.append(r)
        got.setdefault(src.kind, []).extend(out)
        status[src.key] = {"state": "ok", "ms": int((time.monotonic() - s0) * 1000), "n": len(out)}

    await asyncio.gather(*(one(s) for s in sources))
    groups = []
    for kind, rows in got.items():
        seen: set[str] = set()
        uniq = []
        for r in sorted(rows, key=lambda r: -r["score"]):
            k = r.get("dedupe") or f"{r['kind']}:{r['id']}"
            if k in seen:
                continue
            seen.add(k)
            r.pop("dedupe", None)
            uniq.append(r)
        if uniq:
            groups.append({"kind": kind, "label": LABELS.get(kind, kind), "results": uniq[:limit], "more": len(uniq) > limit,
                           "best": uniq[0]["score"]})
    groups.sort(key=lambda g: (-g["best"], ORDER.index(g["kind"]) if g["kind"] in ORDER else 99))
    return {"q": q, "took_ms": int((time.monotonic() - t0) * 1000), "groups": groups, "status": status,
            "pending": any(v["state"] == "slow" for v in status.values())}


def pick(sources: list[Source], kinds: str) -> list[Source]:
    """`kinds` = "file,photo" (empty = all)."""
    want = {k.strip() for k in (kinds or "").split(",") if k.strip()}
    return [s for s in sources if not want or s.kind in want]


def snippet_around(text: str, q: str, width: int = 160) -> str:
    """A short one-line piece of `text` around the first query word found."""
    flat = " ".join((text or "").split())
    if not flat:
        return ""
    low = flat.lower()
    at = min((i for i in (low.find(w) for w in words_of(q)) if i >= 0), default=-1)
    if at < 0 or len(flat) <= width:
        return flat[:width] + ("…" if len(flat) > width else "")
    start = max(0, at - width // 3)
    piece = flat[start:start + width]
    return ("…" if start else "") + piece + ("…" if start + width < len(flat) else "")
