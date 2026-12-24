"""Music page helpers for Task 7 (playlists, recommendations, recognition, import finishing).

The storage is the existing ``routes_library.PLAYLISTS`` / ``playlists.json`` file: this module only
mutates dictionaries that are handed to it, so it can be tested without a server or a disk. The
HTTP layer lives in ``routes_music.py``.

Nothing here writes a new store, and no API key is ever logged or returned to a client.
"""

from __future__ import annotations

import json
import random
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

import spotify_import

MAX_IDS = 2000
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._'-]{0,59}\Z")
UA = spotify_import.UA
DEEZER = "https://api.deezer.com"
ACOUSTID = "https://api.acoustid.org/v2/lookup"
NOT_FOUND = "Couldn't find this song — try closer to the speaker"
NOT_INSTALLED = ("Song recognition isn't installed on the server yet. Ask the owner to install "
                 "'songrec' (a free, Shazam-compatible recognizer) on the server.")


class PlaylistError(ValueError):
    """A bad request from the phone (unknown name, duplicate name, bad id list)."""


class PlaylistNotFound(PlaylistError):
    """The named playlist is not in this account's store (404 on read/delete)."""


class RecognizerUnavailable(RuntimeError):
    """No recognizer is installed/configured; the route reports it clearly."""


# --------------------------------------------------------------------------- playlist mutations
def _clean_ids(ids: Any) -> list[str]:
    if not isinstance(ids, list) or len(ids) > MAX_IDS:
        raise PlaylistError(f"send at most {MAX_IDS} song ids")
    out: list[str] = []
    for value in ids:
        if not isinstance(value, str) or not value.strip():
            raise PlaylistError("song ids must be non-empty strings")
        out.append(value[:64])
    return out


def _clone(data: dict[str, Any] | None) -> dict[str, Any]:
    return {str(k): dict(v) if isinstance(v, dict) else v for k, v in (data or {}).items()}


def _row(data: dict[str, Any], key: str) -> dict[str, Any]:
    row = data.get(key)
    if not isinstance(row, dict):
        raise PlaylistNotFound("no such playlist")
    return dict(row)


def _ids(row: dict[str, Any]) -> list[str]:
    return [str(i) for i in (row.get("ids") or []) if isinstance(i, (str, int))][:MAX_IDS]


