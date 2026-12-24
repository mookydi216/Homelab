"""Hi-res FLAC cap (owner 2026-11-29: "cap quality at 24-bit / 44.1 kHz FLAC (~1 GB/h) and convert existing bigger
files").

Daily, after the audiobook cleanup: every FLAC under the music folders with a sample rate above 44.1 kHz or more than
24 bits is re-encoded to FLAC 24-bit / 44.1 kHz (still lossless at CD rate; a 192 kHz track shrinks ~4x). Tags and
cover art are kept (ffmpeg -map 0 -map_metadata 0). The original is replaced only after the new file probes as
FLAC 44.1 kHz with the same length (±1 s); on any doubt the original stays and is not tried again.
Files under a folder holding a `.homelab-hq` marker are never touched.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

import jsonfile

MAX_RATE = 44_100
MAX_BITS = 24
TMP = ".homelab-cap.flac"


def probe(f: Path) -> dict[str, Any]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                          "stream=sample_rate,bits_per_raw_sample,codec_name:format=duration", "-of", "json", str(f)],
                         capture_output=True, text=True, timeout=60, check=False)
    d = json.loads(out.stdout or "{}")
    st = (d.get("streams") or [{}])[0]
    return {"codec": st.get("codec_name", ""), "rate": int(st.get("sample_rate") or 0),
            "bits": int(st.get("bits_per_raw_sample") or 0), "duration": float((d.get("format") or {}).get("duration") or 0)}


def too_big(p: dict[str, Any]) -> bool:
    return p.get("codec") == "flac" and (p.get("rate", 0) > MAX_RATE or p.get("bits", 0) > MAX_BITS)


def _mark(f: Path) -> str:
    st = f.stat()
    return f"{st.st_size}:{st.st_mtime_ns}"


def _protected(f: Path, root: Path) -> bool:
    return any((d / ".homelab-hq").exists() for d in [f.parent, *f.parent.parents] if d == root or root in d.parents)


class MusicCap:
    def __init__(self, roots: Callable[[], list[Path]], state_path: Path, enabled: bool = True,
                 log: Callable[[str], None] = print, probe_fn: Callable[[Path], dict[str, Any]] = probe,
                 run: Callable[[list[str]], int] | None = None) -> None:
        self.roots, self.state_path, self.enabled, self.log = roots, state_path, enabled, log
        self.probe = probe_fn
        self.run_cmd = run or (lambda cmd: subprocess.run(cmd, capture_output=True, timeout=1800, check=False).returncode)
        self.busy = False

    def _state(self) -> dict[str, Any]:
        d = jsonfile.load(self.state_path, {})
        return d if isinstance(d, dict) else {}

    def run(self, dry: bool = False) -> dict[str, Any]:
        if not self.enabled or self.busy:
            return {"skipped": True}
        self.busy = True
        st = self._state()
        failed: dict[str, str] = st.setdefault("failed", {})
        fine: dict[str, str] = st.get("fine") or {}      # path -> size and time of a file already seen to be small enough
        still: dict[str, str] = {}
        done, saved, found = 0, 0, []
        try:
            for root in self.roots():
                if not root.is_dir():
                    continue
                for f in sorted(root.rglob("*.flac")):
                    if f.name.endswith(TMP):
                        if not dry:
                            f.unlink(missing_ok=True)    # half a conversion from a power cut
                        continue
                    if str(f) in failed or ".trash" in f.parts or _protected(f, root):
                        continue
                    try:
                        mark = _mark(f)
                        if fine.get(str(f)) == mark:
                            still[str(f)] = mark
                            continue
                        before = self.probe(f)
                    except (OSError, ValueError, subprocess.SubprocessError):
                        continue
                    if not too_big(before):
                        if before.get("codec"):
                            still[str(f)] = mark
                        continue
                    found.append(str(f))
                    if dry:
                        continue
                    tmp = f.with_name(f.stem + TMP)
                    tmp.unlink(missing_ok=True)
                    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(f), "-map", "0", "-map_metadata", "0",
                           "-c:a", "flac", "-compression_level", "8", "-ar", str(MAX_RATE), "-sample_fmt", "s32",
                           "-bits_per_raw_sample", str(MAX_BITS), "-c:v", "copy", str(tmp)]
                    size = f.stat().st_size
                    try:
                        ok = self.run_cmd(cmd) == 0 and tmp.exists()
                        after = self.probe(tmp) if ok else {}
                        ok = ok and after.get("codec") == "flac" and after.get("rate") == MAX_RATE \
                            and abs(after.get("duration", 0) - before.get("duration", 0)) <= 1.0
                    except (OSError, ValueError, subprocess.SubprocessError) as e:
                        ok, after = False, {"error": str(e)}
                    if not ok:
                        tmp.unlink(missing_ok=True)
                        failed[str(f)] = "conversion could not be verified"
                        continue
                    if not f.exists() or _mark(f) != mark:       # tagged, replaced or deleted meanwhile: look again tomorrow
                        tmp.unlink(missing_ok=True)
                        continue
                    saved += max(0, size - tmp.stat().st_size)
                    tmp.replace(f)
                    done += 1
            st["fine"] = still
            st["last_run"] = int(time.time())
            st["converted"] = int(st.get("converted", 0)) + done
            st["saved_bytes"] = int(st.get("saved_bytes", 0)) + saved
            jsonfile.save(self.state_path, st, indent=0, private=False)
            if done:
                self.log(f"music_cap: {done} hi-res FLAC file(s) -> 24-bit/44.1 kHz, {saved / 2**20:.0f} MiB saved")
            return {"dry": dry, "found": len(found), "converted": done, "saved_bytes": saved,
                    "examples": found[:10]}
        finally:
            self.busy = False
