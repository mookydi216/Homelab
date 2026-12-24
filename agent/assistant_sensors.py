"""Where the owner is and what the phone senses (owner 2026-12-02: "add GPS and other sensors for the assistant to
know position and etc.").

The phone (and later the watch) sends one small sample every few minutes through `POST /v1/assistant/sensors`:
position, speed, battery, network kind, steps today, light, pressure. This module turns a sample into

* the owner's named place ("home", "school", "work", ...) from the places the owner saved (or said:
  "this is school" saves the current position),
* an activity word (still / walking / running / vehicle) from speed,
* events for the habit engine: `place_enter`, `place_leave`, `trip_start`, `trip_end`, so rules like "leaving school
  -> queue the bus-ride chapters" can be learned,
* one latest-state record the chat prompt and the trip planner read.

Pure functions only (no network, no DB writes except through the AssistantDB handed in); tests: test_assistant_sensors.py.
Privacy: positions never leave the server; the latest record is overwritten, events keep only the place NAME and
a coarse position rounded to ~1 km, never the exact coordinates.
"""

from __future__ import annotations

import math
import time
from typing import Any

DEFAULT_RADIUS_M = 150
MAX_PLACES = 30


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _f(v: Any, lo: float, hi: float) -> float | None:  # noqa: ANN401
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if lo <= x <= hi and not math.isnan(x) else None


def clean_places(raw: Any) -> list[dict[str, Any]]:  # noqa: ANN401
    """Validate the saved places: [{name, lat, lon, radius}] (radius metres, 30..2000)."""
    out: list[dict[str, Any]] = []
    for p in raw if isinstance(raw, list) else []:
        if not isinstance(p, dict):
            continue
        name = str(p.get("name") or "").strip().lower()[:40]
        lat, lon = _f(p.get("lat"), -90, 90), _f(p.get("lon"), -180, 180)
        if not name or lat is None or lon is None:
            continue
        rad = _f(p.get("radius"), 30, 2000) or DEFAULT_RADIUS_M
        out.append({"name": name, "lat": round(lat, 6), "lon": round(lon, 6), "radius": int(rad)})
    return out[:MAX_PLACES]


def nearest_place(lat: float, lon: float, places: list[dict[str, Any]]) -> str:
    """The name of the saved place the position is inside (the closest one when several overlap), else ''."""
    best, best_d = "", 1e18
    for p in places:
        d = haversine_m(lat, lon, p["lat"], p["lon"])
        if d <= p["radius"] and d < best_d:
            best, best_d = p["name"], d
    return best


def activity(speed_mps: float | None, prev_activity: str = "") -> str:
    """still < 0.6 m/s, walking < 2.2, running < 4.5, else vehicle. A little hysteresis so it doesn't flicker."""
    if speed_mps is None:
        return prev_activity or "unknown"
    s = max(0.0, speed_mps)
    if s < 0.6:
        return "still"
    if s < 2.2:
        return "walking"
    if s < 4.5:
        return "vehicle" if prev_activity == "vehicle" and s > 3.5 else "running"
    return "vehicle"


def clean_sample(body: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    """Keep only known, in-range fields. lat/lon are optional (a sample may be battery-only)."""
    now = time.time() if now is None else now
    s: dict[str, Any] = {"ts": now}
    lat, lon = _f(body.get("lat"), -90, 90), _f(body.get("lon"), -180, 180)
    if lat is not None and lon is not None:
        s.update(lat=lat, lon=lon)
        for k, lo, hi in (("acc", 0, 100000), ("speed", 0, 200), ("alt", -500, 10000), ("bearing", 0, 360)):
            v = _f(body.get(k), lo, hi)
            if v is not None:
                s[k] = round(v, 1)
    for k, lo, hi in (("batt", 0, 100), ("steps", 0, 500000), ("light", 0, 200000), ("pressure", 300, 1100), ("hr", 20, 240)):
        v = _f(body.get(k), lo, hi)
        if v is not None:
            s[k] = int(v) if k in ("batt", "steps", "hr") else round(v, 1)
    if "chg" in body:
        s["chg"] = bool(body.get("chg"))
    net = str(body.get("net") or "").lower()
    if net in ("wifi", "cell", "none", "ethernet"):
        s["net"] = net
    return s


def coarse(lat: float, lon: float) -> list[float]:
    """~1 km grid, for events (never the exact position)."""
    return [round(lat, 2), round(lon, 2)]


def update(prev: dict[str, Any], sample: dict[str, Any], places: list[dict[str, Any]]) -> tuple[dict[str, Any], list[tuple[str, str, str]]]:
    """-> (new latest record, events [(kind, subject, value)]).

    A battery-only sample keeps the last position (marked stale by its own `fix_ts`)."""
    latest = dict(prev or {})
    events: list[tuple[str, str, str]] = []
    for k, v in sample.items():
        latest[k] = v
    if "lat" in sample:
        latest["fix_ts"] = sample["ts"]
        place = nearest_place(sample["lat"], sample["lon"], places)
        was = str(prev.get("place") or "") if prev else ""
        if place != was:
            if was:
                events.append(("place_leave", was, ""))
            if place:
                events.append(("place_enter", place, ""))
                latest["place_since"] = sample["ts"]
            else:
                latest["place_since"] = 0
        latest["place"] = place
        act = activity(sample.get("speed"), str(prev.get("activity") or "") if prev else "")
        was_act = str(prev.get("activity") or "") if prev else ""
        if act == "vehicle" and was_act != "vehicle":
            events.append(("trip_start", place or was, ""))
        elif was_act == "vehicle" and act != "vehicle":
            events.append(("trip_end", place, ""))
        latest["activity"] = act
    return latest, events


def describe(latest: dict[str, Any], now: float | None = None) -> str:
    """One plain sentence for the chat prompt / "where am I?"."""
    if not latest or "ts" not in latest:
        return "I have no position from the phone yet."
    now = time.time() if now is None else now
    bits: list[str] = []
    fix = float(latest.get("fix_ts") or 0)
    if fix and now - fix < 6 * 3600:
        place = str(latest.get("place") or "")
        since = float(latest.get("place_since") or 0)
        if place:
            t = time.strftime("%H:%M", time.localtime(since)) if since else ""
            bits.append(f"At {place}" + (f" since {t}" if t else ""))
        else:
            bits.append("Out and about (not at a saved place)")
        act = str(latest.get("activity") or "")
        if act and act not in ("unknown", "still"):
            bits.append(act)
        age = int((now - fix) / 60)
        if age >= 10:
            bits.append(f"last position {age} min ago")
    else:
        bits.append("No recent position")
    if "batt" in latest:
        bits.append(f"phone battery {latest['batt']} %" + (" charging" if latest.get("chg") else ""))
    if latest.get("net"):
        bits.append({"wifi": "on Wi-Fi", "cell": "on mobile data", "none": "offline", "ethernet": "wired"}.get(latest["net"], ""))
    if "steps" in latest:
        bits.append(f"{latest['steps']} steps today")
    return ", ".join(b for b in bits if b) + "."


def public_view(latest: dict[str, Any]) -> dict[str, Any]:
    """What the routes return: everything the phone sent, plus the sentence."""
    return {**(latest or {}), "text": describe(latest)}
