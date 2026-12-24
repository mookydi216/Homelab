"""YouTube video downloader (owner request, 2026-11-09): "add a youtube video downloader so i can
just send the server a youtube video link and it autodownloads and stores it for later."

Uses `yt-dlp` (not a hand-rolled extractor - YouTube's page format changes too often for that to be
worth maintaining, and `yt-dlp` is the actively-maintained standard tool for this). Downloads run in
a background thread (a video can take minutes - far too long for one HTTP request) and land in a
"Downloads" subfolder of the configured movies library, so they show up in the Library tab like any
other movie once done, through the existing `media_library.Library` scan - this module only writes
files, it doesn't duplicate the library's own listing/streaming logic.
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

MAX_JOBS_KEPT = 50
_YT_ID = re.compile(r"\[([A-Za-z0-9_-]{11})\]\.[^.]+$", re.I)
_MAX_THUMB = 12 * 1024 * 1024


def youtube_id(name: str) -> str:
    """The 11-character video id yt-dlp puts in `[brackets]` at the end of a filename."""
    hit = _YT_ID.search(str(name or "").strip())
    return hit.group(1) if hit else ""


def thumbnail_for(path: Path) -> Path | None:
    """A saved thumbnail beside the video, fetching the public YouTube image once if an old download has none.

    Only the server makes this outside request; the phone just asks the existing library cover route.
    A failed fetch is remembered by the cover route's empty cache marker, so a dead video is not retried forever.
    """
    p = Path(path)
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        side = p.with_suffix(ext)
        if side.is_file() and 0 < side.stat().st_size < _MAX_THUMB:
            return side
    vid = youtube_id(p.name)
    if not vid:
        return None
    dest = p.with_suffix(".jpg")
    try:
        with urllib.request.urlopen(f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", timeout=8) as reply:
            raw = reply.read(_MAX_THUMB + 1)
        if not raw or len(raw) > _MAX_THUMB:
            return None
        dest.write_bytes(raw)
        return dest
    except Exception:  # noqa: BLE001 - no network, removed video: the row still works with its title card
        return None


def _find_ffmpeg() -> str | None:
    """`shutil.which` alone missed a just-installed ffmpeg here (2026-11-09): `winget install`
    updates the registry's PATH, but a process already running when that happened - this agent,
    for instance, or anything launched the same way this session's shell was - keeps its old,
    unrefreshed PATH until it restarts. Fall back to winget's own per-user shim location so a fresh
    install works immediately, without requiring the owner to reboot or restart the agent first."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    winget_shim = Path(os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Links\ffmpeg.exe"))
    return str(winget_shim) if winget_shim.is_file() else None


