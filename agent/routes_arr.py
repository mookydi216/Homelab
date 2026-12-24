"""Radarr (movies), Sonarr (TV), Lidarr (music) and Prowlarr (indexers) from the phone. Manager devices only.
{app} is radarr | sonarr | lidarr (prowlarr: status only). Connect them in Integrations (kinds radarr/sonarr/lidarr/prowlarr,
url + api_key) or with `agent.py integrations-import ~/services/integrations.env`.

  GET    /v1/arr                              {apps: {radarr: {connected, ok, version?, queue?, error?}, ...}}
  GET    /v1/arr/{app}/status                 {ok, app, version, issues: [{type, message}], queue, queue_errors, root_folders | indexers, apps}
  GET    /v1/arr/{app}/queue                  {queue: [{id, title, release, detail, status, state, progress (0-100), size, timeleft, eta, client, messages}]}
  GET    /v1/arr/{app}/recent?n=20            {items: [ITEM]}   newest additions to the library
  GET    /v1/arr/{app}/history?n=20           {history: [{date, event, title, quality}]}
  GET    /v1/arr/{app}/lookup?q=              {items: [ITEM]}   search the online catalogue (TMDb / TVDb / MusicBrainz)
  POST   /v1/arr/{app}/add {id? | q?, search?=true, high?=false, quality?=compact|uhd|original}
                                              {added, already, high, item: ITEM}
                                              id = tmdbId (radarr) / tvdbId (sonarr) / foreignArtistId (lidarr) from a lookup hit;
                                              or q = search text and the first hit is added. Starts looking for a download at once.
                                              high = Ultra-HD profile + `homelab-hq` marker, so the normalizer never shrinks it.
  POST   /v1/arr/{app}/item/{id}/search       {ok}   look for a download again
  DELETE /v1/arr/{app}/item/{id}?files=0|1    {ok}   remove from the library (files=1 also deletes the files)
  ITEM = {id (null = not in the library), tmdbId|tvdbId|foreignArtistId, title, year, overview, poster, monitored, has_file,
          added, size, status, in_library}
"""

from __future__ import annotations

import asyncio
import html
import json
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request

import anime_audio
import arr as arr_mod
import jsonfile
from integrations import Http, short_error
import routes_anime
from server_app import offload, CFG, CONFIG_PATH, app, manager_auth
from smart import integrations

MEDIA = ("radarr", "sonarr", "lidarr", "lazylibrarian")
NAMES = {"radarr": "Radarr", "sonarr": "Sonarr", "lidarr": "Lidarr", "lazylibrarian": "LazyLibrarian", "prowlarr": "Prowlarr"}


def client(name: str) -> arr_mod.Arr | arr_mod.LazyArr:
    if name not in arr_mod.APPS:
        raise HTTPException(404, "unknown app")
    c = integrations.get(name)
    if not c or not c.get("url"):
        raise HTTPException(409, f"{NAMES[name]} is not connected yet (Server > Integrations)")
    if name == "lazylibrarian":
        return arr_mod.LazyArr(c["url"], c.get("api_key", ""))
    return arr_mod.Arr(name, c["url"], c.get("api_key", ""))


def _media(name: str) -> str:
    if name not in MEDIA:
        raise HTTPException(404, "use radarr, sonarr, lidarr or lazylibrarian")
    return name


# Anime lives in its own pages (Sonarr tag `anime`). Keep it out of the ordinary Series list. A short
# cache means the extra `all()` call is made at most once every two minutes.
_ANIME_CACHE: dict[str, tuple[float, set[str], set[str]]] = {}


def _anime_filter(name: str) -> tuple[set[str], set[str]]:
    if name != "sonarr":
        return set(), set()
    hit = _ANIME_CACHE.get(name)
    if hit and time.time() - hit[0] < 120:
        return hit[1], hit[2]
    try:
        rows = client(name).all()
    except Exception:  # noqa: BLE001 - no tag list available: show everything rather than nothing
        return set(), set()
    anime = [r for r in rows if any("anime" in str(t).lower() for t in (r.get("tags") or []))]
    ids = {str(r.get("id")) for r in anime if r.get("id") is not None}
    titles = {re.sub(r"[^a-z0-9]+", " ", str(r.get("title") or "").lower()).strip() for r in anime}
    titles.discard("")
    _ANIME_CACHE[name] = (time.time(), ids, titles)
    return ids, titles


