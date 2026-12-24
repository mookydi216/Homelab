"""Is the owner using the system? (task A1, owner: "downloads can run during the day, but keep heavy stuff that reduces
user experience for when I'm not using it - not only at night but at school or work").

State: using (something is playing now) | home_idle | away (phone not at home, or on a trip, or HA says not_home) |
asleep (quiet hours). Heavy work (encodes, sweeps, caption jobs) waits only while `using`; downloads never wait.
Pure `decide()`; `heavy_wait()` is what other modules call (cached 20 s, fed by `set_provider`). Tests: test_assistant_presence.py.
"""

from __future__ import annotations

import time
from typing import Any, Callable

FRESH_S = 40 * 60          # a phone position older than this says nothing
_provider: Callable[[], dict[str, Any]] | None = None
_cache: tuple[float, dict[str, Any]] = (0.0, {})


def decide(sig: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    """sig: playing(bool), remote_stream(bool), sensors(latest dict), ha_person(str|''), quiet(list[int,int]), override_until(float), enabled(bool)."""
    now = time.time() if now is None else now
    if not sig.get("enabled", True):
        return {"state": "away", "why": "heavy-work rule is off"}
    if float(sig.get("override_until") or 0) > now:
        return {"state": "away", "why": "you asked to run heavy work now"}
    if sig.get("playing"):
        return {"state": "using", "why": "something is playing" + (" (streaming from outside)" if sig.get("remote_stream") else "")}
    s = sig.get("sensors") or {}
    fresh = s.get("fix_ts") and now - float(s["fix_ts"]) < FRESH_S
    if fresh:
        place, act = str(s.get("place") or ""), str(s.get("activity") or "")
        if act == "vehicle":
            return {"state": "away", "why": "on a trip"}
        if place and place != "home":
            return {"state": "away", "why": f"at {place}"}
        if not place:
            return {"state": "away", "why": "out and about"}
    elif str(sig.get("ha_person") or "") == "not_home":
        return {"state": "away", "why": "Home Assistant says nobody is home"}
    lo, hi = (sig.get("quiet") or [1, 7])[:2]
    h = time.localtime(now).tm_hour
    if (lo <= h < hi) if lo <= hi else (h >= lo or h < hi):   # 23-7 goes over midnight
        return {"state": "asleep", "why": "quiet hours"}
    return {"state": "home_idle", "why": "home, nothing playing"}


def set_provider(fn: Callable[[], dict[str, Any]] | None) -> None:
    global _provider, _cache
    _provider, _cache = fn, (0.0, {})


def current(now: float | None = None) -> dict[str, Any]:
    global _cache
    now = time.time() if now is None else now
    if now - _cache[0] < 20 and _cache[1]:
        return _cache[1]
    try:
        out = decide(_provider() if _provider else {}, now)
    except Exception:  # noqa: BLE001 - never let a signal failure stop (or start) heavy work by accident
        out = {"state": "home_idle", "why": "signals unavailable"}
    _cache = (now, out)
    return out


def heavy_wait() -> bool:
    """True while heavy work should pause."""
    return current()["state"] == "using"