class YoutubeDownloads:
    def __init__(self, dest_dir: Callable[[], Path | None]) -> None:
        self.dest_dir = dest_dir  # callable: re-reads the configured movies folder each time, not a stale snapshot
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def start(self, url: str, requested_by: str = "") -> str:
        job_id = uuid.uuid4().hex[:12]
        job = {"id": job_id, "url": url, "status": "queued", "pct": 0.0, "title": "",
               "error": "", "by": requested_by, "started": time.time(), "file": ""}
        with self._lock:
            self._jobs[job_id] = job
            if len(self._jobs) > MAX_JOBS_KEPT:
                for old_id in sorted(self._jobs, key=lambda k: self._jobs[k]["started"])[:len(self._jobs) - MAX_JOBS_KEPT]:
                    del self._jobs[old_id]
        threading.Thread(target=self._run, args=(job_id, url), daemon=True).start()
        return job_id

    def _run(self, job_id: str, url: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            return
        try:
            self._download(job, url)
        except Exception as e:  # noqa: BLE001 - a bad URL, a geo-block, a network blip must not crash the thread
            job["status"] = "error"
            job["error"] = f"{type(e).__name__}: {e}"

    def _download(self, job: dict[str, Any], url: str) -> None:
        try:
            import yt_dlp
        except ImportError:
            job["status"], job["error"] = "error", "yt-dlp not installed on the server (pip install yt-dlp)"
            return
        dest = self.dest_dir()
        if dest is None:
            job["status"], job["error"] = "error", "no movies library folder is configured ([library] in config.toml)"
            return
        dest.mkdir(parents=True, exist_ok=True)
        job["status"] = "downloading"

        def hook(d: dict[str, Any]) -> None:
            if d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                done = d.get("downloaded_bytes") or 0
                if total:
                    job["pct"] = round(100 * done / total, 1)
            elif d.get("status") == "finished":
                job["pct"] = 100.0
                job["status"] = "processing"  # merging/remuxing audio+video - still not done

        ffmpeg = _find_ffmpeg()
        if ffmpeg is None:
            # Checked against a real video while building this (2026-11-09): modern YouTube serves
            # essentially nothing as one combined audio+video stream any more, so there is no usable
            # fallback format without ffmpeg to mux them - every real download needs it, not just
            # "best" quality ones. Fail clearly here instead of yt-dlp's own less actionable error.
            job["status"] = "error"
            job["error"] = "ffmpeg is not installed on the server (needed to combine video+audio) - install it, e.g. 'winget install ffmpeg' on Windows, then try again"
            return
        opts = {
            "outtmpl": str(dest / "%(title).200B [%(id)s].%(ext)s"),
            "format": "bv*[height<=1080]+ba/b[height<=1080]/best",
            "merge_output_format": "mp4",
            # Owner request 2026-11-22: save the video's own thumbnail beside the file so the phone can show it.
            "writethumbnail": True,
            "progress_hooks": [hook],
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "ffmpeg_location": ffmpeg,
            # YouTube serves video as many small DASH fragments; yt-dlp defaults to fetching them
            # one at a time, which is the main reason downloads were slow (2026-11-09 report).
            "concurrent_fragment_downloads": 8,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            job["title"] = info.get("title") or job["title"]
            job["file"] = Path(ydl.prepare_filename(info)).with_suffix(".mp4").name
        job["status"] = "done"
        job["pct"] = 100.0

    def status(self, job_id: str) -> dict[str, Any] | None:
        return self._jobs.get(job_id)

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            jobs = list(self._jobs.values())
        return sorted(jobs, key=lambda j: -j["started"])[:limit]


# --------------------------------------------------------------------------- status helpers
STATUS_WORDS = {"queued": "Waiting", "downloading": "Downloading", "processing": "Processing",
                "done": "Done", "error": "Failed"}


def status_word(status: str) -> str:
    """A friendly word for a download job's status."""
    return STATUS_WORDS.get(str(status or ""), str(status or "unknown").title())


def is_active(status: str) -> bool:
    """Whether a job is still running (queued / downloading / processing)."""
    return str(status or "") in ("queued", "downloading", "processing")


def job_line(job: dict[str, Any]) -> str:
    """One-line status for a YouTube download job, for a list row or notification."""
    j = job or {}
    title = str(j.get("title") or "")
    if not title:
        raw = str(j.get("url") or "?")
        title = raw.rsplit("/", 1)[-1][:50] or raw[:50]
    pct = float(j.get("pct") or 0)
    line = f"{title} - {status_word(j.get('status'))}"
    if is_active(j.get("status")):
        line += f" {pct:.0f}%"
    if j.get("error"):
        line += f" ({str(j['error'])[:70]})"
    return line


def jobs_summary(jobs: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts of done / active / failed downloads for a status card."""
    rows = jobs or []
    return {"total": len(rows),
            "done": sum(1 for j in rows if j.get("status") == "done"),
            "active": sum(1 for j in rows if is_active(j.get("status"))),
            "failed": sum(1 for j in rows if j.get("status") == "error")}


def display_title(job: dict[str, Any]) -> str:
    """The best available title for a job: its known title, else the video id from the URL."""
    j = job or {}
    if j.get("title"):
        return str(j["title"])
    url = str(j.get("url") or "")
    for marker in ("v=", "youtu.be/", "/shorts/", "/watch/"):
        if marker in url:
            tail = url.split(marker, 1)[1]
            return tail.split("&", 1)[0].split("?", 1)[0].split("/", 1)[0][:20]
    return url[:50] or "video"
