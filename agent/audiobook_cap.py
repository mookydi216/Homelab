"""Audiobook size cap (owner 2026-12-18: "the same kind of quality reduction as the anime, movies and series, but for the
audiobooks, to reduce the space they use").

Speech needs far less than music: a 128-320 kbps MP3 or a lossless FLAC audiobook is re-encoded to 64 kbps mono
(about 29 MB per hour instead of 60-300 MB), which sounds the same for a narrator.

- MP3 stays MP3 (64 kbps mono, LAME): same file name, so the book <-> audiobook pairing (same name) is untouched.
- M4B / M4A stay as they are (AAC 64 kbps mono), chapters and cover kept.
- FLAC / WAV / WMA / AAC become an .m4b with the same name (AAC 64 kbps mono, tags, chapters and cover kept).
- Left alone: files at or under 96 kbps (already compact), files under 10 MB, Opus/Ogg (already efficient), anything
  in a folder with a `.homelab-hq` marker, files changed in the last 30 min (still downloading / being written).
- The new file must probe as audio with the same length (+-1 % / 2 s) and be at least 15 % smaller; only then does it
  replace the original (os.replace). On any doubt the original stays and the file is not tried again.
- One file at a time, `nice`/`ionice`, at most `budget_s` seconds of work per run (the agent runs it every 15 min).
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

TARGET_KBPS = 64
COMPACT_KBPS = 96            # at or under this an audiobook is already small
MIN_BYTES = 10 * 1024 * 1024
SETTLE_S = 30 * 60
SAME_EXT = {".mp3", ".m4b", ".m4a"}
TO_M4B = {".flac", ".wav", ".wma", ".aac"}


def probe(f: Path) -> dict[str, Any]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                          "stream=codec_name,channels,bit_rate:format=duration,bit_rate", "-of", "json", str(f)],
                         capture_output=True, text=True, timeout=120, check=False)
    d = json.loads(out.stdout or "{}")
    st = (d.get("streams") or [{}])[0]
    fmt = d.get("format") or {}
    dur = float(fmt.get("duration") or 0)
    kbps = int(st.get("bit_rate") or fmt.get("bit_rate") or 0) / 1000
    if not kbps and dur:
        kbps = f.stat().st_size * 8 / dur / 1000
    return {"codec": st.get("codec_name", ""), "channels": int(st.get("channels") or 0), "duration": dur, "kbps": kbps}


def _protected(f: Path, root: Path) -> bool:
    return any((d / ".homelab-hq").exists() for d in [f.parent, *f.parent.parents] if d == root or root in d.parents)


def has_cover(f: Path) -> bool:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=index", "-of", "csv=p=0",
                          str(f)], capture_output=True, text=True, timeout=60, check=False)
    return bool(out.stdout.strip())


def command(src: Path, out: Path, cover: bool | None = None) -> list[str]:
    cover = has_cover(src) if cover is None else cover
    base = ["nice", "-n", "15", "ionice", "-c3", "ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "2", "-i", str(src),
            "-map", "0:a:0", *(["-map", "0:v:0", "-c:v", "copy"] if cover else []), "-map_metadata", "0", "-ac", "1",
            "-b:a", f"{TARGET_KBPS}k"]
    if out.suffix.lower() == ".mp3":
        return base + ["-c:a", "libmp3lame", "-id3v2_version", "3", str(out)]
    return base + ["-map_chapters", "0", "-c:a", "aac", *(["-disposition:v:0", "attached_pic"] if cover else []),
                   "-movflags", "+faststart", "-f", "mp4", str(out)]


class AudiobookCap:
    def __init__(self, roots: Callable[[], list[Path]], state_path: Path, enabled: bool = True,
                 log: Callable[[str], None] = print, probe_fn: Callable[[Path], dict[str, Any]] = probe,
                 run: Callable[[list[str]], int] | None = None, budget_s: int = 20 * 60) -> None:
        self.roots, self.state_path, self.enabled, self.log = roots, state_path, enabled, log
        self.probe, self.budget_s = probe_fn, budget_s
        self.run_cmd = run or (lambda cmd: subprocess.run(cmd, capture_output=True, timeout=4 * 3600, check=False).returncode)
        self.busy = False
        self.current = ""

    def _state(self) -> dict[str, Any]:
        try:
            d = json.loads(self.state_path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, d: dict[str, Any]) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=0), encoding="utf-8")
        tmp.replace(self.state_path)

    def status(self) -> dict[str, Any]:
        st = self._state()
        return {"enabled": self.enabled, "busy": self.busy, "current": self.current, "target_kbps": TARGET_KBPS,
                "converted": int(st.get("converted", 0)), "saved_bytes": int(st.get("saved_bytes", 0)),
                "last_run": st.get("last_run"), "skipped": len(st.get("done") or {}), "failed": len(st.get("failed") or {}),
                "last": (st.get("history") or [])[-5:]}

    def candidates(self) -> list[tuple[Path, Path]]:
        st = self._state()
        skip = set(st.get("failed") or {}) | set(st.get("done") or {})
        out = []
        for root in self.roots():
            if not root.is_dir():
                continue
            for f in sorted(root.rglob("*")):
                ext = f.suffix.lower()
                if ext not in SAME_EXT | TO_M4B or not f.is_file() or str(f) in skip or ".trash" in f.parts:
                    continue
                if any(p.startswith(".") for p in f.relative_to(root).parts[:-1]) or _protected(f, root):
                    continue
                s = f.stat()
                if s.st_size < MIN_BYTES or time.time() - s.st_mtime < SETTLE_S:
                    continue
                out.append((root, f))
        return out

    def run(self, dry: bool = False) -> dict[str, Any]:
        if not self.enabled or self.busy:
            return {"skipped": True}
        self.busy = True
        started = time.time()
        st = self._state()
        failed: dict[str, str] = st.setdefault("failed", {})
        done_map: dict[str, str] = st.setdefault("done", {})     # files looked at and already compact
        hist: list[dict[str, Any]] = st.setdefault("history", [])
        done, saved, found = 0, 0, []
        try:
            for _root, f in self.candidates():
                if time.time() - started > self.budget_s:
                    break
                try:
                    import game_mode   # a game is running / "pause everything heavy" is on: try again later
                    if game_mode.ACTIVE:
                        break
                except Exception:  # noqa: BLE001
                    pass
                try:
                    before = self.probe(f)
                except (OSError, ValueError, subprocess.SubprocessError):
                    continue
                if before.get("codec") in ("opus", "vorbis") or not before.get("duration") or \
                        (before.get("kbps", 0) <= COMPACT_KBPS and before.get("codec") not in ("flac", "pcm_s16le", "pcm_s24le")):
                    done_map[str(f)] = "already compact"
                    continue
                found.append(str(f))
                if dry:
                    continue
                out_final = f if f.suffix.lower() in SAME_EXT else f.with_suffix(".m4b")
                if out_final != f and out_final.exists():
                    failed[str(f)] = f"{out_final.name} already exists"
                    continue
                tmp = f.with_name(f.stem + ".homelab-small" + out_final.suffix)
                tmp.unlink(missing_ok=True)
                size = f.stat().st_size
                self.current = f.name
                try:
                    ok = self.run_cmd(command(f, tmp)) == 0 and tmp.exists()
                    after = self.probe(tmp) if ok else {}
                    tol = max(2.0, before["duration"] * 0.01)
                    ok = ok and abs(after.get("duration", 0) - before["duration"]) <= tol and \
                        tmp.stat().st_size <= size * 0.85
                except (OSError, ValueError, subprocess.SubprocessError, KeyError):
                    ok = False
                if not ok:
                    tmp.unlink(missing_ok=True)
                    failed[str(f)] = "could not be made smaller and verified"
                    continue
                new_size = tmp.stat().st_size
                os.replace(tmp, out_final)
                if out_final != f:
                    f.unlink()
                saved += size - new_size
                done += 1
                done_map[str(out_final)] = "converted"
                hist.append({"t": int(time.time()), "file": out_final.name, "before": size, "after": new_size})
                del hist[:-200]
            st["last_run"] = int(time.time())
            st["converted"] = int(st.get("converted", 0)) + done
            st["saved_bytes"] = int(st.get("saved_bytes", 0)) + saved
            self._save(st)
            if done:
                self.log(f"audiobook_cap: {done} audiobook file(s) -> {TARGET_KBPS} kbps mono, {saved / 2**20:.0f} MiB saved")
            return {"dry": dry, "found": len(found), "converted": done, "saved_bytes": saved, "examples": found[:10]}
        finally:
            self.busy = False
            self.current = ""
