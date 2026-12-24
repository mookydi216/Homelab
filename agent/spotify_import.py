"""Spotify playlist import (owner request 2026-11-22).

Paste a Spotify playlist (or album) link: the server reads its track list from Spotify's public embed page (no
account or API key), skips every song already in the music library, finds each missing one on YouTube Music
(yt-dlp, the result whose length is closest to Spotify's), saves it as MP3 with title, artist, album and cover
art in `<music>/<Artist>/<Title>.mp3`, and then saves a playlist of the same name in the app.

`spotify-index.json` (next to config.toml) remembers which Spotify track became which file, so a song that is
in several playlists is downloaded once.
"""

from __future__ import annotations

import json
import queue
import re
import shutil
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import jsonfile

AUDIO = (".mp3", ".m4a", ".flac", ".ogg", ".opus", ".wav", ".aac")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
# A hung yt-dlp call used to hold the import slot forever (the phone got a 409 for every later import). Each search
# / download now runs in its own worker and a timeout fails just that song; the other songs still carry on.
LOOKUP_TIMEOUT = 20.0
DOWNLOAD_TIMEOUT = 180.0
JOB_LIMIT = 50
# 2026-11-29 (owner: playlist downloads are slow and stop): a few songs at once, and an import cut by an agent
# restart starts again by itself a minute after the restart (songs already saved are skipped in a second).
PARALLEL = 3
RESUME_AFTER_S = 60.0


def _bounded(call: Callable[[], Any], timeout: float, what: str) -> Any:  # noqa: ANN401
    """Run [call] in a daemon worker and give up after [timeout] seconds instead of blocking all imports.

    yt-dlp can hang inside extract_info with no timeout of its own. A daemon worker cannot keep the agent
    process alive after a restart, and a timeout only fails this one song - the rest of the playlist carries on.
    """
    box: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    def run() -> None:
        try:
            box.put((True, call()))
        except BaseException as e:  # noqa: BLE001 - the caller decides what to do with the error
            box.put((False, e))

    threading.Thread(target=run, name="spotify-work", daemon=True).start()
    try:
        ok, value = box.get(timeout=timeout)
    except queue.Empty as e:
        raise TimeoutError(f"{what} timed out after {timeout:g}s") from e
    if not ok:
        raise value
    return value


# --------------------------------------------------------------------------- reading the playlist
def parse_link(link: str) -> tuple[str, str]:
    """('playlist'|'album', id) from an open.spotify.com link or a spotify: URI."""
    s = (link or "").strip()
    m = re.search(r"(playlist|album)[/:]([A-Za-z0-9]{10,40})", s)
    if not m:
        raise ValueError("paste a Spotify playlist or album link (open.spotify.com/playlist/…)")
    return m.group(1), m.group(2)


def read_playlist(link: str, fetch: Callable[[str], str] | None = None) -> dict[str, Any]:
    kind, pid = parse_link(link)
    url = f"https://open.spotify.com/embed/{kind}/{pid}"
    html = (fetch or _get)(url)
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
    if not m:
        raise ValueError("Spotify did not send the playlist (is it public?)")
    page = (json.loads(m.group(1)).get("props") or {}).get("pageProps") or {}
    ent = ((page.get("state") or {}).get("data") or {}).get("entity")
    if not ent:
        # 2026-11-23: a private playlist (links with "pt=") answers "not found" without the owner's Spotify login
        raise ValueError("Spotify won't show this playlist without your login - it's private. In Spotify open the "
                         "playlist › ⋯ › Make public (or Add to profile), then import it again.")
    tracks = []
    for t in ent.get("trackList") or []:
        artists = [a.strip() for a in re.split(r",\s*", str(t.get("subtitle") or "").replace(" ", " ")) if a.strip()]
        if not t.get("title"):
            continue
        tracks.append({"uri": str(t.get("uri") or ""), "title": str(t["title"]), "artists": artists or ["Unknown artist"],
                       "ms": int(t.get("duration") or 0)})
    cover = ""
    try:
        cover = ent["coverArt"]["sources"][0]["url"]
    except (KeyError, IndexError, TypeError):
        pass
    return {"kind": kind, "id": pid, "name": str(ent.get("name") or ent.get("title") or "Spotify playlist"),
            "cover": cover, "tracks": tracks}