def _without_anime(name: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ids, titles = _anime_filter(name)
    if not ids and not titles:
        return rows
    return [r for r in rows if str(r.get("id")) not in ids
            and re.sub(r"[^a-z0-9]+", " ", str(r.get("title") or "").lower()).strip() not in titles]


# --------------------------------------------------------------------------- "already on the server" (2026-11-29)
# Owner: Recommended / Popular / New must never show films, series, anime, manga, books or music the owner
# already has, on every client. One short-lived index per kind, built from Radarr / Sonarr / Jellyfin /
# Lidarr and the Books / Manga shelves. An offline integration fails open: it never empties a list.
_OWNED_CACHE: dict[str, tuple[float, dict[str, frozenset[Any]]]] = {}
_OWNED_LOCK = threading.Lock()
_OWNED_TTL = 120.0
_YEAR_TAIL = re.compile(r"\s+(?:19|20)\d{2}$")
_OWNED_STOP = {"the", "and", "for", "with", "from", "that", "this", "book", "books", "novel", "archive",
               "a", "of", "to", "in", "on", "by"}


def _owned_norm(value: Any) -> str:  # noqa: ANN401
    """The phone's MediaSplit.norm/core: lowercase, non-alphanumerics to spaces, no trailing year."""
    return _YEAR_TAIL.sub("", routes_anime._norm(value)).strip()


def _owned_words(value: Any) -> frozenset[str]:  # noqa: ANN401
    return frozenset(w for w in _owned_norm(value).split() if len(w) > 2 and w not in _OWNED_STOP)


def _arr_owned_rows(name: str) -> list[dict[str, Any]]:
    try:
        return [r for r in (client(name).all() or []) if isinstance(r, dict)]
    except Exception:  # noqa: BLE001 - a disconnected arr must not blank recommendations
        return []


def _jellyfin_owned(types: str) -> tuple[set[str], set[str]]:
    """Jellyfin provider ids and titles for a type family; never hold a suggestion list behind a slow server."""
    info = integrations.get("jellyfin") or {}
    if not info.get("url") or not info.get("api_key"):
        return set(), set()
    ids: set[str] = set()
    titles: set[str] = set()
    try:
        import jellyfin as jf_mod
        http = Http(info["url"], jf_mod.auth_headers(info["api_key"]), timeout=5)
        c = jf_mod.Jellyfin(info["url"], info["api_key"], http=http)
        raw = http.call(f"/Items?userId={c._user_id()}&recursive=true&fields=ProviderIds"
                        f"&includeItemTypes={quote(types)}&limit=500") or {}
        for i in raw.get("Items") or []:
            prov = i.get("ProviderIds") or {}
            ids.update(str(prov[k]) for k in ("Tmdb", "Tvdb", "Imdb", "MusicBrainzArtist", "MusicBrainzAlbum") if prov.get(k))
            name = _owned_norm(i.get("Name"))
            if name:
                titles.add(name)
    except Exception:  # noqa: BLE001 - title matching from Radarr/Sonarr still works without Jellyfin
        pass
    return ids, titles


def _owned_index(kind: str) -> dict[str, frozenset[Any]]:
    with _OWNED_LOCK:
        hit = _OWNED_CACHE.get(kind)
        if hit and time.time() - hit[0] < _OWNED_TTL:
            return hit[1]
    ids: set[str] = set()
    titles: set[str] = set()
    words: set[frozenset[str]] = set()
    if kind in ("movies", "tv", "anime"):
        rows = _arr_owned_rows("radarr" if kind == "movies" else "sonarr")
        if kind == "tv":
            rows = [r for r in rows if not routes_anime._is_anime(r)]
        elif kind == "anime":
            rows = [r for r in rows if routes_anime._is_anime(r)]
        for r in rows:
            ids.update(str(r[k]) for k in ("tmdbId", "tvdbId", "imdbId", "key") if r.get(k))
            name = _owned_norm(r.get("title"))
            if name:
                titles.add(name)
        jf_ids, jf_titles = _jellyfin_owned("Movie" if kind == "movies" else "Series")
        ids.update(jf_ids)
        titles.update(jf_titles)
    elif kind == "manga":
        # Read manga.py's state and shelf, but do not edit that module (another agent owns it).
        try:
            import manga
            for mid, entry in ((getattr(manga, "_st", None) or {}).get("following") or {}).items():
                ids.add(str(mid))
                titles.update(n for n in (_owned_norm(entry.get("title")), _owned_norm(entry.get("title_en"))) if n)
            for row in ((manga.downloaded() or {}).get("series") or []):
                ids.add(str(row.get("id") or ""))
                titles.update(n for n in (_owned_norm(row.get("title")), _owned_norm(row.get("title_en"))) if n)
        except Exception:  # noqa: BLE001 - no manga state yet means nothing to hide
            pass
        ids.discard("")
    elif kind == "books":
        # The same per-title word set as routes_library._book_recommendations: an Anna's Archive file name
        # and a catalogue title rarely match exactly, but the whole shelf in one word set hid everything.
        try:
            from server_app import library
            for b in (library.scan("books", False) or []):
                name = _owned_norm(b.get("title"))
                if name:
                    titles.add(name)
                w = _owned_words(b.get("title"))
                if w:
                    words.add(w)
        except Exception:  # noqa: BLE001
            pass
    elif kind == "music":
        # Albums on the shelf are rarely word-for-word identical to a catalogue row ("Artist - Live", "Remaster").
        # Keep per-row word sets, as for books, instead of one shelf-wide set that would hide every artist.
        for r in _arr_owned_rows("lidarr"):
            ids.update(str(r[k]) for k in ("foreignArtistId", "key") if r.get(k))
            for key in ("title", "artistName"):
                name = _owned_norm(r.get(key))
                if name:
                    titles.add(name)
                    words.add(_owned_words(r.get(key)))
        try:
            from server_app import library
            for row in (library.scan("music", False) or []):
                for key in ("title", "artist", "album"):
                    name = _owned_norm(row.get(key))
                    if name:
                        titles.add(name)
                        words.add(_owned_words(row.get(key)))
        except Exception:  # noqa: BLE001
            pass
        jf_ids, jf_titles = _jellyfin_owned("MusicAlbum,Audio,MusicArtist")
        ids.update(jf_ids)
        titles.update(jf_titles)
    out: dict[str, frozenset[Any]] = {
        "ids": frozenset(ids), "titles": frozenset(titles),
        "words": frozenset(w for w in words if w),
    }
    with _OWNED_LOCK:
        _OWNED_CACHE[kind] = (time.time(), out)
    return out


def invalidate_owned(kind: str | None = None) -> None:
    """Forget the owned index after an add/remove, so a new shelf item disappears from suggestions at once.

    The For You and New lists are cached for hours; a cached copy would otherwise keep showing the title
    even though the shelf index is fresh. Both modules are imported lazily to avoid an import cycle.
    """
    with _OWNED_LOCK:
        if kind:
            _OWNED_CACHE.pop(kind, None)
        else:
            _OWNED_CACHE.clear()
    try:
        import routes_foryou
        with routes_foryou._CACHE_LOCK:
            routes_foryou._CACHE.clear()
    except Exception:  # noqa: BLE001 - nothing cached yet, or the module is not loaded
        pass
    try:
        import routes_anime
        routes_anime._NEW_CACHE.update(at=0.0, airing=[])
    except Exception:  # noqa: BLE001
        pass


def without_owned(kind: str, rows: list[dict[str, Any]], id_fields: tuple[str, ...] = (
        "id", "key", "tmdbId", "tvdbId", "imdbId", "foreignArtistId")) -> list[dict[str, Any]]:
    """Drop rows whose arr/Jellyfin/MangaDex id or normalised title is already on the server."""
    idx = _owned_index(kind)
    if not idx["ids"] and not idx["titles"] and not idx["words"]:
        return list(rows)
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if any(row.get(k) and str(row[k]) in idx["ids"] for k in id_fields):
            continue
        name = _owned_norm(row.get("title") or row.get("name") or row.get("series"))
        if not name:
            out.append(row)
            continue
        if name in idx["titles"]:
            continue
        if idx["words"]:
            w = _owned_words(name)
            if w and any(len(w & shelf) / len(w) >= 0.6 and len(w & shelf) >= min(2, len(w))
                         for shelf in idx["words"]):
                continue
        out.append(row)
    return out


async def _call(name: str, fn: Any, *a: Any) -> Any:  # noqa: ANN401
    try:
        return await offload("external", fn, *a, limit=32)
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise HTTPException(404, f"not found in {NAMES[name]}") from None
        raise HTTPException(502, f"{NAMES[name]}: " + short_error(e)) from None
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"{NAMES[name]}: " + short_error(e)) from None