def playlist_create(data: dict[str, Any] | None, prefix: str, name: str, ids: Any = None,
                    at: int | None = None, **extra: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Create (or replace the ids of) one playlist, keeping any cover/source already saved."""
    if not NAME_RE.fullmatch(name):
        raise PlaylistError("name must be 1..60 letters, numbers, spaces, . _ - or '")
    key = prefix + name
    out = _clone(data)
    row = _row(out, key) if key in out else {}
    row.update({"ids": _clean_ids(ids or []), "at": at if at is not None else int(time.time() * 1000), **extra})
    out[key] = row
    return out, {"ok": True, "name": name, "count": len(row["ids"])}


def playlist_rename(data: dict[str, Any] | None, prefix: str, old: str, new: str,
                    at: int | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    if not NAME_RE.fullmatch(new):
        raise PlaylistError("name must be 1..60 letters, numbers, spaces, . _ - or '")
    src, dst = prefix + old, prefix + new
    if src not in (data or {}):
        raise PlaylistNotFound("no such playlist")
    if dst != src and dst in (data or {}):
        raise PlaylistError("a playlist with that name already exists")
    out = _clone(data)
    row = out.pop(src)
    if isinstance(row, dict):
        row = dict(row)
        row["at"] = at if at is not None else int(time.time() * 1000)
    out[dst] = row
    return out, {"ok": True, "name": new}


def playlist_delete(data: dict[str, Any] | None, prefix: str, name: str) -> tuple[dict[str, Any], dict[str, Any]]:
    key = prefix + name
    if key not in (data or {}):
        raise PlaylistNotFound("no such playlist")
    out = _clone(data)
    out.pop(key)
    return out, {"ok": True, "name": name}


def playlist_reorder(data: dict[str, Any] | None, prefix: str, name: str, ids: Any,
                     at: int | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Drag-to-reorder: every existing song must appear exactly once in the new order."""
    key = prefix + name
    row = _row(_clone(data or {}), key)
    old = _ids(row)
    new = _clean_ids(ids)
    if len(new) != len(old) or sorted(new) != sorted(old):
        raise PlaylistError("send every song of the playlist exactly once")
    out = _clone(data)
    row = dict(out[key])
    row["ids"] = new
    row["at"] = at if at is not None else int(time.time() * 1000)
    out[key] = row
    return out, {"ok": True, "name": name, "count": len(new)}


def playlist_add(data: dict[str, Any] | None, prefix: str, name: str, iid: Any,
                 position: Any = None, at: int | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    key = prefix + name
    row = _row(_clone(data or {}), key)
    song = _clean_ids([iid])[0]
    ids = _ids(row)
    if song in ids:
        return _clone(data), {"ok": True, "added": False, "count": len(ids)}
    try:
        where = max(0, min(int(position), len(ids))) if position is not None else len(ids)
    except (TypeError, ValueError):
        where = len(ids)
    out = _clone(data)
    row = dict(out[key])
    row["ids"] = ids[:where] + [song] + ids[where:]
    row["at"] = at if at is not None else int(time.time() * 1000)
    out[key] = row
    return out, {"ok": True, "added": True, "count": len(row["ids"])}


def playlist_remove(data: dict[str, Any] | None, prefix: str, name: str, iid: str,
                    at: int | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    key = prefix + name
    row = _row(_clone(data or {}), key)
    ids = _ids(row)
    left = [i for i in ids if i != iid]
    if len(left) == len(ids):
        return _clone(data), {"ok": True, "removed": False, "count": len(ids)}
    out = _clone(data)
    row = dict(out[key])
    row["ids"] = left
    row["at"] = at if at is not None else int(time.time() * 1000)
    out[key] = row
    return out, {"ok": True, "removed": True, "count": len(left)}


# --------------------------------------------------------------------------- recommendations
def _http_json(url: str, fetch: Callable[[str], dict[str, Any]] | None) -> dict[str, Any]:
    get = fetch or _url_json
    try:
        row = get(url)
    except Exception:  # noqa: BLE001 - a dead API must not break the playlist screen
        return {}
    return row if isinstance(row, dict) else {}


def _url_json(url: str) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=8) as r:  # noqa: S310 - fixed Deezer/AcoustID hosts
        return json.loads(r.read(2 << 20))


def playlist_artists(ids: list[str], rows: list[dict[str, Any]]) -> list[str]:
    """The artists of the songs in a playlist, from the music library rows (imports use `<Artist>/` folders)."""
    by_id = {str(r.get("id")): r for r in rows or []}
    out: list[str] = []
    for iid in ids or []:
        row = by_id.get(str(iid)) or {}
        folder = str(row.get("folder") or "").split("/")[-1].strip()
        parts = [p.strip() for p in str(row.get("title") or "").split(" - ")]
        artist = folder or (parts[0] if len(parts) > 1 else "")
        if artist and spotify_import.norm(artist) not in {spotify_import.norm(a) for a in out}:
            out.append(artist[:80])
        if len(out) >= 5:
            break
    return out


def _song(title: Any, artist: Any, cover: Any, url: Any, sid: Any) -> dict[str, str]:
    return {"title": str(title or "").strip()[:120], "artist": str(artist or "").strip()[:120],
            "cover": str(cover or "")[:400], "url": str(url or "")[:400], "id": str(sid or "")[:64]}


def deezer_candidates(artists: list[str], fetch: Callable[[str], dict[str, Any]] | None = None,
                      seeds: int = 3, related: int = 2) -> list[dict[str, str]]:
    """Songs by the playlist's artists and by artists Deezer says are related. No API key needed."""
    out: list[dict[str, str]] = []
    for name in (artists or [])[:seeds]:
        found = _http_json(DEEZER + "/search/artist?q=" + urllib.parse.quote(name) + "&limit=2", fetch)
        aid = next((a.get("id") for a in (found.get("data") or []) if isinstance(a, dict) and a.get("id")), None)
        if not aid:
            continue
        top = _http_json(f"{DEEZER}/artist/{aid}/top?limit=15", fetch)
        for t in (top.get("data") or [])[:15]:
            if isinstance(t, dict) and t.get("title"):
                album = t.get("album") or {}
                out.append(_song(t["title"], (t.get("artist") or {}).get("name") or name,
                                 album.get("cover_medium") or t.get("cover_medium") or "",
                                 t.get("link") or "", t.get("id") or ""))
        rel = _http_json(f"{DEEZER}/artist/{aid}/related?limit={related}", fetch)
        for a in (rel.get("data") or [])[:related]:
            if not isinstance(a, dict) or not a.get("id"):
                continue
            their = _http_json(f"{DEEZER}/artist/{a['id']}/top?limit=8", fetch)
            for t in (their.get("data") or [])[:8]:
                if isinstance(t, dict) and t.get("title"):
                    album = t.get("album") or {}
                    out.append(_song(t["title"], (t.get("artist") or {}).get("name") or a.get("name") or name,
                                     album.get("cover_medium") or t.get("cover_medium") or "",
                                     t.get("link") or "", t.get("id") or ""))
    return out


def ytdlp_candidates(artists: list[str], extract: Callable[[str], dict[str, Any]] | None = None) -> list[dict[str, str]]:
    """Key-free fallback: YouTube Music radio for the playlist's artists, flat (no download)."""
    if extract is None:
        def extract(search: str) -> dict[str, Any]:  # noqa: ANN202 - yt_dlp is optional here
            import yt_dlp
            with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "extract_flat": True,
                                   "playlistend": 20}) as y:
                return y.extract_info(search, download=False) or {}
    out: list[dict[str, str]] = []
    for name in (artists or [])[:2]:
        try:
            info = extract(f"ytsearch10:{name} radio") or {}
        except Exception:  # noqa: BLE001 - the next artist may still work
            continue
        for e in (info.get("entries") or [])[:20]:
            if not isinstance(e, dict) or not e.get("title"):
                continue
            thumb = ""
            for t in e.get("thumbnails") or []:
                if isinstance(t, dict) and (t.get("url") or "").startswith("http"):
                    thumb = t["url"]
                    break
            out.append(_song(re.sub(r"\s*\[[^\]]{11}\]$", "", str(e["title"])),
                             e.get("channel") or e.get("uploader") or name, thumb,
                             e.get("url") or (f"https://www.youtube.com/watch?v={e['id']}" if e.get("id") else ""),
                             e.get("id") or ""))
    return out


