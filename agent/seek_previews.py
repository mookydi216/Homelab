"""Little pictures above the seek bar (2026-12-19, owner's pick 13). One picture sheet per film or episode, made the first time
somebody plays it: about 200 frames, each taken by jumping into the file, so the whole film is never read."""

from __future__ import annotations

import io
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import jsonfile

W, COLS, MOST = 192, 10, 200
DIR = Path.home() / ".cache" / "homelab-previews"
CACHE_MAX = 400 << 20
_busy: dict[str, float] = {}
_lock = threading.Lock()
_one = threading.Semaphore(1)


def plan(seconds: float) -> tuple[float, int]:
    """(seconds between pictures, how many)."""
    step = max(10.0, seconds / MOST)
    return step, max(1, int(seconds // step))


def frame(path: Path, at: float) -> bytes:
    p = subprocess.run(["nice", "-n", "15", "ffmpeg", "-v", "error", "-skip_frame", "nokey", "-ss", f"{at:.1f}", "-i", str(path), "-map", "0:v:0", "-frames:v", "1", "-an", "-sn",
                        "-vf", f"scale={W}:-2", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "6", "-"], capture_output=True, timeout=40, check=False)
    return p.stdout


def make(key: str, path: Path, seconds: float) -> dict[str, Any]:
    from PIL import Image
    step, n = plan(seconds)
    sheet, h, got, misses = None, 0, 0, 0
    for i in range(n):
        try:
            im = Image.open(io.BytesIO(frame(path, i * step + step / 2))).convert("RGB")
        except (OSError, subprocess.SubprocessError):
            misses += 1
            if misses > 8 and not got:
                raise ValueError("no pictures could be read from this file") from None
            continue
        if sheet is None:
            h = im.height
            sheet = Image.new("RGB", (W * COLS, h * -(-n // COLS)))
        sheet.paste(im.resize((W, h)), (i % COLS * W, i // COLS * h))
        got += 1
    if sheet is None:
        raise ValueError("no pictures could be read from this file")
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = DIR / f"{key}.tmp"
    sheet.save(tmp, "JPEG", quality=70)
    tmp.replace(DIR / f"{key}.jpg")
    info = {"step": step, "count": n, "cols": COLS, "w": W, "h": h}
    jsonfile.save(DIR / f"{key}.json", info)
    return info


def tidy() -> None:
    fs = sorted(DIR.glob("*.jpg"), key=lambda f: -f.stat().st_mtime)
    used = 0
    for f in fs:
        used += f.stat().st_size
        if used > CACHE_MAX:
            f.unlink(missing_ok=True)
            f.with_suffix(".json").unlink(missing_ok=True)


def get(iid: str, find: Any) -> dict[str, Any]:  # noqa: ANN401
    """The sheet's facts, or {state: "making"} while it is made in the background. find() -> (file, seconds)."""
    if not re.fullmatch(r"[A-Za-z0-9-]{8,64}", iid):
        raise ValueError("bad id")
    info = jsonfile.load(DIR / f"{iid}.json", None)
    if info and (DIR / f"{iid}.jpg").exists():
        return {"state": "ready", **info}
    with _lock:
        if iid in _busy:
            t = _busy[iid]
            if t == 0 or time.time() < t:           # running, or failed less than an hour ago
                return {"state": "making" if t == 0 else "none"}
        _busy[iid] = 0

    def work() -> None:
        try:
            with _one:
                path, seconds = find()
                if not path or seconds < 120:
                    raise ValueError("too short, or not on this computer")
                make(iid, path, seconds)
                tidy()
            _busy.pop(iid, None)
        except Exception:  # noqa: BLE001 - the film plays without pictures
            _busy[iid] = time.time() + 3600
    threading.Thread(target=work, daemon=True, name="seek-previews").start()
    return {"state": "making"}


def sheet(iid: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9-]{8,64}", iid):
        raise ValueError("bad id")
    return (DIR / f"{iid}.jpg").read_bytes()
