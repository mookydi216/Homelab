"""Post-import media normalizer: keeps new TV/anime files at the owner's chosen size.

Owner request 2026-11-28: "keep all new downloads at this quality ... after downloading convert
at smaller quality then delete original." Sonarr imports a finished torrent into ~/TV, often as a
22 Mbps 1080p remux with a dozen subtitle streams. This module quietly re-encodes the LIBRARY copy
to 1080p H.264 CRF 24, one file at a time, with `ionice -c3 nice 15` and at most a few encoder
threads. The file in qBittorrent's download folder is never touched, so seeding continues.

Owner request 2026-11-29: series/anime stay 1080p H.264 CRF 24 (<= 8 Mbps) but are now also
re-encoded when a file is merely "big" (a 1.5 GB episode); films keep their own resolution up to
4K/2160p and are re-encoded to HEVC so they stay sharp but smaller. A `.homelab-uhd` marker gives a
series the film treatment, `.homelab-hq` still means "never touch". The backlog runs continuously
(one file at a time) instead of one file per tick, and a file that cannot be made smaller is
remembered so the queue never retries it forever.

Safety rules:
- only settled, regular video files under the configured roots (never .trash or a .part file);
- skip files already at/below the configured bitrate, so a second pass does not re-encode them;
- encode to a sibling temporary file, ffprobe it, and require a smaller, complete, h264/<=1080p result;
- replace the original with os.replace() only after every check passes; on any failure the original stays;
- remember each file's size/mtime/inode, so a later Sonarr import of the same episode is looked at again;
- one job at a time, a lock that other ticks never wait behind, and a fail-closed status/API.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

import jsonfile

VIDEO = {".mkv", ".mp4", ".m4v", ".mov", ".webm", ".ts", ".avi"}
SKIP_DIR = re.compile(r"^\.|^@eaDir$|^lost\+found$", re.I)
# arr.py writes this beside a title the owner opted into "Higher quality": never shrink that folder.
HQ_MARKER = ".homelab-hq"
# A series the owner picked "4K compact" for: keep its resolution (like a film) instead of 1080p.
UHD_MARKER = ".homelab-uhd"
DEFAULT_ROOTS = ("~/TV", "~/Videos/TV Shows")
DEFAULT_MOVIE_ROOTS = ("~/Movies", "~/Videos/Movies")
MIN_BYTES = 450 * 1024 * 1024          # 450 MB: below this an episode is already compact
SETTLE_SECONDS = 15 * 60               # do not touch an episode Sonarr has not finished writing
MAX_BPS = 8_000_000                    # hard ceiling for the 1080p series encode (owner: <= 8 Mbps)
SMALL_BPS = 4_000_000                  # an existing H.264/HEVC file at or under this is left alone
# Films: (height ceiling, maxrate, "already small" rate). Resolution is kept, never upscaled.
MOVIE_CAPS = ((1080, 6_000_000, 3_500_000), (1440, 10_000_000, 6_000_000), (2160, 16_000_000, 9_000_000))
MOVIE_MIN_BYTES = 2 * 1024 ** 3        # films under 2 GB are already compact
HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}

Runner = Callable[[list[str], int], None]


READ_HOLD_S = 180.0   # after a page was opened, conversion stays paused this long: the pages being read come first
READ_AT = float("-inf")


def reading_now() -> None:
    global READ_AT
    READ_AT = time.monotonic()


class Skip(Exception):
    """This file is not worth converting (already small, too new, unsupported, ...)."""


class Interrupted(Exception):
    """The encode was killed from outside (OOM killer, shutdown): retry the file on a later pass."""


def _expand(value: Any) -> Path:
    return Path(os.path.expanduser(str(value)))


class MediaNormalizer:
    def __init__(self, state: str | os.PathLike[str], cfg: dict[str, Any] | None = None,
                 log: Callable[[str], None] | None = None, runner: Runner | None = None,
                 probe: Callable[[Path], dict[str, Any]] | None = None) -> None:
        cfg = cfg or {}
        self.path = Path(state)
        self.log = log or (lambda m: None)
        self._runner = runner
        self._probe_fn = probe or self._ffprobe
        self.enabled = bool(cfg.get("enabled", True))
        roots = [_expand(x) for x in (cfg.get("roots") or DEFAULT_ROOTS)]
        movie_roots = [_expand(x) for x in (cfg.get("movie_roots") or DEFAULT_MOVIE_ROOTS)]
        # Older configs listed film folders in `roots`; they belong to the film profile now.
        movie_keys = {str(m) for m in movie_roots} | {str(_expand(m)) for m in DEFAULT_MOVIE_ROOTS}
        self.movie_roots = movie_roots + [r for r in roots if str(r) in movie_keys and r not in movie_roots]
        self.series_roots = [r for r in roots if str(r) not in movie_keys]
        self.roots = self.series_roots + self.movie_roots
        self.movie_height = max(720, min(2160, int(cfg.get("movie_max_height", 2160))))
        self.movie_crf = max(18, min(32, int(cfg.get("movie_crf", 24))))
        self.movie_min_bytes = max(0, int(cfg.get("movie_min_bytes", MOVIE_MIN_BYTES)))
        self.small_bps = max(1, int(cfg.get("small_video_bps", SMALL_BPS)))
        self.continuous = bool(cfg.get("continuous", True))
        # Owner 2026-11-29: hardware encoding on the Intel GPU (VA-API, HD 630). ~10x faster than x264 here.
        # "vaapi" = GPU first, then CPU decode + GPU encode, then the software encoder; "none" = software only.
        self.hw = str(cfg.get("hwaccel", "vaapi")).lower()
        self.hw_device = str(cfg.get("hw_device", "/dev/dri/renderD128"))
        # Measured on a 1080p anime clip: GPU H.264 quality 26 ~ x264 CRF 24 (SSIM 0.987) at ~25 % more bytes;
        # GPU HEVC 10-bit quality 24 beats x264 (SSIM 0.991).
        self.hw_series_q = max(18, min(40, int(cfg.get("hw_series_quality", 26))))
        self.hw_film_q = max(18, min(40, int(cfg.get("hw_film_quality", 24))))
        self.last_encoder = ""
        # Owner 2026-11-29: films on the gaming PC's RTX (NVENC) when it is paired and on; see pc_encoder.py.
        self.remote: Any = None
        self.pc_films = bool(cfg.get("pc_films", True))
        self.pc_film_q = max(15, min(40, int(cfg.get("pc_film_quality", 24))))
        self.height = max(480, min(2160, int(cfg.get("height", 1080))))
        self.crf = max(18, min(32, int(cfg.get("crf", 24))))
        self.min_bytes = max(0, int(cfg.get("min_bytes", MIN_BYTES)))
        self.settle = max(0, int(cfg.get("settle_seconds", SETTLE_SECONDS)))
        self.max_bps = max(1, int(cfg.get("max_video_bps", MAX_BPS)))
        self.threads = max(1, min(4, int(cfg.get("threads", 4))))
        self.timeout = max(60, int(cfg.get("timeout", 5 * 3600)))
        self.data: dict[str, Any] = jsonfile.load(self.path, {"items": {}, "runs": []}) or {}
        self.data.setdefault("items", {})
        self.data.setdefault("runs", [])
        if not isinstance(self.data["items"], dict):
            self.data["items"] = {}
        if not isinstance(self.data["runs"], list):
            self.data["runs"] = []
        # Before 2026-11-29 an encode stopped by an agent restart (ffmpeg exit 255) was stored as "failed" and
        # never retried. Forget those so the file is encoded again.
        for key in [k for k, v in self.data["items"].items()
                    if isinstance(v, dict) and "ffmpeg failed (255)" in str(v.get("failed") or "")]:
            del self.data["items"][key]
        # Re-entrant: tick() holds the single-flight lock while normalize() calls _remember()/_save().
        self._lock = threading.RLock()
        self._current = ""
        self.paused = False
        self.pause_check: Callable[[], bool] = self.someone_watching if cfg.get("pause_while_watching", True) else (lambda: False)

    def _high_quality(self, folder: Path) -> bool:
        """A `.homelab-hq` marker in a title folder (or above it) opts that title out of compaction."""
        try:
            folder = folder.resolve()
            roots = tuple(root.resolve() for root in self.roots)
        except OSError:
            return False
        for parent in (folder, *folder.parents):
            if (parent / HQ_MARKER).exists():
                return True
            if parent in roots:
                break
        return False

    def _uhd(self, folder: Path) -> bool:
        try:
            folder = folder.resolve()
        except OSError:
            return False
        for parent in (folder, *folder.parents):
            if (parent / UHD_MARKER).exists():
                return True
            if parent == parent.parent or any(parent == r.resolve() for r in self.roots):
                break
        return False

    def _is_movie(self, p: Path) -> bool:
        try:
            rp = p.resolve()
        except OSError:
            return False
        for root in self.movie_roots:
            try:
                rp.relative_to(root.resolve())
                return True
            except (ValueError, OSError):
                pass
        return False

    def profile(self, p: Path) -> dict[str, Any]:
        """What this file should become: "series" (1080p H.264) or "film" (own resolution, HEVC)."""
        film = self._is_movie(p) or self._uhd(p.parent)
        if film:
            return {"name": "film", "height": self.movie_height, "codec": "hevc", "crf": self.movie_crf,
                    "min_bytes": self.movie_min_bytes if self._is_movie(p) else self.min_bytes}
        return {"name": "series", "height": self.height, "codec": "h264", "crf": self.crf,
                "min_bytes": self.min_bytes}

    @staticmethod
    def movie_caps(height: int) -> tuple[int, int]:
        for ceiling, maxrate, small in MOVIE_CAPS:
            if height <= ceiling:
                return maxrate, small
        return MOVIE_CAPS[-1][1], MOVIE_CAPS[-1][2]

    # ------------------------------------------------------------------ state
    def _save(self) -> None:
        with self._lock:
            snapshot = json.loads(json.dumps(self.data))
        jsonfile.save(self.path, snapshot, indent=1, private=False)

    @staticmethod
    def fingerprint(p: Path) -> str:
        st = p.stat()
        return f"{st.st_size}:{int(st.st_mtime)}:{st.st_ino}"

    def _remember_failed(self, p: Path, reason: str) -> None:
        """A file that cannot be made smaller is not retried until it changes (no endless 16-min loop)."""
        try:
            fp = self.fingerprint(p)
        except OSError:
            return
        self.data["items"][str(p)] = {"t": int(time.time()), "fingerprint": fp, "failed": reason[:200]}
        self._save()

    def _remember(self, p: Path, before: dict[str, Any], after: dict[str, Any]) -> None:
        self.data["items"][str(p)] = {
            "t": int(time.time()), "fingerprint": self.fingerprint(p),
            "before_bytes": before.get("bytes", 0), "after_bytes": after.get("bytes", 0),
            "codec": after.get("codec", ""), "height": after.get("height", 0),
        }
        self.data["runs"] = (self.data["runs"] + [{"t": int(time.time()), "path": str(p),
                                                    "from": before.get("bytes", 0), "to": after.get("bytes", 0)}])[-200:]
        self._save()

    def status(self, peek: int = 0) -> dict[str, Any]:
        runs = self.data.get("runs") or []
        return {
            "enabled": self.enabled, "busy": self._lock.locked(), "current": self._current, "paused": self.paused,
            "encoder": "gpu (VA-API)" if self.hw_ok() else "cpu", "last_encoder": self.last_encoder,
            "films_on_pc": bool(self.pc_films and self.remote is not None), "where": getattr(self, "_current_where", ""),
            "roots": [str(x) for x in self.roots], "target": {"height": self.height, "crf": self.crf},
            "movie_roots": [str(x) for x in self.movie_roots],
            "movie_target": {"max_height": self.movie_height, "codec": "hevc", "crf": self.movie_crf},
            "processed": len(self.data.get("items") or {}), "last": runs[-1] if runs else None,
            "saved_bytes": sum(max(0, int(r.get("before_bytes", 0)) - int(r.get("after_bytes", 0)))
                               for r in (self.data.get("items") or {}).values() if isinstance(r, dict)),
            "runs": runs[-10:], "candidates": self.peek(peek)[0] if peek else [],
        }

    # ------------------------------------------------------------------ discovery
    def peek(self, limit: int = 10) -> tuple[list[dict[str, Any]], int]:
        """Bounded preview of what would be converted next (largest first). Does no encoding."""
        found: list[dict[str, Any]] = []
        total = 0
        seen: set[str] = set()
        for root in self.roots:
            if not root.is_dir():
                continue
            for folder, dirs, files in os.walk(root, followlinks=False):
                if self._high_quality(Path(folder)):
                    dirs[:] = []          # an opted-out title: do not even count its episodes
                    continue
                dirs[:] = sorted(d for d in dirs if not SKIP_DIR.match(d)
                                 and not (Path(folder) / d).is_symlink()
                                 and not (Path(folder) / d / HQ_MARKER).exists())
                for name in sorted(files):
                    p = Path(folder) / name
                    if p.suffix.lower() not in VIDEO or p.is_symlink() or "normalizing" in name.lower():
                        continue
                    key = str(p.resolve())
                    if key in seen:
                        continue
                    seen.add(key)
                    total += 1
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    floor = self.movie_min_bytes if self._is_movie(p) else self.min_bytes
                    if st.st_size < floor or time.time() - st.st_mtime < self.settle:
                        continue
                    rec = (self.data.get("items") or {}).get(key) or {}
                    if rec.get("fingerprint") == self.fingerprint(p):
                        continue
                    found.append({"path": str(p), "bytes": st.st_size, "reason": "larger than target or not h264"})
                    found.sort(key=lambda r: -r["bytes"])
                    found = found[:max(0, limit)]
        return found, total

    def candidates(self, limit: int = 1) -> list[Path]:
        rows, _ = self.peek(max(1, limit) * 20)
        return [Path(r["path"]) for r in rows[:limit]]

    # ------------------------------------------------------------------ ffprobe
    def _ffprobe(self, path: Path) -> dict[str, Any]:
        exe = shutil.which("ffprobe")
        if not exe:
            return {}
        try:
            proc = subprocess.run(
                [exe, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                capture_output=True, text=True, timeout=60, check=False)
            data = json.loads(proc.stdout or "{}")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return {}
        fmt = data.get("format") or {}
        videos = [s for s in (data.get("streams") or []) if s.get("codec_type") == "video"]
        video = videos[0] if videos else {}
        duration = 0.0
        try:
            duration = float(fmt.get("duration") or video.get("duration") or 0)
        except (TypeError, ValueError):
            pass
        size = 0
        try:
            size = int(fmt.get("size") or 0)
        except (TypeError, ValueError):
            pass
        return {
            "codec": str(video.get("codec_name") or "").lower(),
            "width": int(video.get("width") or 0), "height": int(video.get("height") or 0),
            "duration": duration, "bytes": size or path.stat().st_size,
            "bps": (size or path.stat().st_size) * 8 / duration if duration > 1 else 0,
            "streams": len(data.get("streams") or []),
            "pix_fmt": str(video.get("pix_fmt") or ""),
            "transfer": str(video.get("color_transfer") or "").lower(),
            "primaries": str(video.get("color_primaries") or "").lower(),
            "matrix": str(video.get("color_space") or "").lower(),
        }

    def _already_small(self, info: dict[str, Any], prof: dict[str, Any] | None = None) -> bool:
        prof = prof or {"name": "series", "height": self.height}
        height, bps, codec = info.get("height", 0), info.get("bps", 0), info.get("codec")
        if prof["name"] == "film":
            _, small = self.movie_caps(height)
            return codec in ("hevc", "av1") and 0 < height <= prof["height"] and bps <= small
        if not (0 < height <= prof["height"]):
            return False
        # Efficient codecs at a modest rate would only grow if re-encoded to H.264.
        return (codec == "h264" and bps <= min(self.small_bps, self.max_bps)) or \
            (codec in ("hevc", "av1") and bps <= self.small_bps)

    # ------------------------------------------------------------------ encoding
    def command(self, src: Path, out: Path, prof: dict[str, Any] | None = None,
                info: dict[str, Any] | None = None) -> list[str]:
        prof = prof or {"name": "series", "height": self.height, "codec": "h264", "crf": self.crf}
        info = info or {}
        base: list[str] = []
        if shutil.which("ionice"):
            base += ["ionice", "-c3"]
        if shutil.which("nice"):
            base += ["nice", "-n", "15"]
        base.append("ffmpeg")
        height = int(prof["height"])
        width_cap = height * 16 // 9
        ext = src.suffix.lower()
        mkv = ext == ".mkv"
        # MKV keeps every audio track (dub + original) and every subtitle plus the fonts ASS subtitles
        # need; other containers keep the first audio/subtitle as before.
        maps = ["-map", "0:v:0", "-map", "0:a?" if mkv else "0:a:0?", "-map", "0:s?" if mkv else "0:s:0?"]
        if mkv:
            maps += ["-map", "0:t?"]
        if prof["codec"] == "hevc":
            hdr = info.get("transfer") in HDR_TRANSFERS
            ten_bit = hdr or "10" in info.get("pix_fmt", "")
            pix = "yuv420p10le" if ten_bit else "yuv420p"
            maxrate, _ = self.movie_caps(min(height, int(info.get("height") or height)))
            vf = (f"scale=w='min(iw,{width_cap})':h='min(ih,{height})':"
                  f"force_original_aspect_ratio=decrease:force_divisible_by=2,format={pix}")
            x265 = [f"pools={self.threads}", "log-level=error", f"vbv-maxrate={maxrate // 1000}",
                    f"vbv-bufsize={maxrate * 2 // 1000}"]
            if hdr:
                x265 += ["hdr10=1", "repeat-headers=1"]
                for key, name in (("primaries", "colorprim"), ("transfer", "transfer"), ("matrix", "colormatrix")):
                    if info.get(key):
                        x265.append(f"{name}={info[key]}")
            video = ["-vf", vf, "-c:v", "libx265", "-preset", "veryfast", "-crf", str(prof["crf"]),
                     "-pix_fmt", pix, "-tag:v", "hvc1", "-x265-params", ":".join(x265)]
            audio = ["-c:a", "aac", "-b:a", "320k"]
        else:
            vf = (f"scale=w='min(iw,{width_cap})':h='min(ih,{height})':"
                  f"force_original_aspect_ratio=decrease:force_divisible_by=2,format=yuv420p")
            video = ["-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", str(prof["crf"]),
                     "-maxrate", str(self.max_bps), "-bufsize", str(self.max_bps * 2),
                     "-profile:v", "high", "-pix_fmt", "yuv420p"]
            audio = ["-c:a", "aac", "-b:a", "160k", "-ac", "2"]
        cmd = base + ["-hide_banner", "-nostdin", "-y", "-i", str(src)] + maps + video + audio
        if mkv:
            cmd += ["-c:s", "copy", "-c:t", "copy"]
        elif ext in (".mp4", ".m4v", ".mov"):
            cmd += ["-c:s", "mov_text", "-movflags", "+faststart"]
        else:
            cmd += ["-sn"]
        cmd += ["-map_metadata", "0", "-map_chapters", "0", "-threads", str(self.threads), str(out)]
        return cmd

    @staticmethod
    def _video_bps(path: Path, duration: float) -> float:
        """Bitrate of the video stream alone (subtitle fonts and extra audio tracks can be most of an anime MKV)."""
        exe = shutil.which("ffprobe")
        if not exe or duration <= 1:
            return 0.0
        try:
            out = subprocess.run([exe, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=size",
                                  "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=300, check=False)
            total = sum(int(x) for x in out.stdout.split() if x.strip().isdigit())
        except (OSError, subprocess.TimeoutExpired):
            return 0.0
        return total * 8 / duration

    def hw_ok(self) -> bool:
        return self.hw == "vaapi" and os.access(self.hw_device, os.R_OK | os.W_OK)

    def hw_command(self, src: Path, out: Path, prof: dict[str, Any], info: dict[str, Any], hw_decode: bool) -> list[str]:
        """GPU (VA-API) encode with the same stream mapping as the software command."""
        sw = self.command(src, out, prof, info)
        i = sw.index("ffmpeg")
        base, rest = sw[:i + 1], sw[i + 1:]
        height = int(prof["height"]); width_cap = height * 16 // 9
        film = prof["codec"] == "hevc"
        ten_bit = film and (info.get("transfer") in HDR_TRANSFERS or "10" in info.get("pix_fmt", ""))
        fmt = "p010" if ten_bit else "nv12"
        scale = (f"scale_vaapi=w='min(iw,{width_cap})':h='min(ih,{height})':format={fmt}:"
                 f"force_original_aspect_ratio=decrease:force_divisible_by=2")
        if hw_decode:
            pre = ["-hwaccel", "vaapi", "-hwaccel_device", self.hw_device, "-hwaccel_output_format", "vaapi"]
            vf = scale
        else:
            pre = ["-vaapi_device", self.hw_device]
            vf = f"format={'p010le' if ten_bit else 'nv12'},hwupload," + scale
        # drop the software video options (from -vf up to the audio codec) and put the GPU ones in their place
        start = rest.index("-vf"); end = rest.index("-c:a")
        if film:
            maxrate, _ = self.movie_caps(min(height, int(info.get("height") or height)))
            video = ["-vf", vf, "-c:v", "hevc_vaapi", "-rc_mode", "ICQ", "-global_quality", str(self.hw_film_q),
                     "-profile:v", "main10" if ten_bit else "main", "-tag:v", "hvc1"]
        else:
            video = ["-vf", vf, "-c:v", "h264_vaapi", "-rc_mode", "ICQ", "-global_quality", str(self.hw_series_q),
                     "-profile:v", "high"]
        inp = rest.index("-i")
        return base + rest[:inp] + pre + rest[inp:start] + video + rest[end:]

    @staticmethod
    def someone_watching() -> bool:
        """A Jellyfin transcode (its own ffmpeg, visible from the host) is running: someone is watching now.
        2026-12-02 (A1): also true while the assistant's presence says the owner is using the system."""
        if time.monotonic() - READ_AT < READ_HOLD_S:   # 2026-12-19: a manga page was opened a moment ago
            return True
        try:
            import game_mode   # 2026-12-18 (Q2): game mode / "pause everything heavy" is on
            if game_mode.ACTIVE:
                return True
        except Exception:  # noqa: BLE001
            pass
        try:
            import assistant_presence
            if assistant_presence.heavy_wait():
                return True
        except Exception:  # noqa: BLE001 - presence is optional
            pass
        try:
            for pid in os.listdir("/proc"):
                if not pid.isdigit():
                    continue
                try:
                    with open(f"/proc/{pid}/cmdline", "rb") as fh:
                        if b"jellyfin-ffmpeg" in fh.read(200):
                            return True
                except OSError:
                    continue
        except OSError:
            pass
        return False

    def _run(self, cmd: list[str], timeout: int) -> None:
        if self._runner is not None:
            self._runner(cmd, timeout)
            return
        # App audit 2026-11-29: a Jellyfin transcode took 42 s to start while this encoder used every core.
        # The encode now pauses (SIGSTOP) while someone is watching and continues (SIGCONT) afterwards;
        # paused time does not count against the timeout.
        with tempfile.TemporaryFile() as err:
            self._watch_encode(cmd, timeout, err)

    def _watch_encode(self, cmd: list[str], timeout: int, err: Any) -> None:  # noqa: ANN401
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=err)
        active, paused, last_check = 0.0, False, 0.0
        try:
            while True:
                try:
                    proc.wait(timeout=2)
                    break
                except subprocess.TimeoutExpired:
                    pass
                now = time.monotonic()
                if now - last_check >= 5:
                    last_check = now
                    watch = self.pause_check()
                    if watch and not paused:
                        proc.send_signal(signal.SIGSTOP)
                        paused = True
                        self.paused = True
                    elif not watch and paused:
                        proc.send_signal(signal.SIGCONT)
                        paused = False
                        self.paused = False
                if not paused:
                    active += 2
                    if active > timeout:
                        proc.kill()
                        proc.wait()
                        raise subprocess.TimeoutExpired(cmd, timeout)
        finally:
            if paused and proc.poll() is None:
                proc.send_signal(signal.SIGCONT)
            self.paused = False
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        if proc.returncode and proc.returncode < 0:
            # Killed by a signal (out-of-memory killer, agent stop): not the file's fault - try it again later.
            raise Interrupted(f"ffmpeg was stopped by signal {-proc.returncode}")
        if proc.returncode:
            err.seek(0)
            raw = err.read()[-4000:].decode("utf-8", "replace")
            if proc.returncode == 255 and "received signal" in raw.lower():
                # ffmpeg catches SIGTERM/SIGINT (agent restart) and exits 255 "received signal 15"
                raise Interrupted("ffmpeg was stopped (agent restart)")
            tail = " | ".join(raw.strip().splitlines()[-4:])
            raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {tail[:400]}")

    def _verify(self, src_info: dict[str, Any], out_info: dict[str, Any], src_bytes: int, out_bytes: int,
                prof: dict[str, Any] | None = None) -> None:
        prof = prof or {"codec": "h264", "height": self.height}
        if not out_info.get("codec") or not out_info.get("duration"):
            raise Skip("the new file could not be inspected")
        if out_info["codec"] != prof["codec"] or out_info.get("height", 0) > prof["height"]:
            raise Skip(f"the new file is not {prof['height']}p {prof['codec'].upper()}")
        if abs(out_info["duration"] - src_info.get("duration", 0)) > max(3.0, src_info.get("duration", 0) * 0.02):
            raise Skip("the new file's length does not match the original")
        if out_bytes <= 0 or out_bytes >= src_bytes * 0.92:
            raise Skip(f"not smaller enough ({out_bytes} vs {src_bytes} bytes)")

    def normalize(self, src: Path) -> dict[str, Any]:
        """Convert one verified library file. Raises Skip/RuntimeError; never removes the original on failure."""
        src = Path(src).resolve()
        if not src.is_file() or src.is_symlink() or src.suffix.lower() not in VIDEO:
            raise Skip("not a supported regular video file")
        if not self.enabled:
            raise Skip("normalizer is disabled in config")
        for root in self.roots:
            try:
                src.relative_to(root.resolve())
                break
            except ValueError:
                pass
        else:
            raise Skip("outside the configured media roots")
        if self._high_quality(src.parent):
            raise Skip("Higher quality title: left untouched")
        prof = self.profile(src)
        st, started_as = src.stat(), self.fingerprint(src)
        if st.st_size < prof["min_bytes"]:
            raise Skip("already a small file")
        if time.time() - st.st_mtime < self.settle:
            raise Skip("the file was changed too recently")
        rec = (self.data.get("items") or {}).get(str(src)) or {}
        if rec.get("fingerprint") == started_as:
            raise Skip("already normalized")
        before = self._probe_fn(src)
        if not before.get("duration"):
            self._remember_failed(src, "ffprobe could not read the original")
            raise Skip("ffprobe could not read the original")
        if self._already_small(before, prof):
            self._remember(src, {"bytes": st.st_size}, {"bytes": st.st_size, "codec": before.get("codec", ""),
                                                        "height": before.get("height", 0)})
            raise Skip("already at the target bitrate")
        # 2026-12-08: a name near the 255-byte limit failed forever with "File name too long" once the marker was added;
        # the marker now replaces the end of the name instead (the hash keeps two long names from sharing a temp file).
        tag = ".homelab-normalizing" + src.suffix
        stem = src.stem
        if len((stem + tag).encode()) > 250:
            h = hashlib.sha1(src.name.encode()).hexdigest()[:8]
            stem = stem.encode()[:250 - len(tag.encode()) - 9].decode(errors="ignore") + "-" + h
        tmp = src.with_name(stem + tag)
        if tmp.exists():
            # Only one pass runs (single-flight lock), so a leftover temp file is from an interrupted
            # encode (agent restart / power cut): remove it instead of skipping the episode forever.
            tmp.unlink(missing_ok=True)
        self._current = str(src)
        try:
            self.log(f"normalize ({prof['name']}): {src}")
            attempts: list[tuple[str, list[str]]] = []
            if prof["name"] == "film" and self.pc_films and self.remote is not None and self._runner is None:
                try:
                    if self.remote.available(wake=True):
                        attempts.append(("pc", []))
                except Exception as e:  # noqa: BLE001 - the PC is optional
                    self.log(f"normalize: gaming PC not usable ({e})")
            if self.hw_ok() and self._runner is None:
                attempts.append(("gpu", self.hw_command(src, tmp, prof, before, True)))
                attempts.append(("gpu-upload", self.hw_command(src, tmp, prof, before, False)))
            attempts.append(("cpu", self.command(src, tmp, prof, before)))
            try:
                for n, (label, cmd) in enumerate(attempts):
                    last = n == len(attempts) - 1
                    try:
                        if label == "pc":
                            hdr = before.get("transfer") in HDR_TRANSFERS
                            maxrate, _ = self.movie_caps(min(int(prof["height"]), int(before.get("height") or prof["height"])))
                            self._current_where = "gaming PC"
                            self.remote.encode(src, tmp, {
                                "codec": "hevc", "quality": self.pc_film_q, "max_height": int(prof["height"]),
                                "ten_bit": bool(hdr or "10" in before.get("pix_fmt", "")), "hdr": bool(hdr),
                                "maxrate": int(maxrate)}, self.timeout * 3, lambda: not self.enabled)
                        else:
                            self._current_where = "this server"
                            self._run(cmd, self.timeout * (3 if prof["name"] == "film" else 1))
                        after = self._probe_fn(tmp)
                        out_bytes = tmp.stat().st_size
                        if label != "cpu" and prof["name"] == "series" and \
                                self._video_bps(tmp, after.get("duration", 0)) > self.max_bps * 1.05:
                            raise Skip(f"GPU result over {self.max_bps // 1_000_000} Mbps")
                        self._verify(before, after, st.st_size, out_bytes, prof)
                        self.last_encoder = label
                        break
                    except Interrupted:
                        raise
                    except (Skip, RuntimeError) as e:
                        tmp.unlink(missing_ok=True)
                        if last:
                            raise
                        self.log(f"normalize: {label} encode not used ({e}); trying the next way")
            except Skip as e:
                self._remember_failed(src, str(e))
                raise
            except RuntimeError as e:
                # ffmpeg itself failed (damaged file, odd stream): do not loop on it every pass.
                self._remember_failed(src, str(e))
                raise
            except Interrupted:
                raise   # not remembered: the next pass encodes it again
            # Hours may have passed: Sonarr can have put a better release here, or the owner deleted it or asked for "original"
            if not src.is_file() or self.fingerprint(src) != started_as or self._high_quality(src.parent):
                raise Skip("the original changed during the conversion: it is left as it is")
            os.chmod(tmp, st.st_mode)
            os.replace(tmp, src)  # atomic: readers see either the whole original or the whole smaller file
            self._remember(src, {"bytes": st.st_size}, {"bytes": out_bytes, "codec": after["codec"], "height": after["height"]})
            return {"path": str(src), "from": st.st_size, "to": out_bytes, "saved": st.st_size - out_bytes}
        finally:
            self._current = ""
            tmp.unlink(missing_ok=True)

    def tick(self, limit: int = 1, path: str = "") -> dict[str, Any]:
        """One non-overlapping pass. Returns immediately when another pass is still running."""
        if not self.enabled:
            return {"ok": False, "reason": "disabled", "busy": False}
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "reason": "busy", "busy": True}
        results: list[dict[str, Any]] = []
        errors: list[str] = []
        try:
            if path:
                targets: list[Path] = [Path(os.path.expanduser(path)).resolve()]
            else:
                targets = self.candidates(limit)
            done = 0
            tried: set[str] = set()
            while targets:
                target = targets.pop(0)
                key = str(target.resolve())
                if key in tried:
                    continue
                tried.add(key)
                done += 1
                try:
                    results.append(self.normalize(target))
                except Skip as e:
                    errors.append(f"{target.name}: {e}")
                except Exception as e:  # noqa: BLE001 - one bad file must not stop the queue
                    errors.append(f"{target.name}: {type(e).__name__}: {e}")
                    self.log(f"normalize failed for {target}: {e}")
                # Continuous backlog: keep going one file at a time until nothing is left (or disabled).
                if not targets and not path and self.continuous and self.enabled and done < max(limit, 1) * 1000:
                    targets = [t for t in self.candidates(len(tried) + 1) if str(t.resolve()) not in tried][:1]
        finally:
            self._lock.release()
        return {"ok": bool(results), "results": results, "skipped": errors, "busy": False}
