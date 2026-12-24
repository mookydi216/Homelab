"""Recommendations from what the owner has (owner request 2026-11-23: "popular now based on my likes and the movies,
anime and series I have"), plus Popular lists for books and manga.

  GET /v1/foryou?kind=movies|tv|anime|anime_new
                                          rows shaped like /v1/arr/popular (+ "why"), so the phone's Popular code and
                                         "Get this" (/v1/arr/popular-add) work unchanged. anime_new = this week's airing anime
                                         for the Search screen's "New anime" section.
  GET /v1/popular/books                  Open Library's weekly trending books   {items: [{title, author, year, cover}]}
  GET /v1/popular/manga                  MangaDex's most-followed series not yet followed (manga rows)

Sources, none needing a key:
  films   Radarr's own recommendations for the films in the library (its "Discover" list)
  series  shows on TVmaze's schedule this week, ranked by how well their genres match the series you have
  anime   AniList's recommendations for the anime on your Anime list, most recommended first
Each list leaves out what is already in the library and is kept 6 hours.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import threading
import time
import urllib.request
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from fastapi import Depends, HTTPException

import background
import routes_arr as ra
import routes_anime
import taste
from server_app import app, auth, manager_auth

# API-06: every distinct "More like this" title used to leave a permanent key here. Keep a bounded LRU
# and sweep expired entries on read; the fixed kind keys and the sim: keys follow the same 6 h TTL.
CACHE_MAX = 200
CACHE_TTL = 6 * 3600
_CACHE: OrderedDict[str, tuple[float, list[dict[str, Any]]]] = OrderedDict()
_CACHE_LOCK = threading.Lock()
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)", "Accept": "application/json"}


def _sweep_cache(now: float) -> None:
    for k in [k for k, hit in _CACHE.items() if now - hit[0] >= CACHE_TTL]:
        _CACHE.pop(k, None)


def _cache_get(key: str) -> list[dict[str, Any]] | None:
    """Fresh cached rows, or None. Also drops expired keys (including old sim: keys) on every read."""
    with _CACHE_LOCK:
        _sweep_cache(time.time())
        hit = _CACHE.get(key)
        if hit is None:
            return None
        _CACHE.move_to_end(key)
        return hit[1]


def _cache_rows(key: str) -> list[dict[str, Any]] | None:
    """Rows for a fixed kind, even when slightly stale (similarity uses the shelf as a pool)."""
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is None:
            return None
        _CACHE.move_to_end(key)
        return hit[1]


def _cache_lookup(key: str) -> tuple[list[dict[str, Any]] | None, bool]:
    """Rows plus freshness, without sweeping the entry away before a stale copy can be served."""
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is None:
            return None, False
        _CACHE.move_to_end(key)
        return hit[1], (time.time() - hit[0]) < CACHE_TTL


def _cache_put(key: str, rows: list[dict[str, Any]]) -> None:
    with _CACHE_LOCK:
        _sweep_cache(time.time())
        _CACHE[key] = (time.time(), rows)
        _CACHE.move_to_end(key)
        while len(_CACHE) > CACHE_MAX:
            _CACHE.popitem(last=False)


# A slow public API must never hold the phone's request open. When a stale list exists, answer with it
# immediately and refresh it once in the background; one key never has two refreshes in flight.
_REFRESHING: set[str] = set()
_REFRESH_LOCK = threading.Lock()


def _refresh_later(key: str, fn: Any, *args: Any) -> None:  # noqa: ANN401
    with _REFRESH_LOCK:
        if key in _REFRESHING:
            return
        _REFRESHING.add(key)

    def run() -> None:
        try:
            _cache_put(key, fn(*args))
        except Exception:  # noqa: BLE001 - the previous list stays usable
            pass
        finally:
            with _REFRESH_LOCK:
                _REFRESHING.discard(key)

    threading.Thread(target=run, name=f"foryou-refresh-{key[:20]}", daemon=True).start()


def _get_json(url: str, data: bytes | None = None, timeout: float = 8) -> Any:  # noqa: ANN401
    req = urllib.request.Request(url, data=data, headers={**UA, **({"Content-Type": "application/json"} if data else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - fixed public APIs
        return json.loads(r.read(8 << 20))


# --------------------------------------------------------------------------- films
def _movies() -> list[dict[str, Any]]:
    rows = ra.client("radarr").http.call("/importlist/movie?includeRecommendations=true&includeTrending=false&includePopular=false") or []
    rows = [r for r in rows if not r.get("isExisting") and not r.get("isExcluded") and r.get("tmdbId")]
    rows.sort(key=lambda r: -float(((r.get("ratings") or {}).get("tmdb") or {}).get("value") or 0))
    out = []
    for r in rows[:60]:
        poster = r.get("remotePoster") or next((i.get("remoteUrl") or i.get("url") for i in (r.get("images") or [])
                                                if isinstance(i, dict) and i.get("coverType") == "poster"), "")
        out.append({"key": int(r["tmdbId"]), "title": str(r.get("title") or ""), "year": int(r.get("year") or 0),
                    "overview": str(r.get("overview") or "")[:600], "poster": str(poster or ""),
                    "genres": [str(g) for g in (r.get("genres") or [])][:4], "kind": "movies",
                    "why": "Because of the films you have"})
    rows = [r for r in out if r["title"]] or ra._popular_movie_rows()
    # Owner 2026-11-29: Recommended/Popular/New never show films already on the server (every client).
    return ra.without_owned("movies", rows)


# --------------------------------------------------------------------------- series
def _my_series() -> tuple[set[int], dict[str, int], list[str]]:
    rows = ra.client("sonarr").all() or []
    owned = {int(r.get("tvdbId") or 0) for r in rows}
    genres: dict[str, int] = {}
    names = []
    for r in rows:
        if any("anime" in str(t).lower() for t in (r.get("tags") or [])):
            continue
        names.append(str(r.get("title") or ""))
        for g in r.get("genres") or []:
            genres[str(g)] = genres.get(str(g), 0) + 1
    return owned, genres, names


def _tv() -> list[dict[str, Any]]:
    owned, liked, _names = _my_series()
    shows: dict[int, dict[str, Any]] = {}
    today = datetime.date.today()
    # Owner report 2026-11-27: this page took 47-60 s when TVmaze was slow, so the phone called it a lost
    # connection. Two days, four parallel requests with a hard 5 s timeout each: at most ~5 s total.
    urls = [f"https://api.tvmaze.com/schedule/web?date={(today - datetime.timedelta(days=back)).isoformat()}"
            if kind == "web" else
            f"https://api.tvmaze.com/schedule?country=US&date={(today - datetime.timedelta(days=back)).isoformat()}"
            for back in range(2) for kind in ("web", "us")]
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="foryou-tv") as pool:
        futures = [pool.submit(_get_json, url, None, 5) for url in urls]
        for fut in as_completed(futures, timeout=12):
            try:
                events = fut.result(timeout=1)
            except Exception:  # noqa: BLE001 - one schedule missing is fine
                continue
            for e in events or []:
                sh = (e.get("_embedded") or {}).get("show") or e.get("show") or {}
                tvdb = int(((sh.get("externals") or {}).get("thetvdb")) or 0)
                if tvdb and tvdb not in owned and sh.get("language") in (None, "English"):
                    shows.setdefault(tvdb, sh)
    top = [g for g, _ in sorted(liked.items(), key=lambda kv: -kv[1])[:4]]

    def score(sh: dict[str, Any]) -> float:
        g = set(sh.get("genres") or [])
        return sum(liked.get(x, 0) for x in g) * 10 + float(sh.get("weight") or 0) / 10
    out = []
    for tvdb, sh in sorted(shows.items(), key=lambda kv: -score(kv[1]))[:60]:
        img = sh.get("image") or {}
        match = [g for g in (sh.get("genres") or []) if g in liked]
        out.append({"key": tvdb, "title": str(sh.get("name") or ""), "year": int(str(sh.get("premiered") or "0")[:4] or 0),
                    "overview": ra._strip(sh.get("summary") or "")[:600], "poster": str(img.get("original") or img.get("medium") or ""),
                    "genres": [str(g) for g in (sh.get("genres") or [])][:4], "kind": "tv",
                    "why": ("Because you like " + ", ".join(match[:2])) if match else
                           ("Popular this week" if not top else "New this week")})
    ra._TVDB_POPULAR.update(r["key"] for r in out)
    return ra.without_owned("tv", [r for r in out if r["title"]])


# --------------------------------------------------------------------------- anime
_ANI_Q = ("query($s:String){Media(search:$s,type:ANIME){id title{english romaji} recommendations(sort:RATING_DESC,perPage:12){nodes{"
          "rating mediaRecommendation{id title{english romaji} startDate{year} description(asHtml:false) genres "
          "coverImage{large} isAdult}}}}}")


def _anime() -> list[dict[str, Any]]:
    mine = [r for r in (routes_anime._sonarr().all() or []) if routes_anime._is_anime(r)]
    have = {routes_anime._norm(r.get("title")) for r in mine}
    found: dict[int, dict[str, Any]] = {}
    # Three parallel AniList calls at 6 s each, not eight sequential 15 s calls.
    asks = [(r, json.dumps({"query": _ANI_Q, "variables": {"s": r.get("title")}}).encode()) for r in mine[:3]]
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="foryou-anime") as pool:
        futures = {pool.submit(_get_json, "https://graphql.anilist.co", body, 6): r for r, body in asks}
        for fut in as_completed(futures, timeout=10):
            r = futures[fut]
            try:
                m = (fut.result(timeout=1).get("data") or {}).get("Media") or {}
            except Exception:  # noqa: BLE001
                continue
            for n in ((m.get("recommendations") or {}).get("nodes") or []):
                rec = n.get("mediaRecommendation") or {}
                if not rec or rec.get("isAdult"):
                    continue
                t = rec.get("title") or {}
                title = str(t.get("english") or t.get("romaji") or "")
                if not title or routes_anime._norm(title) in have:
                    continue
                row = found.setdefault(int(rec["id"]), {
                    "key": int(rec["id"]), "title": title, "year": int((rec.get("startDate") or {}).get("year") or 0),
                    "overview": ra._strip(rec.get("description") or "")[:600], "poster": str((rec.get("coverImage") or {}).get("large") or ""),
                    "genres": [str(g) for g in (rec.get("genres") or [])][:4], "kind": "anime", "score": 0,
                    "why": "Because you watch " + str(r.get("title") or "")})
                row["score"] += int(n.get("rating") or 0) + 5
    rows = sorted(found.values(), key=lambda x: -x["score"])[:60]
    for x in rows:
        x.pop("score", None)
    if not rows:
        rows = ra._popular_anime()
    rows = ra.without_owned("anime", rows)
    # popular-add looks anime picks up in the popular cache by AniList id
    ra.popular_merge("anime", rows)
    return rows


def _anime_new() -> list[dict[str, Any]]:
    """New anime for Search > New anime: reuse the AniList airing query behind /v1/anime/new.

    The rows keep key/title/poster/year/overview/genres/kind for the phone's PopularDialog, and add
    episode/aired/popularity for its "Ep 5 · 2 days ago" subtitle. No second AniList client.
    """
    rows = routes_anime._new_airing(set())
    rows = ra.without_owned("anime", rows)
    ra.popular_merge("anime", rows)   # a tap's "Get this show" resolves the AniList id from this cache
    return [dict(r, why="New this week") for r in rows]


def _sim_key(kind: str, title: str) -> str:
    return f"sim:{kind}:{title.strip().lower()[:80]}"


def _with_taste(rows: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    """Owner's 👍/👎 (taste.py): disliked titles never show; look-alikes of liked ones go first. Look-alike lists come
    from the Similar cache only (never a slow lookup inside this request); a missing one is warmed for next time."""
    sim_kind = {"anime_new": "anime"}.get(kind, kind)
    fn = {"movies": _similar_movies, "tv": _similar_tv, "anime": _similar_anime, "books": _similar_books,
          "manga": _similar_manga}.get(sim_kind)

    def similar(title: str) -> list[dict[str, Any]] | None:
        key = _sim_key(sim_kind, title)
        hit = _cache_rows(key)
        if hit is None and fn is not None:
            _refresh_later(key, fn, title.strip())
        return hit
    try:
        return taste.Taste.load().apply(rows, kind, similar if fn is not None else None)
    except Exception:  # noqa: BLE001 - ratings must never break a list
        return rows


@app.get("/v1/foryou", dependencies=[Depends(routes_anime.viewer_auth("any"))])
async def foryou(kind: str = "movies") -> Any:  # noqa: ANN401
    fn = {"movies": _movies, "tv": _tv, "anime": _anime, "anime_new": _anime_new}.get(kind)
    if fn is None:
        raise HTTPException(400, "kind: movies, tv, anime or anime_new")
    rows, fresh = _cache_lookup(kind)
    if rows:
        if kind in ("anime", "anime_new") and ra.popular_get("anime") is None:  # keep add-lookup filled after a restart
            ra.popular_set("anime", rows)
        if fresh:
            return {"items": _with_taste(rows, kind)}
        _refresh_later(kind, fn)
        return {"items": _with_taste(rows, kind), "refreshing": True}
    try:
        rows = await asyncio.wait_for(asyncio.to_thread(fn), timeout=12)
    except Exception:  # noqa: BLE001 - includes asyncio.TimeoutError; the stale/empty path is the answer
        # Never make the phone wait half a minute for a recommendation list. A cold outage returns an empty
        # page quickly; a later tap retries in the background from the same key.
        _refresh_later(kind, fn)
        return {"items": [], "refreshing": True}
    _cache_put(kind, rows)
    if kind in ("anime", "anime_new") and ra.popular_get("anime") is None:
        ra.popular_set("anime", rows)
    return {"items": _with_taste(rows, kind)}


# --------------------------------------------------------------------------- popular books / manga
def _books_popular() -> list[dict[str, Any]]:
    d = _get_json("https://openlibrary.org/trending/weekly.json?limit=30")
    out = []
    for w in d.get("works") or []:
        cid = w.get("cover_i")
        out.append({"title": str(w.get("title") or ""), "author": ", ".join((w.get("author_name") or [])[:2]),
                    "year": str(w.get("first_publish_year") or ""),
                    "cover": f"https://covers.openlibrary.org/b/id/{cid}-M.jpg" if cid else ""})
    # Copy of routes_library._book_recommendations' owned check: no trending book the owner has on the shelf.
    return ra.without_owned("books", [r for r in out if r["title"]])


def _manga_popular() -> list[dict[str, Any]]:
    import manga
    data = manga._get("/manga", {"limit": 24, "includes[]": ["cover_art"], "order[followedCount]": "desc",
                                 "contentRating[]": ["safe", "suggestive"], "hasAvailableChapters": "true"})
    following = set((manga._st or {}).get("following") or {})
    rows = [r for r in (manga._row(m) for m in data.get("data") or []) if r["id"] not in following][:20]
    # Manga follows AND chapters saved on disk (manga.downloaded) count as owned - read in routes_arr.
    return ra.without_owned("manga", rows)


@app.get("/v1/popular/books", dependencies=[Depends(auth)])
async def popular_books() -> Any:  # noqa: ANN401
    rows = _cache_get("books")
    if not rows:
        try:
            rows = await asyncio.to_thread(_books_popular)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"Open Library: {str(e)[:120]}") from None
        _cache_put("books", rows)
    return {"items": _with_taste(rows, "books")}


@app.get("/v1/popular/manga", dependencies=[Depends(manager_auth)])
async def popular_manga() -> Any:  # noqa: ANN401
    rows = _cache_get("manga")
    if not rows:
        try:
            rows = await asyncio.to_thread(_manga_popular)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"MangaDex: {str(e)[:120]}") from None
        _cache_put("manga", rows)
    return {"items": _with_taste(rows, "manga")}


# --------------------------------------------------------------------------- "More like this" (2026-11-23)
def _overlap(a: list[str], b: list[str]) -> float:
    a2, b2 = {x.lower() for x in a}, {x.lower() for x in b}
    return len(a2 & b2) / (len(a2 | b2) or 1)


def _similar_movies(title: str) -> list[dict[str, Any]]:
    look = (ra.client("radarr").lookup(title) or [])[:1]
    genres = list((look[0].get("genres") if look else []) or [])
    me = int((look[0].get("tmdbId") if look else 0) or 0)
    pool = {r["key"]: r for r in (_cache_rows("movies") or _movies())}
    for r in ra._popular_movie_rows():
        pool.setdefault(r["key"], r)
    rows = [dict(r, why="Similar genres: " + ", ".join(sorted(set(genres) & set(r["genres"]))[:3]))
            for r in pool.values() if r["key"] != me and _overlap(genres, r["genres"]) > 0]
    rows.sort(key=lambda r: -_overlap(genres, r["genres"]))
    return rows[:20]


def _similar_tv(title: str) -> list[dict[str, Any]]:
    try:
        sh = _get_json("https://api.tvmaze.com/singlesearch/shows?q=" + urllib.request.quote(title))
    except Exception:  # noqa: BLE001
        sh = {}
    genres = list(sh.get("genres") or [])
    pool = _cache_rows("tv") or _tv()
    rows = [dict(r, why="Similar genres: " + ", ".join(sorted(set(genres) & set(r["genres"]))[:3]))
            for r in pool if r["title"].lower() != title.lower() and _overlap(genres, r["genres"]) > 0]
    rows.sort(key=lambda r: -_overlap(genres, r["genres"]))
    return rows[:20]


def _similar_anime(title: str) -> list[dict[str, Any]]:
    m = (_get_json("https://graphql.anilist.co", json.dumps({"query": _ANI_Q, "variables": {"s": title}}).encode())
         .get("data") or {}).get("Media") or {}
    out = []
    for n in ((m.get("recommendations") or {}).get("nodes") or []):
        rec = n.get("mediaRecommendation") or {}
        if not rec or rec.get("isAdult"):
            continue
        t = rec.get("title") or {}
        out.append({"key": int(rec["id"]), "title": str(t.get("english") or t.get("romaji") or ""),
                    "year": int((rec.get("startDate") or {}).get("year") or 0), "overview": ra._strip(rec.get("description") or "")[:600],
                    "poster": str((rec.get("coverImage") or {}).get("large") or ""), "genres": [str(g) for g in (rec.get("genres") or [])][:4],
                    "kind": "anime", "why": "Fans of " + title[:40] + " like it"})
    ra.popular_merge("anime", out)
    return [r for r in out if r["title"]]


def _similar_books(title: str) -> list[dict[str, Any]]:
    q = urllib.request.quote(title.split(" -- ")[0][:80])
    hit = ((_get_json(f"https://openlibrary.org/search.json?q={q}&limit=1&fields=subject,key,title") or {}).get("docs") or [{}])[0]
    generic = {"fiction", "classics", "novel", "novels", "literature", "english literature", "american literature", "juvenile fiction",
               "fiction, general", "general", "large type books", "accessible book", "protected daisy", "in library", "open library staff picks",
               "long now manual for civilization", "reading level-grade 9", "reading level-grade 10", "reading level-grade 11", "reading level-grade 12"}
    subjects = [s for s in (hit.get("subject") or []) if len(s) < 40 and s.lower() not in generic
                and not s.lower().startswith(("nyt", "new york times", "reading level", "fiction, "))][:3]
    seen, out = {str(hit.get("title") or "").lower()}, []
    for s in subjects:
        try:
            d = _get_json(f"https://openlibrary.org/subjects/{urllib.request.quote(s.lower().replace(' ', '_'))}.json?limit=12")
        except Exception:  # noqa: BLE001
            continue
        for w in d.get("works") or []:
            t = str(w.get("title") or "")
            if t and t.lower() not in seen:
                seen.add(t.lower())
                cid = w.get("cover_id")
                out.append({"title": t, "author": ", ".join(a.get("name", "") for a in (w.get("authors") or [])[:2]),
                            "cover": f"https://covers.openlibrary.org/b/id/{cid}-M.jpg" if cid else "", "why": "Also about " + s})
    return out[:20]


def _similar_manga(title: str) -> list[dict[str, Any]]:
    import manga
    found = manga.search(title, 1)
    if not found:
        return []
    raw = (manga._get(f"/manga/{found[0]['id']}", {}).get("data") or {}).get("attributes") or {}
    tags = [t.get("id") for t in (raw.get("tags") or []) if (t.get("attributes") or {}).get("group") in ("genre", "theme")][:3]
    params: dict[str, Any] = {"limit": 20, "includes[]": ["cover_art"], "order[followedCount]": "desc",
                              "contentRating[]": ["safe", "suggestive"]}
    if tags:
        params["includedTags[]"] = tags
    rows = [manga._row(m) for m in (manga._get("/manga", params).get("data") or [])]
    return [dict(r, why="Same kind as " + title[:40]) for r in rows if r["id"] != found[0]["id"]][:20]


@app.get("/v1/similar", dependencies=[Depends(routes_anime.viewer_auth("any"))])
async def similar(kind: str = "movies", title: str = "") -> Any:  # noqa: ANN401
    fn = {"movies": _similar_movies, "tv": _similar_tv, "anime": _similar_anime, "books": _similar_books, "manga": _similar_manga}.get(kind)
    if fn is None or len(title.strip()) < 2:
        raise HTTPException(400, "kind: movies|tv|anime|books|manga and a title")
    key = _sim_key(kind, title)
    # sim: keys are TTL-only for freshness, but a stale copy is still a better answer than a lost connection.
    rows, fresh = _cache_lookup(key)
    if rows:
        if fresh:
            return {"items": _with_taste(rows, kind)}
        _refresh_later(key, fn, title.strip())
        return {"items": _with_taste(rows, kind), "refreshing": True}
    try:
        rows = await asyncio.wait_for(asyncio.to_thread(fn, title.strip()), timeout=12)
    except Exception:  # noqa: BLE001 - a slow suggestion list must not disconnect the phone
        _refresh_later(key, fn, title.strip())
        return {"items": [], "refreshing": True}
    _cache_put(key, rows)
    return {"items": _with_taste(rows, kind)}


def _warm() -> None:
    """Review MEDIA-08: fill the For You rows once a couple of minutes after start, so the first open is not cold."""
    time.sleep(120)
    for kind, fn in (("movies", _movies), ("tv", _tv), ("anime", _anime), ("anime_new", _anime_new)):
        rows, fresh = _cache_lookup(kind)
        if rows and fresh:
            continue
        try:
            _cache_put(kind, fn())
        except Exception:  # noqa: BLE001 - a later page open retries
            pass


background.start(_warm, "foryou-warm")
