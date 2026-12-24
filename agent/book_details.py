"""Book details and recommendations from Google Books, with Open Library fallback (no API key, HTTPS only).

The phone's book search used to show a title and two lines and nothing else. This module gives every
search hit a real cover, description, author, rating and page count, and "For you" builds a suggestion
list from the books the owner actually has/reads - the agent does all the internet work, the phone only
talks to the Homelab server.

  details(query)      -> one book's public metadata (cover is an https thumbnail URL)
  cover_bytes(query)  -> the same book's cover image, fetched from an allowlisted Google host
  recommend(titles)   -> books like the ones named in `titles`, each with a `why` line
"""

from __future__ import annotations

import hashlib
import json
import threading
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

API = "https://www.googleapis.com/books/v1/volumes"
OPENLIB = "https://openlibrary.org/search.json"
UA = "Homelab-Books/1.0"
CACHE = Path(__file__).resolve().parent / "books-cache" / "details.json"
MAX_IMAGE = 8 * 1024 * 1024
TTL = 30 * 60                      # details and suggestions change slowly; be kind to the API
STOP = {"the", "and", "for", "with", "from", "that", "this", "book", "books", "novel", "edition", "archive",
        "a", "of", "to", "in", "on", "by"}
ALLOWED = ("books.google.com", "books.googleusercontent.com", "www.googleapis.com", "books.google.co.uk",
           "openlibrary.org", "covers.openlibrary.org")

_cache: dict[str, tuple[float, Any]] = {}
try:
    _disk = json.loads(CACHE.read_text(encoding="utf-8"))
    if isinstance(_disk, dict):
        for _k, _v in _disk.items():
            if isinstance(_v, list) and len(_v) == 2:
                _cache[_k] = (float(_v[0]), _v[1])
except (OSError, ValueError, TypeError):
    pass


_flush_timer: Any = None
_flush_lock = threading.Lock()


def _flush() -> None:
    global _flush_timer
    with _flush_lock:
        _flush_timer = None
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE.with_suffix(".tmp")
        tmp.write_text(json.dumps({k: [t, v] for k, (t, v) in list(_cache.items())[-400:]}), encoding="utf-8")
        tmp.replace(CACHE)
    except (OSError, TypeError, ValueError):
        pass


def _remember(key: str, value: Any) -> Any:
    """Memory is the source of truth; the file is written 2 s after a change (one write per recommendation burst,
    not one per looked-up book)."""
    global _flush_timer
    _cache.pop(key, None)   # to the end: only the newest 400 go to disk
    _cache[key] = (time.time(), value)
    if len(_cache) > 1000:
        for old in list(_cache)[:500]:
            _cache.pop(old, None)
    with _flush_lock:
        if _flush_timer is None:
            _flush_timer = threading.Timer(2.0, _flush)
            _flush_timer.daemon = True
            _flush_timer.start()
    return value


def _cached(key: str) -> Any:
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < TTL:
        return hit[1]
    return None


def _fetch(url: str, timeout: float = 20.0) -> bytes:
    host = urllib.parse.urlsplit(url).hostname or ""
    if urllib.parse.urlsplit(url).scheme != "https" or not any(host == h or host.endswith("." + h) for h in ALLOWED):
        raise ValueError("only Google Books images are fetched here")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - host checked above
        return r.read(MAX_IMAGE + 1)


# 2026-11-29: Google Books answers 429 to keyless callers for long stretches; every later call waited on it
# again, so For You took ~90 s and the phone gave up. After a 429 Google is skipped for a while (Open Library
# answers instead).
GOOGLE_BACKOFF_S = 900
_google_off_until = 0.0


