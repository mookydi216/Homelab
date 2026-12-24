"""Spotify playlist import routes (2026-11-22). See spotify_import.py.

  POST /v1/music/spotify          {url}  -> the job (starts downloading the missing songs)
  GET  /v1/music/spotify               -> recent jobs (including interrupted ones after a restart)
  GET  /v1/music/spotify/{job}         -> one job: {name, total, done, new, had, failed[], state, current}
  GET/POST /v1/music/session           -> the phone's music queue + place, per owner / profile session
Managers only (it adds to the shared music folder); the playlist is saved for the account/device that asked.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import jsonfile
import spotify_import
from server_app import CONFIG_PATH, app, auth, library, manager_auth


def _music_root() -> Path | None:
    roots = library.dirs.get("music") or []
    if not roots:
        return None
    roots[0].mkdir(parents=True, exist_ok=True)
    return roots[0]


def _save_playlist(prefix: str, name: str, files: list[Path]) -> None:
    import routes_library as rl
    root = _music_root()
    ids = []
    for f in files:
        try:
            ids.append(library.make_id(root, f.relative_to(root).as_posix()))
        except ValueError:
            continue
    library._cache.pop("music", None)  # the new songs show at once
    with rl._PLAYLIST_LOCK:            # the phone may be editing another playlist of the same file
        data = rl._playlists_load()
        # Spotify names can contain "/" or emoji: routes_library only accepts [A-Za-z0-9 ._'-]{1..60}.
        data[prefix + spotify_import.playlist_name(name)] = {"ids": ids, "at": int(time.time() * 1000), "source": "spotify"}
        jsonfile.save(rl.PLAYLISTS, data)


importer = spotify_import.Importer(_music_root, CONFIG_PATH.parent / "spotify-index.json", _save_playlist,
                                   jobs_path=CONFIG_PATH.parent / "spotify-jobs.json")


@app.post("/v1/music/spotify", dependencies=[Depends(manager_auth)])
async def spotify_start(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    import routes_library as rl
    try:
        job = await asyncio.to_thread(importer.start, str(body.get("url") or ""), rl._pl_prefix(request))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from None
    except OSError as e:
        raise HTTPException(502, f"could not reach Spotify: {e}") from None
    return {**job, "message": f"Importing “{job['name']}”: {job['total']} songs; ones you already have are skipped"}


@app.get("/v1/music/spotify", dependencies=[Depends(manager_auth)])
async def spotify_jobs() -> Any:  # noqa: ANN401
    # Live jobs take precedence over their journal snapshots; a restarted agent still shows its interrupted ones.
    rows = {str(j["id"]): j for j in importer.journal.values() if isinstance(j, dict) and j.get("id")}
    rows.update(importer.jobs)
    return {"items": sorted(rows.values(), key=lambda j: -(j.get("started") or 0))[:10]}


@app.get("/v1/music/spotify/{jid}", dependencies=[Depends(manager_auth)])
async def spotify_job(jid: str) -> Any:  # noqa: ANN401
    job = importer.jobs.get(jid) or importer.known(jid)
    if job is None:
        raise HTTPException(404, "no such import")
    return job


# --------------------------------------------------------------------------- music playback session
# Additive (an old phone never calls these routes): one small JSON file, keyed exactly like playlists so an
# account's queue cannot overwrite the owner's or another account's. Music resume used to be local-only, so a
# playlist started on one device could not be picked up on another (or after the app's data was cleared).
SESSIONS = CONFIG_PATH.parent / "music-sessions.json"
_SESSION_LOCK = threading.Lock()


def _session_key(request: Request) -> str:
    import routes_library as rl
    return rl._pl_prefix(request) or "_owner/"


def _sessions_load() -> dict[str, Any]:
    data = jsonfile.load(SESSIONS, {})
    return data if isinstance(data, dict) else {}


@app.get("/v1/music/session", dependencies=[Depends(auth)])
async def music_session_get(request: Request) -> Any:  # noqa: ANN401
    """The last music queue / position of this owner or signed-in profile; {} when there is none."""
    data = await asyncio.to_thread(_sessions_load)
    row = data.get(_session_key(request))
    return row if isinstance(row, dict) else {}


@app.post("/v1/music/session", dependencies=[Depends(auth)])
async def music_session_save(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Save {ids, current_id, pos_ms, shuffle, updated_at}; an older report never replaces a newer one."""
    import routes_library as rl
    if request.headers.get("x-profile-session"):
        rl._check(request, "music")
    if not isinstance(body, dict):
        raise HTTPException(400, "send a JSON object")
    ids = body.get("ids") or []
    if not isinstance(ids, list) or len(ids) > 2000:
        raise HTTPException(400, "send at most 2000 ids")
    clean = [v[:64] for v in ids if isinstance(v, str) and v][:2000]
    try:
        pos = max(0, min(int(body.get("pos_ms") or 0), 24 * 3600 * 1000))
    except (TypeError, ValueError):
        pos = 0
    key = _session_key(request)
    row = {"ids": clean, "current_id": str(body.get("current_id") or "")[:64], "pos_ms": pos,
           "shuffle": bool(body.get("shuffle")), "updated_at": int(time.time() * 1000)}

    def write() -> dict[str, Any]:
        with _SESSION_LOCK:
            data = _sessions_load()
            old = data.get(key)
            if isinstance(old, dict) and int(old.get("updated_at") or 0) > row["updated_at"]:
                return old
            data[key] = row
            jsonfile.save(SESSIONS, data)
            return row

    return {"ok": True, **await asyncio.to_thread(write)}
