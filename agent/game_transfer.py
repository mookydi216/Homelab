"""2026-12-06 (owner: "make me able to transfer the downloaded games from the Homelab server to the gaming PC").

A finished game download (qBittorrent category pc-games / retro-games, or any folder under ~/Downloads or ~/Games)
is copied to the gaming PC over SSH (scp, the server's own key; the PC user is an admin) into
`E:/Games/Homelab/<name>` by default ([gamingpc] games_dir). Nothing on the server is moved or deleted.
Progress = bytes already on the PC (asked every few seconds) / bytes of the source. One copy at a time.
"""
from __future__ import annotations

import base64
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

QB_ROOT = Path.home() / "Downloads" / "torrents"           # qBittorrent's /downloads (services/qbittorrent compose)
ALLOWED = [Path.home() / "Downloads", Path.home() / "Games"]


def host_path(p: str) -> Path:
    """qBittorrent's container path -> the server path; server paths pass through."""
    s = str(p or "")
    if s.startswith("/downloads"):
        return QB_ROOT / s[len("/downloads"):].lstrip("/")
    return Path(s).expanduser()


def allowed(p: Path) -> bool:
    try:
        r = p.resolve()
    except OSError:
        return False
    return any(r == a.resolve() or a.resolve() in r.parents for a in ALLOWED if a.exists())


def size_of(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def ps_quote(s: str) -> str:
    """A PowerShell single-quoted text. PowerShell also takes the typographic quotes as closing quotes."""
    return "'" + re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", s) + "'"


def windows_name(s: str) -> str:
    """A folder name Windows accepts ("Game: The Sequel" has a colon, which it does not)."""
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s).strip()[:120].rstrip(" .") or "game"


class Transfers:
    def __init__(self, host: Callable[[], str], user: str = "d", key: str = "~/.ssh/homelab_gamingpc",
                 dest: str = "E:/Games/Homelab", run: Callable[..., Any] = subprocess.run) -> None:
        self.host, self.user, self.key, self.dest, self.run = host, user, str(Path(key).expanduser()), dest.rstrip("/"), run
        self.jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._turn = threading.Lock()

    def _ssh(self, cmd: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
        return self.run(["ssh", "-i", self.key, "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                         f"{self.user}@{self.host()}", cmd], capture_output=True, text=True, timeout=timeout, check=False)

    def _powershell(self, script: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
        """Sent encoded: names of downloads hold quotes, % and $, and pass through two shells on the way."""
        code = base64.b64encode(("$ProgressPreference='SilentlyContinue'; " + script).encode("utf-16-le")).decode()
        return self._ssh("powershell -NoProfile -EncodedCommand " + code, timeout)

    def _remote_bytes(self, folder: str) -> int:
        cp = self._powershell(f"(Get-ChildItem -LiteralPath {ps_quote(folder)} -Recurse -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum", 30)
        try:
            return int((cp.stdout or "0").strip().splitlines()[-1] or 0)
        except (ValueError, IndexError):
            return 0

    def start(self, src: Path, name: str = "", on_done: Callable[[str], None] | None = None) -> dict[str, Any]:
        if not src.exists():
            raise ValueError("that download is not on the server any more")
        if not allowed(src):
            raise ValueError("only downloads (Downloads, Games) can be sent to the gaming PC")
        if not self.host():
            raise ValueError("the gaming PC is not paired")
        nm = windows_name(name or src.name)
        job = {"id": uuid.uuid4().hex[:10], "name": nm, "src": str(src), "dest": f"{self.dest}/{nm}", "state": "queued",
               "bytes": 0, "total": size_of(src), "error": "", "started": int(time.time())}
        with self._lock:
            self.jobs[job["id"]] = job
        threading.Thread(target=self._go, args=(job, on_done), name="game-to-pc", daemon=True).start()
        return dict(job)

    def _go(self, job: dict[str, Any], on_done: Callable[[str], None] | None) -> None:
        with self._turn:
            stop = threading.Event()
            try:
                job["state"] = "copying"
                dest = job["dest"]
                mk = self._powershell(f"New-Item -ItemType Directory -Force -Path {ps_quote(dest)} | Out-Null")
                if mk.returncode != 0:
                    raise RuntimeError("could not reach the gaming PC over SSH: " + (mk.stderr or "")[-200:])
                src = Path(job["src"])
                # copy the folder's CONTENTS (or the single file) into dest
                items = [str(p) for p in sorted(src.iterdir())] if src.is_dir() else [str(src)]

                def watch() -> None:
                    while not stop.wait(8):
                        try:
                            job["bytes"] = self._remote_bytes(dest)
                        except (OSError, subprocess.SubprocessError):
                            pass                      # a slow answer: the next look tells
                threading.Thread(target=watch, daemon=True).start()
                cp = self.run(["scp", "-r", "-q", "-i", self.key, "-o", "BatchMode=yes", *items,
                               f"{self.user}@{self.host()}:{dest}/"], capture_output=True, text=True, timeout=12 * 3600, check=False)
                stop.set()
                if cp.returncode != 0:
                    raise RuntimeError("copy failed: " + (cp.stderr or "")[-240:])
                job["bytes"] = self._remote_bytes(dest)
                if job["total"] and job["bytes"] < job["total"] * 0.99:
                    raise RuntimeError(f"only {job['bytes']} of {job['total']} bytes arrived")
                job["state"] = "done"
                job["finished"] = int(time.time())
                if on_done:
                    on_done(dest)
            except Exception as e:  # noqa: BLE001
                job.update(state="failed", error=str(e)[:300])
            finally:
                stop.set()

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return sorted((dict(j) for j in self.jobs.values()), key=lambda j: -j["started"])[:20]