@app.get("/v1/arr", dependencies=[Depends(manager_auth)])
async def arr_overview() -> Any:  # noqa: ANN401
    async def one(name: str) -> dict[str, Any]:
        if not integrations.get(name):
            return {"connected": False, "ok": False}
        try:
            return {"connected": True, **(await _call(name, client(name).status))}
        except HTTPException as e:
            return {"connected": True, "ok": False, "error": e.detail}
    names = list(arr_mod.APPS)
    rows = await asyncio.gather(*(one(n) for n in names))
    return {"apps": dict(zip(names, rows))}


@app.get("/v1/arr/{name}/status", dependencies=[Depends(manager_auth)])
async def arr_status(name: str) -> Any:  # noqa: ANN401
    return await _call(name, client(name).status)


@app.get("/v1/arr/{name}/queue", dependencies=[Depends(manager_auth)])
async def arr_queue(name: str, include_anime: bool = False) -> Any:  # noqa: ANN401
    c = client(_media(name))
    rows = await _call(name, c.queue)
    return {"queue": rows if include_anime else await asyncio.to_thread(_without_anime, name, rows)}


@app.get("/v1/arr/{name}/recent", dependencies=[Depends(manager_auth)])
async def arr_recent(name: str, n: int = 20, include_anime: bool = False) -> Any:  # noqa: ANN401
    c = client(_media(name))
    rows = await _call(name, c.recent, max(1, min(n, 100)))
    if _media(name) == "lazylibrarian":
        rows = await asyncio.to_thread(_mark_owned_books, rows)
    return {"items": rows if include_anime else await asyncio.to_thread(_without_anime, name, rows)}


def _book_key(title: str) -> set[str]:
    t = re.split(r"\s*--\s*|[:(\[]", str(title or ""))[0].replace("_", " ").lower()
    return {w for w in re.findall(r"[a-z0-9']{3,}", t) if w not in {"the", "and", "book", "novel"}}


def _mark_owned_books(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """2026-11-29 (owner: the wanted list shows books I already have): LazyLibrarian only knows the files it
    fetched itself. A wanted book whose title is already on the Books shelf (Anna's Archive, upload, phone)
    is shown as owned instead of wanted."""
    try:
        from server_app import library
        shelf = [_book_key(b.get("title") or b.get("name") or "") for b in library.scan("books", False)]
    except Exception:  # noqa: BLE001 - never hide the list because the shelf could not be read
        return rows
    shelf = [k for k in shelf if k]
    for r in rows:
        if r.get("has_file"):
            continue
        k = _book_key(str(r.get("title") or ""))
        if k and any(k <= s or (len(k) >= 2 and len(k & s) / len(k) >= 0.8) for s in shelf):
            r["has_file"] = True
            r["status"] = "Have (on the shelf)"
            r["on_shelf"] = True
    return rows


@app.get("/v1/arr/{name}/history", dependencies=[Depends(manager_auth)])
async def arr_history(name: str, n: int = 20) -> Any:  # noqa: ANN401
    return {"history": await _call(name, client(_media(name)).history, max(1, min(n, 100)))}


@app.get("/v1/arr/{name}/lookup", dependencies=[Depends(manager_auth)])
async def arr_lookup(name: str, q: str = "") -> Any:  # noqa: ANN401
    return {"items": await _call(name, client(_media(name)).lookup, q)}


@app.post("/v1/arr/{name}/add", dependencies=[Depends(manager_auth)])
async def arr_add(name: str, request: Request) -> Any:  # noqa: ANN401
    try:
        body = await request.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict) or not (body.get("id") or str(body.get("q") or "").strip()):
        raise HTTPException(400, "send {id} from a search result, or {q}")
    c = client(_media(name))
    tags = body.get("tags")
    tags = [str(t) for t in tags if str(t).strip()] if isinstance(tags, list) else None
    high = bool(body.get("high"))
    quality = str(body.get("quality") or "")
    dub = bool(body.get("dub")) and name == "sonarr"   # owner 2026-11-30: English dub releases for anime

    async def add() -> Any:  # noqa: ANN401
        out = await _call(name, lambda: c.add(body.get("id"), str(body.get("q") or ""),
                                             search=bool(body.get("search", True)), tags=tags, high=high,
                                             quality=quality, dub=dub))
        if (out or {}).get("added") or (out or {}).get("already"):
            await asyncio.to_thread(invalidate_owned)   # it is on the shelf now: stop suggesting it
        return out

    return await add()


@app.post("/v1/arr/{name}/item/{item_id}/search", dependencies=[Depends(manager_auth)])
async def arr_item_search(name: str, item_id: int) -> Any:  # noqa: ANN401
    return await _call(name, client(_media(name)).search, item_id)


@app.delete("/v1/arr/{name}/item/{item_id}", dependencies=[Depends(manager_auth)])
async def arr_item_remove(name: str, item_id: int, files: int = 0) -> Any:  # noqa: ANN401
    return await _call(name, client(_media(name)).remove, item_id, bool(files))


# --------------------------------------------------------------------------- Prowlarr: search every indexer, send one to qBittorrent
# The links stay on the server (the app only gets a result number), so a phone can't be used to fetch arbitrary URLs.
_found: dict[str, list[dict[str, Any]]] = {}
_found_at: dict[str, float] = {}
_FOUND_FILE = CONFIG_PATH.parent / "prowlarr-results.json"


_found_lock = threading.Lock()


def _found_save() -> None:
    """Atomic, locked write (review DL-07): two searches at once no longer interleave or truncate the file."""
    with _found_lock:
        try:
            jsonfile.save(_FOUND_FILE, {"found": dict(_found), "at": dict(_found_at)}, indent=None)
        except OSError:
            pass


# Review DL-07: identical searches typed at the same time share one Prowlarr fan-out.
_inflight: dict[tuple[str, str], asyncio.Future] = {}