def _search(query: str, limit: int) -> list[dict[str, Any]]:
    global _google_off_until
    if time.time() < _google_off_until:
        raise OSError("Google Books is rate-limiting this server; using Open Library")
    url = API + "?" + urllib.parse.urlencode({"q": query, "maxResults": max(1, min(40, limit)), "printType": "books"})
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=12) as r:  # noqa: S310 - fixed https host
            data = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            _google_off_until = time.time() + GOOGLE_BACKOFF_S
        raise
    out: list[dict[str, Any]] = []
    for item in data.get("items") or []:
        v = item.get("volumeInfo") or {}
        links = v.get("imageLinks") or {}
        cover = str(links.get("thumbnail") or links.get("smallThumbnail") or "").replace("http://", "https://")
        out.append({
            "title": str(v.get("title") or "")[:200],
            "author": ", ".join(str(a) for a in (v.get("authors") or [])[:3])[:120],
            "year": str(v.get("publishedDate") or "")[:10],
            "description": re.sub(r"<[^>]+>", " ", str(v.get("description") or ""))[:600].strip(),
            "pages": v.get("pageCount") or 0,
            "rating": v.get("averageRating") or 0,
            "ratings": v.get("ratingsCount") or 0,
            "categories": [str(c) for c in (v.get("categories") or [])[:5]],
            "language": str(v.get("language") or ""),
            "cover": cover,
            "link": str(v.get("canonicalVolumeLink") or v.get("infoLink") or ""),
        })
    return [b for b in out if b["title"]]


def _openlibrary(query: str, limit: int) -> list[dict[str, Any]]:
    """Fallback metadata when Google Books is empty or rate-limits the agent."""
    url = OPENLIB + "?" + urllib.parse.urlencode({
        "q": query, "limit": max(1, min(40, limit)),
        "fields": "key,title,author_name,first_publish_year,cover_i,subject,number_of_pages_median,first_sentence",
    })
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 - fixed https host
        data = json.loads(r.read().decode("utf-8", "replace"))
    out: list[dict[str, Any]] = []
    for doc in data.get("docs") or []:
        title = str(doc.get("title") or "")[:200]
        if not title:
            continue
        cover_id = doc.get("cover_i")
        cover = f"https://covers.openlibrary.org/b/id/{int(cover_id)}-M.jpg" if cover_id else ""
        first = doc.get("first_sentence")
        if isinstance(first, dict):
            desc = str(first.get("value") or "")
        elif isinstance(first, list) and first and isinstance(first[0], dict):
            desc = str(first[0].get("value") or "")
        else:
            desc = str(first or "")
        key = str(doc.get("key") or "")
        out.append({
            "title": title,
            "author": ", ".join(str(a) for a in (doc.get("author_name") or [])[:3])[:120],
            "year": str(doc.get("first_publish_year") or "")[:10],
            "description": re.sub(r"<[^>]+>", " ", desc)[:600].strip(),
            "pages": doc.get("number_of_pages_median") or 0,
            "rating": 0,
            "ratings": 0,
            "categories": [str(c) for c in (doc.get("subject") or [])[:5]],
            "language": (str((doc.get("language") or [""])[0]) if isinstance(doc.get("language"), list)
                         else str(doc.get("language") or "")),
            "cover": cover,
            "link": ("https://openlibrary.org" + key) if key.startswith("/") else key,
        })
    return out


def _ol_subject(subject: str, limit: int) -> list[dict[str, Any]]:
    """Popular works for one Open Library subject ("science fiction" -> /subjects/science_fiction.json)."""
    slug = re.sub(r"[^a-z0-9]+", "_", subject.lower()).strip("_")[:60]
    if not slug:
        return []
    url = f"https://openlibrary.org/subjects/{slug}.json?" + urllib.parse.urlencode({"limit": max(1, min(50, limit)),
                                                                                     "published_in": "1990-2030"})
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - fixed https host
        data = json.loads(r.read().decode("utf-8", "replace"))
    out: list[dict[str, Any]] = []
    for w in data.get("works") or []:
        title = str(w.get("title") or "")[:200]
        if not title:
            continue
        cover_id = w.get("cover_id")
        key = str(w.get("key") or "")
        out.append({"title": title, "author": ", ".join(str(a.get("name") or "") for a in (w.get("authors") or [])[:3])[:120],
                    "year": str(w.get("first_publish_year") or "")[:10], "description": "", "pages": 0, "rating": 0,
                    "ratings": 0, "categories": [str(c) for c in (w.get("subject") or [])[:5]], "language": "",
                    "cover": f"https://covers.openlibrary.org/b/id/{int(cover_id)}-M.jpg" if cover_id else "",
                    "link": ("https://openlibrary.org" + key) if key.startswith("/") else key})
    return out


