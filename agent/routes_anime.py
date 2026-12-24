"""Anime watcher + downloader, in the same style as the movie (Radarr) downloader.

Owner request 2026-11-21/22. There is no extra service to install: Sonarr is the watcher (tag a series
`anime`), Prowlarr searches the indexers with the anime category, and qBittorrent's `anime` category holds
the files. This endpoint presents those existing integrations as one set of Anime pages for the phone, and
keeps those anime series out of the ordinary Series pages (Books/Manga are separate the same way).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import threading
import json
import urllib.request
import re
import secrets
import time
from typing import Any

from fastapi import Depends, HTTPException, Request

from arr import HQ_TAG
from server_app import app, auth, manager_auth, profiles


def viewer_auth(kind: str) -> Any:  # noqa: ANN401
    """Reading (not adding / downloading / deleting): the manager, or an account allowed to watch [kind]
    (owner request 2026-11-23: the Video mini app shows Anime to accounts that have it)."""
    def dep(request: Request) -> str:
        if request.headers.get("x-profile-session"):
            auth(request)
            from routes_cloud import profile_session
            who = profile_session(request)
            if kind == "any" and not any(profiles.can_media(who, k) for k in ("movies", "series", "anime")) \
                    or kind != "any" and not profiles.can_media(who, kind):
                raise HTTPException(403, f"this account has no access to {kind}")
            return who
        return manager_auth(request)
    return dep

# Prowlarr links stay on the server. A separate token store means an Anime search never invalidates a
# search happening on the Movies or Series page.
_found: dict[str, list[dict[str, Any]]] = {}
_FOUND_AT: dict[str, float] = {}


def _sonarr() -> Any:  # noqa: ANN401
    from routes_arr import client  # lazy: routes_arr depends on server_app being loaded
    return client("sonarr")


# Review MEDIA-07: Anime home, search, "new episodes" and Popular each asked Sonarr for the whole series list.
# One shared copy for 45 s (dropped after an add) serves them all.
_ALL_CACHE: list[Any] = [0.0, None]
_ALL_LOCK = threading.Lock()


def _db_open() -> Any:  # noqa: ANN401
    import sqlite3
    from server_config import CFG as _C
    path = str((_C.get("sonarr") or {}).get("db") or (Path.home() / "services" / "arr" / "sonarr" / "sonarr.db"))
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)


def _db_json(raw: Any, default: Any) -> Any:  # noqa: ANN401
    try:
        return json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default


def _db_image(images: list[Any], kind: str) -> str:
    for i in images:
        if isinstance(i, dict) and i.get("coverType") == kind and str(i.get("remoteUrl") or "").startswith("http"):
            return str(i["remoteUrl"])
    return ""


_DB_STATUS = {0: "continuing", 1: "ended", 2: "upcoming", -1: "deleted"}
_DB_COLS = "Id, TvdbId, Title, Year, Overview, Tags, Monitored, Images, Seasons, Ratings, Genres, Status, Added"


def _db_row(r: tuple[Any, ...], labels: dict[Any, str], eps: list[tuple[Any, ...]]) -> dict[str, Any]:
    sid, tvdb, title, year, overview, tags, mon, images, seasons, ratings, genres, status, added = r
    imgs = _db_json(images, [])
    return {"id": sid, "tvdbId": tvdb, "title": title, "year": year, "overview": str(overview or "")[:400],
            "poster": _db_image(imgs, "poster"), "fanart": _db_image(imgs, "fanart"),
            "rating": float((_db_json(ratings, {}) or {}).get("value") or 0), "monitored": bool(mon),
            "has_file": any(e[4] for e in eps), "added": added, "size": 0,
            "status": _DB_STATUS.get(status, str(status)), "in_library": True,
            "genres": [str(g) for g in _db_json(genres, [])][:5],
            "seasons": [{"season_number": x.get("seasonNumber"), "monitored": bool(x.get("monitored"))}
                        for x in _db_json(seasons, []) if isinstance(x, dict)],
            "episodes": [{"season_number": e[0], "episode_number": e[1], "title": str(e[2] or ""),
                          "air_date": str(e[3] or ""), "has_file": bool(e[4])} for e in eps[:80]],
            "tags": [labels.get(t, str(t)) for t in _db_json(tags, [])], "offline": True}


def _db_series() -> list[dict[str, Any]]:
    """2026-12-08 (owner: "animes are appearing again in series"; Sonarr is stopped while the server is on phone 4G): the
    series and their tags read straight from Sonarr's own database file, read-only - no Sonarr, no network. Rows match
    arr.slim (poster, fanart, has_file, seasons, episodes...) so pages look the same, plus `offline: true`.
    2026-12-08 (owner: "anime not working correctly" - no poster and "Looking for episodes"): the full fields."""
    db = _db_open()
    try:
        labels = {i: l for i, l in db.execute("select Id, Label from Tags")}
        eps: dict[Any, list[tuple[Any, ...]]] = {}
        for row in db.execute("select SeriesId, SeasonNumber, EpisodeNumber, Title, AirDate, EpisodeFileId > 0 "
                              "from Episodes order by SeriesId, SeasonNumber, EpisodeNumber"):
            eps.setdefault(row[0], []).append(row[1:])
        return [_db_row(r, labels, eps.get(r[0], [])) for r in db.execute(f"select {_DB_COLS} from Series")]
    finally:
        db.close()


def db_details(key: str = "", q: str = "") -> dict[str, Any] | None:
    """The details page (GET /v1/arr/details?app=sonarr) for a series in the library while Sonarr is off: same shape
    as the live answer, episodes with their overviews, from the database file. None when it is not in the library."""
    db = _db_open()
    try:
        labels = {i: l for i, l in db.execute("select Id, Label from Tags")}
        if key.strip().isdigit():
            r = db.execute(f"select {_DB_COLS} from Series where TvdbId = ? or Id = ?", (int(key), int(key))).fetchone()
        else:
            r = db.execute(f"select {_DB_COLS} from Series where lower(Title) = lower(?)", (q.strip(),)).fetchone()
        if r is None:
            return None
        rows = db.execute("select SeasonNumber, EpisodeNumber, Title, AirDate, EpisodeFileId > 0, Overview from Episodes "
                          "where SeriesId = ? order by SeasonNumber, EpisodeNumber", (r[0],)).fetchall()
        out = _db_row(r, labels, [x[:5] for x in rows])
        counts: dict[Any, int] = {}
        for x in rows:
            counts[x[0]] = counts.get(x[0], 0) + 1
        for s in out["seasons"]:
            s["episode_count"] = counts.get(s["season_number"], 0)
        out["episodes"] = [{"season_number": x[0], "episode_number": x[1], "title": str(x[2] or ""),
                            "air_date": str(x[3] or ""), "overview": str(x[5] or ""), "has_file": bool(x[4])}
                           for x in rows[:120]]
        out.update(app="sonarr", key=int(r[1] or 0), genres=out["genres"][:6],
                   note="Sonarr is off (data hold) - shown from its saved library.")
        return out
    finally:
        db.close()


def _all_series(c: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
    with _ALL_LOCK:
        at, rows = _ALL_CACHE
        if rows is not None and time.time() - at < 45:
            return rows
    try:
        rows = (c or _sonarr()).all()
    except Exception:  # noqa: BLE001 - Sonarr off: its database file still knows every series and its tags
        rows = _db_series()
    with _ALL_LOCK:
        _ALL_CACHE[0], _ALL_CACHE[1] = time.time(), rows
    return rows


def _forget_series() -> None:
    with _ALL_LOCK:
        _ALL_CACHE[0], _ALL_CACHE[1] = 0.0, None


def _norm(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _is_anime(row: dict[str, Any]) -> bool:
    return any("anime" in str(t).lower() for t in (row.get("tags") or []))


def _split_titles(rows: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
    """Authoritative title sets from Sonarr's `anime` tag: (anime, ordinary series).

    Both lists are normalised exactly like the phone's title matcher. A Sonarr row without a title is ignored;
    a failure to read Sonarr is handled by the caller so the pages fail open instead of going blank.
    """
    anime: set[str] = set()
    series: set[str] = set()
    for row in rows:
        name = _norm(row.get("title"))
        if not name:
            continue
        (anime if _is_anime(row) else series).add(name)
    return anime, series


def _prune_found() -> None:
    now = time.time()
    for token in [k for k, at in _FOUND_AT.items() if now - at > 30 * 60]:
        _found.pop(token, None)
        _FOUND_AT.pop(token, None)
    if len(_found) > 30:
        for token in list(_found)[:len(_found) - 30]:
            _found.pop(token, None)
            _FOUND_AT.pop(token, None)


def _tag_series(c: Any, series_id: Any, label: str | list[str] = "anime") -> None:  # noqa: ANN401
    """Put the anime tag (and, on request, the Higher-quality tag) on a Sonarr series."""
    if series_id in (None, ""):
        return
    sid = int(series_id)
    labels = [label] if isinstance(label, str) else list(label)
    tags = c.http.call("/tag") or []
    wanted: list[Any] = []
    for name in labels:
        tag = next((t for t in tags if str(t.get("label", "")).lower() == str(name).lower()), None)
        if tag is None:
            tag = c.http.call("/tag", {"label": name}, method="POST")
        if tag and tag.get("id"):
            wanted.append(tag["id"])
    if not wanted:
        return
    body = c.http.call(f"/series/{sid}") or {}
    ids = list(body.get("tags") or [])
    for tid in wanted:
        if tid not in ids:
            ids.append(tid)
    body["tags"] = ids
    body["seriesType"] = "anime"   # 2026-11-23: absolute episode numbers - otherwise airing anime never matches
    c.http.call(f"/series/{sid}", body, method="PUT")
    if HQ_TAG in [str(x).lower() for x in labels]:
        c._mark_high(body)   # type: ignore[attr-defined]  # keep the normalizer away from this title


@app.get("/v1/anime", dependencies=[Depends(viewer_auth("anime"))])
async def anime_home() -> Any:  # noqa: ANN401
    """One call for the Anime screens: connection state, watched series, queue and recent additions."""
    try:
        from smart import integrations
        info = integrations.get("sonarr") or {}
    except Exception:  # noqa: BLE001
        info = {}
    connected = bool(info.get("url") and info.get("api_key"))
    if not connected:
        return {"connected": False, "items": [], "queue": [], "recent": [], "error": "Sonarr is not connected"}
    # 2026-12-08: Sonarr may be stopped on purpose (download hold). The list still comes from its database file;
    # only the queue and the "recently added" need Sonarr itself.
    c = _sonarr()
    res = await asyncio.gather(asyncio.to_thread(_all_series, c), asyncio.to_thread(c.queue), asyncio.to_thread(c.recent, 20),
                               return_exceptions=True)
    if isinstance(res[0], Exception):
        raise HTTPException(502, f"Sonarr: {res[0]}"[:200])
    items = res[0]
    paused = isinstance(res[1], Exception) or any(i.get("offline") for i in items[:1])
    queue = [] if isinstance(res[1], Exception) else res[1]
    recent = [] if isinstance(res[2], Exception) else res[2]
    # Anime is defined by the Sonarr `anime` tag. No fallback to all series: that was what mixed ordinary
    # TV into the Anime page and anime into the Series page.
    tagged = [i for i in items if _is_anime(i)]
    ids = {str(i.get("id")) for i in tagged}
    titles = {_norm(i.get("title")) for i in tagged}
    return {"connected": True, "items": tagged,
            "queue": [q for q in queue if _norm(q.get("title")) in titles],
            "recent": [r for r in recent if str(r.get("id")) in ids or _norm(r.get("title")) in titles],
            "tagged": bool(tagged), "untagged_series": len(items) - len(tagged),
            "watcher": "Sonarr", "downloader": "qBittorrent (anime)",
            **({"paused": True, "note": "Downloads are paused (Sonarr is off) - your anime list is shown from its records."} if paused else {})}


@app.get("/v1/anime/titles", dependencies=[Depends(viewer_auth("anime"))])
async def anime_titles() -> Any:  # noqa: ANN401
    """Normalised anime titles, so the ordinary Series page can hide them (no extra service needed)."""
    try:
        rows = await asyncio.to_thread(_all_series)
    except Exception:  # noqa: BLE001 - an offline Sonarr must not break the Series page
        return {"titles": [], "ids": []}
    anime, _ = _split_titles(rows)
    return {"titles": sorted(anime),
            "ids": sorted({str(r.get("id")) for r in rows if _is_anime(r) and r.get("id") is not None})}


@app.get("/v1/media/split", dependencies=[Depends(viewer_auth("any"))])
async def media_split() -> Any:  # noqa: ANN401
    """One small authority list for both pages: anime titles to hide from Series, series titles to hide from Anime.

    `available:false` means Sonarr could not be read; clients must fail open (show their unfiltered lists)
    rather than hiding everything. No service restart or new integration is needed for this route.
    """
    try:
        rows = await asyncio.to_thread(_all_series)
    except Exception:  # noqa: BLE001 - an offline Sonarr must not break either page
        return {"anime": [], "series": [], "available": False}
    anime, series = _split_titles(rows)
    return {"anime": sorted(anime), "series": sorted(series), "available": True}


@app.post("/v1/anime/watch", dependencies=[Depends(manager_auth)])
async def anime_watch(request: Request) -> Any:  # noqa: ANN401
    """Add a series to Sonarr and tag it `anime` in one step, so it appears on Anime but not Series."""
    try:
        body = await request.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict) or not (body.get("id") or str(body.get("q") or "").strip()):
        raise HTTPException(400, "send {id} from a search result, or {q}")
    c = _sonarr()
    from routes_arr import _call
    from arr import resolve_quality
    quality = resolve_quality("sonarr", body.get("quality"), bool(body.get("high")))
    high = quality == "original"
    labels = ["anime"] + ([HQ_TAG] if high else [])
    # 2026-11-30 (owner): an anime can be followed in English dub; Sonarr keeps the `anime-dub` tag and,
    # when available, its English language profile. Existing files are never changed.
    dub = bool(body.get("dub"))
    out = await _call("sonarr", lambda: c.add(body.get("id"), str(body.get("q") or ""),
                                              search=bool(body.get("search", True)), tags=labels, high=high,
                                              quality=quality, dub=dub))
    try:
        item = out.get("item") or {}
        sid = item.get("id")
        if not sid:
            rows = await asyncio.to_thread(_all_series, c)
            match = next((r for r in rows if str(r.get("tvdbId")) == str(body.get("id"))
                          or _norm(r.get("title")) == _norm(item.get("title"))), None)
            sid = (match or {}).get("id")
        await asyncio.to_thread(_tag_series, c, sid, labels)
    except Exception as e:  # noqa: BLE001 - the series is added; a failed tag only affects its shelf
        out["tag_error"] = str(e)[:160]
    _forget_series()
    try:
        import routes_arr as ra
        ra.invalidate_owned()   # a newly watched anime must stop appearing in Popular / New
    except Exception:  # noqa: BLE001 - the series was added; a stale suggestion index is not fatal
        pass
    out["tagged"] = not out.get("tag_error")
    out["high"] = high
    out["quality"] = quality
    return out


@app.get("/v1/anime/search", dependencies=[Depends(viewer_auth("anime"))])
async def anime_search(q: str = "") -> Any:  # noqa: ANN401
    """Local anime first, then the Sonarr catalogue and Prowlarr anime results, in one request.

    The phone's own search bar also does this locally first; this endpoint is the one-call version used
    when the phone wants everything at once. Download links never leave the server.
    """
    term = re.sub(r"\s+", " ", str(q or "")).strip()[:120]
    if len(term) < 2:
        return {"local": [], "catalogue": [], "online": [], "token": ""}
    c = _sonarr()
    try:
        mine, catalogue = await asyncio.gather(asyncio.to_thread(_all_series, c), asyncio.to_thread(c.lookup, term))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Sonarr: {e}"[:200]) from None
    local = [r for r in mine if _is_anime(r) and term.lower() in str(r.get("title") or "").lower()][:20]
    try:
        from routes_arr import _call, client
        rows = await _call("prowlarr", client("prowlarr").find, term, "anime")
    except Exception:  # noqa: BLE001 - a slow indexer must not hide local results
        rows = []
    _prune_found()
    token = secrets.token_hex(8)
    _found[token], _FOUND_AT[token] = rows, time.time()
    online = [{k: v for k, v in r.items() if k != "link"} | {"n": i} for i, r in enumerate(rows[:30])]
    return {"local": local, "catalogue": catalogue[:20], "online": online, "token": token}


@app.post("/v1/anime/grab", dependencies=[Depends(manager_auth)])
async def anime_grab(request: Request) -> Any:  # noqa: ANN401
    """Send result N of an anime search to qBittorrent's anime category."""
    try:
        body = await request.json()
    except ValueError:
        body = {}
    token = str(body.get("token") or "")
    rows = _found.get(token) or []
    n = int(body.get("n", -1))
    if not rows or not 0 <= n < len(rows):
        raise HTTPException(410, "search again: these results are no longer kept")
    import routes_torrents
    await routes_torrents._call(routes_torrents.client().add, [rows[n]["link"]], None, "anime")
    return {"ok": True, "title": rows[n].get("title", ""), "category": "anime"}