try:
    _d = json.loads(_FOUND_FILE.read_text())
    _found.update({k: v for k, v in _d.get("found", {}).items() if time.time() - _d.get("at", {}).get(k, 0) < 7200})
    _found_at.update({k: v for k, v in _d.get("at", {}).items() if k in _found})
except (OSError, ValueError):
    pass


@app.get("/v1/arr/prowlarr/search", dependencies=[Depends(manager_auth)])
async def prowlarr_search(q: str = "", kind: str = "", dub: bool = False) -> Any:  # noqa: ANN401
    if len(q.strip()) < 2:
        raise HTTPException(400, "type at least 2 letters")
    if kind not in arr_mod.Arr.CATEGORY:
        raise HTTPException(400, "kind: movies, tv, music, books, audiobooks, anime or empty")
    extra_task = None
    free_books_task = None
    if kind == "books":   # 2026-12-03 (L1): the free e-book sites join Prowlarr's results, one Get button for all of them
        import book_sources
        import open_books

        async def free_books() -> list[dict[str, Any]]:
            got = await asyncio.to_thread(open_books.search, q.strip())
            out = []
            for r in got:
                if book_sources.matches({"title": r.get("title", ""), "author": r.get("author", "")}, q.strip()):
                    out.append({"title": f"{r.get('title', '')} - {r.get('author', '')} [free e-book: {r.get('source', 'site')}]".strip(),
                                "size": 0, "seeders": None, "leechers": None, "indexer": "Free book sites", "age_days": None,
                                "protocol": "direct", "categories": ["Books/EBook"],
                                "link": f"openbook:{r.get('source', '')}|{r.get('id', '')}|{r.get('title', '')}|{r.get('author', '')}"})
            return out[:6]
        free_books_task = asyncio.create_task(asyncio.wait_for(free_books(), timeout=13))
    if kind == "audiobooks":   # 2026-11-24 (owner): AudioBook Bay + LibriVox next to Prowlarr's sites, asked at the same time
        import audiobook_sources as abs_

        async def extra() -> list[dict[str, Any]]:
            got = await asyncio.gather(asyncio.to_thread(abs_.abb_search, q.strip()),
                                       asyncio.to_thread(abs_.librivox_search, q.strip()), return_exceptions=True)
            return [r for g in got if isinstance(g, list) for r in g]
        extra_task = asyncio.create_task(asyncio.wait_for(extra(), timeout=13))
    key = (q.strip().lower(), kind, bool(dub))
    failed: HTTPException | None = None      # Prowlarr's error, told only when the other sources have nothing either
    try:
        fut = _inflight.get(key)
        if fut is None:
            fut = asyncio.ensure_future(_call("prowlarr", client("prowlarr").find, q.strip(), kind))
            _inflight[key] = fut
            fut.add_done_callback(lambda _f, k=key: (_inflight.pop(k, None), _f.cancelled() or _f.exception()))
        rows = await asyncio.wait_for(asyncio.shield(fut), timeout=13)
    except TimeoutError:
        failed, rows = HTTPException(504, "Prowlarr didn't answer in time"), []
    except HTTPException as e:
        failed, rows = e, []
    if failed is not None and extra_task is None and free_books_task is None:
        raise failed
    if extra_task is not None:
        try:
            more = await extra_task
        except Exception:  # noqa: BLE001 - the other sources are a bonus
            more = []
        rows = more + list(rows)   # the dedicated audiobook sites first
    if dub:
        # 2026-11-30 (owner: "find/download dubs"): only English-dub releases are offered, on the server side.
        # The shared in-flight list is never mutated; another screen can still ask for the plain subbed results.
        # Indexers' anime category returns nothing for "<title> dual audio", and a plain title search rarely shows a
        # dub on the first page, so two extra searches run across all categories ("Spy x Family dual audio" -> 289).
        async def more(term: str) -> list[dict[str, Any]]:
            try:
                return await asyncio.wait_for(_call("prowlarr", client("prowlarr").find, term, ""), timeout=20)
            except Exception:  # noqa: BLE001 - an extra search is a bonus, never an error for the phone
                return []
        extra_rows = await asyncio.gather(more(q.strip() + " dual audio"), more(q.strip() + " english dub"))
        seen: set[tuple[str, Any]] = set()
        merged: list[dict[str, Any]] = []
        for r in [*list(rows), *[x for got in extra_rows for x in got]]:
            k = (str(r.get("title") or "").lower(), r.get("size"))
            if k not in seen and anime_audio.is_english_dub(r.get("title")):
                seen.add(k)
                merged.append(r)
        rows = anime_audio.dubbed_first(merged)
    if not rows and kind in ("tv", "anime") and not dub:   # 2026-12-03 (L2): nothing under this name - try the alternative season names
        import series_sources
        mm = re.match(r"^(.*?)\s*(?:s0?|season\s*|part\s*)(\d{1,2})$", q.strip(), re.I)
        if mm:
            for alt in [v for v in series_sources.name_variants(mm.group(1), int(mm.group(2))) if v.lower() != q.strip().lower()][:4]:
                try:
                    rows = await asyncio.wait_for(_call("prowlarr", client("prowlarr").find, alt, kind), timeout=10)
                except Exception:  # noqa: BLE001
                    continue
                if rows:
                    break
    if free_books_task is not None:
        try:
            rows = list(await free_books_task) + list(rows)
        except Exception:  # noqa: BLE001 - the free sites are a bonus, never an error for the phone
            pass
        if failed is not None and not rows:
            raise failed
    import secrets
    token = secrets.token_hex(8)
    # 2026-11-22: the app searches films AND series (or eBooks AND audiobooks) at the same time, so clearing on
    # every search made the other list's Grab fail ("Could not add that one"). Keep the last 30 for 2 hours, on disk
    # too, so an agent restart doesn't lose them either.
    _found[token] = rows
    _found_at[token] = time.time()
    for old in sorted(_found_at, key=_found_at.get)[:-30] + [t for t, at in _found_at.items() if time.time() - at > 7200]:
        _found.pop(old, None)
        _found_at.pop(old, None)
    await asyncio.to_thread(_found_save)
    return {"token": token, "items": [{k: v for k, v in r.items() if k != "link"} | {"n": i} for i, r in enumerate(rows)]}