# subjects worth recommending from (Open Library mixes in "Fiction", "Large type books", award tags, ...)
_SUBJECT_SKIP = re.compile(r"^(fiction|large type|in library|accessible|protected|nyt:|award:|series:|franchise:|form:|"
                           r"open_syllabus|long now|reading level|english|american|translations|juvenile)", re.I)


_GENRE = re.compile(r"(science fiction|fantasy|thriller|myster|detective|romance|horror|space opera|dystopia|"
                    r"adventure|historical fiction|crime|cyberpunk|young adult|humou?r|literary)", re.I)


def _subjects_of(rows: list[dict[str, Any]]) -> list[str]:
    """The seed's story genres (Open Library / Google categories), most common first."""
    seen: dict[str, int] = {}
    for row in rows:
        for c in row.get("categories") or []:
            c = re.sub(r"^genre:", "", str(c)).split(",")[0].strip()
            if c and not _SUBJECT_SKIP.match(c) and len(c) <= 40 and _GENRE.search(c):
                seen[c.lower()] = seen.get(c.lower(), 0) + 1
    return [c for c, _ in sorted(seen.items(), key=lambda kv: -kv[1])][:3]


def details(query: str, limit: int = 1) -> dict[str, Any]:
    """Public metadata for one title. Empty dict if Google Books has nothing to say."""
    q = re.sub(r"\s+", " ", str(query or "")).strip()[:120]
    if len(q) < 2:
        return {}
    key = "detail:" + q.lower()
    hit = _cached(key)
    if not hit:
        hit = []
        try:
            hit = _search("intitle:" + q, min(5, max(1, limit)))
            if not hit:                      # long Anna's Archive titles often aren't indexed verbatim
                hit = _search(q, min(5, max(1, limit)))
        except (OSError, ValueError, json.JSONDecodeError):
            pass
        if not hit:                          # Google can be empty or rate-limit the whole house
            try:
                hit = _openlibrary(q, min(5, max(1, limit)))
            except (OSError, ValueError, json.JSONDecodeError):
                pass
        if hit:
            hit = _remember(key, hit)
    return hit[0] if hit else {}


def cover_bytes(query: str) -> bytes | None:
    """Cover image for a title, only from an allowlisted Google Books host."""
    url = str(details(query).get("cover") or "")
    if not url:
        return None
    try:
        raw = _fetch(url)
        return raw if raw and len(raw) <= MAX_IMAGE else None
    except (OSError, ValueError):
        return None


def _clean(title: str) -> str:
    """Anna's Archive filenames make poor search terms: cut at '--', drop '[series]' and '(6)'."""
    t = re.split(r"\s*--\s*", str(title or ""))[0]
    t = re.sub(r"\[[^\]]*\]", " ", t)
    t = re.sub(r"\(\d+\)\s*$", "", t).replace("_", " ")
    return re.sub(r"\s+", " ", t).strip()[:120]


def _words(title: str) -> list[str]:
    return [w for w in re.findall(r"[A-Za-z][A-Za-z'-]{2,}", title.lower()) if w not in STOP]


def _query_rows(query: str) -> list[dict[str, Any]]:
    """Title search, then looser full-text / Open Library search if nothing was found."""
    for q in ("intitle:" + query, query):
        try:
            rows = _search(q, 8)
            if rows:
                return rows
        except (OSError, ValueError, json.JSONDecodeError):
            continue
    try:
        return _openlibrary(query, 8)
    except (OSError, ValueError, json.JSONDecodeError):
        return []


# summaries, box sets and omnibus editions are not new books
_JUNK = re.compile(r"\b(summary|summaries|analysis of|study guide|box(ed)? set|book set|collection \d|books? \d+\s*-\s*\d+|"
                   r"omnibus|sparknotes|cliffsnotes|workbook)\b|\s/\s|\s&\s", re.I)


