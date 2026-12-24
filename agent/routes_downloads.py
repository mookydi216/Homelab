"""Finished torrents filed into the library (download_sorter.py), every 2 minutes in the background. Manager devices only.

  GET  /v1/downloads                         {enabled, items: [{hash, name, t, category, kind, state, why?, dest?, files?: [{from, to, how}]}]}
                                             state: sorted | unsure | error | in_library;  how: linked | copied | exists
  GET  /v1/downloads/settings                {enabled, path_map, categories_ok}
  POST /v1/downloads/settings {enabled}      auto-sort on / off
  POST /v1/downloads/run                     look at qBittorrent now -> {new: [records]}
  POST /v1/downloads/{hash}/sort {kind: movie|music|book, title?, year?, artist?, album?, author?}
                                             file it as that (an alert's one-tap button) -> the record
  POST /v1/downloads/{hash}/ignore           drop its "couldn't sort" alert, leave it in Downloads
  POST /v1/downloads/setup                   point the movies / music / books categories at Downloads/torrents/<category>
                                             (so the library only gets the cleanly named links) -> {categories}
Alerts: id "sort:<hash12>", x "Couldn't sort “name”: why", actions: [{label, method, path, body}] (sort as movie / music /
book, leave it).
"""

from __future__ import annotations

import asyncio
import os
import random
import sys
import threading

import background
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException

import download_sorter
from server_app import ALERT_SOURCES, CFG, CONFIG_PATH, app, library, manager_auth
from smart import integrations

_cfg = CFG.get("downloads") or {}
PATH_MAP = {"/downloads": "~/Downloads/torrents", "/movies": "~/Movies", "/music": "~/Music", "/books": "~/Books", **(_cfg.get("path_map") or {})}
EVERY = float(_cfg.get("check_minutes", 2)) * 60


def _lib() -> dict[str, Path]:
    pick = lambda k: (library.dirs.get(k) or [None])[0]  # noqa: E731
    # 2026-11-26: season packs go to Videos/TV Shows until a TV library is configured.
    series = _cfg.get("series_dir") or pick("tv") or str(Path.home() / "Videos" / "TV Shows")
    games = _cfg.get("games_dir") or str(Path.home() / "Games" / "PC")   # 2026-12-17: PC games
    return {"movie": pick("movies"), "music": pick("music"), "book": pick("books"), "series": Path(series), "game": Path(games)}


sorter = download_sorter.Sorter(CONFIG_PATH.parent / "downloads-sorted.json", _lib, PATH_MAP)
if "auto_sort" in _cfg and not _cfg["auto_sort"]:
    sorter.data["enabled"] = False
ALERT_SOURCES.append(sorter.alerts)
_busy = threading.Lock()

# DL-09: qBittorrent's category list is read on every settings open. Keep a short-lived copy and refresh
# it after Setup writes categories; the response shape and manager auth are unchanged.
_CAT_LOCK = threading.Lock()
_CAT_TTL = 30.0
_CAT_CACHE: tuple[float, dict[str, Any]] = (0.0, {})


def _categories(force: bool = False) -> dict[str, Any]:
    global _CAT_CACHE
    now = time.monotonic()
    with _CAT_LOCK:
        at, data = _CAT_CACHE
        if not force and data and now - at < _CAT_TTL:
            return {k: dict(v) if isinstance(v, dict) else v for k, v in data.items()}
        data = dict(_qbit().categories() or {})
        _CAT_CACHE = (now, data)
        return {k: dict(v) if isinstance(v, dict) else v for k, v in data.items()}


def _find_torrent(q: Any, h: str) -> dict[str, Any] | None:  # noqa: ANN401
    """Ask qBittorrent for one hash; only fall back to a full scan for clients that cannot filter."""
    try:
        rows = q.torrents(hashes=h)
    except TypeError:
        rows = q.torrents()
    return next((x for x in rows if str(x.get("hash", "")).lower() == h), None)


def _held_off() -> bool:
    """2026-12-17: the download apps are stopped on purpose (.no-autostart) - a timeout then is expected, not news."""
    try:
        import routes_net
        return "qbittorrent" in routes_net._apps_stopped()
    except Exception:  # noqa: BLE001
        return False


def _qbit() -> Any:  # noqa: ANN401
    import routes_torrents
    return routes_torrents.client()


def _jellyfin_refresh(_: list[dict[str, Any]]) -> None:
    c = integrations.get("jellyfin")
    if c:
        try:
            import jellyfin
            jellyfin.Jellyfin(c["url"], c.get("api_key", "")).scan()
        except Exception as e:  # noqa: BLE001
            print(f"downloads: Jellyfin refresh failed: {e}", file=sys.stderr)