def _get(url: str) -> str:
    """Public embed fetch: retry only transient failures (rate limit, 5xx, dropped connection, timeout)."""
    last: Exception | None = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en"})
            with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 - fixed Spotify host
                return r.read(4 << 20).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = e
            if e.code != 429 and e.code < 500:
                raise   # 404 on a private playlist is not transient; keep the clear "make it public" message
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
        if attempt < 2:
            time.sleep(0.4 * (2 ** attempt))
    raise last if last is not None else RuntimeError("could not reach Spotify")


# --------------------------------------------------------------------------- matching what is already there
def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[\(\[][^\)\]]*(feat|ft\.|with|remaster|version|edit|from)[^\)\]]*[\)\]]", " ", s)
    s = re.sub(r"\s-\s.*(remaster|version|edit|mix).*$", " ", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def safe_name(s: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s).strip(" .")
    return s[:120] or "Unknown"


def playlist_name(s: str) -> str:
    """A Spotify name must fit routes_library's playlist rule: 1..60 [A-Za-z0-9 ._'-], starting with a letter/digit."""
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    s = re.sub(r"[^A-Za-z0-9 ._'-]+", " ", s).strip()
    s = re.sub(r"^[^A-Za-z0-9]+", "", s)
    return s[:60].rstrip(" ._'-") or "Spotify playlist"


class Library:
    """The music folder as seen by the importer: which songs are already there."""

    def __init__(self, root: Path, index_path: Path) -> None:
        self.root = root
        self.index_path = index_path
        self.index: dict[str, str] = jsonfile.load(index_path, {})
        self.keys: dict[str, Path] = {}
        for f in root.rglob("*") if root.is_dir() else []:
            if f.suffix.lower() in AUDIO and f.is_file():
                self.keys.setdefault(norm(f.stem), f)
                self.keys.setdefault(norm(f.parent.name + " " + f.stem), f)

    def find(self, t: dict[str, Any]) -> Path | None:
        rel = self.index.get(t["uri"])
        if rel and (self.root / rel).is_file():
            return self.root / rel
        title = norm(t["title"])
        for a in t["artists"]:
            hit = self.keys.get(norm(a + " " + t["title"])) or self.keys.get(norm(a + " " + title))
            if hit:
                return hit
        hit = self.keys.get(title)
        # a bare title only counts when the file sits under one of the track's artists (same song, not a namesake)
        if hit and any(norm(a) and norm(a) in norm(str(hit.parent)) for a in t["artists"]):
            return hit
        return None

    def remember(self, t: dict[str, Any], f: Path) -> None:
        rel = f.relative_to(self.root).as_posix()
        self.keys[norm(f.parent.name + " " + f.stem)] = f
        if self.index.get(t["uri"]) != rel:
            self.index[t["uri"]] = rel
            jsonfile.save(self.index_path, self.index, indent=0, private=False)


# --------------------------------------------------------------------------- downloading one song
def _pick(entries: list[dict[str, Any]], want_s: float) -> dict[str, Any] | None:
    best, gap = None, 1e9
    for e in entries:
        if not e or not e.get("url") and not e.get("id"):
            continue
        d = float(e.get("duration") or 0)
        g = abs(d - want_s) if d and want_s else 30.0
        if g < gap:
            best, gap = e, g
    return best if best is not None and gap <= 25 else None


def download(t: dict[str, Any], dest: Path, album: str, ytdl: Any = None) -> Path:
    """Find the song on YouTube Music (then plain YouTube), save it as tagged MP3 with cover art. Raises on failure."""
    import yt_dlp
    yd = ytdl or yt_dlp
    artist = t["artists"][0]
    q = f'{", ".join(t["artists"])} {t["title"]}'
    want = t["ms"] / 1000
    pick = None
    for search in (f"https://music.youtube.com/search?q={urllib.parse.quote(q)}#songs", f"ytsearch5:{q} audio"):
        def lookup() -> Any:  # noqa: ANN401
            with yd.YoutubeDL({"quiet": True, "no_warnings": True, "extract_flat": True, "playlistend": 5}) as y:
                return y.extract_info(search, download=False)

        try:
            info = _bounded(lookup, LOOKUP_TIMEOUT, "song search")
            pick = _pick(list((info or {}).get("entries") or [])[:5], want)
        except TimeoutError:
            raise   # don't spend another whole timeout on the second search
        except Exception:  # noqa: BLE001 - try the next search
            pick = None
        if pick:
            break
    if not pick:
        raise RuntimeError("no matching song found")
    url = pick.get("url") or f"https://www.youtube.com/watch?v={pick['id']}"
    dest.mkdir(parents=True, exist_ok=True)
    tmp = dest / f".import-{uuid.uuid4().hex[:8]}"
    opts = {
        "outtmpl": str(tmp) + ".%(ext)s", "format": "bestaudio/best", "noplaylist": True, "quiet": True,
        "no_warnings": True, "writethumbnail": True,
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"},
                           {"key": "FFmpegThumbnailsConvertor", "format": "jpg"},
                           {"key": "EmbedThumbnail"}],
    }

    def fetch() -> Any:  # noqa: ANN401
        with yd.YoutubeDL(opts) as y:
            return y.extract_info(url, download=True)

    try:
        _bounded(fetch, DOWNLOAD_TIMEOUT, "song download")
        got = tmp.with_suffix(".mp3")
        if not got.is_file():
            raise RuntimeError("the download did not produce an MP3")
        out = dest / f"{safe_name(t['title'])}.mp3"
        # Spotify's own title / artist / album, keeping the embedded cover (ffmpeg -c copy rewrites only the tags)
        tagged = tmp.with_suffix(".tag.mp3")
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(got), "-map", "0", "-c", "copy", "-id3v2_version", "3",
                            "-metadata", f"title={t['title']}", "-metadata", f"artist={', '.join(t['artists'])}",
                            "-metadata", f"album_artist={artist}", "-metadata", f"album={album}", str(tagged)],
                           capture_output=True, timeout=120, check=False)
        shutil.move(str(tagged if r.returncode == 0 and tagged.is_file() else got), out)
        return out
    finally:
        for leftover in dest.glob(tmp.name + "*"):
            leftover.unlink(missing_ok=True)