def filter_songs(candidates: list[dict[str, str]], finder: Callable[[dict[str, Any]], Any] | None,
                 owned: list[str] | None = None, offset: int = 0, seed: str = "", limit: int = 10
                 ) -> list[dict[str, str]]:
    """Never suggest a song already in the library. `finder` is spotify_import.Library.find.

    `offset` pages through the pool (Refresh with no seed), while a `seed` shuffles it, so the phone's
    Refresh button shows a different ten without repeating what you already have.
    """
    have = {spotify_import.norm(s) for s in (owned or []) if s}
    seen: set[tuple[str, str]] = set()
    pool: list[dict[str, str]] = []
    for c in candidates or []:
        if not isinstance(c, dict) or not c.get("title"):
            continue
        key = (spotify_import.norm(str(c["title"])), spotify_import.norm(str(c.get("artist") or "")))
        if not key[0] or key in seen:
            continue
        if key[0] in have or spotify_import.norm(f"{c.get('artist') or ''} {c['title']}") in have:
            continue
        seen.add(key)
        if finder is not None:
            try:
                if finder({"uri": "", "title": str(c["title"]), "artists": [str(c.get("artist") or "Unknown")]}) is not None:
                    continue
            except Exception:  # noqa: BLE001 - a broken library lookup must not hide all suggestions
                pass
        pool.append({"title": c["title"], "artist": c.get("artist") or "", "cover": c.get("cover") or "",
                     "url": c.get("url") or "", "id": c.get("id") or ""})
    if not pool:
        return []
    size = max(1, min(int(limit), 50))
    start = max(0, int(offset)) % len(pool)
    if seed:
        start = random.Random(str(seed)).randrange(len(pool))
    # Wrap around so a small pool still fills ten rows; never repeat within those rows.
    return [pool[(start + i) % len(pool)] for i in range(min(size, len(pool)))]


def default_finder() -> Callable[[dict[str, Any]], Any] | None:
    """The real library finder. Built lazily: tests can inject their own and need no config path."""
    try:
        from server_config import CONFIG_PATH
        from server_app import library
        root = (library.dirs.get("music") or [None])[0]
        if root is None:
            return None
        lib = spotify_import.Library(root, CONFIG_PATH.parent / "spotify-index.json")
        return lib.find
    except Exception:  # noqa: BLE001 - no music folder yet: fall back to the library rows' own titles
        return None


