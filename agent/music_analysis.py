"""Local, offline music analysis (F82): a rough tempo / loudness / mood guess per track.

ffmpeg decodes at most the first 45 seconds to 8 kHz mono PCM; numpy then estimates an onset envelope and
its autocorrelation (70..180 BPM). This is NOT a trained classifier: `bpm` is a periodic-peak estimate and
`mood` is a hand-written heuristic over tempo, mean loudness and energy variation. When the peak is weak
`bpm` is honestly reported as 0. Results are cached on disk by `iid|mtime` so a re-scan does not re-decode.

ffmpeg may be unavailable (the bundled portable copy is preferred, else whatever is on PATH); failures are
returned as {"error": ...} and never raised into the request handler.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import jsonfile
from server_config import CONFIG_PATH

FILENAME = CONFIG_PATH.parent / "music-analysis.json"
RATE = 8000         # ffmpeg output sample rate
HOP = 1024          # samples between analysis frames
ENV_RATE = 50       # onset envelope resampled to 50 Hz, for sub-frame tempo resolution
WINDOW = 45         # seconds decoded per track
MAX_CACHE = 5000
SOURCE = "ffmpeg+numpy (first 45s)"

_CACHE: dict[str, dict[str, Any]] | None = None
_LOCK = threading.Lock()
_PATH_READY = False


def ffmpeg_bin() -> str:
    """Bare ffmpeg command name, or "" when there is no ffmpeg on this server.

    The PATH injection mirrors converter.py:40-48 (bundled portable ffmpeg first). It is repeated here
    instead of importing converter so this small helper has no dependency on the whole converter stack.
    """
    global _PATH_READY
    if not _PATH_READY:
        local = Path(__file__).resolve().parent.parent / "tools" / "ffmpeg"
        if local.is_dir():
            for bindir in sorted(local.glob("*/bin")):
                if (bindir / "ffmpeg.exe").is_file() or (bindir / "ffmpeg").is_file():
                    os.environ["PATH"] = str(bindir) + os.pathsep + os.environ.get("PATH", "")
                    break
        _PATH_READY = True
    return shutil.which("ffmpeg") or ""


def _load() -> dict[str, dict[str, Any]]:
    global _CACHE
    if _CACHE is None:
        data = jsonfile.load(FILENAME, {})
        _CACHE = ({str(k): dict(v) for k, v in data.items() if isinstance(k, str) and isinstance(v, dict)}
                  if isinstance(data, dict) else {})
    return _CACHE


def cached(iid: str, mtime: Any) -> dict[str, Any] | None:
    row = _load().get(f"{iid}|{mtime}")
    return dict(row) if row is not None else None


def all_cached() -> dict[str, dict[str, Any]]:
    """Every cached analysis, keyed by `iid|mtime` (for a phone's smart shuffle)."""
    with _LOCK:
        return {k: dict(v) for k, v in _load().items()}


def _remember(key: str, result: dict[str, Any]) -> None:
    with _LOCK:
        data = _load()
        data.pop(key, None)
        data[key] = result
        while len(data) > MAX_CACHE:  # insertion order: drop the oldest first
            data.pop(next(iter(data)))
        try:
            jsonfile.save(FILENAME, data)
        except OSError:
            pass  # a read-only disk must not lose the result for this request


def _tempo(flux: "Any", np: "Any") -> float:
    """Autocorrelation peak of the onset envelope, in BPM; 0 when there is no confident peak."""
    times = np.arange(len(flux), dtype=np.float64) * (HOP / RATE)
    grid = np.arange(0.0, float(times[-1]), 1.0 / ENV_RATE)
    if len(grid) < 8:
        return 0.0
    env = np.interp(grid, times, flux).astype(np.float64)
    env -= env.mean()
    power = float(np.dot(env, env))
    if power <= 1e-12:
        return 0.0
    corr = np.correlate(env, env, mode="full")[len(env) - 1:]
    corr /= power
    lo = max(2, int(ENV_RATE * 60.0 / 180.0))       # 180 BPM -> 17 frames
    hi = min(len(corr) - 2, int(ENV_RATE * 60.0 / 70.0))  # 70 BPM -> 42 frames
    if hi <= lo:
        return 0.0
    lags = np.arange(lo, hi + 1)
    scores = corr[lags]
    peak = float(scores.max())
    if peak < 0.20 or peak < 1.35 * float(scores.mean()):
        return 0.0  # flat / noisy envelope: do not pretend we found a beat
    idx = int(scores.argmax())
    lag = float(lags[idx])
    if 0 < idx < len(scores) - 1:  # parabolic interpolation between neighbouring lags
        a, b, c = float(scores[idx - 1]), peak, float(scores[idx + 1])
        den = a - 2.0 * b + c
        if den:
            lag = max(lo, min(hi, lag + 0.5 * (a - c) / den))
    return round(60.0 * ENV_RATE / lag, 1)


def analyze_path(path: str | Path, iid: str, mtime: Any) -> dict[str, Any]:
    """Analyze one file (cached by id+mtime). Always returns a dict, never raises."""
    key = f"{iid}|{mtime}"
    hit = cached(iid, mtime)
    if hit is not None and "error" not in hit:
        return hit
    try:
        import numpy as np  # available in the agent venv; kept local so the module imports without it

        exe = ffmpeg_bin()
        if not exe:
            raise RuntimeError("ffmpeg is not available on the server")
        cmd = [exe, "-nostdin", "-v", "error", "-t", str(WINDOW), "-i", str(path),
               "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
        proc = subprocess.run(cmd, capture_output=True, timeout=90, check=False)
        if not proc.stdout:
            detail = (proc.stderr or b"").decode("utf-8", "replace").strip()[-200:]
            raise RuntimeError(detail or f"ffmpeg exited with {proc.returncode}")
        samples = np.frombuffer(proc.stdout, dtype="<i2").astype(np.float32) / 32768.0
        if samples.size < HOP * 8:
            raise ValueError("too little audio to analyse")
        frames = np.lib.stride_tricks.sliding_window_view(samples, HOP)[::HOP]
        rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1) + 1e-12)

        # Spectral-flux-like onset strength: only positive energy changes count as onsets.
        mag = np.abs(np.fft.rfft(frames * np.hanning(HOP).astype(np.float32), axis=1))
        flux = np.zeros(len(frames), dtype=np.float32)
        flux[1:] = np.maximum(0.0, np.diff(mag, axis=0)).sum(axis=1)
        peak = float(flux.max())
        if peak > 0:
            flux /= peak

        bpm = _tempo(flux, np)
        mean_e = float(rms.mean())
        variability = float(rms.std()) / (mean_e + 1e-9)
        dbfs = round(float(20.0 * np.log10(mean_e + 1e-9)), 1)

        # Heuristic, not a trained mood classifier: tempo + mean loudness + how much the loudness jumps.
        if mean_e <= 0.04 or (0 < bpm <= 92 and mean_e <= 0.10 and variability <= 0.8):
            mood = "calm"
        elif (bpm >= 120 and mean_e >= 0.08) or (mean_e >= 0.14 and variability >= 0.35):
            mood = "energetic"
        else:
            mood = "steady"
        result = {"bpm": bpm, "mood": mood, "dbfs": dbfs, "energy": round(mean_e, 4),
                  "source": SOURCE, "at": int(time.time() * 1000)}
    except Exception as e:  # noqa: BLE001 - a bad file must not fail the whole batch job
        result = {"error": str(e) or e.__class__.__name__}
    if "error" not in result:
        _remember(key, result)  # errors are not cached: a later retry can succeed
    return dict(result)
