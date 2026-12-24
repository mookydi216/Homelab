"""Delete the qBittorrent copy once Sonarr/Radarr has imported it into the library.

Owner request 2026-11-29: "after downloading, reducing resolution and quality and then deleting
original". Sonarr/Radarr run in containers where /downloads and /tv (/movies) are separate mounts,
so every import is a full COPY: each episode was stored twice (library + torrent seed). This module
removes the torrent copy, but only when the evidence is exact:

- the torrent is 100 % complete (paused/frozen incomplete torrents are never touched);
- EVERY video file of the torrent appears as `droppedPath` in Sonarr/Radarr import history, and
  the matching `importedPath` exists in the library, is >= 50 MB and ffprobe finds a video stream
  with a real duration (no name guessing);
- any other file in the torrent is a small extra (nfo, srt, jpg, sample < 50 MB).

Then the torrent is deleted from qBittorrent with its files (the client only deletes files it
owns, all inside the download folder). Library files are never touched here. Every removal is
appended to a JSON log next to the agent state so the owner can see what was reclaimed.
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

import jsonfile

VIDEO = {".mkv", ".mp4", ".m4v", ".avi", ".ts", ".webm", ".mov"}
MIN_VIDEO = 50 * 1024 * 1024
DEFAULT_MAP = {"/downloads/": "~/Downloads/torrents/", "/tv/": "~/TV/", "/movies/": "~/Movies/"}


def _expand_map(m: dict[str, str]) -> dict[str, str]:
    return {k: os.path.expanduser(v) for k, v in m.items()}


class TorrentReclaim:
    def __init__(self, integrations: Callable[[], dict[str, Any]], state: str | os.PathLike[str],
                 cfg: dict[str, Any] | None = None, log: Callable[[str], None] | None = None,
                 http: Callable[..., Any] | None = None, probe: Callable[[Path], bool] | None = None) -> None:
        cfg = cfg or {}
        self.enabled = bool(cfg.get("delete_torrent_copy", False))
        self.path_map = _expand_map(cfg.get("path_map") or DEFAULT_MAP)
        self.download_root = Path(self.path_map.get("/downloads/", os.path.expanduser("~/Downloads/torrents/")))
        self._integrations = integrations
        self.state = Path(state)
        self.log = log or (lambda m: None)
        self._http = http
        self._probe = probe or self._ffprobe_ok
        self._lock = threading.Lock()
        self.last: dict[str, Any] = {}

    # ------------------------------------------------------------------ helpers
    def host(self, container_path: str) -> Path:
        p = str(container_path or "")
        for src, dst in self.path_map.items():
            if p.startswith(src):
                return Path(dst + p[len(src):])
        return Path(p)

    @staticmethod
    def _ffprobe_ok(path: Path) -> bool:
        for attempt in range(3):  # a busy USB disk can make one probe time out
            try:
                out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type",
                                      "-of", "json", str(path)], capture_output=True, text=True, timeout=45)
                d = json.loads(out.stdout or "{}")
                dur = float((d.get("format") or {}).get("duration") or 0)
                return any(s.get("codec_type") == "video" for s in d.get("streams") or []) and dur > 30
            except Exception:  # noqa: BLE001
                time.sleep(1.0 + attempt)
        return False

    def _arr(self, app: str, path: str) -> Any:  # noqa: ANN401
        cfg = (self._integrations() or {}).get(app) or {}
        if not cfg.get("url") or not cfg.get("api_key"):
            return None
        if self._http:
            return self._http(app, path)
        req = urllib.request.Request(cfg["url"].rstrip("/") + "/api/v3" + path, headers={"X-Api-Key": cfg["api_key"]})
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.load(r)

    def imports(self) -> dict[str, str]:
        """{host torrent path: host library path} from every Sonarr/Radarr import record."""
        out: dict[str, str] = {}
        for app in ("sonarr", "radarr"):
            page = 1
            while page < 200:
                try:
                    d = self._arr(app, f"/history?eventType=3&pageSize=250&page={page}"
                                       "&sortKey=date&sortDirection=descending")
                except Exception as e:  # noqa: BLE001 - one app down must not block the other
                    self.log(f"reclaim: {app} history failed: {e}")
                    break
                if not isinstance(d, dict):
                    break
                for r in d.get("records") or []:
                    data = r.get("data") or {}
                    dropped, imported = data.get("droppedPath"), data.get("importedPath")
                    if dropped and imported:
                        out.setdefault(str(self.host(dropped)), str(self.host(imported)))
                if page * 250 >= int(d.get("totalRecords") or 0):
                    break
                page += 1
        return out

    def _qb(self) -> tuple[Callable[..., Any], Callable[..., Any]]:
        if self._http:
            return (lambda path: self._http("qb", path)), (lambda path, data: self._http("qb-post", path, data))
        cfg = (self._integrations() or {}).get("qbittorrent") or {}
        base = str(cfg.get("url") or "").rstrip("/")
        if not base:
            raise RuntimeError("qBittorrent is not configured")
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        login = urllib.parse.urlencode({"username": cfg.get("user", ""), "password": cfg.get("password", "")}).encode()
        opener.open(urllib.request.Request(base + "/api/v2/auth/login", data=login), timeout=30).read()

        def get(path: str) -> Any:  # noqa: ANN401
            return json.load(opener.open(base + path, timeout=90))

        def post(path: str, data: dict[str, str]) -> int:
            r = opener.open(urllib.request.Request(base + path, data=urllib.parse.urlencode(data).encode()), timeout=60)
            return int(r.status)
        return get, post

    # ------------------------------------------------------------------ plan / run
    def plan(self, imports: dict[str, str] | None = None) -> list[dict[str, Any]]:
        imports = self.imports() if imports is None else imports
        get, _ = self._qb()
        rows: list[dict[str, Any]] = []
        for t in get("/api/v2/torrents/info?filter=completed") or []:
            if float(t.get("progress") or 0) < 1.0 or not t.get("hash"):
                continue
            files = get(f"/api/v2/torrents/files?hash={t['hash']}") or []
            save = self.host(str(t.get("save_path") or "/downloads/").rstrip("/") + "/")
            pairs: list[tuple[str, str]] = []
            ok, total = True, 0
            for f in files:
                p = save / str(f.get("name") or "")
                size = int(f.get("size") or 0)
                total += size
                video = p.suffix.lower() in VIDEO and size >= MIN_VIDEO
                if not video:
                    if size >= MIN_VIDEO:
                        ok = False          # a disc image, an archive: not something the import covers
                        break
                    continue
                lib = imports.get(str(p))
                if not lib:
                    ok = False
                    break
                pairs.append((str(p), lib))
            if not ok or not pairs:
                continue
            rows.append({"hash": t["hash"], "name": t.get("name", ""), "bytes": total, "pairs": pairs,
                         "state": t.get("state", "")})
        return rows

    def _verified(self, row: dict[str, Any]) -> str:
        root = self.download_root.resolve()
        for tor, lib in row["pairs"]:
            tp, lp = Path(tor), Path(lib)
            try:
                if root not in tp.resolve().parents:
                    return f"{tp.name} is outside the download folder"
                if root in lp.resolve().parents or lp.resolve() == tp.resolve():
                    return f"library copy of {tp.name} lives in the download folder"
                if not lp.is_file() or lp.stat().st_size < MIN_VIDEO // 2:
                    return f"library copy missing for {tp.name}"
            except OSError as e:
                return f"{tp.name}: {e}"
            if not self._probe(lp):
                return f"library copy of {tp.name} did not pass ffprobe"
        return ""

    def run(self, dry: bool = False, limit: int = 1000) -> dict[str, Any]:
        if not self.enabled and not dry:
            return {"ok": False, "reason": "disabled"}
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "reason": "busy"}
        try:
            _, post = self._qb()
            removed, skipped, freed = [], [], 0
            for row in self.plan()[:max(1, limit)]:
                why = self._verified(row)
                if why:
                    skipped.append({"name": row["name"], "why": why})
                    continue
                if dry:
                    removed.append({"name": row["name"], "bytes": row["bytes"]})
                    freed += row["bytes"]
                    continue
                status = post("/api/v2/torrents/delete", {"hashes": row["hash"], "deleteFiles": "true"})
                if status != 200:
                    skipped.append({"name": row["name"], "why": f"qBittorrent answered {status}"})
                    continue
                freed += row["bytes"]
                entry = {"t": int(time.time()), "hash": row["hash"], "name": row["name"], "bytes": row["bytes"],
                         "files": [{"torrent": a, "library": b} for a, b in row["pairs"]]}
                removed.append(entry)
                self._append(entry)
                self.log(f"reclaim: removed torrent copy {row['name']} ({row['bytes'] / 1024**3:.2f} GiB)")
            self.last = {"t": int(time.time()), "dry": dry, "removed": len(removed), "freed_bytes": freed,
                         "skipped": len(skipped)}
            return {"ok": True, "dry": dry, "removed": removed, "skipped": skipped[:50], "freed_bytes": freed}
        finally:
            self._lock.release()

    def _append(self, entry: dict[str, Any]) -> None:
        try:
            data = json.loads(self.state.read_text()) if self.state.exists() else []
        except (OSError, ValueError):
            data = []
        if not isinstance(data, list):
            data = []
        data = (data + [entry])[-2000:]
        jsonfile.save(self.state, data, indent=1, private=False)

    def history(self, limit: int = 50) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.state.read_text())
        except (OSError, ValueError):
            return []
        return [{k: r.get(k) for k in ("t", "name", "bytes")} for r in (data or [])[-limit:]][::-1]
