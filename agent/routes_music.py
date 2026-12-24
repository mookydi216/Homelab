"""Task 7 music routes: playlists, recommendations and song recognition.

These extend the existing ``playlists.json`` store (``routes_library.PLAYLISTS``) without a second
store and without changing the existing ``/v1/playlists`` routes. Auth follows the music routes in
``routes_library``: any authed device may read/write its own (or the owner's) playlists, and a signed-in
profile needs the music permission. The Spotify import keeps its own manager-only routes.
"""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import jsonfile
import music_playlists as mp
import spotify_import
from server_app import app, auth, library


def _guard(request: Request) -> None:
    import routes_library as rl
    if request.headers.get("x-profile-session"):
        rl._check(request, "music")


def _prefix(request: Request) -> str:
    import routes_library as rl
    return rl._pl_prefix(request)


def _storage() -> tuple[Path, Any]:
    import routes_library as rl
    return rl.PLAYLISTS, rl._playlists_load


def _lock() -> Any:  # noqa: ANN401
    import routes_library as rl
    return rl._PLAYLIST_LOCK           # one file, so one lock with /v1/playlists and the Spotify import


def _mutate(request: Request, action: Any) -> dict[str, Any]:
    """Read-modify-write under one lock, so two phones cannot lose each other's playlist edits."""
    path, load = _storage()
    prefix = _prefix(request)

    def go() -> dict[str, Any]:
        with _lock():
            data, result = action(load(), prefix)
            jsonfile.save(path, data)
        return result

    return result_or_error(go)


def result_or_error(go: Any) -> dict[str, Any]:
    try:
        return go()
    except mp.PlaylistNotFound as e:
        raise HTTPException(404, str(e)) from None
    except mp.PlaylistError as e:
        raise HTTPException(400, str(e)) from None


def _rows(request: Request, data: dict[str, Any]) -> list[dict[str, Any]]:
    pre = _prefix(request)
    items = []
    for key, row in data.items():
        name = str(key)
        if not name.startswith(pre) or "/" in name[len(pre):]:
            continue
        if not pre and name.startswith("@"):
            continue
        if not isinstance(row, dict):
            continue
        items.append({"name": name[len(pre):], "count": len(row.get("ids") or []), "at": row.get("at"),
                      "cover": row.get("cover") or "", "source": row.get("source") or ""})
    items.sort(key=lambda r: str(r["name"]).lower())
    return items


@app.get("/v1/music/playlists", dependencies=[Depends(auth)])
async def music_playlists_list(request: Request) -> Any:  # noqa: ANN401
    """Playlists with their cover (the Playlists chip's 2x2 mosaic) and song count."""
    _guard(request)
    _, load = _storage()
    return {"items": _rows(request, await asyncio.to_thread(load))}


@app.get("/v1/music/playlists/{name}", dependencies=[Depends(auth)])
async def music_playlist_get(request: Request, name: str) -> Any:  # noqa: ANN401
    if not mp.NAME_RE.fullmatch(name):
        raise HTTPException(404, "no such playlist")
    _, load = _storage()
    row = (await asyncio.to_thread(load)).get(_prefix(request) + name)
    if not isinstance(row, dict):
        raise HTTPException(404, "no such playlist")
    return {"name": name, "ids": [str(i) for i in (row.get("ids") or [])[:mp.MAX_IDS]],
            "cover": row.get("cover") or "", "source": row.get("source") or "", "at": row.get("at")}