# --------------------------------------------------------------------------- new episodes (2026-11-23)
_NEW_CACHE: dict[str, Any] = {"at": 0.0, "airing": []}
_AIRING_Q = ("query($from:Int,$to:Int){Page(perPage:50){airingSchedules(airingAt_greater:$from,airingAt_lesser:$to,sort:TIME_DESC){"
             "episode airingAt media{id title{english romaji} coverImage{large} popularity isAdult startDate{year} "
             "description(asHtml:false) genres format}}}}")


def _new_mine() -> list[dict[str, Any]]:
    """Episodes of the owner's anime that aired in the last 14 days, newest first, with whether they are on disk."""
    import datetime
    c = _sonarr()
    now = datetime.datetime.now(datetime.UTC)
    cal = c.http.call(f"/calendar?start={(now - datetime.timedelta(days=14)).date()}&end={(now + datetime.timedelta(days=1)).date()}"
                      "&includeSeries=true&unmonitored=true") or []
    tags = {t["id"]: str(t.get("label", "")).lower() for t in c._cached("/tag", 120) or []}
    out = []
    for e in cal:
        s = e.get("series") or {}
        aired = str(e.get("airDateUtc") or "")
        if "anime" not in {tags.get(t) for t in s.get("tags") or []} or not aired or aired > now.strftime("%Y-%m-%dT%H:%M:%SZ"):
            continue
        poster = next((i.get("remoteUrl") or i.get("url") for i in s.get("images") or [] if i.get("coverType") == "poster"), "")
        out.append({"title": s.get("title"), "tvdb": s.get("tvdbId"), "poster": poster, "season": e.get("seasonNumber"),
                    "episode": e.get("episodeNumber"), "aired": aired, "has_file": bool(e.get("hasFile"))})
    out.sort(key=lambda x: x["aired"], reverse=True)
    seen, uniq = set(), []
    for x in out:   # one tile per series: its newest episode
        if x["title"] not in seen:
            seen.add(x["title"]); uniq.append(x)
    return uniq