# --------------------------------------------------------------------------- the job
class Importer:
    """Spotify imports are journaled so an agent restart turns a half-done job into a clear terminal state.

    The playlist itself is overwritten after every successful song: if the agent dies mid-import the phone still
    finds a usable playlist with the songs that made it, instead of nothing at all.
    """

    def __init__(self, music_root: Callable[[], Path | None], index_path: Path,
                 save_playlist: Callable[[str, str, list[Path]], None], jobs_path: Path | None = None) -> None:
        self.music_root = music_root
        self.index_path = index_path
        self.save_playlist = save_playlist
        self.jobs_path = jobs_path or index_path.parent / "spotify-jobs.json"
        self.jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self.journal = self._load_journal()
        self._recover()
        self._schedule_resume()

    def _load_journal(self) -> dict[str, Any]:
        data = jsonfile.load(self.jobs_path, {})
        return data if isinstance(data, dict) else {}

    def _write_journal(self, data: dict[str, Any]) -> None:
        try:
            jsonfile.save(self.jobs_path, data, indent=0, private=False)
        except OSError:  # a full/temporary disk must not kill an otherwise good import
            pass

    def _persist(self, job: dict[str, Any]) -> None:
        snap = {**job, "failed": list(job.get("failed") or [])}
        with self._lock:
            data = self._load_journal()
            data[str(job["id"])] = snap
            if len(data) > JOB_LIMIT:
                keep = sorted(data, key=lambda k: int((data[k] or {}).get("started") or 0))[-JOB_LIMIT:]
                data = {k: data[k] for k in keep}
            self.journal = data
            self._write_journal(data)

    def _recover(self) -> None:
        """A 'running' row in the journal belongs to a previous process: it cannot finish after a restart."""
        changed = False
        for row in self.journal.values():
            if isinstance(row, dict) and row.get("state") == "running" and str(row.get("id")) not in self.jobs:
                row["state"] = "interrupted"
                row["msg"] = "The agent restarted during this import. Start it again to finish the missing songs."
                row["current"] = ""
                changed = True
        if changed:
            self._write_journal(self.journal)

    def _schedule_resume(self) -> None:
        """The newest import that a restart interrupted (and that knows its link) starts again by itself."""
        rows = [r for r in self.journal.values() if isinstance(r, dict) and r.get("state") == "interrupted"
                and r.get("link") and not r.get("resumed_as")]
        if not rows:
            return
        row = max(rows, key=lambda r: int(r.get("started") or 0))

        def go() -> None:
            try:
                new = self.start(str(row["link"]), str(row.get("prefix") or ""))
            except Exception as e:  # noqa: BLE001 - Spotify down / another import running: leave it for the owner
                row["msg"] = f"Could not restart by itself ({str(e)[:80]}). Start it again to finish the missing songs."
                self._persist(row)
                return
            row["resumed_as"] = new["id"]
            row["msg"] = "Restarted by itself after the agent restart."
            self._persist(row)

        t = threading.Timer(RESUME_AFTER_S, go)
        t.daemon = True
        t.start()

    def known(self, jid: str) -> dict[str, Any] | None:
        row = self.journal.get(jid)
        return row if isinstance(row, dict) else None

    def start(self, link: str, owner_prefix: str) -> dict[str, Any]:
        root = self.music_root()
        if root is None:
            raise ValueError("no music folder is set up on the server")
        pl = read_playlist(link)
        if not pl["tracks"]:
            raise ValueError("that playlist has no songs Spotify will show")
        jid = uuid.uuid4().hex[:10]
        job = {"id": jid, "name": playlist_name(pl["name"]), "cover": pl["cover"], "total": len(pl["tracks"]),
               "done": 0, "new": 0, "had": 0, "failed": [], "state": "running", "current": "", "msg": "",
               "started": int(time.time()), "link": link, "prefix": owner_prefix}
        with self._lock:                    # two taps on Import must not start two
            if any(j["state"] == "running" for j in self.jobs.values()):
                raise RuntimeError("an import is already running - wait for it to finish")
            self.jobs[jid] = job
        self._persist(job)
        threading.Thread(target=self._run, args=(job, pl, root, owner_prefix), name="spotify-import", daemon=True).start()
        return job

    def _run(self, job: dict[str, Any], pl: dict[str, Any], root: Path, prefix: str) -> None:
        try:
            self._import(job, pl, root, prefix)
        except Exception as e:  # noqa: BLE001 - e.g. the music disk is away: "running" would refuse every later import
            job.update(state="error", current="", error=str(e)[:200])
            self._persist(job)

    def _import(self, job: dict[str, Any], pl: dict[str, Any], root: Path, prefix: str) -> None:
        lib = Library(root, self.index_path)
        files: list[Path] = []
        name = playlist_name(pl["name"])

        def save_partial() -> None:
            if not files:
                return
            try:
                self.save_playlist(prefix, name, files)   # idempotent overwrite of the same named playlist
            except Exception as e:  # noqa: BLE001 - keep downloading even if the playlist store is unhappy
                job["error"] = f"songs saved, but the playlist was not: {e}"

        lock = threading.Lock()
        slots: list[Path | None] = [None] * len(pl["tracks"])   # playlist order is kept although songs finish out of order

        def one(i: int, t: dict[str, Any]) -> None:
            song = f'{t["artists"][0]} - {t["title"]}'
            job["current"] = song
            had = False
            try:
                with lock:
                    f = lib.find(t)
                    had = f is not None
                    if had:
                        job["had"] += 1
                if not had:
                    f = _bounded(lambda: download(t, root / safe_name(t["artists"][0]), pl["name"]),
                                 DOWNLOAD_TIMEOUT, "song download")
                    with lock:
                        job["new"] += 1
                with lock:
                    lib.remember(t, f)
                    slots[i] = f
            except Exception as e:  # noqa: BLE001 - one song failing never stops the rest
                with lock:
                    job["failed"].append({"song": song, "why": str(e)[:160]})
            with lock:
                job["done"] += 1
                files[:] = [x for x in slots if x is not None]
                if not had:                     # a crash now still leaves a playlist of everything saved so far
                    save_partial()
                    self._persist(job)

        with ThreadPoolExecutor(max_workers=PARALLEL, thread_name_prefix="spotify-song") as pool:
            list(pool.map(lambda it: one(*it), enumerate(pl["tracks"])))
        job["current"] = ""
        save_partial()
        job["state"] = "error" if job.get("error") else "done"
        self._persist(job)