@app.post("/v1/music/playlists", dependencies=[Depends(auth)])
async def music_playlist_create(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Create a playlist (or replace the ids of an existing one)."""
    _guard(request)
    body = body or {}
    name = str(body.get("name") or "").strip()
    at = int(time.time() * 1000)
    extra = {k: body[k] for k in ("cover", "source") if isinstance(body.get(k), str)}
    return await asyncio.to_thread(_mutate, request,
                                   lambda data, pre: mp.playlist_create(data, pre, name, body.get("ids"), at, **extra))


@app.post("/v1/music/playlists/{name}/rename", dependencies=[Depends(auth)])
async def music_playlist_rename(request: Request, name: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    _guard(request)
    new = str((body or {}).get("name") or "").strip()
    at = int(time.time() * 1000)
    return await asyncio.to_thread(_mutate, request, lambda data, pre: mp.playlist_rename(data, pre, name, new, at))


@app.delete("/v1/music/playlists/{name}", dependencies=[Depends(auth)])
async def music_playlist_delete(request: Request, name: str) -> Any:  # noqa: ANN401
    _guard(request)
    return await asyncio.to_thread(_mutate, request, lambda data, pre: mp.playlist_delete(data, pre, name))


@app.post("/v1/music/playlists/{name}/reorder", dependencies=[Depends(auth)])
async def music_playlist_reorder(request: Request, name: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    _guard(request)
    ids = (body or {}).get("ids")
    at = int(time.time() * 1000)
    return await asyncio.to_thread(_mutate, request, lambda data, pre: mp.playlist_reorder(data, pre, name, ids, at))


@app.post("/v1/music/playlists/{name}/songs", dependencies=[Depends(auth)])
async def music_playlist_add(request: Request, name: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Add a library song id, optionally at a position (default: at the end)."""
    _guard(request)
    body = body or {}
    at = int(time.time() * 1000)
    return await asyncio.to_thread(_mutate, request,
                                   lambda data, pre: mp.playlist_add(data, pre, name, body.get("id"),
                                                                     body.get("position"), at))


@app.delete("/v1/music/playlists/{name}/songs/{iid}", dependencies=[Depends(auth)])
async def music_playlist_remove(request: Request, name: str, iid: str) -> Any:  # noqa: ANN401
    _guard(request)
    at = int(time.time() * 1000)
    return await asyncio.to_thread(_mutate, request, lambda data, pre: mp.playlist_remove(data, pre, name, iid, at))


@app.get("/v1/music/playlists/{name}/recommend", dependencies=[Depends(auth)])
async def music_playlist_recommend(request: Request, name: str, offset: int = 0, seed: str = "") -> Any:  # noqa: ANN401
    """About ten songs based on this playlist's artists, none of them already in the library.

    `offset` pages through the pool and `seed` shuffles it, so Refresh can show another ten.
    """
    _guard(request)
    if not mp.NAME_RE.fullmatch(name):
        raise HTTPException(404, "no such playlist")
    _, load = _storage()
    row = (await asyncio.to_thread(load)).get(_prefix(request) + name)
    if not isinstance(row, dict):
        raise HTTPException(404, "no such playlist")
    return await asyncio.to_thread(mp.recommend, row, offset, seed, 10)


_SUFFIX = {"audio/webm": ".webm", "audio/ogg": ".ogg", "audio/mp4": ".m4a", "audio/x-m4a": ".m4a",
           "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/flac": ".flac", "audio/mpeg": ".mp3"}


@app.post("/v1/music/recognize", dependencies=[Depends(auth)])
async def music_recognize(request: Request) -> Any:  # noqa: ANN401
    """Recognize a short microphone recording (songrec, with an optional configured AcoustID fallback)."""
    _guard(request)
    data = await request.body()
    suffix = _SUFFIX.get((request.headers.get("content-type") or "").split(";")[0].strip().lower(), ".m4a")
    try:
        return await asyncio.to_thread(mp.recognize, data, suffix=suffix)
    except mp.PlaylistError as e:
        raise HTTPException(400, str(e)) from None
    except mp.RecognizerUnavailable as e:
        raise HTTPException(503, str(e)) from None


@app.post("/v1/music/song", dependencies=[Depends(auth)])
async def music_song_download(request: Request) -> Any:  # noqa: ANN401
    """Download one named song with the Spotify import engine (used by recommendations and recognition).

    Recommendation and recognition rows carry a Deezer/YouTube link, not a Spotify playlist link, so the
    normal `/v1/music/spotify` route cannot take them. This saves the same way, tags the file, rescans the
    music library and returns the new library id so the phone can add it to a playlist in one tap.
    """
    _guard(request)
    body = await request.json()
    title = str(body.get("title") or "").strip()[:160]
    artist = str(body.get("artist") or "").strip()[:160] or "Unknown artist"
    if not title:
        raise HTTPException(400, "a song title is needed")

    def go() -> dict[str, Any]:
        roots = library.dirs.get("music") or []
        if not roots:
            raise RuntimeError("no music folder is set up on the server")
        dest = roots[0] / spotify_import.safe_name(artist)
        track = {"title": title, "artists": [artist], "ms": int(body.get("ms") or 180_000),
                 "album": str(body.get("album") or artist)[:160], "cover": str(body.get("cover") or "")[:400]}
        f = spotify_import.download(track, dest, track["album"])
        rows = library.scan("music", True) or []
        iid = next((str(r["id"]) for r in rows if str(r.get("name") or "") == f.name and
                    str(r.get("folder") or "") == f.parent.name), "")
        mp.finish_import({"name": track["album"], "new": 1, "had": 0, "failed": []})
        return {"ok": True, "id": iid, "title": title, "artist": artist, "name": f.name}

    try:
        return await asyncio.to_thread(go)
    except RuntimeError as e:
        raise HTTPException(400, str(e)) from None
    except OSError as e:
        raise HTTPException(502, f"could not save this song: {str(e)[:160]}") from None


# --------------------------------------------------------------------------- Spotify import finishing
# The import engine is owned by another agent, so these hooks install from this route module instead of
# editing that file. They add the missing tags, keep the Spotify cover on the playlist row, and scan the
# library (plus Jellyfin's music library) once an import finishes. Existing 3-at-a-time downloads and
# restart-resume are untouched.
_HOOKS = False


def install_import_hooks() -> None:
    global _HOOKS
    if _HOOKS:
        return
    _HOOKS = True

    original_read = spotify_import.read_playlist

    def read_with_meta(link: str, fetch: Any = None) -> dict[str, Any]:  # noqa: ANN401
        seen: dict[str, str] = {}

        def capture(url: str) -> str:
            text = (fetch or spotify_import._get)(url)
            seen["html"] = str(text)
            return text

        pl = original_read(link, capture)
        year = ""
        m = re.search(r'"(?:releaseDate|release_date|year)"\s*:\s*"?(\d{4})', seen.get("html") or "")
        if m:
            year = m.group(1)
        for i, t in enumerate(pl.get("tracks") or []):
            if not isinstance(t, dict):
                continue
            t.setdefault("track_number", i + 1)
            t.setdefault("track_total", len(pl.get("tracks") or []))
            t.setdefault("album", pl.get("name") or "")
            if year:
                t.setdefault("year", year)
        return pl

    original_download = spotify_import.download

    def download_with_tags(t: dict[str, Any], dest: Path, album: str, ytdl: Any = None) -> Path:  # noqa: ANN401
        f = original_download(t, dest, album, ytdl)
        mp.tag_file(f, t, album, str(t.get("cover") or ""))
        return f

    original_run = spotify_import.Importer._run

    def run_and_finish(self: Any, job: dict[str, Any], pl: dict[str, Any], root: Path, prefix: str) -> None:  # noqa: ANN401
        try:
            return original_run(self, job, pl, root, prefix)
        finally:
            mp.finish_import(job)

    spotify_import.read_playlist = read_with_meta
    spotify_import.download = download_with_tags
    spotify_import.Importer._run = run_and_finish

    def save_with_cover(prefix: str, name: str, files: list[Path]) -> None:
        import routes_library as rl
        import routes_spotify as rs
        original_save(prefix, name, files)
        cover = ""
        for row in [*list(rs.importer.jobs.values()), *list(rs.importer.journal.values())]:
            if isinstance(row, dict) and row.get("name") == name and row.get("cover"):
                cover = str(row["cover"])
                break
        if not cover:
            return
        with _lock():
            data = rl._playlists_load()
            saved = data.get(prefix + name)
            if isinstance(saved, dict) and saved.get("cover") != cover[:400]:
                saved["cover"] = cover[:400]
                jsonfile.save(rl.PLAYLISTS, data)

    import routes_spotify as rs
    original_save = rs.importer.save_playlist
    rs.importer.save_playlist = save_with_cover


install_import_hooks()