def _new_airing(mine: set[str]) -> list[dict[str, Any]]:
    """Popular anime that aired a new episode in the last 7 days (AniList), not already on the owner's list."""
    import routes_arr as ra
    if time.time() - _NEW_CACHE["at"] > 3 * 3600 or not _NEW_CACHE["airing"]:
        now = int(time.time())
        req = urllib.request.Request("https://graphql.anilist.co", data=json.dumps(
            {"query": _AIRING_Q, "variables": {"from": now - 7 * 86400, "to": now}}).encode(),
            headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"})
        with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - fixed public API
            sched = ((json.loads(r.read(4 << 20)).get("data") or {}).get("Page") or {}).get("airingSchedules") or []
        best: dict[int, dict[str, Any]] = {}
        for a in sched:
            m = a.get("media") or {}
            if not m or m.get("isAdult") or m.get("format") not in ("TV", "TV_SHORT", "ONA"):
                continue
            t = m.get("title") or {}
            row = {"key": int(m["id"]), "title": str(t.get("english") or t.get("romaji") or ""), "year": int((m.get("startDate") or {}).get("year") or 0),
                   "overview": ra._strip(m.get("description") or "")[:600], "poster": str((m.get("coverImage") or {}).get("large") or ""),
                   "genres": [str(g) for g in (m.get("genres") or [])][:4], "kind": "anime", "episode": a.get("episode"),
                   "aired": int(a.get("airingAt") or 0), "popularity": int(m.get("popularity") or 0)}
            if row["key"] not in best or row["aired"] > best[row["key"]]["aired"]:
                best[row["key"]] = row
        fresh = ra.without_owned("anime", sorted(best.values(), key=lambda x: -x["popularity"])[:30])
        _NEW_CACHE.update(at=time.time(), airing=fresh)
        # so "Watch" (popular-add) finds them by AniList id
        ra.popular_merge("anime", fresh)
    return [r for r in _NEW_CACHE["airing"] if _norm(r["title"]) not in mine]


@app.get("/v1/anime/new", dependencies=[Depends(viewer_auth("anime"))])
async def anime_new() -> Any:  # noqa: ANN401
    """The Anime page's "New episodes" row: your downloaded episodes, plus airing anime you do not own.

    2026-11-29 (owner): "New episodes" is downloaded only - entries with has_file false are still on the
    Downloads / Partials pages. Airing rows carry the PopularDialog fields (key, title, poster, year,
    overview, genres, kind, episode, aired, popularity) so a tap can open the same detail dialog.
    """
    try:
        mine = [e for e in await asyncio.to_thread(_new_mine) if e.get("has_file")]
    except Exception as e:  # noqa: BLE001
        mine, err = [], str(e)[:120]
    else:
        err = ""
    try:
        import routes_arr as ra
        have = {_norm(r.get("title")) for r in await asyncio.to_thread(_all_series) if _is_anime(r)}
        airing = await asyncio.to_thread(_new_airing, have)
        airing = await asyncio.to_thread(ra.without_owned, "anime", airing)
    except Exception:  # noqa: BLE001
        airing = []
    return {"mine": mine, "airing": airing, "error": err}


@app.post("/v1/anime/remove", dependencies=[Depends(manager_auth)])
async def anime_remove(request: Request) -> Any:  # noqa: ANN401
    """Delete an anime (owner request 2026-11-23): its folder goes to ~/TV/.trash (put back from the PC), its queued
    downloads are cancelled, and Sonarr forgets it (with an exclusion, so a list never adds it back). {id: sonarr id}"""
    from pathlib import Path
    import shutil
    body = await request.json()
    try:
        sid = int(body.get("id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "id: the Sonarr series id") from None
    c = _sonarr()

    def go() -> dict[str, Any]:
        s = c.http.call(f"/series/{sid}") or {}
        if not s:
            raise HTTPException(404, "that anime is not in Sonarr any more")
        moved = ""
        inside = str(s.get("path") or "")
        if inside.startswith("/tv/"):
            src = Path.home() / "TV" / inside[len("/tv/"):]
            if src.is_dir() and any(src.rglob("*")):
                trash = Path.home() / "TV" / ".trash"
                trash.mkdir(exist_ok=True)
                dst, n = trash / src.name, 1
                while dst.exists():
                    dst = trash / f"{src.name} ({n})"
                    n += 1
                shutil.move(str(src), str(dst))
                moved = str(dst)
        q = (c.http.call(f"/queue?pageSize=1000&seriesIds={sid}") or {}).get("records") or []
        ids = [r["id"] for r in q if r.get("seriesId") == sid]
        if ids:
            c.http.call("/queue/bulk?removeFromClient=true&blocklist=false", {"ids": ids}, method="DELETE")
        c.http.call(f"/series/{sid}?deleteFiles=false&addImportListExclusion=true", method="DELETE")
        try:
            import routes_arr as ra
            ra.invalidate_owned()
        except Exception:  # noqa: BLE001 - removal already succeeded
            pass
        return {"ok": True, "title": s.get("title"), "trash": moved, "cancelled": len(ids)}
    return await asyncio.to_thread(go)


# ---------------------------------------------------------------------------------------- relay (2026-12-13)
# Owner: "the server downloads them, sends them to phone then deletes them from itself" - opt-in per series; the safety
# checks live in anime_relay.py (relay on, file inside ~/TV, phone copy complete, Sonarr knows the file).

@app.get("/v1/anime/relay", dependencies=[Depends(viewer_auth("anime"))])
async def anime_relay_list() -> Any:  # noqa: ANN401
    import anime_relay
    d = anime_relay.load()
    import phone_storage
    return {"series": [{"id": int(k), **v} for k, v in d["series"].items()], "all": phone_storage.relay_all("anime"),
            "log": d["log"][:30], "freed": sum(int(r.get("bytes") or 0) for r in d["log"])}


@app.post("/v1/anime/relay", dependencies=[Depends(manager_auth)])
async def anime_relay_set(request: Request) -> Any:  # noqa: ANN401
    """{id: sonarr series id, on: bool, title}. Switching on also asks Sonarr to search for the missing episodes."""
    import anime_relay
    body = await request.json()
    try:
        sid = int(body.get("id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "id: the Sonarr series id") from None
    row = anime_relay.set_series(sid, bool(body.get("on")), str(body.get("title") or "")[:200])
    searched = False
    if row["on"]:
        try:
            c = _sonarr()
            await asyncio.to_thread(c.http.call, "/command", {"name": "SeriesSearch", "seriesId": sid}, "POST")
            searched = True
        except Exception:  # noqa: BLE001 - Sonarr off (download hold): the switch is still saved
            pass
    return {"ok": True, "series": {"id": sid, **row}, "searched": searched}


@app.post("/v1/anime/relay/done", dependencies=[Depends(manager_auth)])
async def anime_relay_done(request: Request) -> Any:  # noqa: ANN401
    """The phone finished a copy: {jf_id, size}. Deletes the server's file only if every relay check passes."""
    import anime_relay
    from routes_jellyfin import client as jf_client
    body = await request.json()
    jf_id = str(body.get("jf_id") or "")
    if not re.fullmatch(r"[0-9a-fA-F]{32}", jf_id):
        raise HTTPException(400, "jf_id: a Jellyfin item id")

    def go() -> dict[str, Any]:
        jf = jf_client()
        item = jf.http.call(f"/Items/{jf_id}?userId={jf._user_id()}") or {}
        try:
            out = anime_relay.done(str(item.get("Path") or ""), int(body.get("size") or 0), _sonarr(),
                                   title=f"{item.get('SeriesName') or ''} · {item.get('Name') or ''}".strip(" ·"))
        except anime_relay.RelayRefused as e:
            raise HTTPException(409, str(e)) from None
        try:
            jf.scan()
        except Exception:  # noqa: BLE001 - Jellyfin catches up on its own scan
            pass
        return out
    return await asyncio.to_thread(go)