def run_now() -> list[dict[str, Any]]:
    if not integrations.get("qbittorrent"):
        return []
    with _busy:
        return sorter.run_once(_qbit(), _jellyfin_refresh)


def _loop() -> None:
    # DL-12: jitter keeps restarts from polling in lockstep; failures back off instead of hammering qBittorrent.
    time.sleep(60 + random.uniform(0, 10))
    failures = 0
    while True:
        ok = not sorter.enabled
        if sorter.enabled:
            try:
                run_now()
                ok = True
            except Exception as e:  # noqa: BLE001 - qBittorrent down: try again next time
                if not _held_off():
                    print(f"downloads: {e}", file=sys.stderr)
        failures = 0 if ok else min(8, failures + 1)
        base = EVERY if ok else min(EVERY * 16, EVERY * (2 ** failures))
        time.sleep(base * random.uniform(0.85, 1.15))


if os.environ.get("HOMELAB_FILES_INDEX", "1") != "0":  # (tests switch background work off)
    background.start(_loop, "download-sorter")  # review START-04: starts after the server listens


async def _call(fn: Any, *a: Any) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(fn, *a)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        from integrations import short_error
        raise HTTPException(502, "qBittorrent: " + short_error(e)) from None


@app.get("/v1/downloads", dependencies=[Depends(manager_auth)])
async def downloads_list(limit: int = 100) -> Any:  # noqa: ANN401
    return {"enabled": sorter.enabled, "items": sorter.items()[: max(1, min(limit, 500))]}


def _categories_ok() -> bool | None:
    try:
        cats = _categories()
    except Exception:  # noqa: BLE001
        return None
    return all(not str((cats.get(c) or {}).get("save_path", "")).rstrip("/") in ("/movies", "/music", "/books") for c in cats)


@app.get("/v1/downloads/settings", dependencies=[Depends(manager_auth)])
async def downloads_settings() -> Any:  # noqa: ANN401
    return {"enabled": sorter.enabled, "path_map": PATH_MAP, "categories_ok": await asyncio.to_thread(_categories_ok)}


@app.post("/v1/downloads/settings", dependencies=[Depends(manager_auth)])
async def downloads_settings_set(body: dict[str, Any]) -> Any:  # noqa: ANN401
    if "enabled" in body:
        def change() -> None:
            with _busy:
                sorter.set_enabled(bool(body["enabled"]))
        await asyncio.to_thread(change)
    return {"enabled": sorter.enabled}


@app.post("/v1/downloads/run", dependencies=[Depends(manager_auth)])
async def downloads_run() -> Any:  # noqa: ANN401
    return {"new": await _call(run_now)}


@app.post("/v1/downloads/setup", dependencies=[Depends(manager_auth)])
async def downloads_setup() -> Any:  # noqa: ANN401
    def work() -> dict[str, Any]:
        q = _qbit()
        for name, path in {"movies": "/downloads/movies", "music": "/downloads/music", "books": "/downloads/books"}.items():
            q.save_category(name, path)
        return _categories(force=True)   # one categories() call after the writes; refresh the settings cache
    return {"categories": await _call(work)}


@app.post("/v1/downloads/{h}/sort", dependencies=[Depends(manager_auth)])
async def downloads_sort(h: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    kind = str(body.get("kind", ""))
    if kind not in download_sorter.SORT_KINDS:
        raise HTTPException(400, "kind: movie, music, book or series")

    def work() -> dict[str, Any]:
        q = _qbit()
        t = _find_torrent(q, h.lower())   # DL-09: one hash query instead of listing every torrent
        if t is None:
            raise HTTPException(404, "qBittorrent no longer has that torrent")
        over = {k: body.get(k) for k in ("title", "year", "artist", "album", "author")}
        over["force"] = True
        with _busy:   # DL-05: a manual sort must not race the background sorter over the same JSON state
            rec = sorter.handle(t, [f["name"] for f in q.files(h)], kind, over)
        if rec["state"] == "sorted":
            _jellyfin_refresh([rec])
        return rec
    return await _call(work)


@app.post("/v1/downloads/{h}/ignore", dependencies=[Depends(manager_auth)])
async def downloads_ignore(h: str) -> Any:  # noqa: ANN401
    if not sorter.ignore(h.lower()):
        raise HTTPException(404, "nothing known about that download")
    return {"ok": True}