def recommend(row: dict[str, Any], offset: int = 0, seed: str = "", limit: int = 10, *,
              scan: Callable[[], list[dict[str, Any]]] | None = None,
              fetch: Callable[[str], dict[str, Any]] | None = None,
              finder: Callable[[dict[str, Any]], Any] | None = None,
              extract: Callable[[str], dict[str, Any]] | None = None) -> dict[str, Any]:
    """~10 songs based on the playlist's artists; no song in the library is ever suggested."""
    from server_app import library
    songs = scan or (lambda: library.scan("music", False))
    try:
        rows = songs() or []
    except Exception:  # noqa: BLE001
        rows = []
    ids = [str(i) for i in (row.get("ids") or [])][:MAX_IDS]
    artists = playlist_artists(ids, rows)
    if not artists:
        return {"items": [], "offset": int(offset), "seed": str(seed)}
    candidates = deezer_candidates(artists, fetch)
    if not candidates:
        candidates = ytdlp_candidates(artists, extract)
    by_id = {str(r.get("id")): r for r in rows}
    owned = [str(by_id.get(i, {}).get("title") or "") for i in ids]
    items = filter_songs(candidates, default_finder() if finder is None else finder, owned,
                         offset=offset, seed=seed, limit=limit)
    return {"items": items, "offset": int(offset), "seed": str(seed),
            "next_offset": int(offset) + 1}


# --------------------------------------------------------------------------- song recognition
def _songrec(exe: str, path: Path, runner: Callable[..., Any] | None) -> str:
    run = runner or subprocess.run
    done = run([exe, "audio-file-to-recognized-song", str(path)], capture_output=True, text=True,
               timeout=45, check=False)
    return str(getattr(done, "stdout", "") or "")


def _found(data: Any) -> dict[str, str]:
    """songrec prints a JSON object (sometimes wrapped in `track`); null means no match."""
    if not isinstance(data, dict):
        return {}
    track = data.get("track") or data.get("song") or data
    if not isinstance(track, dict):
        return {}
    artist = track.get("artist") or {}
    if isinstance(artist, dict):
        artist_name = artist.get("name") or ""
    else:
        artist_name = str(artist)
    album = track.get("album") or {}
    if isinstance(album, dict):
        album_name = album.get("name") or ""
        cover = album.get("cover") or album.get("cover_medium") or ""
    else:
        album_name, cover = str(album), ""
    title = str(track.get("title") or "").strip()
    if not title:
        return {}
    return {"title": title[:120], "artist": str(artist_name or "Unknown artist")[:120],
            "album": str(album_name)[:120], "cover": str(track.get("cover") or cover or "")[:400],
            "url": str(track.get("link") or track.get("url") or "")[:400]}


def _acoustid(path: Path, key: str, runner: Callable[..., Any] | None,
              fetch: Callable[[str], dict[str, Any]] | None) -> dict[str, str]:
    """Optional fallback, used only when a key is already configured. The key stays out of logs/errors."""
    if not shutil.which("fpcalc"):
        return {}
    run = runner or subprocess.run
    fp = run(["fpcalc", "-json", str(path)], capture_output=True, text=True, timeout=60, check=False)
    raw = str(getattr(fp, "stdout", "") or "")
    try:
        info = json.loads(raw)
        dur, code = int(info["duration"]), str(info["fingerprint"])
    except (ValueError, KeyError, TypeError):
        return {}
    url = (f"{ACOUSTID}?client={urllib.parse.quote(key)}&duration={dur}"
           f"&fingerprint={urllib.parse.quote(code)}&meta=recordings+releasegroups")
    data = _http_json(url, fetch)
    for result in (data.get("results") or [])[:3]:
        for rec in (result.get("recordings") or [])[:3]:
            title = str(rec.get("title") or "").strip()
            if not title:
                continue
            artists = rec.get("artists") or []
            artist = artists[0].get("name") if artists and isinstance(artists[0], dict) else ""
            releases = rec.get("releasegroups") or []
            album = releases[0].get("title") if releases and isinstance(releases[0], dict) else ""
            return {"title": title[:120], "artist": str(artist or "Unknown artist")[:120],
                    "album": str(album or "")[:120], "cover": "", "url": ""}
    return {}


