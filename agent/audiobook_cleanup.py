"""Audiobook cleanup (owner request 2026-11-29: "Clean up audiobooks. And make the whole clean up automatic").

audio_join.py joins a book that came as many chapter files into ONE file in the join folder (SSD) and lists that
instead, but kept every original part: in ~/Books and, as a hard link, in the torrent's download folder. That is
each such book stored twice (11.7 GiB of parts for 24 joined books on 2026-11-29).

For every joined book this job:
1. checks the joined file is complete: its length is at least 97 % of the parts' total and the parts have not
   changed since the join (same signature);
2. finds the qBittorrent torrents holding those parts (same inode = the hard link) and only goes on when every
   audio file of those torrents belongs to this book and the torrent is 100 % complete;
3. marks the joined file as the book FIRST (audio_join.mark_consolidated: same id, so listening places, the
   e-book link and watch copies keep working, and no re-join of half-deleted parts can ever start);
4. deletes those torrents with their files and then the parts in ~/Books.
Nothing else in ~/Books is touched (e-books, covers, other audiobooks). Every removal is logged.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

import audio_join

AUDIO = {".mp3", ".m4a", ".m4b", ".aac", ".ogg", ".opus", ".flac", ".wav", ".wma", ".mp4"}


def _duration(f: Path) -> float:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)],
                             capture_output=True, text=True, timeout=60)
        return float(out.stdout.strip() or 0)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0.0


class AudiobookCleanup:
    def __init__(self, library: Any, reclaimer: Any, state: str | os.PathLike[str], enabled: bool = True,  # noqa: ANN401
                 log: Callable[[str], None] | None = None, duration: Callable[[Path], float] | None = None) -> None:
        self.library = library
        self.reclaimer = reclaimer   # torrent_reclaim.TorrentReclaim: qBittorrent access + container path mapping
        self.state = Path(state)
        self.enabled = enabled
        self.log = log or (lambda m: None)
        self._duration = duration or _duration
        self._lock = threading.Lock()
        self.last: dict[str, Any] = {}

    def _groups(self) -> list[dict[str, Any]]:
        join_dir: Path | None = getattr(self.library, "join_dir", None)
        if join_dir is None or not join_dir.is_dir():
            return []
        roots = [Path(r).resolve() for r in self.library.dirs.get("books", [])]
        out = []
        for m in sorted(join_dir.glob("*.json")):
            try:
                meta = json.loads(m.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(meta, dict) or meta.get("consolidated") or not meta.get("parts"):
                continue
            parts = [Path(p) for p in meta["parts"]]
            root = next((r for r in roots if r in parts[0].resolve().parents), None)
            joined = next((f for f in join_dir.glob(m.stem + ".*") if f.suffix not in (".json", ".lock", ".tmp")), None)
            if root is None or joined is None:
                continue
            out.append({"gid": m.stem, "title": meta.get("title", m.stem), "parts": parts, "sig": meta.get("sig"),
                        "root": root, "joined": joined})
        return out

    def _check(self, g: dict[str, Any]) -> str:
        parts: list[Path] = g["parts"]
        if not all(p.is_file() for p in parts):
            return "some parts are already gone"
        try:
            if audio_join._sig(parts) != g["sig"]:
                return "the parts changed since the join"
        except OSError as e:
            return str(e)
        whole = self._duration(g["joined"])
        total = sum(self._duration(p) for p in parts)
        if total <= 0 or whole < total * 0.97:
            return f"joined file is shorter than its parts ({whole:.0f} s of {total:.0f} s)"
        return ""

    def _seeding(self) -> list[tuple[dict[str, Any], dict[tuple[int, int], Path]]]:
        """Every torrent with its files on disk by inode. Asked once per run: it is one request per torrent."""
        get, _ = self.reclaimer._qb()
        out = []
        for t in get("/api/v2/torrents/info") or []:
            save = self.reclaimer.host(str(t.get("save_path") or "/downloads/").rstrip("/") + "/")
            files: dict[tuple[int, int], Path] = {}
            for f in get(f"/api/v2/torrents/files?hash={t['hash']}") or []:
                p = save / str(f.get("name") or "")
                try:
                    st = p.stat()
                except OSError:
                    continue
                files[(st.st_dev, st.st_ino)] = p
            out.append((t, files))
        return out

    @staticmethod
    def _torrents(seeding: list[tuple[dict[str, Any], dict[tuple[int, int], Path]]], inodes: set[tuple[int, int]],
                  allowed: set[tuple[int, int]]) -> tuple[list[dict[str, Any]], str]:
        """Completed torrents holding any of these inodes; an error text when one also holds audio outside `allowed`."""
        hits = []
        for t, files in seeding:
            if not inodes & files.keys():
                continue
            other = [p.name for key, p in files.items() if key not in allowed and p.suffix.lower() in AUDIO]
            if float(t.get("progress") or 0) < 1.0:
                return [], f"torrent {t.get('name', '')} is not complete"
            if other:
                return [], f"torrent {t.get('name', '')} also holds other audio ({other[0]})"
            hits.append(t)
        return hits, ""

    def run(self, dry: bool = True) -> dict[str, Any]:
        if not dry and not self.enabled:
            return {"ok": False, "reason": "disabled"}
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "reason": "busy"}
        try:
            listing = {it["id"]: it for it in self.library.audiobooks(True)}
            skipped: list[dict[str, Any]] = []
            ready: list[dict[str, Any]] = []
            for g in self._groups():
                why = "" if g["gid"] in listing else "not listed as one book yet"
                why = why or self._check(g)
                if why:
                    skipped.append({"title": g["title"], "why": why})
                    continue
                g["inodes"] = set()
                for p in g["parts"]:
                    st = p.stat()
                    g["inodes"].add((st.st_dev, st.st_ino))
                ready.append(g)
            # A torrent may hold several books (a series pack): it can go when ALL its audio belongs to books that
            # passed the checks in this same run. Repeat until stable, since dropping one book can block a torrent.
            seeding = self._seeding() if ready else []
            while True:
                allowed = set().union(*(g["inodes"] for g in ready))
                keep, changed = [], False
                for g in ready:
                    torrents, why = self._torrents(seeding, g["inodes"], allowed)
                    if why:
                        skipped.append({"title": g["title"], "why": why})
                        changed = True
                    else:
                        g["torrents"] = torrents
                        keep.append(g)
                ready = keep
                if not changed:
                    break
            done, freed = [], 0
            for g in ready:
                g["bytes"] = sum(p.stat().st_size for p in g["parts"])
                freed += g["bytes"]
            if dry:
                done = [{"title": g["title"], "parts": len(g["parts"]), "bytes": g["bytes"], "torrents": len(g["torrents"])}
                        for g in ready]
            else:
                _, post = self.reclaimer._qb()
                for g in ready:   # every book first becomes its joined file, before any deletion
                    audio_join.mark_consolidated(g["joined"].parent, g["gid"], g["root"], listing[g["gid"]])
                gone: set[str] = set()
                for g in ready:
                    for t in g["torrents"]:
                        if t["hash"] in gone:
                            continue
                        status = post("/api/v2/torrents/delete", {"hashes": t["hash"], "deleteFiles": "true"})
                        gone.add(t["hash"])
                        self.log(f"audiobook cleanup: removed torrent {t.get('name', '')} ({status})")
                for g in ready:
                    removed = 0
                    for p in g["parts"]:
                        try:
                            p.unlink()
                            removed += 1
                        except FileNotFoundError:
                            removed += 1
                        except OSError as e:
                            self.log(f"audiobook cleanup: could not delete {p}: {e}")
                    entry = {"t": int(time.time()), "title": g["title"], "parts": removed, "bytes": g["bytes"],
                             "torrents": [t.get("name", "") for t in g["torrents"]]}
                    done.append(entry)
                    self._append(entry)
                    self.log(f"audiobook cleanup: {g['title']} is now one file ({removed} parts, {g['bytes'] / 2**20:.0f} MB)")
                if done:
                    try:
                        self.library.invalidate("books")
                    except Exception:  # noqa: BLE001
                        pass
            self.last = {"t": int(time.time()), "dry": dry, "books": len(done), "freed_bytes": freed, "skipped": len(skipped)}
            return {"ok": True, "dry": dry, "books": done, "skipped": skipped, "freed_bytes": freed}
        finally:
            self._lock.release()

    def _append(self, entry: dict[str, Any]) -> None:
        try:
            data = json.loads(self.state.read_text()) if self.state.exists() else []
        except (OSError, ValueError):
            data = []
        data = ((data if isinstance(data, list) else []) + [entry])[-500:]
        tmp = self.state.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        os.replace(tmp, self.state)
