"""Manga auto-follower: search, follow, download chapters into the Books library, check for new chapters.
Manager devices only. New chapters appear on the Manga page; no phone alert is raised (see manga.alerts).
"""

from __future__ import annotations

import asyncio
import secrets
import threading
import time
from typing import Any

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import Response

import manga
from host_monitor import hub
from server_app import app, manager_auth
from server_config import CONFIG_PATH


def _bad(e: Exception) -> HTTPException:
    return HTTPException(400, str(e))


_IMPORT_LOCK = threading.Lock()
_IMPORT_JOBS: dict[str, dict[str, Any]] = {}


@app.get("/v1/manga", dependencies=[Depends(manager_auth)])
async def manga_state() -> Any:  # noqa: ANN401
    def work() -> dict[str, Any]:
        return {"settings": manga.settings(), "following": manga.following(), "recent": manga.recent(),
                "directory": str(manga.directory()), "downloads": manga.download_progress(),
                "pace": manga.pace(), "sources_down": manga.sources_down()}
    return await asyncio.to_thread(work)


@app.get("/v1/manga/library", dependencies=[Depends(manager_auth)])
async def manga_library(iid: str = "") -> Any:  # noqa: ANN401
    """Every downloaded series, one tile per book with its chapters - including ones no longer followed.

    Review MEDIA-01: `?iid=` returns only the series that holds that chapter (the reader's need), from the
    same cached shelf, so opening a chapter no longer ships the whole library to the phone."""
    view = await asyncio.to_thread(manga.downloaded)
    if not iid:
        return view
    rows = [s for s in (view.get("series") or [])
            if any(str(c.get("iid") or "") == iid for c in (s.get("items") or []))]
    return {**{k: v for k, v in view.items() if k != "series"}, "series": rows}


@app.get("/v1/manga/search", dependencies=[Depends(manager_auth)])
async def manga_search(q: str = "", limit: int = 20, mangadex: int = 1, extra: int = 1) -> Any:  # noqa: ANN401
    """mangadex=0: the phone already searched MangaDex itself and only wants the other catalogs (2026-12-06)."""
    try:
        return {"results": await asyncio.to_thread(manga.search, q, limit, bool(mangadex), bool(extra))}
    except manga.MangaError as e:
        raise _bad(e) from None


@app.get("/v1/manga/sources", dependencies=[Depends(manager_auth)])
async def manga_sources_for(title: str = "") -> Any:  # noqa: ANN401
    """2026-12-06: every site that has this series, its chapter count and newest chapter; `best` = the newest."""
    return await asyncio.to_thread(manga.sources_for, title)


@app.get("/v1/manga/recommend", dependencies=[Depends(manager_auth)])
async def manga_recommend(limit: int = 12, titles: list[str] = Query(default=[])) -> Any:  # noqa: ANN401
    """New series picked from the tags of the ones the owner follows and has been reading."""
    return {"items": await asyncio.to_thread(manga.recommend, limit, titles)}


@app.get("/v1/manga/likes", dependencies=[Depends(manager_auth)])
async def manga_likes() -> Any:  # noqa: ANN401
    """Saved liked / want-to-read series. Stored on the server; nothing is downloaded or followed."""
    return {"items": await asyncio.to_thread(manga.likes)}


