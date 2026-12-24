"""I6: ambience generated on the server (no downloads): rain, brown noise, ocean, cafe murmur, fire crackle.

`render(kind, seconds, rate)` -> int16 numpy array, loop-safe (the end is cross-faded into the start); `wav_bytes()` wraps it for
streaming. Layered noise only - deterministic with a seed. Tests: test_soundscape.py.
"""

from __future__ import annotations

import io
import wave

import numpy as np

KINDS = ("rain", "brown", "ocean", "cafe", "fire")


def _lp(x: np.ndarray, k: int) -> np.ndarray:
    """Moving average of k samples (= np.convolve(x, ones(k) / k, "same"), but as quick for a wide window as for a small one)."""
    total = np.concatenate(([0.0], np.cumsum(x)))
    end = np.arange(len(x)) + (k - 1) // 2 + 1
    return (total[np.minimum(end, len(x))] - total[np.maximum(end - k, 0)]) / k


def _norm(x: np.ndarray, peak: float = 0.6) -> np.ndarray:
    m = float(np.max(np.abs(x))) or 1.0
    return x / m * peak


def _loop(x: np.ndarray, fade: int) -> np.ndarray:
    """Cross-fade the tail into the head so the clip repeats with no click."""
    fade = min(fade, len(x) // 4)
    w = np.linspace(0, 1, fade)
    out = x[:-fade].copy()
    out[:fade] = out[:fade] * w + x[-fade:] * (1 - w)
    return out


def render(kind: str, seconds: float = 30.0, rate: int = 22050, seed: int = 1) -> np.ndarray:
    if kind not in KINDS:
        raise ValueError("kind: " + ", ".join(KINDS))
    n = int(seconds * rate) + int(2 * rate)
    rng = np.random.default_rng(seed)
    white = rng.standard_normal(n)
    t = np.arange(n) / rate
    if kind == "brown":
        x = np.cumsum(white)
        x -= _lp(x, rate // 2)
    elif kind == "rain":
        x = white - _lp(white, 6)                                   # hiss
        drops = (rng.random(n) > 0.9992) * rng.standard_normal(n) * 4
        x = x + _lp(drops, 8)
    elif kind == "ocean":
        swell = 0.55 + 0.45 * np.sin(2 * np.pi * t / 9.0 + rng.random() * 6.28)
        x = _lp(white, 40) * swell
    elif kind == "cafe":
        x = _lp(white, 12) * (0.6 + 0.4 * np.sin(2 * np.pi * t / 3.7)) + _lp(rng.standard_normal(n), 30)
        clinks = (rng.random(n) > 0.99985) * 3.0
        x = x + _lp(clinks * rng.standard_normal(n), 3)
    else:  # fire
        x = _lp(white, 25) * 0.6
        x = x + (rng.random(n) > 0.9995) * rng.standard_normal(n) * 3
    x = _loop(_norm(x), 2 * rate)
    return (x[: int(seconds * rate)] * 32767).astype(np.int16)


def wav_bytes(samples: np.ndarray, rate: int = 22050) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.tobytes())
    return buf.getvalue()
