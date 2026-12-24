"""2026-11-30 (owner): links sent from the Tor screen are saved on the SERVER, outside every media library.

* a web link -> a self-contained HTML page in `<tor folder>/pages/`
* a bookmark -> `<tor folder>/bookmarks.json`
* a file/video link -> `<tor folder>/files/` (curl or yt-dlp through the container's SOCKS proxy)

Nothing here calls a library scan, qBittorrent, the download sorter, or a delete. Existing filenames get a -1 suffix
instead of being overwritten. Jobs keep running in background threads when the phone leaves the screen.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

import jsonfile
import pages as pages_mod

VIDEO = re.compile(r"(?i)(youtube\.com/watch|youtu\.be/|vimeo\.com/|/watch\?v=)")      # a direct .mp4 link is a plain file for curl


def proxy_hostport(proxy: str) -> tuple[str, str]:
    u = urllib.parse.urlsplit(str(proxy or "socks5h://127.0.0.1:9150"))
    return u.hostname or "127.0.0.1", str(u.port or 9150)


def safe_name(url: str) -> str:
    u = urllib.parse.urlsplit(str(url or ""))
    raw = urllib.parse.unquote(u.path).rstrip("/").split("/")[-1]
    raw = re.sub(r"\s+", " ", re.sub(r"[^A-Za-z0-9._ -]", "_", raw)).strip(" .")[:110]
    return raw or (u.hostname or "download").replace(".", "_")[:60]


def free_path(folder: Path, name: str) -> Path:
    p = folder / name
    if not p.exists():
        return p
    stem, ext = os.path.splitext(name)
    for i in range(1, 1000):
        p = folder / f"{stem}-{i}{ext}"
        if not p.exists():
            return p
    raise RuntimeError("too many files with that name")


class TorLinks:
    def __init__(self, folder: Path, proxy: str, runner: Any = None, pages: Any = None) -> None:
        self.folder, self.proxy = Path(folder), str(proxy)
        self._run = runner or (lambda *a, **k: subprocess.run(a, capture_output=True, text=True, **k))
        self.pages = pages or pages_mod.PageStore(self.folder / "pages", allow_private=False,
                                                  proxy=self.proxy, allow_onion=True)
        self.jobs: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._stems: set[str] = set()       # names of videos on their way

    def _bookmarks_file(self) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        return self.folder / "bookmarks.json"

    def _load(self) -> list[dict[str, Any]]:
        rows = jsonfile.load(self._bookmarks_file(), [])
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    def bookmark(self, url: str, title: str = "") -> dict[str, Any]:
        final = pages_mod.check_url(url, allow_private=False, proxy=self.proxy, allow_onion=True)
        with self._lock:
            rows = self._load()
            old = next((r for r in rows if str(r.get("url")) == final), None)
            if old:
                return old
            row = {"url": final, "title": str(title or urllib.parse.urlsplit(final).hostname or final)[:160],
                   "saved": int(time.time())}
            jsonfile.save(self._bookmarks_file(), [row, *rows][:500], indent=1)
        return row

    def save_page(self, url: str) -> dict[str, Any]:
        return self.pages.save("_tor", url)

    def download(self, url: str, locked_for: str = "") -> dict[str, Any]:
        """`locked_for` = a manager device id: when done, the file goes into the locked place (encrypted) if that device
        has it unlocked; otherwise it waits in the Tor downloads for Import (2026-12-06)."""
        final = pages_mod.check_url(url, allow_private=False, proxy=self.proxy, allow_onion=True)
        job = {"id": f"{int(time.time() * 1000):x}", "url": final, "kind": "video" if VIDEO.search(final) else "file",
               "state": "queued", "title": safe_name(final), "path": "", "error": "", "saved": int(time.time()),
               "locked": bool(locked_for), "_dev": locked_for}
        with self._lock:
            self.jobs.insert(0, job)
            self.jobs = self.jobs[:60]
        threading.Thread(target=self._work, args=(job,), name="tor-link", daemon=True).start()
        return dict(job)

    def _video_stem(self, dest: Path, title: str) -> str:
        """Every YouTube link is called "watch": yt-dlp would take the first one for all the others."""
        base = re.sub(r"[^\w.-]", "_", title)[:90]
        with self._lock:
            stem, n = base, 0
            while (dest / stem).exists() or stem in self._stems or any(dest.glob(stem + ".*")):
                n += 1
                stem = f"{base}-{n}"
            self._stems.add(stem)
        return stem

    def _work(self, job: dict[str, Any]) -> None:
        try:
            job["state"] = "downloading"
            dest = self.folder / "files"
            dest.mkdir(parents=True, exist_ok=True)
            host, port = proxy_hostport(self.proxy)
            if job["kind"] == "video":
                stem = self._video_stem(dest, job["title"])
                argv = [sys.executable, "-m", "yt_dlp", "--proxy", self.proxy, "--no-playlist", "-o",
                        str(dest / f"{stem}.%(ext)s"), job["url"]]
                try:
                    cp = self._run(*argv, timeout=3600)
                    made = sorted(dest.glob(stem + ".*"), key=lambda p: -p.stat().st_mtime)
                finally:
                    with self._lock:
                        self._stems.discard(stem)
                final_file = made[0] if made else None
            else:
                part = dest / f".{uuid.uuid4().hex}.part"
                argv = ["curl", "--fail", "--location", "--socks5-hostname", host + ":" + port,
                        "--connect-timeout", "25", "--max-time", "3600", "--retry", "2", "-o", str(part), job["url"]]
                final_file = None
                try:
                    cp = self._run(*argv, timeout=3700)
                    if cp.returncode == 0:
                        with self._lock:           # two downloads of the same name must not pick the same free one
                            final_file = free_path(dest, job["title"])
                            os.replace(part, final_file)
                finally:
                    part.unlink(missing_ok=True)
            if cp.returncode != 0 or final_file is None:
                raise RuntimeError((cp.stderr or cp.stdout or "download failed").strip()[:220])
            job.update(state="done", path=str(final_file), title=final_file.name)
            if job.get("_dev"):
                try:
                    import routes_locked
                    row = routes_locked.save_tor_download(str(job["_dev"]), final_file)
                    job.update(path="locked:" + row["id"] if row else job["path"],
                               note="" if row else "The locked place was locked - open Locked files and tap Import.")
                except Exception as e:  # noqa: BLE001 - the plain file stays in the Tor folder for Import
                    job["note"] = f"Not moved into the locked place: {str(e)[:120]}"
        except Exception as e:  # noqa: BLE001 - a bad link must never kill the agent
            job.update(state="error", error=str(e)[:220])

    def status(self, jid: str) -> dict[str, Any] | None:
        with self._lock:
            j = next((dict(j) for j in self.jobs if j["id"] == jid), None)
        if j:
            j.pop("_dev", None)
        return j

    def items(self) -> dict[str, Any]:
        with self._lock:
            jobs = [{k: v for k, v in j.items() if k != "_dev"} for j in self.jobs[:30]]
        try:
            saved = self.pages.list("_tor")[:30]
        except (OSError, ValueError):
            saved = []
        return {"downloads": jobs, "bookmarks": self._load()[:100], "pages": saved, "folder": str(self.folder)}