# --------------------------------------------------------------------------- Popular films and series (owner request 2026-11-22)
# Radarr's own Discover screen uses /api/v3/importlist/movie?...includePopular=true: no new account or key. Sonarr has
# no popular endpoint, so TV comes from TMDb with the OWNER'S own free read token ([tmdb] token in config.toml, from
# themoviedb.org › Settings › API); without one the TV row is simply not shown. (2026-11-22, Claude: a copy of another
# app's built-in key was removed - it belongs to that project.) Sonarr maps tmdb:<id> to its tvdbId when adding.
# The list changes slowly: keep it for four hours.
def _tmdb() -> Http | None:
    tok = str((CFG.get("tmdb") or {}).get("token") or "").strip()
    return Http("https://api.themoviedb.org/3", {"Authorization": "Bearer " + tok}, timeout=15) if tok else None


POPULAR_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_POPULAR_LOCK = threading.Lock()


def popular_get(kind: str) -> tuple[float, list[dict[str, Any]]] | None:
    """API-06/DL-10: one locked reader for the popular cache (a copy, so callers cannot mutate it)."""
    with _POPULAR_LOCK:
        hit = POPULAR_CACHE.get(kind)
        return (hit[0], list(hit[1])) if hit else None


def popular_set(kind: str, rows: list[dict[str, Any]]) -> None:
    with _POPULAR_LOCK:
        POPULAR_CACHE[kind] = (time.time(), list(rows))


def popular_merge(kind: str, rows: list[dict[str, Any]], cap: int = 200) -> None:
    """Recommendations add to the anime list for popular-add; keep that append bounded too."""
    with _POPULAR_LOCK:
        old = (POPULAR_CACHE.get(kind) or (time.time(), []))[1]
        seen = {r.get("key") for r in old}
        merged = list(old) + [r for r in rows if r.get("key") not in seen]
        POPULAR_CACHE[kind] = (time.time(), merged[-cap:])


# DL-10: one refresh per kind at a time. A stale list is served immediately while that single refresh runs;
# a cold miss makes every caller wait for the same task instead of hitting Radarr/TVmaze/AniList together.
_POPULAR_TASKS: dict[str, asyncio.Task] = {}
_POPULAR_TASK_LOCK = asyncio.Lock()
_POPULAR_TTL = 4 * 60 * 60
_POPULAR_FNS = {"movies": "_popular_movie_rows", "tv": "_popular_tv_rows", "anime": "_popular_anime"}


async def _start_popular_refresh(kind: str) -> asyncio.Task:
    loop = asyncio.get_running_loop()
    async with _POPULAR_TASK_LOCK:
        task = _POPULAR_TASKS.get(kind)
        if task is not None and not task.done() and task.get_loop() is loop:
            return task

        async def work() -> list[dict[str, Any]]:
            try:
                rows = await asyncio.wait_for(asyncio.to_thread(globals()[_POPULAR_FNS[kind]]), timeout=25)
            except TimeoutError:
                raise HTTPException(504, "the popular list did not answer in time") from None
            except HTTPException:
                raise
            except Exception as e:  # noqa: BLE001
                raise HTTPException(502, short_error(e)) from None
            if rows:                       # an empty answer is a failed look, not worth four hours of an empty page
                popular_set(kind, rows)
            return rows

        task = loop.create_task(work(), name=f"popular-{kind}")
        _POPULAR_TASKS[kind] = task

        def _clear(done: asyncio.Task) -> None:
            if _POPULAR_TASKS.get(kind) is done:
                _POPULAR_TASKS.pop(kind, None)
            if not done.cancelled():   # a background refill has no awaiter: consume its exception here
                done.exception()

        task.add_done_callback(_clear)
        return task


async def _popular_rows(kind: str) -> list[dict[str, Any]]:
    hit = popular_get(kind)
    if hit is not None:
        at, rows = hit
        if time.time() - at < _POPULAR_TTL:
            return await asyncio.to_thread(without_owned, kind, rows)
        await _start_popular_refresh(kind)   # stale-while-revalidate: answer now, refill once in the background
        return await asyncio.to_thread(without_owned, kind, rows)
    rows = await asyncio.shield(await _start_popular_refresh(kind))
    return await asyncio.to_thread(without_owned, kind, rows)


TV_GENRES = {10759: "Action & Adventure", 16: "Animation", 35: "Comedy", 80: "Crime", 99: "Documentary",
             18: "Drama", 10751: "Family", 14: "Fantasy", 36: "History", 27: "Horror", 10402: "Music",
             9648: "Mystery", 10749: "Romance", 878: "Science Fiction", 10770: "TV Movie", 53: "Thriller",
             10752: "War", 37: "Western", 10765: "Sci-Fi & Fantasy"}


def _popular_movie_rows() -> list[dict[str, Any]]:
    rows = client("radarr").http.call("/importlist/movie?includeRecommendations=false&includeTrending=false&includePopular=true") or []
    out = []
    for r in rows[:20]:
        poster = r.get("remotePoster") or next((i.get("remoteUrl") or i.get("url") for i in (r.get("images") or [])
                                                if isinstance(i, dict) and i.get("coverType") == "poster"), "")
        out.append({"key": int(r.get("tmdbId") or 0), "title": str(r.get("title") or ""), "year": int(r.get("year") or 0),
                    "overview": str(r.get("overview") or ""), "poster": str(poster or ""),
                    "genres": [str(g) for g in (r.get("genres") or [])][:4], "kind": "movies"})
    return [r for r in out if r["key"] and r["title"]]


_TVDB_POPULAR: set[int] = set()


