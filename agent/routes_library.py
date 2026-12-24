"""Movies, music and books for the web UI and the apps (R23, R18): list what is in the library folders,
hand out a streaming ticket, or read a file in pieces over the encrypted channel (for the apps)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, HTTPException, Request, Response

import annas
import audio_match
import audio_missing
import audio_places
import book_details
import book_series_check
import custom_sites
import open_books
import book_covers
import book_meta
import yt_download
import books_convert
import jsonfile
import music_analysis
import stacks
import library as library_mod
import media_library as ml
from routes_cloud import _needs, profile_session
from server_config import CFG, CONFIG_PATH, set_config_table_value
import host_monitor
import hot_cache
import media_normalize
from server_app import app, auth, library, manager_auth, offload, listen_control, media_tickets, profiles, reading_plans, scanner

finder = annas.Annas(dict(CFG.get("annas") or {}))  # optional book search, off unless the owner turns it on
PERM = {"movies": "stream", "music": "stream", "books": "books", "manga": "books", "youtube": "stream"}
PIECE = 4 * 1024 * 1024
CONVERT_HELP = ("this format needs a converter on the server: djvulibre (ddjvu) for djvu, 7-Zip or bsdtar for rar/cbr, "
                "Calibre (ebook-convert) for lit, chm, pdb, lrf and for Kindle files the apps cannot read")


def bulk_audio_auth(request: Request) -> str:
    """Bulk audiobook grabs change the owner's download queue: manager devices only, never a profile session."""
    if "x-profile-session" in request.headers:
        raise HTTPException(403, "bulk audiobook download is for manager devices only")
    return manager_auth(request)


def _only_keys(body: Any, allowed: set[str]) -> dict[str, Any]:  # noqa: ANN401
    """Reject caller-supplied links, paths, items, queries or tokens outright."""
    if not isinstance(body, dict) or set(body) - allowed:
        raise HTTPException(400, "unexpected fields")
    return body


def _audio_http_error(err: Exception) -> HTTPException:  # noqa: ANN401
    if isinstance(err, audio_missing.NoDiskSpace):
        return HTTPException(507, audio_missing._safe_error(err))
    if isinstance(err, KeyError):
        return HTTPException(404, "no such plan or job")
    if isinstance(err, RuntimeError):
        return HTTPException(409, audio_missing._safe_error(err))
    return HTTPException(400, audio_missing._safe_error(err))


def _check(request: Request, kind: str) -> None:
    """A device (the owner's phone, the PC password's browser) may use everything; an account needs the
    switch for that kind (`stream` for movies and music, `books` for books)."""
    if kind not in ml.KINDS:
        raise HTTPException(404, "no such library")
    if request.headers.get("x-profile-session"):
        who = profile_session(request)
        _needs(who, PERM[kind])
        if kind in ("movies", "music", "youtube") and not profiles.can_media(who, kind):
            raise HTTPException(403, f"this account has no access to {kind}")


async def _find(kind: str, iid: str) -> Path:
    """Resolve one id on a worker. An unknown id can trigger a forced disk walk in `library.find`, so
    doing it on the event loop made a slow book/film look like a dead agent to the watchdog."""
    f = await asyncio.to_thread(library.find, kind, iid)
    if f is None:
        raise HTTPException(404, "not in the library any more")
    return f


_RESCANS: set[asyncio.Task] = set()


async def _rescan_after_change(kind: str, wait: bool = True) -> None:
    """A mutation changed this folder: drop stale id paths/negative cache before the forced scan (MEDIA-11).

    Review DL-11: a downloaded book no longer makes the request wait for a whole-library walk; `wait=False`
    invalidates now and rescans in the background (the next list call sees the new book either way)."""
    await asyncio.to_thread(library.invalidate, kind)
    if wait:
        await asyncio.to_thread(library.scan, kind, True)
        return
    task = asyncio.create_task(asyncio.to_thread(library.scan, kind, True))
    _RESCANS.add(task)
    task.add_done_callback(lambda t: (_RESCANS.discard(t), t.cancelled() or t.exception()))


@app.get("/v1/library", dependencies=[Depends(auth)])
async def library_state(request: Request) -> Any:  # noqa: ANN401
    """Which libraries have a folder (and that this caller may open)."""
    out: dict[str, bool] = {}
    if finder.enabled and not request.headers.get("x-profile-session") and library.enabled("books"):
        out["find"] = True  # the owner turned book search on
    for kind in ml.KINDS:
        try:
            _check(request, kind)
            out[kind] = library.enabled(kind)
        except HTTPException:
            out[kind] = False
    return out


@app.get("/v1/library/random", dependencies=[Depends(auth)])
async def library_random(request: Request, kind: str = "books", count: int = 1, seed: str = "") -> Any:  # noqa: ANN401
    """A few random items for a 'surprise me' shelf (seed makes a day's picks stable)."""
    if kind not in ml.KINDS:
        raise HTTPException(400, "unknown library")
    _check(request, kind)
    return await asyncio.to_thread(library.random_pick, kind, count, seed or None)


@app.get("/v1/library/folders", dependencies=[Depends(auth)])
async def library_folders(request: Request, kind: str = "books") -> Any:  # noqa: ANN401
    """Items grouped under their folder, biggest shelf first."""
    if kind not in ml.KINDS:
        raise HTTPException(400, "unknown library")
    _check(request, kind)
    return await asyncio.to_thread(library.group_by_folder, kind)


@app.get("/v1/library/find", dependencies=[Depends(auth)])
async def library_find_name(request: Request, kind: str = "books", q: str = "", limit: int = 50) -> Any:  # noqa: ANN401
    """Find library items by words in the title / file name."""
    if kind not in ml.KINDS:
        raise HTTPException(400, "unknown library")
    _check(request, kind)
    return await asyncio.to_thread(library.find_by_name, kind, q, limit)


@app.get("/v1/library/stats", dependencies=[Depends(auth)])
async def library_stats(request: Request, kind: str = "books") -> Any:  # noqa: ANN401
    """How many items and bytes are in a library, grouped by file type."""
    if kind not in ml.KINDS:
        raise HTTPException(400, "unknown library")
    _check(request, kind)
    return await asyncio.to_thread(library.stats, kind)


@app.get("/v1/hot-cache", dependencies=[Depends(auth)])
async def hot_cache_status() -> Any:  # noqa: ANN401
    """A4: what the SSD fast lane is holding, its budget and whether making new copies is on."""
    return await asyncio.to_thread(hot_cache.status)


@app.get("/v1/library/recent-items", dependencies=[Depends(auth)])
async def library_recent_items(request: Request, kind: str = "books", limit: int = 20) -> Any:  # noqa: ANN401
    """The newest books / music / films, newest first (a small home-screen shelf)."""
    if kind not in ml.KINDS:
        raise HTTPException(400, "unknown library")
    _check(request, kind)
    return await asyncio.to_thread(library.recent, kind, limit)


def _meta_fields(row: dict[str, Any], rec: dict[str, Any]) -> dict[str, Any]:
    """Add saved book metadata to one copy of a scan row; never mutate the library cache."""
    out = dict(row)
    for field in ("title", "author", "series", "number"):
        value = rec.get(field)
        if value not in (None, "", 0):
            out[field] = value
    return out


