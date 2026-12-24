"""Videos in the gallery (I13): a frame as the thumbnail, and converting to H.264 MP4 at a smaller size.

Both need ffmpeg (optional, like smartctl): the installers offer it, and without it videos simply
show no thumbnail and can't be converted. Converting runs in the background as a job whose progress
the phone polls; the result is a NEW file next to the original, never a replacement.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

IS_WIN = os.name == "nt"


class VideoError(RuntimeError):
    pass


def tool(name: str, here: Path | None = None) -> str | None:
    """ffmpeg / ffprobe on PATH, beside the agent (the Windows installer can put it there) or in the
    usual Windows install folders."""
    found = shutil.which(name)
    if found:
        return found
    exe = name + (".exe" if IS_WIN else "")
    places = [here / exe] if here else []
    if IS_WIN:
        places += [Path(r"C:\Program Files\ffmpeg\bin") / exe, Path(r"C:\ffmpeg\bin") / exe]
    return next((str(p) for p in places if p.exists()), None)


def _run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess:
    flags = {"creationflags": 0x08000000} if IS_WIN else {}  # no console window on Windows
    return subprocess.run(cmd, capture_output=True, timeout=timeout, check=False, **flags)


def probe(src: Path, ffprobe: str) -> dict[str, Any]:
    """Duration (seconds) and the video's size."""
    r = _run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
              "-of", "json", str(src)], 30)
    if r.returncode != 0:
        raise VideoError("not a video ffmpeg can read")
    info = json.loads(r.stdout or b"{}")
    stream = (info.get("streams") or [{}])[0]
    return {"duration": float((info.get("format") or {}).get("duration") or 0), "width": int(stream.get("width") or 0),
            "height": int(stream.get("height") or 0)}


def thumbnail(src: Path, dst: Path, size: int, ffmpeg: str, ffprobe: str | None = None) -> None:
    """One frame (a tenth of the way in, so not a black first frame) as a JPEG of at most size x size."""
    at = 1.0
    if ffprobe:
        try:
            at = min(max(probe(src, ffprobe)["duration"] * 0.1, 0.0), 10.0)
        except (VideoError, ValueError, OSError):
            pass
    tmp = dst.with_name(dst.stem + ".part.jpg")
    vf = f"scale={size}:{size}:force_original_aspect_ratio=decrease"
    r = _run([ffmpeg, "-v", "error", "-y", "-ss", f"{at:.2f}", "-i", str(src), "-frames:v", "1", "-vf", vf,
              "-q:v", "4", str(tmp)], 60)
    if r.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise VideoError("no frame could be read from this video")
    os.replace(tmp, dst)


def convert(src: Path, dst: Path, max_height: int, ffmpeg: str, duration: float,
            progress: Callable[[float], None] = lambda f: None) -> None:
    """H.264 + AAC MP4 no taller than max_height (never upscaled), playable everywhere and streamable
    (moov atom first). Writes dst.part first, so a failed run never leaves a half file."""
    tmp = dst.with_name(dst.name + ".part")
    vf = f"scale=-2:'min({int(max_height)},ih)'"
    cmd = [ffmpeg, "-v", "error", "-y", "-i", str(src), "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
           "-pix_fmt", "yuv420p", "-vf", vf, "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
           "-f", "mp4", "-progress", "pipe:1", "-nostats", str(tmp)]
    flags = {"creationflags": 0x08000000} if IS_WIN else {}
    log = tempfile.TemporaryFile("w+", errors="replace")      # not a pipe: a damaged film fills one and ffmpeg waits forever
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log, text=True, **flags)
    assert proc.stdout is not None
    for line in proc.stdout:  # key=value lines; out_time_us is how far it got
        if line.startswith("out_time_us=") and duration > 0:
            try:
                progress(min(0.99, int(line.split("=", 1)[1]) / 1e6 / duration))
            except ValueError:
                pass
    code = proc.wait()
    log.seek(0)
    err = log.read()[-4000:]
    log.close()
    if code != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise VideoError((err.strip().splitlines() or ["ffmpeg failed"])[-1][:200])
    os.replace(tmp, dst)
    progress(1.0)


def output_name(src: Path, max_height: int) -> Path:
    """`clip.mov` -> `clip 1080p.mp4`, or `clip 1080p (2).mp4` if that exists."""
    base = f"{src.stem} {max_height}p"
    dst = src.with_name(base + ".mp4")
    n = 2
    while dst.exists():
        dst = src.with_name(f"{base} ({n}).mp4")
        n += 1
    return dst


class Jobs:
    """Conversions running in the background, one thread each; the phone polls their progress."""

    def __init__(self) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def start(self, owner: str, work: Callable[[Callable[[float], None]], str]) -> str:
        jid = secrets.token_hex(6)
        job = {"id": jid, "owner": owner, "state": "running", "progress": 0.0, "dst": "", "error": "", "t": time.time()}
        with self._lock:
            self.jobs[jid] = job
            for old in sorted(self.jobs.values(), key=lambda j: j["t"])[:-20]:
                self.jobs.pop(old["id"], None)

        def run() -> None:
            try:
                job["dst"] = work(lambda f: job.update(progress=round(f, 3)))
                job.update(state="done", progress=1.0)
            except Exception as e:  # noqa: BLE001 - reported to the phone
                job.update(state="failed", error=str(e) or e.__class__.__name__)

        threading.Thread(target=run, daemon=True, name=f"video-{jid}").start()
        return jid

    def get(self, jid: str, owner: str) -> dict[str, Any] | None:
        job = self.jobs.get(jid)
        return {k: v for k, v in job.items() if k != "owner"} if job and job["owner"] == owner else None


# --------------------------------------------------------------------------- status helpers
STATE_WORDS = {"running": "Converting", "done": "Done", "failed": "Failed"}


def job_word(state: str) -> str:
    """A friendly word for a conversion job's state."""
    return STATE_WORDS.get(str(state or ""), str(state or "unknown").title())


def job_line(job: dict[str, Any]) -> str:
    """One-line status for a video conversion job, for a list row or notification."""
    j = job or {}
    pct = int(float(j.get("progress") or 0) * 100)
    line = f"{job_word(j.get('state'))} {pct}%"
    if j.get("dst"):
        line += f" - {Path(str(j['dst'])).name}"
    if j.get("error"):
        line += f" ({str(j['error'])[:70]})"
    return line


def jobs_summary(jobs: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts of running / done / failed conversions for a status card."""
    rows = jobs or []
    counts = {s: sum(1 for j in rows if j.get("state") == s) for s in ("running", "done", "failed")}
    return {"total": len(rows), **counts,
            "text": f"{counts['running']} running, {counts['done']} done, {counts['failed']} failed"}


def quality_label(height: int) -> str:
    """A short quality label for a target height: '1080p', '720p', '4K'."""
    h = int(height or 0)
    return {2160: "4K", 1440: "1440p", 1080: "1080p", 720: "720p", 480: "480p", 360: "360p"}.get(h, f"{h}p")


def probe_line(info: dict[str, Any]) -> str:
    """One-line video details: resolution and duration."""
    i = info or {}
    w, h = int(i.get("width") or 0), int(i.get("height") or 0)
    size = f"{w}x{h}" if w and h else "unknown size"
    secs = int(float(i.get("duration") or 0))
    m, s = divmod(secs, 60)
    hr, m = divmod(m, 60)
    dur = f"{hr}:{m:02d}:{s:02d}" if hr else f"{m}:{s:02d}"
    return f"{size} · {dur}"