def _strip(h: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", h or ""))).strip()


def _popular_tv_tvmaze() -> list[dict[str, Any]]:
    """2026-11-23: popular series with no key: what TVmaze lists as airing today (web + US TV), most-followed first."""
    import datetime
    day = datetime.date.today().isoformat()
    shows: dict[int, dict[str, Any]] = {}
    for url in (f"https://api.tvmaze.com/schedule/web?date={day}", f"https://api.tvmaze.com/schedule?country=US&date={day}"):
        try:
            with urllib.request.urlopen(url, timeout=12) as r:  # noqa: S310 - fixed public API
                rows = json.loads(r.read(4 << 20))
        except Exception:  # noqa: BLE001
            continue
        for e in rows:
            sh = (e.get("_embedded") or {}).get("show") or e.get("show") or {}
            tvdb = int(((sh.get("externals") or {}).get("thetvdb")) or 0)
            if tvdb and sh.get("language") in (None, "English", "Japanese") and tvdb not in shows:
                shows[tvdb] = sh
    out = []
    for tvdb, sh in sorted(shows.items(), key=lambda kv: -(kv[1].get("weight") or 0))[:20]:
        img = sh.get("image") or {}
        out.append({"key": tvdb, "title": str(sh.get("name") or ""), "year": int(str(sh.get("premiered") or "0")[:4] or 0),
                    "overview": _strip(sh.get("summary") or "")[:600], "poster": str(img.get("original") or img.get("medium") or ""),
                    "genres": [str(g) for g in (sh.get("genres") or [])][:4], "kind": "tv"})
    _TVDB_POPULAR.update(r["key"] for r in out)
    return [r for r in out if r["title"]]


def _popular_anime() -> list[dict[str, Any]]:
    """Trending anime from AniList's public API (no key)."""
    q = ("query{Page(perPage:20){media(type:ANIME,sort:TRENDING_DESC,isAdult:false,format_in:[TV,TV_SHORT,ONA]){"
         "id title{english romaji} startDate{year} description(asHtml:false) genres coverImage{large}}}}")
    req = urllib.request.Request("https://graphql.anilist.co", data=json.dumps({"query": q}).encode(),
                                 headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"})
    with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - fixed public API
        media = ((json.loads(r.read(4 << 20)).get("data") or {}).get("Page") or {}).get("media") or []
    out = []
    for m in media:
        t = m.get("title") or {}
        out.append({"key": int(m.get("id") or 0), "title": str(t.get("english") or t.get("romaji") or ""),
                    "year": int((m.get("startDate") or {}).get("year") or 0), "overview": _strip(m.get("description") or "")[:600],
                    "poster": str((m.get("coverImage") or {}).get("large") or ""), "genres": [str(g) for g in (m.get("genres") or [])][:4],
                    "kind": "anime"})
    return [r for r in out if r["key"] and r["title"]]


def _popular_tv_rows() -> list[dict[str, Any]]:
    tmdb = _tmdb()
    if tmdb is None:
        return _popular_tv_tvmaze()
    data = tmdb.call("/tv/popular?language=en-US&page=1") or {}
    out = []
    for r in (data.get("results") or [])[:20]:
        path = str(r.get("poster_path") or "")
        out.append({"key": int(r.get("id") or 0), "title": str(r.get("name") or ""),
                    "year": int(str(r.get("first_air_date") or "")[:4] or 0), "overview": str(r.get("overview") or ""),
                    "poster": "https://image.tmdb.org/t/p/w342" + path if path.startswith("/") else "",
                    "genres": [TV_GENRES.get(int(g), str(g)) for g in (r.get("genre_ids") or []) if str(g).isdigit()][:4],
                    "kind": "tv"})
    return [r for r in out if r["key"] and r["title"]]


_JF_PLAY_TIMEOUT = 6   # a details page never waits longer than this for optional Jellyfin play ids
_JF_STOP = {"the", "of", "a", "an", "and", "to", "in", "on", "for", "with"}


def _jf_norm(value: Any) -> str:  # noqa: ANN401
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _jf_words(value: Any) -> set[str]:  # noqa: ANN401
    return {w for w in _jf_norm(value).split() if len(w) > 3 and w not in _JF_STOP}


def _jf_queries(title: str) -> list[str]:
    """Jellyfin's searchTerm is literal: a full Sonarr title often matches nothing, a short tail does."""
    raw = [w for w in re.split(r"[^A-Za-z0-9]+", title) if w]
    strong = [w for w in raw if len(w) > 3 and w.lower() not in _JF_STOP]
    candidates = [title, " ".join(raw[-3:]), " ".join(raw[-2:]),
                  " ".join(strong[-3:]), " ".join(strong[-2:]), strong[-1] if strong else ""]
    out: list[str] = []
    for q in candidates:
        q = q.strip()
        if len(q) >= 3 and q.lower() not in {x.lower() for x in out}:
            out.append(q)
    return out[:4]


def _jf_series_match(row: dict[str, Any], title: str) -> bool:
    """Only attach play ids from the same show: Jellyfin rows carry the series name even for episodes."""
    have = _jf_norm(row.get("series") or row.get("name"))
    want = _jf_norm(title)
    if not have or not want:
        return False
    if have == want or have in want or want in have:
        return True
    strong = _jf_words(title)
    return bool(strong) and len(_jf_words(have) & strong) >= min(2, len(strong))


def _attach_jf_episodes(out: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    """Give Sonarr episodes a Jellyfin play id and its saved position, matched by season/episode.

    Owner report 2026-11-27: an episode with a file on disk still had no Play button, and Play always
    started at 0 even when the phone/watch had already watched half of it. Sonarr says which episodes
    exist; Jellyfin owns the stream and the exact resume second.
    """
    by_ep: dict[tuple[int, int], dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        try:
            key = (int(row.get("season") or 0), int(row.get("episode") or 0))
        except (TypeError, ValueError):
            continue
        by_ep.setdefault(key, row)
    for episode in out.get("episodes") or []:
        if not episode.get("has_file"):
            continue
        try:
            key = (int(episode.get("season_number") or 0), int(episode.get("episode_number") or 0))
        except (TypeError, ValueError):
            continue
        jf = by_ep.get(key)
        if jf:
            episode["play_id"] = str(jf["id"])
            episode["resume_s"] = float(jf.get("resume_s") or 0)
            # 2026-12-02 (J6): the film-strip cards dim watched episodes and show a "Skip intro" badge when the finder has one
            episode["played"] = bool(jf.get("played")) or float(jf.get("played_pct") or 0) >= 90
            try:
                import routes_jellyfin
                found = routes_jellyfin.INTROS.lookup(str(jf["id"])) or {}
                episode["skip_intro"] = "start" in found
            except Exception:  # noqa: BLE001 - the finder is optional
                episode["skip_intro"] = False
            # A small still and the Sonarr overview make the episode rows recognisable without opening them.
            preview = jf.get("backdrop") or jf.get("image")
            if isinstance(preview, str) and preview.startswith("/v1/jellyfin/image/"):
                episode["preview"] = preview


def _jf_episode_rows(title: str) -> list[dict[str, Any]]:
    """Best-effort Jellyfin lookup. An offline Jellyfin removes Play buttons, not the details page.

    Owner report 2026-11-28: only E5 of "Secrets of the Silent Witch" had Play and a preview even though all
    Sonarr episodes were on disk. Jellyfin's searchTerm matches *episode names*, so a search for the show only found
    "The Adventure of the Silent Witch". Jellyfin does have every episode under the matching Series, so resolve the
    series first and list its children; fall back to the old episode-name search for libraries without a Series row.
    """
    info = integrations.get("jellyfin") or {}
    if not info.get("url") or not info.get("api_key") or len(title) < 2:
        return []
    try:
        import jellyfin as jf_mod

        # A details page must not wait for Jellyfin's normal 60s library-scan timeout.
        http = Http(info["url"], jf_mod.auth_headers(info["api_key"]), timeout=5)
        c = jf_mod.Jellyfin(info["url"], info["api_key"], http=http)
        for query in _jf_queries(title):
            rows = (c.items(q=query[:80], types="Series,Episode", limit=200) or {}).get("items") or []
            series = [r for r in rows if isinstance(r, dict) and r.get("id")
                      and str(r.get("type") or "").lower() == "series" and _jf_series_match(r, title)]
            matches = [r for r in rows if isinstance(r, dict) and r.get("id")
                       and str(r.get("type") or "").lower() != "series" and _jf_series_match(r, title)]
            if series:
                # Prefer an exact series name when several similar shows are returned.
                series.sort(key=lambda r: 0 if _jf_norm(r.get("name")) == _jf_norm(title) else 1)
                children = (c.items(parent=series[0]["id"], types="Episode", limit=200) or {}).get("items") or []
                found = [r for r in children if isinstance(r, dict) and r.get("id") and _jf_series_match(r, title)]
                if found:
                    return found
            if matches:
                return matches
        return []
    except Exception:  # noqa: BLE001 - Sonarr's episode list is still useful without Jellyfin
        return []


def _arr_details(app: str, key: str = "", q: str = "") -> dict[str, Any]:
    """One catalogue hit with everything the details page needs, including Sonarr seasons/episodes when known."""
    c = client(app)
    term = (f"{'tmdb' if app == 'radarr' else 'tvdb'}:{int(key)}" if key.strip().isdigit() else q.strip())[:120]
    if not term:
        raise HTTPException(400, "send a key or a title")
    hits = c.http.call(arr_mod.ITEM[app]["lookup"] + "?term=" + quote(term)) or []
    if not hits:
        raise HTTPException(404, "nothing found in the catalogue")
    hit = hits[0]
    out: dict[str, Any] = {
        "app": app, "key": int(hit.get(arr_mod.ITEM[app]["key"]) or (int(key) if key.strip().isdigit() else 0)),
        "title": str(hit.get("title") or ""), "year": hit.get("year"),
        "overview": str(hit.get("overview") or ""), "poster": arr_mod._poster(hit),
        "genres": [str(g) for g in (hit.get("genres") or [])][:6],
        "status": hit.get("status"), "in_library": bool(hit.get("id")),
        "seasons": [{"season_number": s.get("seasonNumber"), "monitored": bool(s.get("monitored")),
                     "episode_count": s.get("episodeCount")} for s in (hit.get("seasons") or []) if isinstance(s, dict)],
        "episodes": [{"season_number": e.get("seasonNumber"), "episode_number": e.get("episodeNumber"),
                      "title": str(e.get("title") or ""), "air_date": str(e.get("airDate") or ""),
                      "overview": str(e.get("overview") or ""), "has_file": bool(e.get("hasFile"))}
                     for e in (hit.get("episodes") or [])[:80] if isinstance(e, dict)],
    }
    if app == "sonarr":
        sid = hit.get("id")
        if not sid:
            tvdb = str(hit.get("tvdbId") or key)
            for row in c.all():
                if str(row.get("tvdbId")) == tvdb or arr_mod._title(row).lower() == out["title"].lower():
                    sid = row.get("id")
                    break
        if sid:
            try:
                eps = c.http.call(f"/episode?seriesId={int(sid)}") or []
            except Exception:  # noqa: BLE001 - seasons alone are still useful
                eps = []
            out["episodes"] = [{"season_number": e.get("seasonNumber"), "episode_number": e.get("episodeNumber"),
                                "title": str(e.get("title") or ""), "air_date": str(e.get("airDate") or ""),
                                "overview": str(e.get("overview") or ""), "has_file": bool(e.get("hasFile")),
                                "episode_id": e.get("id"), "monitored": bool(e.get("monitored"))}
                               for e in eps[:120] if isinstance(e, dict)]
            out["in_library"] = True
    return out


@app.get("/v1/arr/details", dependencies=[Depends(routes_anime.viewer_auth("any"))])
async def arr_details(app: str = "radarr", key: str = "", q: str = "") -> Any:  # noqa: ANN401
    if app not in ("radarr", "sonarr"):
        raise HTTPException(400, "app: radarr or sonarr")
    try:
        out = await asyncio.wait_for(asyncio.to_thread(_arr_details, app, key, q), timeout=30)
        if app == "sonarr" and any(e.get("has_file") for e in out.get("episodes") or []):
            try:
                rows = await asyncio.wait_for(asyncio.to_thread(_jf_episode_rows, out.get("title", "")),
                                              timeout=_JF_PLAY_TIMEOUT)
                _attach_jf_episodes(out, rows)
            except TimeoutError:
                pass   # Jellyfin is optional: Sonarr's episode list still works without Play buttons
            except Exception:  # noqa: BLE001
                pass
        return out
    except TimeoutError:
        out = None
        err = HTTPException(504, "the catalogue did not answer in time")
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        out = None
        err = HTTPException(502, short_error(e))
    # 2026-12-08 (owner: "anime not working correctly" - Info said "[Errno 111] Connection refused"): Sonarr is
    # stopped during the 4G data hold, so a series already in the library is answered from Sonarr's own database.
    if app == "sonarr":
        try:
            off = await asyncio.to_thread(routes_anime.db_details, key, q)
        except Exception:  # noqa: BLE001
            off = None
        if off is not None:
            if any(e.get("has_file") for e in off.get("episodes") or []):
                try:
                    rows = await asyncio.wait_for(asyncio.to_thread(_jf_episode_rows, off.get("title", "")),
                                                  timeout=_JF_PLAY_TIMEOUT)
                    _attach_jf_episodes(off, rows)
                except Exception:  # noqa: BLE001 - Jellyfin is optional
                    pass
            return off
    raise err from None


@app.get("/v1/arr/popular", dependencies=[Depends(routes_anime.viewer_auth("any"))])
async def arr_popular(kind: str = "movies") -> Any:  # noqa: ANN401
    if kind not in ("movies", "tv", "anime"):
        raise HTTPException(400, "kind: movies, tv or anime")
    return {"items": await _popular_rows(kind)}


@app.post("/v1/arr/popular-add", dependencies=[Depends(manager_auth)])
async def arr_popular_add(request: Request) -> Any:  # noqa: ANN401
    """Add a popular hit by TMDb id. Sonarr needs a TVDb id, so resolve tmdb:<id> through its own lookup first."""
    body = await request.json()
    kind = str(body.get("kind", ""))
    try:
        key = int(body.get("key"))
    except (TypeError, ValueError):
        raise HTTPException(400, "key: a TMDb id") from None
    high = bool(body.get("high"))
    quality = str(body.get("quality") or "")
    if kind == "movies":
        c = client("radarr")
        return await _call("radarr", lambda: c.add(key, high=high, quality=quality))
    if kind == "tv" and key in _TVDB_POPULAR:   # a TVmaze row already carries the TVDb id Sonarr wants
        c = client("sonarr")
        return await _call("sonarr", lambda: c.add(key, high=high, quality=quality))
    if kind == "anime":   # AniList id -> the title, then the anime route (adds + tags it so it shows on Anime)
        hit = popular_get("anime")
        rows = hit[1] if hit else await _popular_rows("anime")
        row = next((r for r in rows if r["key"] == key), None)
        if row is None:
            raise HTTPException(404, "that show is not in the Popular list any more")
        import routes_anime

        class _Req:
            async def json(self) -> dict[str, Any]:
                return {"q": row["title"], "search": True, "high": high, "quality": quality}
        return await routes_anime.anime_watch(_Req())  # type: ignore[arg-type]
    if kind == "tv":
        hits = await _call("sonarr", client("sonarr").lookup, f"tmdb:{key}")
        tvdb = next((int(h["tvdbId"]) for h in hits if h.get("tvdbId")), 0)
        if not tvdb:
            raise HTTPException(404, "this show is not in Sonarr's catalogue yet")
        c = client("sonarr")
        return await _call("sonarr", lambda: c.add(tvdb, high=high, quality=quality))
    raise HTTPException(400, "kind: movies or tv")


@app.post("/v1/arr/season", dependencies=[Depends(manager_auth)])
async def arr_season(request: Request) -> Any:  # noqa: ANN401
    """Get just one season of a series or anime (owner request 2026-11-23). {tvdb?|q?, season, anime?}"""
    body = await request.json()
    try:
        season = int(body.get("season"))
    except (TypeError, ValueError):
        raise HTTPException(400, "season: a number") from None
    tags = ["anime"] if body.get("anime") else None
    c = client("sonarr")
    return await _call("sonarr", lambda: c.get_season(body.get("tvdb") or None, str(body.get("q") or ""), season,
                                                      tags, bool(body.get("high")), str(body.get("quality") or ""),
                                                      dub=bool(body.get("dub"))))


@app.post("/v1/arr/episode", dependencies=[Depends(manager_auth)])
async def arr_episode(request: Request) -> Any:  # noqa: ANN401
    """Get one episode now (2026-12-14). {episode_id}: Sonarr monitors and searches for just that episode."""
    body = await request.json()
    try:
        eid = int(body.get("episode_id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "episode_id: a number") from None
    c = client("sonarr")
    return await _call("sonarr", lambda: c.get_episode(eid))


@app.post("/v1/arr/prowlarr/grab", dependencies=[Depends(manager_auth)])
async def prowlarr_grab(request: Request) -> Any:  # noqa: ANN401
    body = await request.json()
    rows = _found.get(str(body.get("token", "")))
    n = int(body.get("n", -1))
    if not rows or not 0 <= n < len(rows):
        raise HTTPException(410, "search again: these results are no longer kept")
    kind = str(body.get("kind", ""))
    category = {"movies": "movies", "tv": "tv", "music": "music", "books": "books", "audiobooks": "books",
                "anime": "anime"}.get(kind, "")
    # 2026-11-26: "search for audiobook" in a book's menu - remember which e-book this download is for,
    # so the file attaches to it when the torrent finishes even if the release name is different.
    if category == "books" and body.get("book"):
        import audio_match
        audio_match.remember(str(body["book"]), str(body.get("bookTitle") or rows[n]["title"]))
    link = str(rows[n]["link"])
    if link.startswith("openbook:"):   # a free e-book (Gutenberg / Standard Ebooks / owner's site): fetched, virus-scanned, added
        import host_monitor
        import open_books
        import routes_library
        src, ident, title, author = (link[9:].split("|", 3) + ["", "", "", ""])[:4]
        roots = [r for r in routes_library.library.dirs.get("books", []) if r.is_dir()]
        if not roots:
            raise HTTPException(409, "no books folder is set up")
        try:
            f = await asyncio.to_thread(open_books.fetch, src, ident, title, author, roots[0] / "Downloaded")
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except OSError as e:
            raise HTTPException(502, f"download failed ({e})") from None
        verdict = await routes_library.scanner.scan_file(str(f), host_monitor.run)
        if verdict.get("infected"):
            f.unlink(missing_ok=True)
            raise HTTPException(422, "the virus scan stopped that file")
        await routes_library._rescan_after_change("books")
        return {"ok": True, "title": title or rows[n]["title"], "category": "books", "folder": str(f.parent)}
    if link.startswith("librivox:"):   # a free LibriVox recording: downloaded straight into the books folder
        import audiobook_sources as abs_
        try:
            where = await asyncio.to_thread(abs_.librivox_get, link, str(rows[n]["title"]))
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return {"ok": True, "title": rows[n]["title"], "category": "books", "folder": where}
    if link.startswith("abb:"):        # AudioBook Bay: the magnet is on the book's page
        import audiobook_sources as abs_
        try:
            link = await asyncio.to_thread(abs_.abb_magnet, link)
        except (OSError, ValueError) as e:
            raise HTTPException(502, f"AudioBook Bay: {e}") from None
    import routes_torrents
    await routes_torrents._call(routes_torrents.client().add, [link], None, category)
    return {"ok": True, "title": rows[n]["title"], "category": category or "(none)"}
