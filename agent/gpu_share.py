"""D2: GPU time-sharing while a game runs on the gaming PC.

`decide(sample, running, manual_stop)` -> {allow, stop, why, caps}. A light game leaves room for background GPU jobs
(encodes, whisper, Ollama, manga translation) under a cap; ANY limit reached stops them at once. A manual stop wins.
Sample: {game(bool), gpu_util(%), vram_free_mb, power_w, power_limit_w, frame_ms, frame_ms_base}. Without a game the GPU is free.
Tests: test_gpu_share.py.
"""

from __future__ import annotations

from typing import Any

CAPS = {"gpu_pct": 30, "vram_mb": 3072}
STOP_UTIL, STOP_VRAM_FREE, STOP_POWER_FRAC, STOP_FRAME_RISE = 90, 1024, 0.95, 0.15
HEAVY_UTIL = 85


def decide(sample: dict[str, Any], running: bool = False, manual_stop: bool = False) -> dict[str, Any]:
    if manual_stop:
        return {"allow": False, "stop": running, "why": "stopped by you", "caps": CAPS}
    if not sample.get("game"):
        return {"allow": True, "stop": False, "why": "no game running", "caps": {"gpu_pct": 100, "vram_mb": 0}}
    util = float(sample.get("gpu_util") or 0)
    free = float(sample.get("vram_free_mb") or 0)
    pw, lim = float(sample.get("power_w") or 0), float(sample.get("power_limit_w") or 0)
    ft, base = float(sample.get("frame_ms") or 0), float(sample.get("frame_ms_base") or 0)
    if util > STOP_UTIL:
        return {"allow": False, "stop": running, "why": f"GPU at {util:.0f} % - the game needs it", "caps": CAPS}
    if free < STOP_VRAM_FREE:
        return {"allow": False, "stop": running, "why": f"only {free:.0f} MB video memory free", "caps": CAPS}
    if lim and pw >= lim * STOP_POWER_FRAC:
        return {"allow": False, "stop": running, "why": "GPU power is near its limit", "caps": CAPS}
    if base and ft > base * (1 + STOP_FRAME_RISE):
        return {"allow": False, "stop": running, "why": f"frame time up {int((ft / base - 1) * 100)} %", "caps": CAPS}
    if util > HEAVY_UTIL:
        return {"allow": False, "stop": False, "why": "heavy game", "caps": CAPS}
    return {"allow": True, "stop": False, "why": "light game: background GPU jobs allowed under a cap", "caps": CAPS}