def recognize(data: bytes, *, suffix: str = ".m4a", runner: Callable[..., Any] | None = None,
              which: Callable[[str], str | None] | None = None,
              songrec: Callable[[str, Path, Callable[..., Any] | None], str] | None = None,
              acoustid: Callable[[Path, str, Callable[..., Any] | None,
                                  Callable[[str], dict[str, Any]] | None], dict[str, str]] | None = None,
              fetch: Callable[[str], dict[str, Any]] | None = None) -> dict[str, Any]:
    """Recognize a recorded snippet. Returns a song dict, or a friendly `found: False` result."""
    if not data:
        raise PlaylistError("send an audio recording")
    if len(data) > 24 * 1024 * 1024:
        raise PlaylistError("the recording is too big (max 24 MB)")
    finder = which or shutil.which
    exe = finder("songrec")
    cfg_key = ""
    try:
        from server_config import CFG
        cfg_key = str(((CFG.get("music") or {}).get("acoustid_key")) or "")
    except Exception:  # noqa: BLE001
        pass
    if not exe and not (cfg_key and (finder("fpcalc") or "")):
        raise RecognizerUnavailable(NOT_INSTALLED)
    safe = re.sub(r"[^a-z0-9]", "", suffix.lower())[:5] or "m4a"
    with tempfile.TemporaryDirectory(prefix="homelab-recognize-") as folder:
        path = Path(folder) / ("snippet." + safe)
        path.write_bytes(data)
        if exe:
            try:
                hit = _found(json.loads((songrec or _songrec)(exe, path, runner)))
            except (ValueError, TypeError, subprocess.TimeoutExpired, OSError):
                hit = {}
            if hit:
                return {"found": True, **hit}
        if cfg_key:
            try:
                hit = (acoustid or _acoustid)(path, cfg_key, runner, fetch)
            except (subprocess.TimeoutExpired, OSError):
                hit = {}
            if hit:
                return {"found": True, **hit}
    return {"found": False, "message": NOT_FOUND}


# --------------------------------------------------------------------------- finishing a Spotify import
def tag_file(path: Path, track: dict[str, Any], album: str = "", cover: str = "") -> Path:
    """Write the complete tag set Spotify needs for Jellyfin to group the song into its album.

    `-map 0 -c copy` keeps the cover that yt-dlp already embedded; a failed ffmpeg never destroys the
    downloaded song. Track number and year come from the playlist row when Spotify exposes them.
    """
    path = Path(path)
    if not path.is_file():
        return path
    artists = [str(a) for a in (track.get("artists") or []) if a] or [str(track.get("artist") or "Unknown artist")]
    args = ["ffmpeg", "-v", "error", "-y", "-i", str(path), "-map", "0", "-c", "copy", "-id3v2_version", "3",
            "-metadata", f"title={track.get('title') or path.stem}",
            "-metadata", f"artist={', '.join(artists)}",
            "-metadata", f"album_artist={track.get('album_artist') or artists[0]}",
            "-metadata", f"album={album or track.get('album') or ''}"]
    number = track.get("track_number") or track.get("track")
    if number:
        args += ["-metadata", f"track={int(number)}"]
    year = str(track.get("year") or track.get("date") or "")[:4]
    if year.isdigit():
        args += ["-metadata", f"date={year}", "-metadata", f"year={year}"]
    if cover:
        args += ["-metadata", f"comment=cover:{str(cover)[:300]}"]
    tagged = path.with_name(f".{path.stem}.tag{path.suffix}")
    try:
        r = subprocess.run(args + [str(tagged)], capture_output=True, timeout=60, check=False)
        if r.returncode == 0 and tagged.is_file():
            shutil.move(str(tagged), str(path))
    except (OSError, subprocess.TimeoutExpired):
        pass
    tagged.unlink(missing_ok=True)
    return path


def finish_import(job: dict[str, Any] | None = None, *, scan: Callable[[], Any] | None = None,
                  jellyfin: Callable[[], Any] | None = None) -> dict[str, bool]:
    """After an import: make the new songs visible at once, then ask Jellyfin to scan its music.

    Both steps are best effort: a Jellyfin that is offline must not turn a completed import into an error.
    """
    from server_app import library
    do_scan = scan or (lambda: library.scan("music", True))
    do_jf = jellyfin or _jellyfin_scan
    scanned = jf = False
    try:
        library._cache.pop("music", None)
        do_scan()
        scanned = True
    except Exception:  # noqa: BLE001
        pass
    try:
        do_jf()
        jf = True
    except Exception:  # noqa: BLE001
        pass
    return {"library": scanned, "jellyfin": jf}


def _jellyfin_scan() -> None:
    import routes_jellyfin
    routes_jellyfin.client().scan()