def _decorate_books(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """2026-11-24: series + reading order for the shelf/reader, from the id-keyed sidecar.

    The sidecar never moves a file, so item ids (and reading places) stay stable. A failure to read it
    must not take the library offline; clients without series support simply ignore the extra fields.
    """
    try:
        meta = book_meta.all()
    except Exception:  # noqa: BLE001 - metadata is decoration, not the library itself
        return items
    return [_meta_fields(i, meta.get(str(i.get("id")), {})) for i in items]


@app.post("/v1/library/books/audio-missing/plan", dependencies=[Depends(bulk_audio_auth)])
async def library_books_audio_missing_plan(request: Request) -> Any:  # noqa: ANN401
    """Preview which e-books have no audio and what conservative release would be grabbed. Nothing is downloaded."""
    body = _only_keys(await request.json(), {"limit", "offset"})
    try:
        return await asyncio.to_thread(audio_missing.make_plan,
                                       body.get("limit", 10), body.get("offset", 0))
    except Exception as e:  # noqa: BLE001 - one feature's search failure must not take the agent down
        raise _audio_http_error(e) from None


@app.post("/v1/library/books/audio-missing/run", dependencies=[Depends(bulk_audio_auth)])
async def library_books_audio_missing_run(request: Request) -> Any:  # noqa: ANN401
    """Start a previewed plan with its one-use token. Callers cannot send items, links or search tokens."""
    body = _only_keys(await request.json(), {"plan_id", "confirm_token"})
    try:
        return {"job": await asyncio.to_thread(audio_missing.start_job,
                                               body.get("plan_id", ""), body.get("confirm_token", ""))}
    except Exception as e:  # noqa: BLE001
        raise _audio_http_error(e) from None


@app.get("/v1/library/books/audio-missing/job/{jid}", dependencies=[Depends(bulk_audio_auth)])
async def library_books_audio_missing_job(jid: str) -> Any:  # noqa: ANN401
    """Progress of one bounded bulk job; all titles are sanitised and no links/paths are exposed."""
    try:
        return await asyncio.to_thread(audio_missing.job_status, jid)
    except Exception as e:  # noqa: BLE001
        raise _audio_http_error(e) from None


@app.post("/v1/library/books/audio-auto", dependencies=[Depends(bulk_audio_auth)])
async def library_books_audio_auto(request: Request) -> Any:  # noqa: ANN401
    """One tap for “Get audiobook”: only e-book ids are accepted; the server picks each release."""
    body = _only_keys(await request.json(), {"book_ids"})
    ids = body.get("book_ids")
    if not isinstance(ids, list) or len(ids) > audio_missing.AUTO_MAX_IDS or any(
            not isinstance(x, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", x) for x in ids):
        raise HTTPException(400, "book_ids must be a list of at most 100 book ids")
    try:
        return {"job": await asyncio.to_thread(audio_missing.start_auto, ids)}
    except Exception as e:  # noqa: BLE001
        raise _audio_http_error(e) from None


@app.get("/v1/library/books/audio-auto/{jid}", dependencies=[Depends(bulk_audio_auth)])
async def library_books_audio_auto_status(jid: str) -> Any:  # noqa: ANN401
    """{state, done, total, items:[{title,state}]} for one one-tap audiobook job."""
    try:
        return await asyncio.to_thread(audio_missing.auto_status, jid)
    except Exception as e:  # noqa: BLE001
        raise _audio_http_error(e) from None


@app.post("/v1/library/books/series-auto", dependencies=[Depends(bulk_audio_auth)])
async def library_books_series_auto(request: Request) -> Any:  # noqa: ANN401
    """One tap for “Get the full series”: name + author only, missing volumes chosen on the server."""
    body = _only_keys(await request.json(), {"name", "author"})
    name, author = str(body.get("name") or "").strip()[:120], str(body.get("author") or "").strip()[:120]
    if len(name) < 2 or len(author) < 2:
        raise HTTPException(400, "enter the series name and author")
    try:
        return {"job": await asyncio.to_thread(audio_missing.start_series_auto, name, author)}
    except Exception as e:  # noqa: BLE001
        raise _audio_http_error(e) from None


@app.get("/v1/library/books/series-auto/{jid}", dependencies=[Depends(bulk_audio_auth)])
async def library_books_series_auto_status(jid: str) -> Any:  # noqa: ANN401
    """Progress of one full-series job, in the same shape as the audiobook job."""
    try:
        return await asyncio.to_thread(audio_missing.auto_status, jid)
    except Exception as e:  # noqa: BLE001
        raise _audio_http_error(e) from None


@app.get("/v1/library/{kind}", dependencies=[Depends(auth)])
async def library_list(request: Request, kind: str, refresh: int = 0) -> Any:  # noqa: ANN401
    if kind == "locked":   # 2026-12-06: the locked place, for the phone's normal player (manager + unlocked only)
        import routes_locked
        return {"items": await asyncio.to_thread(routes_locked.library_rows, request), "folders": ["Locked"]}
    _check(request, kind)
    items = await asyncio.to_thread(library.scan, kind, bool(refresh))
    if kind == "books":
        items = await asyncio.to_thread(_decorate_books, items)
    if kind == "music" and request.headers.get("x-profile-session"):
        # per-account music (2026-11-22): an account limited to some folders only sees those
        allowed = profiles.media_rules(profile_session(request))["music_folders"]
        if allowed:
            items = [i for i in items if any(str(i.get("folder", "")).strip("/") == f or str(i.get("folder", "")).startswith(f + "/")
                                            for f in allowed)]
    return {"items": items, "folders": [str(r.name or r) for r in library.dirs.get(kind, [])]}


@app.post("/v1/library/{kind}/{iid}/play", dependencies=[Depends(auth)])
async def library_play(request: Request, kind: str, iid: str) -> Any:  # noqa: ANN401
    """Secret streaming URLs for one item: the file itself, its cover picture and subtitles if any."""
    if kind == "locked":   # never a plain streaming URL for a locked file: the phone reads it piece by piece
        import routes_locked
        routes_locked.require_unlocked(request)
        return {"name": iid, "locked": True}
    _check(request, kind)
    f = await _find(kind, iid)
    if kind == "books" and books_convert.target_ext(f):  # djvu / rar / cbr: open a converted copy (made once)
        conv = await asyncio.to_thread(books_convert.convert, f, CONFIG_PATH.parent / "books-cache")
        if conv is None:
            raise HTTPException(422, CONVERT_HELP)
        f = conv

    def sidecars() -> tuple[int, Path | None, Path | None, Path | None]:
        return (f.stat().st_size, library.cover_for(f),
                library.subtitle_for(f) if kind == "movies" else None,
                library.audio_for(f) if kind == "books" else None)

    size, cover, sub, audio = await asyncio.to_thread(sidecars)
    out: dict[str, Any] = {"name": f.name, "ext": f.suffix.lstrip(".").lower(), "size": size,
                           "url": "/ui/m/" + media_tickets.issue(f, ml.mime_of(f), f.name)}
    if cover:
        out["cover"] = "/ui/m/" + media_tickets.issue(cover, ml.mime_of(cover), cover.name)
    if sub:
        out["sub"] = "/ui/m/" + media_tickets.issue(sub, "text/vtt; charset=utf-8", sub.name, "srt" if sub.suffix == ".srt" else "")
    if audio:
        out["audio"] = "/ui/m/" + media_tickets.issue(audio, ml.mime_of(audio), audio.name)
    return out


@app.get("/v1/library/{kind}/{iid}/read", dependencies=[Depends(auth)])
async def library_read(request: Request, kind: str, iid: str, offset: int = 0, length: int = PIECE, convert: int = 0) -> Any:  # noqa: ANN401
    """One piece (at most 4 MB) of an item, so an app can stream or download a big file through the
    encrypted channel without holding it all in memory."""
    if kind == "locked":
        import routes_locked
        return await asyncio.to_thread(routes_locked.library_piece, request, iid, int(offset), min(int(length), PIECE))
    _check(request, kind)
    f = await _find(kind, iid)
    if kind in ("books", "manga") and int(offset) == 0:   # opened: an SSD reading copy for next time (hot_cache)
        asyncio.get_running_loop().run_in_executor(None, hot_cache.want, f)
    if kind == "books" and books_convert.target_ext(f, bool(convert)):  # djvu / rar / docx...: the apps read the converted copy
        conv = await asyncio.to_thread(books_convert.convert, f, CONFIG_PATH.parent / "books-cache", bool(convert))
        if conv is None:
            raise HTTPException(422, CONVERT_HELP)
        f = conv
    elif kind in ("books", "manga"):
        f = await asyncio.to_thread(lambda: hot_cache.get(f) or f)
    size = await asyncio.to_thread(lambda: f.stat().st_size)
    n = max(0, min(int(length), PIECE, size - max(0, int(offset))))

    def read() -> bytes:
        with open(f, "rb") as fh:
            fh.seek(max(0, int(offset)))
            return fh.read(n)

    return Response(await asyncio.to_thread(read), media_type="application/octet-stream",
                    headers={"x-total-size": str(size), "x-file-ext": f.suffix.lstrip(".").lower()})


BUNDLE_MAX = 8 * 1024 * 1024


@app.get("/v1/library/{kind}/bundle", dependencies=[Depends(auth)])
async def library_bundle(request: Request, kind: str, ids: str = "") -> Any:  # noqa: ANN401
    """2026-12-17 (owner pick 19): several small whole files (manga chapters) in one reply instead of one call each -
    much quicker through the tunnel. Body: one JSON line [{"id", "size"}...] + "\n", then the files back to back.
    Files that would pass 8 MB in total are left out (the phone asks for them on their own)."""
    if kind not in ("books", "manga"):
        raise HTTPException(400, "books or manga only")
    _check(request, kind)
    want = [i for i in ids.split(",") if i.strip()][:40]
    parts: list[tuple[str, Path]] = []
    total = 0
    for iid in want:
        try:
            f = await _find(kind, iid)
        except HTTPException:
            continue
        if kind == "books" and books_convert.target_ext(f, False):
            continue   # needs converting: the single-file route does that
        size = await asyncio.to_thread(lambda: f.stat().st_size)
        if total + size > BUNDLE_MAX:
            break
        parts.append((iid, f)); total += size

    def build() -> bytes:
        datas = []
        for _iid, f in parts:
            with open(f, "rb") as fh:
                datas.append(fh.read())
        head = json.dumps([{"id": i, "size": len(d)} for (i, _f), d in zip(parts, datas)]).encode() + b"\n"
        return head + b"".join(datas)

    return Response(await asyncio.to_thread(build), media_type="application/octet-stream")


# -- one manga / comic page at a time (2026-11-23, owner: "MangaDex and WeebCentral load chapters almost instantly"):
# the reader shows page 1 as soon as that one image arrives instead of downloading the whole chapter first.
_PAGE_IMG = {"jpg", "jpeg", "png", "gif", "webp", "bmp"}
_PAGE_IDX: dict[str, tuple[float, int, list[str]]] = {}   # path -> (mtime, size, sorted page names); small LRU
_PAGE_TYPES = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp", "bmp": "image/bmp"}


def _page_natural(s: str) -> str:
    """The phone's BookParsers.natural order: lower case, every number padded to 8 digits."""
    return re.sub(r"\d+", lambda m: m.group().zfill(8), s.lower())


_PAGE_LOCK = threading.Lock()
_PAGE_ZIPS: dict[tuple[str, float, int], Any] = {}   # review C6: the last few open chapters (index read once)


def _page_zip(f: Path, st: os.stat_result) -> Any:  # noqa: ANN401
    """An open ZipFile for this chapter, kept for the next pages (zipfile reads are thread-safe)."""
    import zipfile
    key = (str(f), st.st_mtime, st.st_size)
    with _PAGE_LOCK:
        z = _PAGE_ZIPS.pop(key, None)
        if z is None:
            z = zipfile.ZipFile(f)
            while len(_PAGE_ZIPS) >= 8:   # evicted ones are left to close when no thread holds them any more
                _PAGE_ZIPS.pop(next(iter(_PAGE_ZIPS)))
        _PAGE_ZIPS[key] = z   # most recently used last
        return z


def _page_names(f: Path) -> list[str]:
    st = f.stat()
    hit = _PAGE_IDX.get(str(f))
    if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
        return hit[2]
    z = _page_zip(f, st)
    names = sorted((i.filename for i in z.infolist() if not i.is_dir() and i.filename.rsplit(".", 1)[-1].lower() in _PAGE_IMG),
                   key=_page_natural)
    if len(_PAGE_IDX) > 256:
        _PAGE_IDX.pop(next(iter(_PAGE_IDX)), None)
    _PAGE_IDX[str(f)] = (st.st_mtime, st.st_size, names)
    return names


async def _page_file(request: Request, kind: str, iid: str) -> Path:
    _check(request, kind)
    if kind not in ("manga", "books"):
        raise HTTPException(404, "pages are for manga and comics")
    f = await _find(kind, iid)
    media_normalize.reading_now()
    if f.suffix.lower() not in (".cbz", ".zip"):
        raise HTTPException(415, "page by page works for .cbz chapters; download the whole file")
    return await asyncio.to_thread(lambda: hot_cache.get(f) or f)   # the SSD reading copy when there is one


def _hot_open(kind: str, iid: str) -> None:
    """A chapter was opened: it and the next 3 in its folder get SSD reading copies (owner, 2026-11-24)."""
    f = library.find(kind, iid)
    if f is None:
        return
    hot_cache.want(f)
    try:
        sibs = sorted((p for p in f.parent.iterdir() if p.suffix.lower() == f.suffix.lower()), key=lambda p: _page_natural(p.name))
        at = sibs.index(f)
        for nxt in sibs[at + 1:at + 4]:
            hot_cache.want(nxt)
    except (OSError, ValueError):
        pass


@app.get("/v1/library/{kind}/{iid}/pages", dependencies=[Depends(auth)])
async def library_pages(request: Request, kind: str, iid: str) -> Any:  # noqa: ANN401
    """How many pages a .cbz chapter has (in the phone reader's order): {count, size}."""
    f = await _page_file(request, kind, iid)
    if kind == "manga":
        asyncio.get_running_loop().run_in_executor(None, _hot_open, kind, iid)
    try:
        names = await asyncio.to_thread(_page_names, f)
    except Exception:  # noqa: BLE001 - a damaged archive: the app falls back to downloading the file
        raise HTTPException(422, "this chapter file cannot be opened page by page") from None
    return {"count": len(names), "size": await asyncio.to_thread(lambda: f.stat().st_size)}


@app.get("/v1/library/{kind}/{iid}/page/{n}", dependencies=[Depends(auth)])
async def library_page(request: Request, kind: str, iid: str, n: int) -> Any:  # noqa: ANN401
    """One page image of a .cbz chapter, as stored (no re-encoding: full quality)."""
    f = await _page_file(request, kind, iid)

    def read() -> tuple[bytes, str]:
        names = _page_names(f)
        if not 0 <= n < len(names):
            raise HTTPException(404, "no such page")
        return _page_zip(f, f.stat()).read(names[n]), names[n]
    try:
        data, name = await asyncio.to_thread(read)
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        raise HTTPException(422, "this page cannot be read") from None
    return Response(data, media_type=_PAGE_TYPES.get(name.rsplit(".", 1)[-1].lower(), "application/octet-stream"),
                    headers={"cache-control": "private, max-age=86400"})


_AUDIO_LOC: tuple[int, dict[tuple[str, str], tuple[Path, int]]] = (-1, {})
_AUDIO_LOC_LOCK = threading.Lock()


def _audio_locate_cached(iid: str, variant: str) -> tuple[Path, int]:
    """Resolve an audiobook id once per books-scan generation, then re-stat the cached path per chunk.

    MEDIA-10 (2026-11-28): a player asks for 4 MB pieces hundreds of times; a full `find`/`audio_for`
    walk for every piece made a long book slower than it needed to be. The generation key makes a
    rescan invalidate the whole cache at once, and the stat keeps a deleted/replaced file from being
    streamed from a stale answer.
    """
    global _AUDIO_LOC
    key = (str(iid), variant[:80])
    version = library.scan_version("books")
    with _AUDIO_LOC_LOCK:
        hit = _AUDIO_LOC[1].get(key) if _AUDIO_LOC[0] == version else None
    if hit is not None:
        try:
            if hit[0].is_file():
                return hit[0], hit[0].stat().st_size
        except OSError:
            pass
    book = library.find("books", key[0])
    if book is None:
        # 2026-11-23: an audiobook with no e-book (or a joined multi-part one): the phone plays it by its
        # /v1/audiobooks id through this same path, so its player needs no second data source
        book = library.find_audiobook(key[0])
        if book is None:
            raise HTTPException(404, "not in the library any more")
    audio = book if book.suffix.lower().lstrip(".") in ml.KINDS["music"] else library.audio_for(book, key[1] or None)   # variant: "AI narration" etc.
    if audio is None:
        raise HTTPException(404, "this book has no audiobook file" + (f" called “{variant}”" if variant else ""))
    try:
        size = audio.stat().st_size
    except OSError:
        raise HTTPException(404, "this book has no audiobook file any more") from None
    with _AUDIO_LOC_LOCK:
        if _AUDIO_LOC[0] != version:
            _AUDIO_LOC = (version, {})
        _AUDIO_LOC[1][key] = (audio, size)
    return audio, size


@app.get("/v1/library/books/{iid}/audio_read", dependencies=[Depends(auth)])
async def book_audio_read(request: Request, iid: str, offset: int = 0, length: int = PIECE, variant: str = "") -> Any:  # noqa: ANN401
    """A book's own audiobook file (same stem, a sibling - `media_library.Library.audio_for`), read
    in pieces the same way `library_read` serves the book itself - so the existing chunked ExoPlayer
    data source (`LibrarySource`) can stream it with only a different path, no new client plumbing."""
    _check(request, "books")
    # 2026-11-26: every filesystem lookup (including a cold audiobook index walk) stays off the event loop,
    # so a slow book cannot starve /lan/hello and make the watchdog think the agent died.
    audio, size = await asyncio.to_thread(_audio_locate_cached, iid, variant)
    if int(offset) == 0:  # A4: the audiobook being played is this week's read - keep it on the SSD (opt-in)
        asyncio.get_running_loop().run_in_executor(None, hot_cache.want, audio)
    audio = await asyncio.to_thread(lambda: hot_cache.get(audio) or audio)
    n = max(0, min(int(length), PIECE, size - max(0, int(offset))))

    def read() -> bytes:
        with open(audio, "rb") as fh:
            fh.seek(max(0, int(offset)))
            return fh.read(n)

    return Response(await asyncio.to_thread(read), media_type="application/octet-stream",
                    headers={"x-total-size": str(size), "x-file-ext": audio.suffix.lstrip(".").lower()})


@app.get("/v1/audiobooks", dependencies=[Depends(auth)])
async def audiobooks_list(request: Request, refresh: int = 0) -> Any:  # noqa: ANN401
    """Every audio file in the books folders - a book's own audiobook or a bare one with no ebook -
    for a device that downloads and plays them by itself (the watch; `media_library.Library.audiobooks`)."""
    _check(request, "books")
    items = await asyncio.to_thread(library.audiobooks, bool(refresh))
    try:   # 2026-11-23: which book (and which version: "", "AI narration") each one plays through, for the phone list
        owners = await asyncio.to_thread(_audio_owners)
        # 2026-11-26: resolve every id in one worker instead of doing a path lookup per row on the event loop.
        def owners_by_id() -> dict[str, tuple[str, str]]:
            out: dict[str, tuple[str, str]] = {}
            for it in items:
                aid = str(it.get("id") or "")
                f = library.find_audiobook(aid)
                out[aid] = owners.get(str(f.resolve()), ("", "")) if f is not None else ("", "")
            return out
        linked = await asyncio.to_thread(owners_by_id)
        for it in items:
            # 2026-11-26: a title-matched audio keeps its owner even when audio_for cannot be used
            # (joined parts, release name different from the e-book's) - `audiobooks()` filled it in.
            book, variant = linked.get(str(it.get("id") or ""), ("", ""))
            it["book"] = book or str(it.get("book") or "")
            it["variant"] = variant or str(it.get("variant") or "")
            it["has_book"] = bool(it["book"])
    except Exception:  # noqa: BLE001 - the plain list still works for the watch
        pass
    # 2026-11-24: audiobooks ride on their e-book's metadata so the audiobooks shelf can show
    # the same series and reading order as the Books shelf; bare audio can carry its own sidecar row.
    try:
        meta = await asyncio.to_thread(book_meta.all)
        for it in items:
            rec = meta.get(str(it.get("book") or ""), {}) or meta.get(str(it.get("id") or ""), {})
            if rec:
                it.update({f: rec[f] for f in ("series", "number") if rec.get(f) not in (None, "", 0)})
    except Exception:  # noqa: BLE001
        pass
    return {"items": items}


_OWNERS: tuple[int, dict[str, tuple[str, str]]] = (-1, {})


def _audio_owners() -> dict[str, tuple[str, str]]:
    """Resolved audio path -> (library book id, variant key) for every book that has an audiobook.
    INC-05: keyed by the books scan generation, not the current list object (a stale cached list comes back as the
    same object on every request, so the old identity check silently recomputed this whole map each time until a
    background rescan happened to replace it)."""
    global _OWNERS
    version = library.scan_version("books")
    if _OWNERS[0] == version:
        return _OWNERS[1]
    out = _audio_owners_now()
    _OWNERS = (version, out)
    return out


def _audio_owners_now() -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for b in library.scan("books"):
        if not b.get("audio_size"):
            continue
        bp = library.find("books", b["id"])
        if bp is None:
            continue
        for k in [""] + [str(v.get("key")) for v in (b.get("audio_variants") or []) if v.get("key")]:
            a = library.audio_for(bp, k or None)
            if a is not None:
                out.setdefault(str(a.resolve()), (b["id"], k))
    return out


@app.delete("/v1/audiobooks/{aid}", dependencies=[Depends(manager_auth)])
async def audiobook_delete(aid: str) -> Any:  # noqa: ANN401
    """Remove one audiobook file (owner request 2026-11-23). Like a book delete it goes to the library's `.trash`
    folder, so it can be put back from the PC; the e-book beside it stays."""
    f = await asyncio.to_thread(library.find_audiobook, aid)
    if f is None:
        raise HTTPException(404, "that audiobook is not on the server any more")
    jd = library.join_dir
    if jd is not None and f.parent == jd.resolve():   # a joined multi-part audiobook: trash every part, drop the join
        moved = await asyncio.to_thread(_trash_joined, jd, aid, f)
        await _after_audio_delete(aid)
        return {"ok": True, "trash": moved[0] if moved else "", "parts": len(moved)}
    moved_to = await audiobook_delete_file(f)
    await _after_audio_delete(aid)
    return {"ok": True, "trash": moved_to}


async def _after_audio_delete(aid: str) -> None:
    _AUDIO_BOOK.pop(aid, None)
    await _rescan_after_change("books")
    await asyncio.to_thread(library.audiobooks, True)


def _trash_joined(jd: Path, aid: str, f: Path) -> list[str]:
    import audio_join
    parts = [p for p in audio_join.parts(jd, aid) if p.is_file()]
    title = audio_join.only_copy(jd, aid)
    if title or not parts:   # its parts were cleaned up: this file IS the audiobook, so it goes to the trash too
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title).strip(" .")[:110] or aid
        root = next((r for r in library.dirs["books"] if r.is_dir()), None)
        if root is None:
            raise HTTPException(409, "no books folder is set up")
        moved = [_to_trash(f, root, name + f.suffix)]
    else:
        moved = []
    moved += [_to_trash(p, _books_root(p)) for p in parts]
    for x in (f, f.with_suffix(".json")):
        x.unlink(missing_ok=True)
    return moved


async def audiobook_delete_file(f: Path) -> str:
    """Move one audio file into its books folder's `.trash` (restorable from the PC)."""
    return await asyncio.to_thread(_to_trash, f, _books_root(f))


def _books_root(f: Path) -> Path:
    root = next((r for r in library.dirs["books"] if r in f.parents), None)
    if root is None:
        raise HTTPException(400, "that file is not inside a books folder")
    return root


def _to_trash(f: Path, root: Path, name: str = "") -> str:
    """Move a file into its library's `.trash` under a free name."""
    trash = root / ".trash"
    trash.mkdir(exist_ok=True)
    want = Path(name or f.name)
    dst, n = trash / want.name, 1
    while dst.exists():
        dst = trash / f"{want.stem} ({n}){want.suffix}"
        n += 1
    shutil.move(str(f), str(dst))
    return str(dst)


_AUDIO_BOOK: dict[str, str] = {}   # audiobook id -> the library book id it belongs to ("" = a bare audiobook)
_AUDIO_BOOK_SCAN = -1              # the books scan those answers came from


def _place_key(aid: str) -> str:
    """Where an audiobook's listening place lives in the shared reading state: under its BOOK's id - the key the
    phone's player uses - so the watch and the phone resume each other (owner, 2026-11-16). A bare audiobook (no
    ebook) gets its own id."""
    global _AUDIO_BOOK_SCAN
    version = library.scan_version("books")
    if version != _AUDIO_BOOK_SCAN:   # an e-book may have been added or matched since
        _AUDIO_BOOK_SCAN = version
        _AUDIO_BOOK.clear()
    found = _AUDIO_BOOK.get(aid)
    if found is None:
        f = library.find_audiobook(aid)
        if f is None:
            # Owner report 2026-11-27: the phone's book reader starts a sibling audiobook by the BOOK id plus
            # a variant, so its place requests arrive with that id. It is already the shared key the watch and
            # the audiobook shelf resolve to - accept it instead of answering 404 (which made every listen
            # resume from zero). A bare audiobook id is handled by the normal find_audiobook path above.
            if library.find("books", aid) is not None:
                _AUDIO_BOOK[aid] = aid
                return aid
            raise HTTPException(404, "that audiobook is not on the server any more")
        found = _AUDIO_BOOK[aid] = _audio_owners().get(str(f.resolve()), ("", ""))[0]
    # a bare audiobook: its own id - the key the phone uses when it plays one with no e-book (2026-11-23; older
    # watch places were stored under "a:<id>" and are still read, see audiobook_place_get)
    return found or aid


@app.get("/v1/audiobooks/{aid}/place", dependencies=[Depends(auth)])
async def audiobook_place_get(request: Request, aid: str) -> Any:  # noqa: ANN401
    """The last listening place of this audiobook on ANY device of this account: {ms, f, at} (at = epoch ms), or {}."""
    key = await asyncio.to_thread(_place_key, aid)
    try:
        allpos = (await asyncio.to_thread(_state_load, _state_file(request))).get("pos") or {}
        pos = allpos.get(key) or allpos.get(aid) or allpos.get("a:" + aid) or {}
    except (OSError, ValueError):
        pos = {}
    return {k: pos[k] for k in ("ms", "f", "at") if k in pos} if "ms" in pos else {}


@app.post("/v1/audiobooks/places", dependencies=[Depends(auth)])
async def audiobook_places_put(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """The watch catching up after being offline: {items: [{aid, ms, dur, at}, ...]}. One write for the whole
    batch, into the same book positions the phone uses; an older place never winds a book back."""
    _check(request, "books")
    rows = body.get("items") if isinstance(body, dict) else None
    if not isinstance(rows, list) or len(rows) > 500:
        raise HTTPException(400, "send up to 500 places")
    f = _state_file(request)

    def go() -> dict[str, int]:
        keys: dict[str, str] = {}   # looked up first: that can walk the disk, and the state is locked below
        for aid in {str(r.get("aid") or "") for r in rows if isinstance(r, dict)} - {""}:
            try:
                keys[aid] = _place_key(aid)
            except Exception:  # noqa: BLE001 - deleted since: merge() counts it as skipped
                pass

        def change(state: dict[str, Any]) -> dict[str, int]:
            if not isinstance(state.get("pos"), dict):
                state["pos"] = {}
            return audio_places.merge(state["pos"], rows, keys.__getitem__)
        return _state_change(f, change)

    return {"ok": True, **await asyncio.to_thread(go)}


@app.post("/v1/audiobooks/{aid}/place", dependencies=[Depends(auth)])
async def audiobook_place_put(request: Request, aid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """A device saving where it is in this audiobook: {ms, dur}. Written into the same reading state the phone uses;
    an older report than what is stored (a device that was offline) does not overwrite a newer place."""
    key = await asyncio.to_thread(_place_key, aid)
    ms, dur = max(0, int(body.get("ms", 0))), max(0, int(body.get("dur", 0)))
    at = int(body.get("at") or time.time() * 1000)

    def change(state: dict[str, Any]) -> bool:
        pos = state.setdefault("pos", {})
        old = pos.get(key) or {}
        if int(old.get("at", 0)) > at:
            return False
        pos[key] = {"i": -1, "f": round(ms / dur, 4) if dur else old.get("f", 0), "at": at, "ms": ms}
        return True

    saved = await asyncio.to_thread(_state_change, _state_file(request), change)
    return {"ok": True} if saved else {"ok": True, "kept": "newer"}


@app.get("/v1/audiobooks/{aid}/read", dependencies=[Depends(auth)])
async def audiobook_read(request: Request, aid: str, offset: int = 0, length: int = PIECE) -> Any:  # noqa: ANN401
    """One piece of an audiobook from `/v1/audiobooks`, so the watch can download it (and pick a
    download back up where it stopped) through the encrypted channel."""
    _check(request, "books")
    def locate() -> tuple[Path, int]:
        audio = library.find_audiobook(aid)
        if audio is None:
            raise HTTPException(404, "that audiobook is not on the server any more")
        return audio, audio.stat().st_size
    # 2026-11-26: a cold index build must not block health checks / other routes on the event loop.
    audio, size = await asyncio.to_thread(locate)
    if int(offset) == 0:
        asyncio.get_running_loop().run_in_executor(None, hot_cache.want, audio)
    audio = await asyncio.to_thread(lambda: hot_cache.get(audio) or audio)
    n = max(0, min(int(length), PIECE, size - max(0, int(offset))))

    def read() -> bytes:
        with open(audio, "rb") as fh:
            fh.seek(max(0, int(offset)))
            return fh.read(n)

    return Response(await asyncio.to_thread(read), media_type="application/octet-stream",
                    headers={"x-total-size": str(size), "x-file-ext": audio.suffix.lstrip(".").lower()})


# -- reading positions, bookmarks and reader settings, kept on the server per account so a book resumes on any device
STATE_DIR = CONFIG_PATH.parent / "books-state"
STATE_MAX = 512 * 1024


_STATE_CACHE: dict[str, dict[str, Any]] = {}   # review C4: state.json per account, parsed, kept in memory
# Held from load to save: the phone, the watch and the readers all rewrite this one file, and a save made from an
# older copy would wipe the place another device had just stored.
STATE_LOCK = threading.RLock()


def _state_load(f: Path) -> dict[str, Any]:
    """The account's reading state - from memory after the first read (every write goes through _state_save).
    Raises OSError/ValueError like the plain read did, so callers keep their fallbacks. Returns a deep copy: callers
    edit what they get."""
    hit = _STATE_CACHE.get(str(f))
    if hit is None:
        hit = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(hit, dict):
            raise ValueError("not a state object")
        _STATE_CACHE[str(f)] = hit
    return json.loads(json.dumps(hit))


def _state_save(f: Path, data: str) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    jsonfile.write(f, data, private=False)
    _STATE_CACHE[str(f)] = json.loads(data)


def _state_text(state: dict[str, Any]) -> str:
    data = json.dumps(state, separators=(",", ":"))
    if len(data) > STATE_MAX:
        raise HTTPException(413, "too much reading data")
    return data


def _state_change(f: Path, change: Callable[[dict[str, Any]], Any]) -> Any:  # noqa: ANN401
    """Let `change` edit the saved state, store it, and return what it returned (False = leave the file alone)."""
    with STATE_LOCK:
        try:
            state = _state_load(f)
        except (OSError, ValueError):
            state = {}
        got = change(state)
        if got is not False:
            _state_save(f, _state_text(state))
    return got


def _state_file(request: Request) -> Path:
    _check(request, "books")
    who = profile_session(request) if request.headers.get("x-profile-session") else "_owner"
    return STATE_DIR / (re.sub(r"[^A-Za-z0-9._-]", "_", who)[:64] or "_owner") / "state.json"


@app.get("/v1/books/state", dependencies=[Depends(auth)])
async def books_state_get(request: Request) -> Any:  # noqa: ANN401
    f = _state_file(request)
    try:
        return (await asyncio.to_thread(_state_load, f))
    except (OSError, ValueError):
        return {}


def _preserve_continue_pref(old_state: dict[str, Any], body: dict[str, Any]) -> None:
    """A device with an older books state must not switch another device's Continue-row manga back on."""
    old_prefs = old_state.get("prefs")
    if not isinstance(old_prefs, dict) or "continue_manga" not in old_prefs:
        return
    new_prefs = body.get("prefs")
    if not isinstance(new_prefs, dict):
        new_prefs = {}
        body["prefs"] = new_prefs
    new_prefs.setdefault("continue_manga", old_prefs["continue_manga"])


def _merge_read_marks(old_state: dict[str, Any], body: dict[str, Any]) -> None:
    """2026-11-30 (owner: "the read status is not saving correctly"): `prefs.read` (manga/book "read" marks) was
    replaced wholesale, so a screen holding an older copy (the Manga page, another phone, the watch) erased marks
    the reader had just saved. Marks are now merged: a mark missing from the new copy is kept; `false` is an
    explicit "mark unread" (it wins and also clears that item's saved place)."""
    old_prefs = old_state.get("prefs") if isinstance(old_state.get("prefs"), dict) else {}
    old_read = old_prefs.get("read") if isinstance(old_prefs.get("read"), dict) else {}
    prefs = body.get("prefs")
    if not isinstance(prefs, dict):
        if not old_read:
            return
        prefs = body["prefs"] = {}
    new_read = prefs.get("read") if isinstance(prefs.get("read"), dict) else {}
    merged = {**old_read, **new_read}
    prefs["read"] = {k: v for k, v in merged.items() if v is not False}
    pos = body.get("pos") if isinstance(body.get("pos"), dict) else None
    for k, v in new_read.items():
        if v is False and pos is not None:
            pos.pop(k, None)


@app.put("/v1/books/state", dependencies=[Depends(auth)])
async def books_state_put(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Replace the whole state: {"pos": {book id: {cfi/page, pct, at}}, "marks": {book id: [...]}, "prefs": {...}}.
    A place stored here that is NEWER than the one sent (the watch listened on while this device held an old copy)
    is kept, so one device never winds another back."""
    finished = await asyncio.to_thread(_state_replace, _state_file(request), body)
    if finished:
        asyncio.get_running_loop().run_in_executor(None, _drop_hot, finished)
    return {"ok": True}


def _state_replace(f: Path, body: dict[str, Any]) -> list[str]:
    with STATE_LOCK:
        try:
            old_state = _state_load(f)
        except (OSError, ValueError):
            old_state = {}
        old_pos = old_state.get("pos") or {}
        new_pos = body.setdefault("pos", {}) if isinstance(body.get("pos", {}), dict) else {}
        for k, v in old_pos.items():
            if isinstance(v, dict) and int(v.get("at") or 0) > int((new_pos.get(k) or {}).get("at") or 0):
                new_pos[k] = v
        _preserve_continue_pref(old_state, body)
        _merge_read_marks(old_state, body)
        _state_save(f, _state_text(body))
    return _newly_finished(old_state, body)


def _done(state: dict[str, Any], key: str) -> bool:
    read = ((state.get("prefs") or {}).get("read") or {}) if isinstance(state.get("prefs"), dict) else {}
    pos = (state.get("pos") or {}).get(key) if isinstance(state.get("pos"), dict) else None
    try:
        frac = float((pos or {}).get("f") or 0) if isinstance(pos, dict) else 0.0
    except (TypeError, ValueError):
        frac = 0.0
    return bool(isinstance(read, dict) and read.get(key)) or frac >= 0.97


def _newly_finished(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Ids read to the end (or marked read) by this save that were not before - only those, never the whole list."""
    keys = set(new["pos"]) if isinstance(new.get("pos"), dict) else set()
    prefs = new.get("prefs") if isinstance(new.get("prefs"), dict) else {}
    if isinstance(prefs.get("read"), dict):
        keys |= set(prefs["read"])
    return [k for k in keys if re.fullmatch(r"[0-9a-f]{16}", str(k)) and _done(new, k) and not _done(old, k)][:200]


def _drop_hot(ids: list[str]) -> None:
    """Read: the SSD reading copy goes back to being only on the hard drive (owner, 2026-11-24)."""
    for iid in ids:
        for kind in ("manga", "books"):   # known paths only: an id from the other library must not force a rescan
            f = library._paths.get(kind, {}).get(iid)
            if f is not None:
                hot_cache.drop(f.resolve())
                break


@app.get("/v1/books/{iid}/reading_plan", dependencies=[Depends(auth)])
async def reading_plan_get(iid: str, request: Request) -> Any:  # noqa: ANN401
    """AI-assisted TTS reading plan status/result for one book - "none" if never tried (the app
    then just uses its own on-device heuristic), a progress object while one runs, or the cached plan."""
    _check(request, "books")
    return await asyncio.to_thread(reading_plans.status_for, iid)


@app.post("/v1/books/{iid}/reading_plan", dependencies=[Depends(auth)])
async def reading_plan_start(iid: str, request: Request) -> Any:  # noqa: ANN401
    _check(request, "books")
    f = await _find("books", iid)
    ext = f.suffix.lstrip(".").lower()
    job_id = await asyncio.to_thread(reading_plans.start, iid, f, ext)
    return {"job": job_id}


@app.get("/v1/books/{iid}/reading_plan/summary", dependencies=[Depends(auth)])
async def reading_plan_summary(iid: str, request: Request) -> Any:  # noqa: ANN401
    """A one-line summary and progress card for this book's AI reading plan."""
    import book_reading_plan as brp
    _check(request, "books")
    st = await asyncio.to_thread(reading_plans.status_for, iid)
    plan = st.get("plan")
    return {"line": brp.plan_line(plan), "progress": brp.job_progress(st), "counts": brp.plan_counts(plan)}


@app.get("/v1/books/listen/status", dependencies=[Depends(auth)])
async def listen_status(request: Request) -> Any:  # noqa: ANN401
    """What the phone is reading aloud right now, if anything - for a watch (or any other paired
    device) to show and control. Relayed through this server; see listen_control.py."""
    _check(request, "books")
    return listen_control.status()


@app.post("/v1/books/listen/control", dependencies=[Depends(auth)])
async def listen_control_send(request: Request) -> Any:  # noqa: ANN401
    """A watch sending play/pause/stop - the phone picks it up on its next status report."""
    _check(request, "books")
    body = await request.json()
    cmd = body.get("action")
    if cmd not in ("pause", "resume", "stop"):
        raise HTTPException(400, "action must be pause, resume or stop")
    listen_control.send(cmd)
    return {"ok": True}


@app.post("/v1/books/listen/report", dependencies=[Depends(auth)])
async def listen_report(request: Request) -> Any:  # noqa: ANN401
    """The phone's ReadAloudService reporting what it's doing - and picking up any pending command
    from a watch in the same round trip, so this needs only the one call, not a separate poll."""
    _check(request, "books")
    body = await request.json()
    cmd = listen_control.report(bool(body.get("playing")), str(body.get("title", "")), bool(body.get("paused")))
    return {"command": cmd}


def _owner_only(request: Request) -> None:
    if request.headers.get("x-profile-session"):
        raise HTTPException(403, "only the owner can search for books")
    if not finder.enabled:
        raise HTTPException(404, "book search is off (turn it on under [annas] in config.toml)")


def _annas_owner(request: Request) -> None:
    if request.headers.get("x-profile-session"):
        raise HTTPException(403, "only the owner can change book search")


def _annas_state() -> dict[str, Any]:
    return {"enabled": finder.enabled, "mirror": finder.mirror, "flaresolverr": finder.flaresolverr,
            "preview": finder.search_url("example")}


def _annas_save(enabled: bool, mirror: str, flaresolverr: str) -> None:
    """Persist [annas] and update the live searcher so a restart is not needed."""
    set_config_table_value("annas", "enabled", enabled)
    set_config_table_value("annas", "mirror", mirror)
    set_config_table_value("annas", "flaresolverr", flaresolverr)
    CFG.setdefault("annas", {})["enabled"] = enabled
    CFG["annas"]["mirror"] = mirror
    CFG["annas"]["flaresolverr"] = flaresolverr
    finder.enabled = bool(enabled and mirror.startswith("https://"))
    finder.mirror = mirror
    finder.flaresolverr = flaresolverr


@app.get("/v1/books/annas", dependencies=[Depends(auth)])
async def annas_get(request: Request) -> Any:  # noqa: ANN401
    """The Annas mirror setting for the phone's Books settings (no network call to the mirror)."""
    _annas_owner(request)
    return _annas_state()


@app.post("/v1/books/annas", dependencies=[Depends(auth)])
async def annas_set(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Turn Annas search on/off and set the mirror from the phone. Owner only; https only."""
    _annas_owner(request)
    body = body or {}
    mirror = str(body.get("mirror", "") or "").strip().rstrip("/")
    flaresolverr = str(body.get("flaresolverr", "") or "").strip().rstrip("/")
    enabled = bool(body.get("enabled", bool(mirror)))
    if enabled:
        if not mirror.startswith("https://") or len(mirror) > 500 or any(c in mirror for c in ' \t\r\n"<>'):
            raise HTTPException(400, "enter an https:// mirror address with no spaces or quotes")
    else:
        mirror = mirror if mirror.startswith("https://") else ""
    if flaresolverr and not (flaresolverr.startswith("http://") or flaresolverr.startswith("https://")):
        raise HTTPException(400, "FlareSolverr must be an http:// or https:// address")
    if len(flaresolverr) > 500 or any(c in flaresolverr for c in ' \t\r\n"<>'):
        raise HTTPException(400, "that FlareSolverr address isn't valid")
    await asyncio.to_thread(_annas_save, enabled, mirror, flaresolverr)
    return _annas_state()


@app.post("/v1/books/annas/check", dependencies=[Depends(auth)])
async def annas_check(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Try a mirror from the phone before saving it: returns how many results it found."""
    _annas_owner(request)
    mirror = str((body or {}).get("mirror", "") or "").strip().rstrip("/")
    flaresolverr = str((body or {}).get("flaresolverr", "") or "").strip().rstrip("/")
    q = str((body or {}).get("q", "test") or "test").strip()[:120]
    if not mirror.startswith("https://") or len(mirror) > 500 or any(c in mirror for c in ' \t\r\n"<>'):
        raise HTTPException(400, "enter an https:// mirror address with no spaces or quotes")
    if flaresolverr and not (flaresolverr.startswith("http://") or flaresolverr.startswith("https://")):
        raise HTTPException(400, "FlareSolverr must be an http:// or https:// address")
    trial = annas.Annas({"enabled": True, "mirror": mirror, "flaresolverr": flaresolverr})
    try:
        rows = await asyncio.to_thread(trial.search, q)
    except OSError as e:
        raise HTTPException(502, f"the mirror didn't answer ({e})") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"count": len(rows), "cards": annas.cards(rows)[:8]}


@app.get("/v1/books/find", dependencies=[Depends(auth)])
async def books_find(request: Request, q: str = "") -> Any:  # noqa: ANN401
    _owner_only(request)
    if len(q.strip()) < 2:
        raise HTTPException(400, "type a title or author")
    try:   # review API-01: one route deadline, on the external pool (not the shared default workers)
        rows = await asyncio.wait_for(offload("external", _book_rows, q, limit=16), timeout=25)
    except TimeoutError:
        raise HTTPException(504, "the book sites didn't answer in time - try again") from None
    # `results` stays for the older web reader; `cards` is the Radarr/Prowlarr-style list the book page uses.
    return {"results": rows, "cards": annas.cards(rows), "limits": annas.limits(),
            "source": (rows[0].get("source") if rows else "") or "annas"}


def _book_rows(q: str) -> list[dict[str, Any]]:
    """2026-11-22: LibGen first (Anna's Archive now shows only a human-verification page), the owner's Anna's
    mirror as the fallback. LibGen rows carry the same MD5 Stacks downloads by, so Get still goes to Stacks."""
    import libgen
    try:
        rows = libgen.search(q)
        if rows:
            return _remember_rows(q, rows)
    except OSError:
        pass
    try:
        return _remember_rows(q, finder.search(q))
    except (OSError, PermissionError) as e:
        raise HTTPException(502, f"no book source answered ({e})") from None


# DL-09: the phone sends the query and result number when the owner taps Grab. Re-running the search there
# can return different rows or fail, so keep the short-lived result list the owner actually saw. No response
# field changes: the (query, index) pair itself is the short-lived grab token.
_GRAB_LOCK = threading.Lock()
_GRAB_TTL = 10 * 60.0
_GRAB_MAX = 200
_GRAB_URLS: dict[str, tuple[float, tuple[str, ...]]] = {}


def _query_key(q: str) -> str:
    return " ".join(str(q or "").lower().split())


def _remember_rows(q: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    key = _query_key(q)
    if key:
        urls = tuple(str((r or {}).get("url") or "") for r in rows)
        with _GRAB_LOCK:
            if len(_GRAB_URLS) >= _GRAB_MAX:   # bounded: only the newest half of the queries is kept
                old = sorted(_GRAB_URLS, key=lambda k: _GRAB_URLS[k][0])[: _GRAB_MAX // 2]
                for k in old:
                    _GRAB_URLS.pop(k, None)
            _GRAB_URLS[key] = (time.monotonic() + _GRAB_TTL, urls)
    return rows


def _cached_grab_urls(q: str) -> tuple[str, ...] | None:
    with _GRAB_LOCK:
        hit = _GRAB_URLS.get(_query_key(q))
    if not hit or hit[0] < time.monotonic():
        return None
    return hit[1]


async def _grab_book(request: Request, url: str, internal: bool = False) -> Any:  # noqa: ANN401
    """One shared download path for a pasted link and a picked search result: scan, file, rescan.

    With Stacks connected, Anna's Archive md5 links are queued there instead: it rotates mirrors and
    uses FlareSolverr, then files the finished book in ~/Books for the normal library scan. Plain file
    links (and installs without Stacks) keep the direct download. `internal` is only used by the
    manager-only background series job: it sends no caller data and needs no browser/profile login.
    """
    if not internal:
        _owner_only(request)
    roots = [r for r in library.dirs.get("books", []) if r.is_dir()]
    if not roots:
        raise HTTPException(409, "no books folder is set up")
    if "/ads.php?md5=" in url:   # 2026-11-22: a LibGen result - fetched straight from LibGen (Stacks needs Anna's pages)
        import libgen
        try:
            f = await offload("downloads", libgen.download, url, roots[0] / "Downloaded", annas.MAX_BYTES, limit=8)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except OSError as e:
            raise HTTPException(502, f"download failed ({e})") from None
        verdict = await scanner.scan_file(str(f), host_monitor.run)
        if verdict.get("infected"):
            f.unlink(missing_ok=True)
            raise HTTPException(422, "the virus scan stopped that file")
        await _rescan_after_change("books", wait=False)
        return {"name": f.name, "scanned": verdict.get("ok") is True}
    if stacks.md5_from(url) and stacks.connected():
        try:
            queued = await asyncio.to_thread(stacks.add, url, "homelab-books")
        except (ValueError, RuntimeError) as e:
            raise HTTPException(502, str(e)) from None
        return {"queued": True, "md5": queued["md5"], "name": queued["md5"],
                "message": queued["message"], "scanned": False}
    try:
        f = await offload("downloads", finder.fetch, url, roots[0] / "Downloaded", limit=8)
    except (ValueError, PermissionError) as e:
        raise HTTPException(400, str(e)) from None
    except OSError as e:
        raise HTTPException(502, f"download failed ({e})") from None
    verdict = await scanner.scan_file(str(f), host_monitor.run)
    if verdict.get("infected"):
        f.unlink(missing_ok=True)
        raise HTTPException(422, "the virus scan stopped that file")
    await _rescan_after_change("books", wait=False)
    return {"name": f.name, "scanned": verdict.get("ok") is True}


@app.post("/v1/books/get", dependencies=[Depends(auth)])
async def books_get(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Download one book from a direct https file link into the books folder, after the virus scan."""
    return await _grab_book(request, str((body or {}).get("url", "")))


@app.post("/v1/books/find/grab", dependencies=[Depends(auth)])
async def books_find_grab(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Pick result N of the last search (by query): like Radarr's 'grab', the file link never leaves the server."""
    _owner_only(request)
    q = str((body or {}).get("q", "")).strip()
    if len(q) < 2:
        raise HTTPException(400, "type a title or author")
    try:
        index = int((body or {}).get("index", -1))
    except (TypeError, ValueError):
        raise HTTPException(400, "bad result number") from None
    urls = _cached_grab_urls(q)   # a tap must download the row the owner saw, not a fresh search result
    if urls is None:
        rows = await asyncio.to_thread(_book_rows, q)
        urls = tuple(str((r or {}).get("url") or "") for r in rows)
    if index < 0 or index >= len(urls) or not urls[index]:
        raise HTTPException(400, "that result is no longer there - search again")
    return await _grab_book(request, urls[index])


@app.get("/v1/books/open/search", dependencies=[Depends(auth)])
async def books_open_search(request: Request, q: str = "", site: str = "") -> Any:  # noqa: ANN401
    """Free books to add: Project Gutenberg and Standard Ebooks (public domain)."""
    if request.headers.get("x-profile-session"):
        raise HTTPException(403, "only the owner can add books")
    if len(q.strip()) < 2:
        raise HTTPException(400, "type a title or author")
    try:
        return {"results": await asyncio.to_thread(open_books.search, q, *([site] if site else []))}
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except OSError as e:
        raise HTTPException(502, f"the book sites didn't answer ({e})") from None


@app.get("/v1/books/details", dependencies=[Depends(auth)])
async def books_details(request: Request, q: str = "") -> Any:  # noqa: ANN401
    """Public details (cover, description, author, rating, pages) for a book from search."""
    _owner_only(request)
    if len(q.strip()) < 2:
        raise HTTPException(400, "type a title")
    try:
        return await asyncio.to_thread(book_details.details, q)
    except (OSError, ValueError) as e:
        raise HTTPException(502, f"the book details didn't answer ({e})") from None


@app.get("/v1/books/cover", dependencies=[Depends(auth)])
async def books_cover(request: Request, q: str = "") -> Any:  # noqa: ANN401
    """Cover art for a searched book, fetched by the server from an allowlisted Google Books host."""
    _owner_only(request)
    if len(q.strip()) < 2:
        raise HTTPException(400, "type a title")
    data = await asyncio.to_thread(book_details.cover_bytes, q)
    if not data:
        raise HTTPException(404, "no cover for that book")
    return Response(content=data, media_type="image/jpeg")


async def _book_recommendations(request: Request, limit: int, owner_only: bool) -> Any:  # noqa: ANN401
    """Suggestions based on the books on the shelf. Owner search also uses reading places."""
    if owner_only:
        _owner_only(request)
    try:
        state = await asyncio.to_thread(_state_load, _state_file(request))
    except (OSError, ValueError):
        state = {}
    places = state.get("pos") or {}
    marks = state.get("marks") or {}
    liked = ((state.get("prefs") or {}).get("liked") or {})
    items = await asyncio.to_thread(library.scan, "books", False)
    titled = {str(b.get("id")): str(b.get("title") or "") for b in items if b.get("title")}
    # "what I read and like": newest reading places first, then bookmarked / starred books, then the shelf.
    seeds = [titled[k] for k in sorted(places, key=lambda k: int((places.get(k) or {}).get("at") or 0), reverse=True) if k in titled and titled[k]]
    liked_ids = [k for k in list(marks) + [x for x, v in liked.items() if v is True or (isinstance(v, dict) and v.get("at"))] if k in titled]
    seeds += [titled[k] for k in liked_ids if k in titled and titled[k] and titled[k] not in seeds]
    seeds += [t for t in titled.values() if t not in seeds]
    have = {re.sub(r"[^a-z0-9]", "", t.lower()) for t in titled.values()}
    # 2026-11-29: this used to be the words of the WHOLE shelf in one set, so with a big library nearly every
    # suggestion looked "owned" and For You was always empty. Compare with one book at a time instead.
    have_sets = [w for w in (frozenset(book_details._words(book_details._clean(t))) for t in titled.values()) if w]

    def owned(book: dict[str, Any]) -> bool:
        title = str(book.get("title") or "")
        if re.sub(r"[^a-z0-9]", "", title.lower()) in have:
            return True
        words = set(book_details._words(book_details._clean(title)))
        # An Anna's Archive filename and a public catalogue title rarely match exactly. Drop editions
        # of books already on the shelf, but keep sequels like "Dune Messiah".
        return bool(words) and any(len(words & h) / len(words) >= 0.6 and len(words & h) >= min(2, len(words))
                                   for h in have_sets)

    # book_details picks up to six *different* seeds from these (2026-11-29: six books of one series gave nothing new)
    out = await asyncio.to_thread(book_details.recommend, seeds[:80], limit, owned)
    return {"items": [b for b in out if not owned(b)][:max(1, limit)]}


@app.get("/v1/books/recommend", dependencies=[Depends(auth)])
async def books_recommend(request: Request, limit: int = 12) -> Any:  # noqa: ANN401
    """Suggestions based on the books already on the shelf and the owner's reading history."""
    return await _book_recommendations(request, limit, True)


@app.get("/v1/library/books/for-you", dependencies=[Depends(auth)])
async def books_for_you(request: Request, limit: int = 12) -> Any:  # noqa: ANN401
    """The same book suggestions, readable by any account that can see books (the web UI uses this)."""
    _check(request, "books")
    return await _book_recommendations(request, limit, False)


@app.get("/v1/library/books/similar", dependencies=[Depends(auth)])
async def books_similar(request: Request, title: str = "") -> Any:  # noqa: ANN401
    """More like this, for the web UI's Books page (the phone calls /v1/similar directly)."""
    _check(request, "books")
    if len(title.strip()) < 2:
        raise HTTPException(400, "type a title")
    from routes_foryou import _similar_books
    return {"items": await asyncio.to_thread(_similar_books, title)}


def _sites_owner(request: Request) -> None:
    if request.headers.get("x-profile-session"):
        raise HTTPException(403, "only the owner can change book sites")


@app.get("/v1/books/sites", dependencies=[Depends(auth)])
async def book_sites(request: Request) -> Any:  # noqa: ANN401
    """The book sites the owner added (besides Project Gutenberg and Standard Ebooks)."""
    _sites_owner(request)
    return {"sites": custom_sites.load()}


@app.post("/v1/books/sites", dependencies=[Depends(auth)])
async def book_sites_save(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Add or replace a site: {name, search_url with {q}, result_regex?, download_regex?, hosts?}."""
    _sites_owner(request)
    try:
        return {"site": custom_sites.save(body)}
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.delete("/v1/books/sites/{site_id}", dependencies=[Depends(auth)])
async def book_sites_delete(request: Request, site_id: str) -> Any:  # noqa: ANN401
    _sites_owner(request)
    if not custom_sites.remove(site_id):
        raise HTTPException(404, "no such site")
    return {"ok": True}


@app.get("/v1/books/sites/summary", dependencies=[Depends(auth)])
async def book_sites_summary(request: Request) -> Any:  # noqa: ANN401
    """A compact settings list: id, name, host and which regexes are set."""
    _sites_owner(request)
    return {"sites": custom_sites.summary()}


@app.post("/v1/books/sites/check", dependencies=[Depends(auth)])
async def book_sites_check(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Live-validation of a site form: {ok, site|error} without saving anything."""
    _sites_owner(request)
    return custom_sites.check(body)


@app.get("/v1/books/sites/export", dependencies=[Depends(auth)])
async def book_sites_export(request: Request) -> Any:  # noqa: ANN401
    """Download all custom sites as a JSON backup."""
    _sites_owner(request)
    return Response(custom_sites.export_text(), media_type="application/json")


@app.post("/v1/books/sites/import", dependencies=[Depends(auth)])
async def book_sites_import(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Restore sites from a backup: {data: <json text>, replace?: bool}."""
    _sites_owner(request)
    try:
        return custom_sites.import_text(str(body.get("data", "")), bool(body.get("replace", False)))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.post("/v1/books/open/get", dependencies=[Depends(auth)])
async def books_open_get(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Add one found book (source + id from the search) to the books folder, after the virus scan."""
    if request.headers.get("x-profile-session"):
        raise HTTPException(403, "only the owner can add books")
    roots = [r for r in library.dirs.get("books", []) if r.is_dir()]
    if not roots:
        raise HTTPException(409, "no books folder is set up")
    try:
        f = await asyncio.to_thread(open_books.fetch, str(body.get("source", "")), str(body.get("id", "")),
                                    str(body.get("title", "")), str(body.get("author", "")), roots[0] / "Downloaded")
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except OSError as e:
        raise HTTPException(502, f"download failed ({e})") from None
    verdict = await scanner.scan_file(str(f), host_monitor.run)
    if verdict.get("infected"):
        f.unlink(missing_ok=True)
        raise HTTPException(422, "the virus scan stopped that file")
    await _rescan_after_change("books")
    return {"name": f.name, "id": ml.Library.make_id(roots[0], f.relative_to(roots[0]).as_posix()), "scanned": verdict.get("ok") is True}


UPLOAD_MAX = 20 * 1024**3  # one file; the pieces keep each request small, this only stops nonsense


@app.post("/v1/library/{kind}/upload", dependencies=[Depends(auth)])
async def library_upload(request: Request, kind: str, name: str, offset: int, total: int, folder: str = "") -> Any:  # noqa: ANN401
    """Add a movie, song or book to the library from a phone or browser, in pieces (the channel caps a request at
    4 MB): each piece is appended at `offset` and the file appears only when all `total` bytes are there. Owner
    devices only; the file type must belong to the library, and it is virus-scanned when finished."""
    if kind not in ml.KINDS:
        raise HTTPException(404, "no such library")
    if request.headers.get("x-profile-session"):
        raise HTTPException(403, "only the owner can add to the library")
    roots = [r for r in library.dirs.get(kind, []) if r.is_dir()]
    if not roots:
        raise HTTPException(409, f"no {kind} folder is set up")
    fname = os.path.basename(name.replace("\\", "/")).strip()
    ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else ""
    # a book's own audiobook file rides in on the same upload (owner request, 2026-11-10: "audio book
    # can be added by putting a audio file inside the book folder whit the same name") - same chunked
    # path, same folder, just an audio extension instead of a book one.
    accepted = ml.KINDS[kind] | (ml.KINDS["music"] if kind == "books" else frozenset())
    if not fname or fname.startswith(".") or ext not in accepted:
        raise HTTPException(400, f"{ext or 'that'} files are not accepted in the {kind} library")
    if len(fname) > 120:  # downloaded books often have very long names; keep the start and the extension
        fname = fname[:120 - len(ext) - 1].rstrip(" ._-") + "." + ext
    if not 0 < total <= UPLOAD_MAX:
        raise HTTPException(413, "bad file size")
    sub = [re.sub(r'[<>:"|?*\x00-\x1f]', "_", p).strip() for p in folder.replace("\\", "/").split("/")]
    if any(p in (".", "..") or p.startswith(".") for p in sub if p):
        raise HTTPException(400, "bad folder")
    dst = roots[0].joinpath(*[p[:80] for p in sub if p], fname)
    if roots[0] not in dst.resolve().parents:
        raise HTTPException(400, "bad folder")
    if offset == 0:
        free = shutil.disk_usage(roots[0]).free
        if free - total < 2 * 1024**3:
            raise HTTPException(507, "the PC's disk is nearly full")
    try:
        r = await asyncio.to_thread(library_mod.write_chunk, dst, offset, await request.body(), total)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if r["done"]:
        verdict = await scanner.scan_file(str(dst), host_monitor.run) if scanner.available else {}
        if verdict.get("infected"):
            dst.unlink(missing_ok=True)
            raise HTTPException(422, "the virus scan stopped that file")
        await _rescan_after_change(kind)
    return r


@app.get("/v1/library/{kind}/{iid}/cover-info", dependencies=[Depends(auth)])
async def library_cover_info(request: Request, kind: str, iid: str) -> Any:  # noqa: ANN401
    """Header-only info for an item's own cover picture (no PIL / no render): format, size, orientation."""
    _check(request, kind)
    f = await _find(kind, iid)
    return await asyncio.to_thread(_cover_info_of, f)


_COVER_INFO: dict[tuple[str, int, int], dict[str, Any]] = {}


def _cover_info_of(f: Path) -> dict[str, Any]:
    """Review C9 (2026-11-24): off the event loop, only the image's first 256 KB (format and size are in the header),
    remembered per (file, size, date). `bytes` stays the real file size."""
    for ext in book_covers.IMG:
        side = f.with_suffix(ext)
        try:
            st = side.stat()
        except OSError:
            continue
        key = (str(side), st.st_size, int(st.st_mtime))
        hit = _COVER_INFO.get(key)
        if hit is None:
            with open(side, "rb") as fh:
                head = fh.read(min(st.st_size, 256 * 1024, book_covers.MAX_RAW))
            hit = dict(book_covers.cover_info(head))
            if not hit.get("width") and st.st_size > len(head):   # size marker past a big embedded thumbnail
                with open(side, "rb") as fh:
                    hit = dict(book_covers.cover_info(fh.read(book_covers.MAX_RAW)))
            hit["bytes"] = st.st_size
            if len(_COVER_INFO) > 2000:
                _COVER_INFO.clear()
            _COVER_INFO[key] = hit
        return dict(hit)
    return {"kind": "", "width": 0, "height": 0, "orientation": "unknown", "aspect": 0.0, "bytes": 0}


def _cover_cache(kind: str, iid: str, f: Path) -> Path:
    """Where one item's small cover JPEG (and its empty / failure markers) live on the server."""
    st = f.stat()
    return CONFIG_PATH.parent / "books-cache" / "covers2" / f"{iid}-{st.st_size}-{int(st.st_mtime)}.jpg"


@app.post("/v1/library/books/{iid}/cover-fetch", dependencies=[Depends(auth)])
async def library_cover_fetch(request: Request, iid: str) -> Any:  # noqa: ANN401
    """Force an Open Library cover lookup for one book (owner-initiated, ignores the failure cache)."""
    _check(request, "books")
    f = await _find("books", iid)
    cache = await asyncio.to_thread(_cover_cache, "books", iid, f)
    data = await asyncio.to_thread(book_covers.openlibrary_cover, f, cache, True)
    return {"ok": bool(data), "bytes": len(data or b"")}


@app.get("/v1/library/{kind}/{iid}/cover", dependencies=[Depends(auth)])
async def library_cover(request: Request, kind: str, iid: str) -> Any:  # noqa: ANN401
    """A small JPEG cover for one item (404 = none: the app draws a title card). Made once, then cached.

    A book with no cover in its own file / sidecar / first page gets one last try from Open Library. Privacy: that
    sends the book's title (and maybe an author guessed from the file name) to a public service; it never happens for
    movies / music, and a failed lookup is remembered for a day so offline servers do not retry on every grid load.
    """
    _check(request, kind)
    f = await _find(kind, iid)
    # review C3 (2026-11-24): all disk work in a thread (it ran on the event loop), and one build per cover - a grid
    # asking twice for the same missing cover waits for the first build instead of making it again
    key = f"{kind}:{iid}"
    lock = _COVER_LOCKS.setdefault(key, asyncio.Lock())
    try:
        async with lock:
            data = await asyncio.to_thread(_cover_bytes, kind, iid, f)
    finally:
        if not lock.locked():
            _COVER_LOCKS.pop(key, None)
    if not data:
        raise HTTPException(404, "no cover")
    return Response(data, media_type="image/jpeg", headers={"cache-control": "private, max-age=86400"})


_COVER_LOCKS: dict[str, asyncio.Lock] = {}


def _cover_bytes(kind: str, iid: str, f: Path) -> bytes:
    """The cached small cover, made (and cached) first if needed; b"" = this item has none."""
    cache = _cover_cache(kind, iid, f)
    known = cache.is_file()
    if known and kind != "books" and cache.stat().st_size == 0:
        return b""
    if not known or cache.stat().st_size == 0:
        def make() -> bytes | None:
            if kind == "books":
                return book_covers.cover_jpeg(f)
            if kind == "youtube":
                # yt-dlp saves a thumbnail for new videos; for older ones the [11-char id] in the filename
                # gives us the public thumbnail, fetched once and saved beside the video.
                thumb = yt_download.thumbnail_for(f)
                return book_covers.thumb(thumb.read_bytes()) if thumb else None
            c = library.cover_for(f)  # a saved MangaDex cover.jpg lives in the series folder
            if c:
                return book_covers.thumb(c.read_bytes())
            if kind == "music":  # 2026-11-22: the art embedded in the song (Spotify imports carry it)
                art = _embedded_art(f)
                return book_covers.thumb(art) if art else None
            if kind == "manga":  # otherwise use the first page of the chapter as a cover
                return book_covers.cover_jpeg(f)
            return None
        data = make() if not known else b""
        if not data and kind == "books":
            data = book_covers.openlibrary_cover(f, cache, False)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(data or b"")  # an empty file remembers "no cover"
    return cache.read_bytes()


def _embedded_art(f: Path) -> bytes | None:
    """The picture inside an audio file (ID3 APIC / MP4 covr / FLAC picture), via ffmpeg; None if it has none."""
    import subprocess
    try:
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-an", "-frames:v", "1", "-c:v", "mjpeg", "-f", "image2", "pipe:1"],
                           capture_output=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 and len(r.stdout) > 500 else None


async def _owner_item(request: Request, kind: str, iid: str) -> Path:
    if kind not in ml.KINDS:
        raise HTTPException(404, "no such library")
    if request.headers.get("x-profile-session"):
        raise HTTPException(403, "only the owner can change the library")
    return await _find(kind, iid)


@app.post("/v1/library/{kind}/{iid}/rename", dependencies=[Depends(auth)])
async def library_rename(request: Request, kind: str, iid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Give a file a new name (the extension stays). A cover picture with the same name beside it follows."""
    f = await _owner_item(request, kind, iid)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(body.get("name", ""))).strip(" .")[:110]
    if not stem:
        raise HTTPException(400, "type a name")
    dst = f.with_name(stem + f.suffix)
    if dst.exists() and dst != f:
        raise HTTPException(409, "a file with that name is already there")
    def go() -> None:
        for ext in book_covers.IMG:
            side = f.with_suffix(ext)
            if side.is_file() and kind == "books":
                side.rename(dst.with_suffix(ext))
        f.rename(dst)
    await asyncio.to_thread(go)
    await _rescan_after_change(kind)
    root = next(r for r in library.dirs[kind] if r == dst.parent or r in dst.parents)
    return {"name": dst.name, "id": ml.Library.make_id(root, dst.relative_to(root).as_posix())}  # the id follows the path


def _move_file_to_folder(kind: str, f: Path, folder: str) -> dict[str, str]:
    """Move one already-resolved library file into a subfolder (covers follow books).

    The route and the series apply both use this, so path validation and the new id cannot drift.
    Synchronous: callers do the disk work on a worker thread. It never deletes anything.
    """
    root = next(r for r in library.dirs[kind] if r == f.parent or r in f.parents)
    try:
        dest_dir = ml.Library.safe_folder(root, folder)
    except (ValueError, OSError):
        raise HTTPException(400, "bad folder name") from None
    dst = dest_dir / f.name
    if dst.exists() and dst != f:
        raise HTTPException(409, "a file with that name is already in that folder")

    def go() -> None:
        dest_dir.mkdir(parents=True, exist_ok=True)
        for ext in book_covers.IMG:
            side = f.with_suffix(ext)
            if side.is_file() and kind == "books":
                side.rename(dst.with_suffix(ext))
        f.rename(dst)

    go()
    rel = dst.relative_to(root).as_posix()
    return {"id": ml.Library.make_id(root, rel), "folder": rel.rsplit("/", 1)[0] if "/" in rel else ""}


@app.post("/v1/library/{kind}/{iid}/move", dependencies=[Depends(auth)])
async def library_move(request: Request, kind: str, iid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Move a file into a subfolder of its library root (creating it if new) - or back to the root
    with an empty name. `media_library.Library.scan` already reports each item's `folder` from its
    path alone, so this is the one piece "collections" (owner request, 2026-11-10: "add collections
    for puting all the books of the same series in a folder") actually needed: grouping was already
    free, moving files into a folder was not."""
    f = await _owner_item(request, kind, iid)
    moved = await asyncio.to_thread(_move_file_to_folder, kind, f, str(body.get("folder", "")))
    await _rescan_after_change(kind)
    return moved


@app.delete("/v1/library/{kind}/{iid}", dependencies=[Depends(auth)])
async def library_delete(request: Request, kind: str, iid: str) -> Any:  # noqa: ANN401
    """Remove a file from the library. It is moved into a `.trash` folder inside the library folder (hidden from the
    lists), not erased, so a mistake can be undone from the PC."""
    f = await _owner_item(request, kind, iid)
    root = next(r for r in library.dirs[kind] if r == f.parent or r in f.parents)
    await asyncio.to_thread(_to_trash, f, root)
    await _rescan_after_change(kind)
    return {"ok": True}


# -- book metadata editor (F80) ----------------------------------------------------------------
# Stored by item id in book-meta.json. Editing these fields never renames or moves the file: ids are
# sha1(root + relative path), so a rename would change the id and lose the book's reading positions.

@app.get("/v1/library/books/metadata", dependencies=[Depends(auth)])
async def books_metadata_all(request: Request) -> Any:  # noqa: ANN401
    """All saved book metadata, keyed by item id. Read-only, so profile sessions may read it too."""
    _check(request, "books")
    return {"items": await asyncio.to_thread(book_meta.all)}


@app.get("/v1/library/books/{iid}/metadata", dependencies=[Depends(auth)])
async def books_metadata_get(request: Request, iid: str) -> Any:  # noqa: ANN401
    """One book's metadata: saved values, with a folder-based guess only where nothing is saved yet."""
    f = await _owner_item(request, "books", iid)  # rejects profile sessions and ids that are no longer in the library
    rows = await asyncio.to_thread(library.scan, "books", False)
    item = next((r for r in rows if r.get("id") == iid), {})
    stored = book_meta.get(iid)
    guess = book_meta.derived(f, item)  # display fallback only - never written to book-meta.json
    merged = {k: (stored[k] if stored.get(k) not in ("", None) else guess.get(k, "")) for k in book_meta.FIELDS}
    return {"id": iid, "title": merged["title"], "folder": item.get("folder", ""),
            "author": merged["author"], "series": merged["series"], "number": merged["number"]}


def _save_book_meta(iid: str, patch: dict[str, Any]) -> dict[str, Any]:
    """The one place that writes book-meta.json for both the editor and the series apply."""
    return book_meta.save(iid, patch)


@app.post("/v1/library/books/{iid}/metadata", dependencies=[Depends(auth)])
async def books_metadata_save(request: Request, iid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Save {title, author, series, number}. Owner only (`_owner_item` rejects profile sessions).

    Deliberately does not rename/move the file: moving it would change the path-derived id and break
    the ID-stable contract used by reading state, covers and playlists.
    """
    await _owner_item(request, "books", iid)
    return await asyncio.to_thread(_save_book_meta, iid, body or {})


# -- reusable book-series check and safe apply (Task 8A) ---------------------------------------
# book_series_check only reports: it never writes a file, deletes a book or acts on a duplicate
# suggestion. The apply route below reuses the same move/metadata helpers as the phone's routes.
_SERIES_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}\Z")
_SERIES_MAX_IDS = 1000


def _series_folder(proposed: dict[str, Any]) -> str:
    """Flat series folder for a proposed row (`Library.safe_folder` does the path safety check)."""
    return str(proposed.get("series") or "").strip()[:80]


def _state_snapshot(state_file: Path, iid: str) -> dict[str, Any]:
    """Copy this book's pos/marks before its id can change. Broken/missing state is just empty."""
    try:
        state = _state_load(state_file)
    except (OSError, ValueError):
        return {}
    out: dict[str, Any] = {}
    for key in ("pos", "marks"):
        bag = state.get(key)
        if isinstance(bag, dict) and iid in bag:
            out[key] = json.loads(json.dumps(bag[iid]))  # a deep copy, callers may edit it
    return out


def _state_rekey(state_file: Path, old_id: str, new_id: str, snap: dict[str, Any]) -> None:
    """Move a book's reading place to its new id; a place already stored for new_id always wins."""
    if old_id == new_id or not snap:
        return

    def change(state: dict[str, Any]) -> bool:
        changed = False
        for key in ("pos", "marks"):
            bag = state.get(key)
            if key in snap and isinstance(bag, dict) and old_id in bag:
                bag.setdefault(new_id, bag.pop(old_id))
                changed = True
        return changed
    _state_change(state_file, change)


def _audio_hint_has(iid: str) -> bool:
    """A live 'want audio' hint is a link too: its release may still be downloading."""
    try:
        hints = jsonfile.load(audio_match.HINT_FILE, {})
    except (OSError, ValueError):
        return False
    return isinstance(hints, dict) and (iid in hints or any(
        isinstance(v, dict) and str(v.get("book") or "") == iid for v in hints.values()))


@app.post("/v1/library/books/series-check", dependencies=[Depends(auth)])
async def books_series_check(request: Request, body: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
    """Full report of every book's current vs proposed title/author/series/number, plus duplicates
    and missing volumes. Read-only: `dry` is accepted for callers following the handoff, but this
    route never writes. `refresh=1` forces a fresh library scan. Scan/OPF reads are off the loop.
    """
    _check(request, "books")
    body = _only_keys(body or {}, {"dry", "refresh"})
    report = await asyncio.to_thread(book_series_check.collect, lib=library, refresh=bool(body.get("refresh", False)))
    report.setdefault("summary", book_series_check.summary(report))
    return report


@app.post("/v1/library/books/series-check/apply", dependencies=[Depends(auth)])
async def books_series_check_apply(request: Request, body: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
    """Apply proposed series metadata/folders to the rows that HAVE a proposed series.

    Owner only. `only_ids` narrows the batch; `dry` previews it. Nothing is deleted and duplicate
    suggestions are only carried through in the report. A move changes the id, so metadata is saved
    under the NEW id and the reading place / audio hint are carried over with it.
    """
    _check(request, "books")
    if request.headers.get("x-profile-session"):
        raise HTTPException(403, "only the owner can apply series fixes")
    body = _only_keys(body or {}, {"only_ids", "dry"})
    dry = bool(body.get("dry", False))
    only_ids: set[str] | None = None
    if body.get("only_ids") is not None:
        ids = body["only_ids"]
        if (not isinstance(ids, list) or len(ids) > _SERIES_MAX_IDS or
                any(not isinstance(x, str) or not _SERIES_ID_RE.fullmatch(x) for x in ids)):
            raise HTTPException(400, f"only_ids must be a list of at most {_SERIES_MAX_IDS} book ids")
        only_ids = set(ids)

    report = await asyncio.to_thread(book_series_check.collect, lib=library, refresh=False)
    state_file = _state_file(request)
    rows_out: list[dict[str, Any]] = []
    applied = failed = skipped = 0
    moved = False
    for row in report.get("rows") or []:
        iid = str(row.get("id") or "")
        if only_ids is not None and iid not in only_ids:
            continue
        current = row.get("current") or {}
        proposed = row.get("proposed") or {}
        folder = _series_folder(proposed)
        if not folder:  # no proposed series: leave the book exactly as it is
            skipped += 1
            continue
        before = {"id": iid, **{k: current.get(k, "") for k in book_meta.FIELDS},
                  "folder": str(row.get("folder") or "")}
        preview = {"id": iid, **{k: proposed.get(k, before[k]) for k in book_meta.FIELDS},
                   "folder": folder}
        if dry:
            rows_out.append({"id": iid, "ok": True, "before": before, "after": preview})
            continue
        try:
            snap = await asyncio.to_thread(_state_snapshot, state_file, iid)
            wanted = int(row.get("audio_size") or 0) > 0 or await asyncio.to_thread(_audio_hint_has, iid)
            f = await _find("books", iid)
            dest = await asyncio.to_thread(_move_file_to_folder, "books", f, folder)
            new_id = str(dest["id"])
            saved = await asyncio.to_thread(_save_book_meta, new_id, proposed)  # id follows the path
            await asyncio.to_thread(_state_rekey, state_file, iid, new_id, snap)
            after = {"id": new_id, **{k: saved.get(k, "") for k in book_meta.FIELDS},
                     "folder": dest["folder"]}
            if wanted and after["title"] and (new_id != iid or after["title"] != before["title"]):
                await asyncio.to_thread(audio_match.remember, new_id, after["title"])
            result = {"id": iid, "ok": True, "before": before, "after": after}
            if new_id != iid:
                result["new_id"] = new_id
            rows_out.append(result)
            applied += 1
            moved = True
        except Exception as e:  # noqa: BLE001 - one bad book must not stop the batch
            failed += 1
            rows_out.append({"id": iid, "ok": False, "before": before, "after": dict(before),
                             "error": audio_missing._safe_error(e)})
    if moved:
        await _rescan_after_change("books", wait=False)  # one invalidation for the whole batch

    summary = dict(report.get("summary") or {})
    summary.update({"eligible": len(rows_out), "skipped_no_series": skipped,
                    "applied": 0 if dry else applied, "failed": 0 if dry else failed,
                    "previewed": len(rows_out) if dry else 0, "dry": dry})
    return {"rows": rows_out, "duplicates": report.get("duplicates") or [],
            "missing": report.get("missing") or [], "summary": summary, "dry": dry}


# -- local music analysis (F82) ---------------------------------------------------------------
_ANALYZE_JOBS: dict[str, dict[str, Any]] = {}
_ANALYZE_LOCK = threading.Lock()
MAX_ANALYZE_JOBS = 20


def _analyze_worker(jid: str, ids: list[str]) -> None:
    """One thread per batch: ffmpeg + numpy work off the event loop, like the other job stores here."""
    job = _ANALYZE_JOBS.get(jid)
    if job is None:
        return
    try:
        rows = library.scan("music", False)
        mtimes = {str(r.get("id")): r.get("mtime", 0) for r in rows}
        for iid in ids:
            try:
                f = library.find("music", iid)
                result = ({"error": "not in the library any more"} if f is None else
                          music_analysis.analyze_path(f, iid, mtimes.get(iid, 0)))
            except Exception as e:  # noqa: BLE001 - one bad file must not stop the batch
                result = {"error": str(e)}
            with _ANALYZE_LOCK:
                job["results"][iid] = result
                if "error" not in result:
                    job["ok"] += 1
                job["done"] += 1
    except Exception as e:  # noqa: BLE001 - finish with an error instead of leaving the job stuck
        with _ANALYZE_LOCK:
            job["error"] = str(e)
            job["done"] = job["total"]


@app.post("/v1/library/music/analyze", dependencies=[Depends(auth)])
async def music_analyze_start(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Start a background analysis of up to 500 music ids; poll the returned job id for results."""
    _check(request, "music")
    if request.headers.get("x-profile-session"):
        raise HTTPException(403, "only the owner can analyse music")
    ids = (body or {}).get("ids")
    if not isinstance(ids, list) or not ids or len(ids) > 500:
        raise HTTPException(400, "send between 1 and 500 music ids")
    clean = list(dict.fromkeys(str(x) for x in ids
                               if isinstance(x, str) and re.fullmatch(r"[0-9a-f]{16}", str(x))))
    if not clean:
        raise HTTPException(400, "no valid music ids")
    jid = uuid.uuid4().hex[:12]
    job: dict[str, Any] = {"id": jid, "done": 0, "total": len(clean), "ok": 0, "results": {}, "error": ""}
    with _ANALYZE_LOCK:
        _ANALYZE_JOBS[jid] = job
        while len(_ANALYZE_JOBS) > MAX_ANALYZE_JOBS:  # insertion order: forget the oldest job
            _ANALYZE_JOBS.pop(next(iter(_ANALYZE_JOBS)))
    threading.Thread(target=_analyze_worker, args=(jid, clean), name=f"music-analyze-{jid}", daemon=True).start()
    return {"job": jid}


@app.get("/v1/library/music/analyze/{jid}", dependencies=[Depends(auth)])
async def music_analyze_job(request: Request, jid: str) -> Any:  # noqa: ANN401
    """Progress and results of one analysis job: {id, done, total, ok, results, error}."""
    _check(request, "music")
    with _ANALYZE_LOCK:
        job = dict(_ANALYZE_JOBS[jid]) if jid in _ANALYZE_JOBS else None
    if job is None:
        raise HTTPException(404, "no such analysis job")
    job["results"] = dict(job["results"])
    return job


@app.get("/v1/library/music/analysis", dependencies=[Depends(auth)])
async def music_analysis_all(request: Request) -> Any:  # noqa: ANN401
    """Every cached analysis, keyed by `iid|mtime`, so the phone can shuffle without re-decoding."""
    _check(request, "music")
    return {"items": await asyncio.to_thread(music_analysis.all_cached)}


# -- verification hash (F90 support) ----------------------------------------------------------
@app.get("/v1/library/{kind}/{iid}/hash", dependencies=[Depends(auth)])
async def library_hash(request: Request, kind: str, iid: str) -> Any:  # noqa: ANN401
    """SHA-256 and byte count of one file, read in 1 MB chunks (never loaded whole into RAM), so a
    phone can check a downloaded trip-pack item. Hashing scans the entire file, so this may be slow
    on huge files; a 200 response after a long read is expected and acceptable.
    """
    _check(request, kind)
    f = await _find(kind, iid)

    def go() -> dict[str, Any]:
        h = hashlib.sha256()
        size = 0
        with open(f, "rb") as fh:
            while chunk := fh.read(1024 * 1024):
                h.update(chunk)
                size += len(chunk)
        return {"sha256": h.hexdigest(), "size": size}

    return await asyncio.to_thread(go)


# -- playlists (F83 support) ------------------------------------------------------------------
PLAYLISTS = CONFIG_PATH.parent / "playlists.json"
_PLAYLIST_LOCK = threading.Lock()
_PLAYLIST_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._'-]{0,59}\Z")


def _pl_prefix(request: Request) -> str:
    """Per-account playlists (2026-11-22): an account keeps its own under "@name/"; devices keep the owner's."""
    if request.headers.get("x-profile-session"):
        return "@" + profile_session(request) + "/"
    return ""


def _playlists_load() -> dict[str, Any]:
    data = jsonfile.load(PLAYLISTS, {})
    return data if isinstance(data, dict) else {}


@app.post("/v1/playlists", dependencies=[Depends(auth)])
async def playlist_save(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Save a named list of library item ids made on the phone (each account has its own playlists)."""
    if request.headers.get("x-profile-session"):
        _check(request, "music")
    body = body or {}
    name = str(body.get("name") or "").strip()
    if not _PLAYLIST_NAME.fullmatch(name):
        raise HTTPException(400, "name must be 1..60 letters, numbers, spaces, . _ - or '")
    ids = body.get("ids")
    if not isinstance(ids, list) or len(ids) > 2000:
        raise HTTPException(400, "send at most 2000 ids")
    clean: list[str] = []
    for value in ids:
        if not isinstance(value, str):
            raise HTTPException(400, "ids must be strings")
        clean.append(value[:64])
    key = _pl_prefix(request) + name

    def go() -> None:
        with _PLAYLIST_LOCK:
            data = _playlists_load()
            old = data.get(key)   # an imported playlist also has a cover: editing its songs must not drop it
            data[key] = {**(old if isinstance(old, dict) else {}), "ids": clean, "at": int(time.time() * 1000)}
            jsonfile.save(PLAYLISTS, data)
    await asyncio.to_thread(go)
    return {"ok": True, "name": name, "count": len(clean)}


@app.get("/v1/playlists", dependencies=[Depends(auth)])
async def playlists_list(request: Request) -> Any:  # noqa: ANN401
    """Names, sizes and save times of all playlists (any authed device may read)."""
    data = await asyncio.to_thread(_playlists_load)
    pre = _pl_prefix(request)
    items = [{"name": str(k)[len(pre):], "count": len(v.get("ids") or []), "at": v.get("at")}
             for k, v in data.items() if isinstance(v, dict) and str(k).startswith(pre) and "/" not in str(k)[len(pre):]
             and (pre or not str(k).startswith("@"))]
    items.sort(key=lambda r: r["name"].lower())
    return {"items": items}


@app.get("/v1/playlists/{name}", dependencies=[Depends(auth)])
async def playlist_get(request: Request, name: str) -> Any:  # noqa: ANN401
    """The ids of one playlist. A name with path characters cannot match the store's safe names."""
    if not _PLAYLIST_NAME.fullmatch(name):
        raise HTTPException(404, "no such playlist")
    data = await asyncio.to_thread(_playlists_load)
    row = data.get(_pl_prefix(request) + name)
    if not isinstance(row, dict):
        raise HTTPException(404, "no such playlist")
    ids = row.get("ids")
    return {"name": name, "ids": [str(i) for i in ids[:2000]] if isinstance(ids, list) else []}