def recommend(titles: list[str], limit: int = 12, owned: Any = None) -> list[dict[str, Any]]:
    """Books like the ones on the owner's shelf / in their reading history.

    `titles` are local book titles (most-read first). Their distinctive words become Google Books
    `intitle:` searches; every result gets a plain-English "Because you read …" line and local copies
    are filtered out by the caller. Results (and their covers) are cached for 30 minutes.
    """
    # 2026-11-29: a shelf of six Murderbot books gave six searches for the same series, all already owned,
    # so the list came back empty. Seeds must differ (no two sharing most title words).
    seeds: list[str] = []
    for t in titles or []:
        c = _clean(t)
        w = set(_words(c))
        if c and w and not any(len(w & set(_words(o))) >= max(1, len(w) // 2) for o in seeds):
            seeds.append(c)
        if len(seeds) >= 6:
            break
    if not seeds:
        return []
    key = "rec4:" + hashlib.sha256("|".join(sorted(s.lower() for s in seeds)).encode()).hexdigest()[:16]
    hit = _cached(key)
    if not hit:
        found: dict[str, dict[str, Any]] = {}
        scores: dict[str, int] = {}

        def lookup(seed: str) -> tuple[str, list[dict[str, Any]], str, list[dict[str, Any]]]:
            terms = _words(seed)
            if not terms:
                return seed, [], "", []
            query = " ".join(terms[:3])
            query_key = "recq:" + hashlib.sha256(query.encode()).hexdigest()[:16]
            rows = _cached(query_key)
            if not rows:
                rows = _query_rows(query) or _query_rows(seed)
                if rows:
                    _remember(query_key, rows)
            # the seed's author = the author of the results that carry the seed's own title words (no extra lookup)
            counts: dict[str, int] = {}
            for row in rows:
                a = str(row.get("author") or "").split(",")[0].strip().lower()
                if a and sum(t in row["title"].lower() for t in terms) >= max(1, len(terms) // 2):
                    counts[a] = counts.get(a, 0) + 1
            author = max(counts, key=counts.get) if counts else ""
            more: list[dict[str, Any]] = []
            mine = [r for r in rows if author and author in str(r.get("author") or "").lower()]
            for subject in _subjects_of(mine)[:1]:
                try:
                    more = _ol_subject(subject, 24)
                except (OSError, ValueError, json.JSONDecodeError):
                    more = []
                for m in more:
                    m["why"] = f"{subject.title()} · like {seed}"
            return seed, rows, author, more

        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=6) as pool:
            looked = list(pool.map(lookup, seeds))
        # 1) more by the same authors (sequels, other series), 2) well-known books of the same kind,
        # interleaved per seed so one genre doesn't fill the list. Loose title-word matches were mostly
        # unrelated ("All about Systems" for All Systems Red) and are no longer used.
        for seed, rows, author, _ in looked:
            seed_key = re.sub(r"[^a-z0-9]", "", seed.lower())
            for row in rows:
                name_key = row["title"].lower()
                row_author = str(row.get("author") or "").lower()
                if (not author or author not in row_author or name_key in found or _JUNK.search(row["title"])
                        or re.sub(r"[^a-z0-9]", "", name_key) == seed_key):
                    continue
                found[name_key] = {**row, "why": f"More by {str(row.get('author') or '').split(',')[0]} · you read {seed}"}
                scores[name_key] = 2
        mores = [more for _, _, _, more in looked]
        for i in range(max((len(m) for m in mores), default=0)):
            for more in mores:
                if i < len(more) and more[i]["title"].lower() not in found and not _JUNK.search(more[i]["title"]):
                    found[more[i]["title"].lower()] = more[i]
                    scores[more[i]["title"].lower()] = 1
        # the caller drops what is already owned, so keep a few times the limit here
        ranked = sorted(found.values(), key=lambda r: -scores.get(r["title"].lower(), 0))
        # `owned` (the caller's shelf check) runs before caching: a cached list of books already owned
        # kept For You empty for half an hour (2026-11-29). A thin list (sites down) is not cached at all.
        if owned is not None:
            ranked = [r for r in ranked if not owned(r)]
        hit = ranked[:max(1, limit) * 2]
        if len(hit) >= min(limit, 6):
            _remember(key, hit)
    return hit