@app.post("/v1/manga/likes", dependencies=[Depends(manager_auth)])
async def manga_like_add(body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        return {"saved": await asyncio.to_thread(manga.like_add, body)}
    except manga.MangaError as e:
        raise _bad(e) from None


@app.post("/v1/manga/likes/status", dependencies=[Depends(manager_auth)])
async def manga_like_status(body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        return {"saved": await asyncio.to_thread(
            manga.like_status, str(body.get("key") or ""), str(body.get("status") or ""))}
    except manga.MangaError as e:
        raise _bad(e) from None


@app.post("/v1/manga/likes/remove", dependencies=[Depends(manager_auth)])
async def manga_like_remove(body: dict[str, Any]) -> Any:  # noqa: ANN401
    return await asyncio.to_thread(manga.like_remove, str(body.get("key") or ""))


@app.get("/v1/manga/{mid}/details", dependencies=[Depends(manager_auth)])
async def manga_details(mid: str) -> Any:  # noqa: ANN401
    """Chapter count, description, rating, tags, author and cover for a searched or followed series."""
    try:
        return await asyncio.to_thread(manga.details, mid)
    except manga.MangaError as e:
        raise _bad(e) from None


@app.get("/v1/manga/{mid}/chapters", dependencies=[Depends(manager_auth)])
async def manga_chapters(mid: str, limit: int = 0, offset: int = 0) -> Any:  # noqa: ANN401
    # Owner report 2026-11-27: a cold MangaDex feed held this request for 10 s and the phone called it a
    # lost connection. Saved chapters are returned immediately; the online list fills for the next open.
    try:
        return await asyncio.to_thread(manga.chapters_view, mid, limit, offset)
    except manga.MangaError as e:
        raise _bad(e) from None


@app.post("/v1/manga/import", dependencies=[Depends(manager_auth)])
async def manga_import(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Start following a list of MangaDex series. Body: {items:[title|url|uuid, ...]} or {text:"one per line"}."""
    raw = body.get("items")
    if not isinstance(raw, list):
        raw = str(body.get("text") or "").splitlines()
    entries = [str(x).strip() for x in raw if str(x).strip()][:100]
    if not entries:
        raise HTTPException(400, "paste at least one MangaDex title, link or UUID")
    jid = secrets.token_hex(6)
    job = {"id": jid, "done": False, "total": len(entries), "index": 0, "imported": [], "failed": [], "error": "",
           "_t0": time.time()}
    with _IMPORT_LOCK:
        for old in [k for k, j in _IMPORT_JOBS.items() if j["done"] and time.time() - j["_t0"] > 3600]:
            del _IMPORT_JOBS[old]
        _IMPORT_JOBS[jid] = job

    def work() -> None:
        try:
            out = manga.import_list(entries)
            with _IMPORT_LOCK:
                job.update({"imported": out["imported"], "failed": out["failed"], "total": out["total"],
                            "index": len(entries), "done": True})
        except Exception as e:  # noqa: BLE001
            with _IMPORT_LOCK:
                job.update({"error": str(e)[:200], "done": True})

    threading.Thread(target=work, name=f"manga-import-{jid}", daemon=True).start()
    return {"job": jid, "count": len(entries)}


@app.get("/v1/manga/import/{jid}", dependencies=[Depends(manager_auth)])
async def manga_import_poll(jid: str) -> Any:  # noqa: ANN401
    with _IMPORT_LOCK:
        job = _IMPORT_JOBS.get(jid)
        if job is None:
            raise HTTPException(404, "no such manga import")
        view = dict(job)
    t0 = float(view.pop("_t0", time.time()))
    view["ms"] = max(0, int((time.time() - t0) * 1000))
    return view


@app.get("/v1/manga/check/{jid}", dependencies=[Depends(manager_auth)])
async def manga_check_status(jid: str) -> Any:  # noqa: ANN401
    """Poll a background check. Cheap: it never touches MangaDex or the library index."""
    job = manga.check_status(jid)
    if job is None:
        raise HTTPException(404, "no such manga check")
    return job


@app.post("/v1/manga/follow", dependencies=[Depends(manager_auth)])
async def manga_follow(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        out = await asyncio.to_thread(manga.follow, str(body.get("id") or ""),
                                      str(body.get("title") or ""), str(body.get("cover") or ""))
    except manga.MangaError as e:
        raise _bad(e) from None
    await hub.bump(True)
    return {"following": out}


@app.post("/v1/manga/status", dependencies=[Depends(manager_auth)])
async def manga_status(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Tag a followed series Reading (new-chapter notifications) or To read (quiet)."""
    try:
        out = await asyncio.to_thread(manga.set_status, str(body.get("id") or ""),
                                      str(body.get("status") or ""))
    except manga.MangaError as e:
        raise _bad(e) from None
    return {"following": out}


@app.post("/v1/manga/status/migrate", dependencies=[Depends(manager_auth)])
async def manga_status_migrate(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """One-shot smart migration: {mid: status, ...}. Writes manga.json once, not once per series."""
    updates = {str(k): str(v) for k, v in body.items()}
    return await asyncio.to_thread(manga.set_status_many, updates)


@app.post("/v1/manga/unfollow", dependencies=[Depends(manager_auth)])
async def manga_unfollow(body: dict[str, Any]) -> Any:  # noqa: ANN401
    return await asyncio.to_thread(manga.unfollow, str(body.get("id") or ""))


@app.post("/v1/manga/remove", dependencies=[Depends(manager_auth)])
async def manga_remove(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Remove a series and (by default) delete its saved chapters and cover from Books/Manga."""
    out = await asyncio.to_thread(manga.remove, str(body.get("id") or ""), bool(body.get("delete_files", True)))
    await hub.bump(True)
    return out


@app.get("/v1/manga/{mid}/cover", dependencies=[Depends(manager_auth)])
async def manga_cover(mid: str) -> Any:  # noqa: ANN401
    """Saved artwork under Books/Manga/<series>, or MangaDex's own cover for a series not downloaded yet.

    Either way the phone only asks this server; MangaDex is never contacted from the app.
    """
    data = await asyncio.to_thread(manga.cover_bytes, mid)
    if not data:
        raise HTTPException(404, "no cover saved for that series")
    return Response(content=data, media_type="image/jpeg")


@app.post("/v1/manga/{mid}/download", dependencies=[Depends(manager_auth)])
async def manga_download(mid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    # Owner 2026-11-29: the phone's language rides with the chapter row. Normalise it here and let
    # manga.download() verify against MangaDex when an older client sends none; never save another language.
    lang = str(body.get("lang") or "").strip().lower()
    if lang and lang != "en":
        raise HTTPException(400, "Manga downloads are English-only")
    chapter = {"id": str(body.get("id") or ""), "chapter": str(body.get("chapter") or ""),
               "title": str(body.get("title") or ""), "lang": lang}
    if not chapter["id"]:
        raise HTTPException(400, "pick a chapter first")
    try:
        out = await asyncio.to_thread(manga.download, mid, chapter, True, lang)
    except (manga.MangaError, OSError) as e:
        raise _bad(e) from None
    return {"saved": out}


@app.post("/v1/manga/backfill", dependencies=[Depends(manager_auth)])
async def manga_backfill_all() -> Any:  # noqa: ANN401
    """Every missing chapter of every followed series (a couple of series at once; stops when the disk gets low)."""
    return await asyncio.to_thread(manga.start_backfill_all)


@app.get("/v1/manga/backfill", dependencies=[Depends(manager_auth)])
async def manga_backfill_status() -> Any:  # noqa: ANN401
    return manga.backfill_status()


@app.get("/v1/manga/catchup", dependencies=[Depends(manager_auth)])
async def manga_catchup_status() -> Any:  # noqa: ANN401
    """Progress of the automatic all-chapters catch-up; additive, manager-only, never scans the disk."""
    return manga.catchup_status()


@app.post("/v1/manga/{mid}/download-all", dependencies=[Depends(manager_auth)])
async def manga_download_all(mid: str) -> Any:  # noqa: ANN401
    """Get every chapter for one series. Manual only: a periodic check must not backfill the whole shelf."""
    try:
        return await asyncio.to_thread(manga.start_download_all, mid)
    except manga.MangaError as e:
        raise _bad(e) from None


@app.post("/v1/manga/dates/fill", dependencies=[Depends(manager_auth)])
async def manga_dates_fill() -> Any:  # noqa: ANN401
    """Learn the release date of every saved chapter (runs in the background; poll with the same route)."""
    return await asyncio.to_thread(manga.fill_release_dates)


@app.get("/v1/manga/gaps", dependencies=[Depends(manager_auth)])
async def manga_gaps() -> Any:  # noqa: ANN401
    """C4: saved series with missing / doubled / unnumbered chapters."""
    import series_gaps
    view = await asyncio.to_thread(manga.downloaded)
    return {"series": series_gaps.report(view.get("series") or [])}


@app.post("/v1/manga/check", dependencies=[Depends(manager_auth)])
async def manga_check_all() -> Any:  # noqa: ANN401
    """Start a background check of every followed series. The phone polls /v1/manga/check/{job}."""
    return await asyncio.to_thread(manga.start_check, "")


@app.post("/v1/manga/{mid}/check", dependencies=[Depends(manager_auth)])
async def manga_check(mid: str) -> Any:  # noqa: ANN401
    """Start a background check of one series; repeated taps join the same job."""
    return await asyncio.to_thread(manga.start_check, mid)


@app.get("/v1/manga/settings", dependencies=[Depends(manager_auth)])
async def manga_settings() -> Any:  # noqa: ANN401
    return manga.settings()


@app.post("/v1/manga/settings", dependencies=[Depends(manager_auth)])
async def manga_settings_save(body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(manga.save_settings, body)
    except (manga.MangaError, ValueError) as e:
        raise _bad(e) from None


@app.post("/v1/manga/{mid}/language", dependencies=[Depends(manager_auth)])
async def manga_language(mid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{lang}: get the whole series in that language (its own folder, every chapter, in the background)."""
    try:
        return await asyncio.to_thread(manga.set_language, mid, str((body or {}).get("lang") or ""))
    except manga.MangaError as e:
        raise HTTPException(400, str(e)) from None


# 2026-11-29 (owner): replace chapters saved before the English-only rule. A dry run (the default) only
# reports; a real run moves old CBZs into Books/Manga/.trash after a verified English download.
@app.post("/v1/manga/language/migrate", dependencies=[Depends(manager_auth)])
async def manga_language_migrate(body: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
    dry = bool((body or {}).get("dry", True))
    return await asyncio.to_thread(manga.start_language_migration, dry)


@app.get("/v1/manga/language/status", dependencies=[Depends(manager_auth)])
async def manga_language_migrate_status() -> Any:  # noqa: ANN401
    """Progress of the current (or last) language migration; safe to poll from the phone."""
    return manga.language_migration_status()


@app.get("/v1/manga/language/status/{jid}", dependencies=[Depends(manager_auth)])
async def manga_language_migrate_job(jid: str) -> Any:  # noqa: ANN401
    view = manga.language_migration_status(jid)
    if not view:
        raise HTTPException(404, "no such language migration")
    return view


@app.get("/v1/manga/language/migrate/{jid}", dependencies=[Depends(manager_auth)])
async def manga_language_migrate_job_alias(jid: str) -> Any:  # noqa: ANN401
    """Same job view as /status/{jid}, for clients that poll the start route's path."""
    view = manga.language_migration_status(jid)
    if not view:
        raise HTTPException(404, "no such language migration")
    return view


# 2026-11-22: a one-time request file (made by an admin on the server) starts the all-series backfill at start-up
_ONCE = CONFIG_PATH.parent / "manga-backfill.once"
if _ONCE.exists():
    _ONCE.unlink(missing_ok=True)
    manga.start_backfill_all()

# 2026-11-23 (owner): full-quality re-download of low-resolution chapters + removal of external-only chapters
_MAINT_ONCE = _ONCE.parent / "manga-maintenance.once"
if _MAINT_ONCE.exists():
    _MAINT_ONCE.unlink(missing_ok=True)
    manga.start_maintenance()


@app.get("/v1/manga/maintenance", dependencies=[Depends(manager_auth)])
async def manga_maintenance_status() -> Any:  # noqa: ANN401
    return manga.maintenance_status()


@app.post("/v1/manga/maintenance", dependencies=[Depends(manager_auth)])
async def manga_maintenance_start() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(manga.start_maintenance)
