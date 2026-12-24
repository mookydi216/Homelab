"""Typo-tolerant search ("did you mean", owner request 2026-11-22: "Rick and morti" found nothing).

  GET /v1/search/fix?q=&kind=movies|tv|anime|books|music|manga  ->  {q, fix, score, from}

When a search finds nothing, the app asks this for the closest real title and searches that instead ("Showing
results for …"). Candidates: titles already in the library (Jellyfin films/series, the book/music/manga shelves),
plus for films/series the online catalogue (Radarr/Sonarr lookup) asked with shorter and shorter starts of the text,
because a typo at the end ("morti") is the usual case. The closest title wins if it is close enough.
"""

from __future__ import annotations

import asyncio
import difflib
import re
import time
import unicodedata
from typing import Any

from fastapi import Depends

from server_app import app, auth, library

_CACHE: dict[str, tuple[float, list[str]]] = {}


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def score(q: str, title: str) -> float:
    """How close the typed text is to a title: whole-string similarity, or a close match to the title's start
    (people type the beginning of a name)."""
    a, b = norm(q), norm(title)
    if not a or not b:
        return 0.0
    full = difflib.SequenceMatcher(None, a, b).ratio()
    head = difflib.SequenceMatcher(None, a, b[:len(a) + 2]).ratio() if len(b) > len(a) else full
    return max(full, head * 0.97)


def best(q: str, titles: list[str], floor: float = 0.78) -> tuple[str, float]:
    top, s = "", 0.0
    a = norm(q)
    for t in titles:
        b = norm(t)
        # the cheap upper bound rules out most titles; the exact comparison is slow over thousands of them
        if not a or not b or max(difflib.SequenceMatcher(None, a, b).quick_ratio(),
                                 difflib.SequenceMatcher(None, a, b[:len(a) + 2]).quick_ratio()) <= s:
            continue
        v = score(q, t)
        if v > s:
            top, s = t, v
    return (top, s) if s >= floor else ("", s)


def _local_titles(kind: str) -> list[str]:
    hit = _CACHE.get(kind)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    out: list[str] = []
    try:
        if kind in ("movies", "tv", "anime"):
            import routes_jellyfin
            jf = routes_jellyfin.client()
            types = {"movies": "Movie", "tv": "Series", "anime": "Series"}[kind]
            for start in range(0, 4000, 200):
                rows = (jf.items(types=types, start=start, limit=200) or {}).get("items") or []
                out += [str(r.get("name") or "") for r in rows]
                if len(rows) < 200:
                    break
        elif kind in ("books", "music", "manga"):
            out = [str(r.get("title") or r.get("name") or "") for r in library.scan(kind)]
            out += list({str(r.get("folder") or "").split("/")[-1] for r in library.scan(kind)})
    except Exception:  # noqa: BLE001 - suggestions are a bonus
        pass
    out = [re.split(r" -- | \(|\[", t)[0].strip() if kind in ("books", "manga", "music") else t for t in out]  # book file names: the title part
    out = [t for t in out if t]
    _CACHE[kind] = (time.time(), out)
    return out


def _online_titles(q: str, kind: str) -> list[str]:
    if kind not in ("movies", "tv", "anime"):
        return []
    import routes_arr
    app_name = "radarr" if kind == "movies" else "sonarr"
    words = q.split()
    titles: list[str] = []
    # the whole text, then without the last word, then shorter (never fewer than one real word)
    for n in range(len(words), 0, -1):
        part = " ".join(words[:n])
        if len(part) < 3:
            break
        try:
            rows = routes_arr.client(app_name).lookup(part) or []
        except Exception:  # noqa: BLE001
            rows = []
        titles += [str(r.get("title") or "") for r in rows[:15]]
        if best(q, titles)[0]:
            break
    return titles


def fix(q: str, kind: str) -> dict[str, Any]:
    q = q.strip()[:120]
    if len(q) < 3:
        return {"q": q, "fix": "", "score": 0.0, "from": ""}
    t, s = best(q, _local_titles(kind))
    if t and norm(t) != norm(q):
        return {"q": q, "fix": t, "score": round(s, 2), "from": "library"}
    t, s = best(q, _online_titles(q, kind))
    if t and norm(t) != norm(q):
        return {"q": q, "fix": t, "score": round(s, 2), "from": "online"}
    return {"q": q, "fix": "", "score": round(s, 2), "from": ""}


# --------------------------------------------------------------------------- word-by-word fix (Find anything)
_VOCAB: dict[str, Any] = {"at": 0.0, "words": frozenset(), "busy": False}


def _build_vocab() -> None:
    """Every word of every indexed file name plus the library titles (about 17k words; ~12 s, so built in the
    background and kept an hour)."""
    import sqlite3
    from pathlib import Path
    words: set[str] = set()
    try:
        db = Path(__file__).with_name("files-index.db")
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
        try:
            for (lname,) in c.execute("SELECT lname FROM files"):
                words.update(w for w in re.split(r"[^a-z0-9]+", lname) if 3 <= len(w) <= 30 and not w.isdigit())
        finally:
            c.close()
    except Exception:  # noqa: BLE001 - no file index yet: the library titles still help
        pass
    for kind in ("books", "music", "manga", "movies", "tv"):
        for t in _local_titles(kind):
            words.update(w for w in norm(t).split() if len(w) >= 3)
    _VOCAB.update(at=time.time(), words=frozenset(words), busy=False)


def _edits(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def fix_words(q: str) -> str:
    """The query with each unknown word replaced by the closest known one ("" when nothing changed or the word
    list is still being built). Short words (< 4 letters) are left alone."""
    if time.time() - _VOCAB["at"] > 3600 and not _VOCAB["busy"]:
        _VOCAB["busy"] = True
        import threading
        threading.Thread(target=_build_vocab, name="fuzzy-vocab", daemon=True).start()
    vocab: frozenset[str] = _VOCAB["words"]
    if not vocab:
        return ""
    out, changed = [], False
    for w in q.split():
        n = norm(w)
        if len(n) < 4 or n in vocab or " " in n or any(ch.isdigit() for ch in n):   # years, sizes stay as typed
            out.append(w)
            continue
        k = 1 if len(n) < 8 else 2   # letters that may be wrong, like the phone's matcher
        near = [c for c in vocab if abs(len(c) - len(n)) <= k]
        hit = next((c for c in difflib.get_close_matches(n, near, n=5, cutoff=0.7) if _edits(n, c) <= k), None)
        if hit and hit != n:
            out.append(hit); changed = True
        else:
            out.append(w)
    return " ".join(out) if changed else ""


@app.get("/v1/search/fix", dependencies=[Depends(auth)])
async def search_fix(q: str = "", kind: str = "movies") -> Any:  # noqa: ANN401
    if kind not in ("movies", "tv", "anime", "books", "music", "manga"):
        kind = "movies"
    return await asyncio.to_thread(fix, q, kind)
