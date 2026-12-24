"""Home & away (location automations): is the owner home, and what happens when they arrive or leave.

The phones that switched "Home & away" on send a small reading now and then (`POST /v1/presence/report`): a coarse
position (network location, not GPS), the Wi-Fi name they are on, and - added by the agent - whether the request came in
over the home network. Each reading becomes a vote:
  * on a home Wi-Fi (its SSID is in `ssids`) or talking to the agent over the home LAN    -> home
  * within `radius_m` of the home point                                                     -> home
  * further than radius + max(50 m, accuracy) away (a hysteresis band, so a fix wobbling at the edge does nothing) -> away
  * anything else (no home set, a poor fix, inside the band)                                -> no vote
A phone only changes state after TWO consistent votes at least MIN_GAP_S apart, and never sooner than DWELL_S after its
last change - no flapping. The household is home while any fresh phone is home and away when every fresh phone is away;
that change is the arrive / leave event the rules react to. The first state ever learned runs no rules.

Pure logic + a JSON file, unit-tested in test_presence.py; the actions (Home Assistant, Ring, backups, the gaming PC) live
in routes_presence.py.
"""

from __future__ import annotations

import datetime as dt
import math
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

import jsonfile

DEFAULT_RADIUS_M = 150
MIN_RADIUS_M, MAX_RADIUS_M = 50, 2000
MIN_GAP_S = 20          # two votes closer than this count as one
DWELL_S = 180           # a phone stays in a new state at least this long before it can change again
FRESH_S = 6 * 3600      # a phone silent for longer than this no longer counts
RECHECK_S = 60          # while a change waits for its second reading, ask the phone to look again this soon
WORST_ACC_M = 2000      # a fix less accurate than this gives no vote
HISTORY_KEEP = 60

DEFAULT_RULES: list[dict[str, Any]] = [
    {"id": "arrive_lights", "when": "arrive", "what": "lights_on", "on": True, "entities": [], "after_sunset": True,
     "title": "Lights on", "sub": "Home Assistant lights, only after sunset"},
    {"id": "arrive_ring_mute", "when": "arrive", "what": "ring_mute", "on": True,
     "title": "Mute Ring motion alerts", "sub": "Doorbell presses still alert"},
    {"id": "arrive_full_speed", "when": "arrive", "what": "full_speed", "on": True,
     "title": "Backups and photo sync at full speed", "sub": "Runs backups due today and syncs this phone's photos now"},
    {"id": "leave_lights", "when": "leave", "what": "lights_off", "on": True, "entities": [],
     "title": "Lights off", "sub": "Home Assistant lights"},
    {"id": "leave_ring_on", "when": "leave", "what": "ring_on", "on": True,
     "title": "Ring motion alerts on", "sub": ""},
    {"id": "leave_gaming_sleep", "when": "leave", "what": "gaming_pc_sleep", "on": True,
     "title": "Gaming PC to sleep", "sub": "If a gaming PC is set up in the agent"},
    {"id": "leave_arm", "when": "leave", "what": "arm", "on": False,
     "title": "Arm", "sub": "While away and armed, every Ring motion or doorbell and every new network device is an alert"},
]
EDITABLE = ("on", "entities", "after_sunset")


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin(math.radians(lat2 - lat1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def sun_elevation(lat: float, lon: float, when: Optional[float] = None) -> float:
    """The sun's elevation in degrees at a place and time (NOAA's simple formula; good to a fraction of a degree)."""
    t = dt.datetime.fromtimestamp(time.time() if when is None else when, dt.timezone.utc)
    day = t.timetuple().tm_yday
    hours = t.hour + t.minute / 60 + t.second / 3600
    g = 2 * math.pi / 365 * (day - 1 + (hours - 12) / 24)
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g) - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g) + 0.000907 * math.sin(2 * g)
            - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    tst = hours * 60 + eqtime + 4 * lon
    ha = math.radians(tst / 4 - 180)
    phi = math.radians(lat)
    cosz = math.sin(phi) * math.sin(decl) + math.cos(phi) * math.cos(decl) * math.cos(ha)
    return 90 - math.degrees(math.acos(max(-1.0, min(1.0, cosz))))


def is_dark(lat: float, lon: float, when: Optional[float] = None) -> bool:
    """After sunset / before sunrise (the sun's upper edge below the horizon)."""
    return sun_elevation(lat, lon, when) < -0.833


def norm_ssid(s: Any) -> str:
    s = str(s or "").strip()
    if len(s) >= 2 and s[0] == s[-1] == '"':  # Android quotes it
        s = s[1:-1]
    return "" if s in ("<unknown ssid>", "0x") else s[:64]


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


class Presence:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.lock = threading.RLock()
        self.state: dict[str, Any] = jsonfile.load(self.path, {})
        self.state.setdefault("home", {})
        self.state.setdefault("status", {"state": "unknown", "since": 0})
        self.state.setdefault("devices", {})
        self.state.setdefault("history", [])
        self.state.setdefault("armed", {"on": False, "since": 0})
        saved = {r["id"]: r for r in self.state.get("rules", []) if isinstance(r, dict) and "id" in r}
        self.state["rules"] = [{**d, **{k: saved[d["id"]][k] for k in EDITABLE if k in saved.get(d["id"], {})}} for d in DEFAULT_RULES]

    def _save(self) -> None:
        jsonfile.save(self.path, self.state)

    # ------------------------------------------------------------------ home
    @property
    def home(self) -> dict[str, Any]:
        return self.state["home"]

    def set_home(self, lat: Any = None, lon: Any = None, radius_m: Any = None, ssids: Optional[list[Any]] = None,
                 add_ssid: Any = None, now: Optional[float] = None) -> dict[str, Any]:
        with self.lock:
            h = self.state["home"]
            la, lo = _num(lat), _num(lon)
            if lat is not None or lon is not None:
                if la is None or lo is None or not (-90 <= la <= 90 and -180 <= lo <= 180):
                    raise ValueError("send lat and lon of the home point")
                h.update(lat=round(la, 6), lon=round(lo, 6), set_at=int(time.time() if now is None else now))
            if radius_m is not None:
                r = _num(radius_m)
                if r is None:
                    raise ValueError("radius_m must be a number of metres")
                h["radius_m"] = int(max(MIN_RADIUS_M, min(MAX_RADIUS_M, r)))
            h.setdefault("radius_m", DEFAULT_RADIUS_M)
            if ssids is not None:
                h["ssids"] = sorted({n for n in (norm_ssid(s) for s in ssids) if n})[:10]
            if add_ssid is not None and norm_ssid(add_ssid):
                h["ssids"] = sorted(set(h.get("ssids", [])) | {norm_ssid(add_ssid)})[:10]
            h.setdefault("ssids", [])
            self.log("home_set", "Home set: " + ", ".join(filter(None, [
                f"{h['radius_m']} m around the point" if "lat" in h else "", ("Wi-Fi " + ", ".join(h["ssids"])) if h["ssids"] else ""])), now=now)
            self._save()
            return dict(h)

    def clear_home(self) -> None:
        with self.lock:
            self.state["home"] = {}
            self._save()

    # ------------------------------------------------------------------ readings
    def vote(self, reading: dict[str, Any]) -> tuple[Optional[str], str]:
        """("home" | "away" | None, why) for one reading."""
        h = self.home
        ssid = norm_ssid(reading.get("ssid"))
        if ssid and ssid in h.get("ssids", []):
            return "home", f"on home Wi-Fi {ssid}"
        if reading.get("lan"):
            return "home", "on the home network"
        lat, lon, acc = _num(reading.get("lat")), _num(reading.get("lon")), _num(reading.get("acc"))
        if lat is None or lon is None or "lat" not in h:
            return None, "no position" if "lat" in h else "home not set"
        acc = max(0.0, acc if acc is not None else 100.0)
        if acc > WORST_ACC_M:
            return None, f"position too rough (±{int(acc)} m)"
        d = haversine_m(h["lat"], h["lon"], lat, lon)
        radius = h.get("radius_m", DEFAULT_RADIUS_M)
        if d <= radius:
            return "home", f"{int(d)} m from home"
        if d >= radius + max(50.0, min(acc, 500.0)):
            return "away", f"{int(d)} m from home" if d < 10_000 else f"{d / 1000:.0f} km from home"
        return None, f"{int(d)} m from home (at the edge)"

    def report(self, device_id: str, reading: dict[str, Any], name: str = "", now: Optional[float] = None) -> dict[str, Any]:
        """One phone's reading. Returns {state, since, device_state, event ("arrive"|"leave"|"learned"|""),
        device_event ("home"|"away"|""), recheck_s, why}."""
        now = time.time() if now is None else now
        with self.lock:
            v, why = self.vote(reading)
            d = self.state["devices"].setdefault(device_id, {"state": "unknown", "since": 0})
            d.update(name=(name or d.get("name") or "Phone")[:60], t=int(now), why=why, vote=v or "")
            dev_event = ""
            if v is None or v == d["state"]:
                if v is not None:
                    d.pop("pend", None)
            else:
                p = d.get("pend")
                if not p or p.get("v") != v:
                    d["pend"] = {"v": v, "n": 1, "t": now, "last": now}
                elif now - p["last"] >= MIN_GAP_S:
                    p.update(n=p["n"] + 1, last=now)
                p = d["pend"]
                if p["n"] >= 2 and (d["state"] == "unknown" or now - d.get("since", 0) >= DWELL_S):
                    d.update(state=v, since=int(now))
                    d.pop("pend", None)
                    dev_event = v
            event = self._aggregate(now)
            self._save()
            return {"state": self.state["status"]["state"], "since": self.state["status"]["since"], "device_state": d["state"],
                    "event": event, "device_event": dev_event, "why": why,
                    "recheck_s": RECHECK_S if d.get("pend") else 0}

    def _aggregate(self, now: float) -> str:
        fresh = [d for d in self.state["devices"].values() if now - d.get("t", 0) <= FRESH_S and d["state"] in ("home", "away")]
        if not fresh:
            return ""
        new = "home" if any(d["state"] == "home" for d in fresh) else "away"
        st = self.state["status"]
        if new == st["state"]:
            return ""
        old = st["state"]
        self.state["status"] = {"state": new, "since": int(now)}
        if old == "unknown":
            self.log("learned", f"Now {'home' if new == 'home' else 'away'} (first reading - no rules run)", now=now)
            return "learned"
        event = "arrive" if new == "home" else "leave"
        who = next((d.get("name", "") for d in fresh if d["state"] == new and d.get("since") == int(now)), "")
        self.log(event, ("Arrived home" if event == "arrive" else "Left home") + (f" ({who})" if who else ""), now=now)
        return event

    def forget_device(self, device_id: str) -> bool:
        with self.lock:
            gone = self.state["devices"].pop(device_id, None) is not None
            self._save()
            return gone

    # ------------------------------------------------------------------ rules, arm, history
    def rules(self, when: str = "") -> list[dict[str, Any]]:
        return [dict(r) for r in self.state["rules"] if not when or r["when"] == when]

    def rule(self, rid: str) -> Optional[dict[str, Any]]:
        return next((dict(r) for r in self.state["rules"] if r["id"] == rid), None)

    def update_rule(self, rid: str, change: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            r = next((x for x in self.state["rules"] if x["id"] == rid), None)
            if r is None:
                raise KeyError(rid)
            if "on" in change:
                r["on"] = bool(change["on"])
            if "after_sunset" in change and "after_sunset" in r:
                r["after_sunset"] = bool(change["after_sunset"])
            if "entities" in change and "entities" in r:
                ents = change["entities"]
                if not isinstance(ents, list):
                    raise ValueError("entities is a list of light entity ids (empty = every light)")
                r["entities"] = [str(e) for e in ents if isinstance(e, str) and e.startswith("light.")][:40]
            self._save()
            return dict(r)

    def set_armed(self, on: bool, why: str = "", now: Optional[float] = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        with self.lock:
            if bool(on) != self.state["armed"]["on"]:
                self.state["armed"] = {"on": bool(on), "since": int(now)}
                self.log("arm", ("Armed" if on else "Disarmed") + (f" ({why})" if why else ""), now=now)
                self._save()
            return dict(self.state["armed"])

    @property
    def armed(self) -> dict[str, Any]:
        return dict(self.state["armed"])

    def log(self, kind: str, text: str, ok: Optional[bool] = None, now: Optional[float] = None) -> None:
        with self.lock:
            e: dict[str, Any] = {"t": int(time.time() if now is None else now), "kind": kind, "text": text[:200]}
            if ok is not None:
                e["ok"] = bool(ok)
            self.state["history"] = (self.state["history"] + [e])[-HISTORY_KEEP:]
            self._save()

    def view(self, now: Optional[float] = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        with self.lock:
            devs = [{"id": k, "name": d.get("name", ""), "state": d["state"], "since": d.get("since", 0), "last": d.get("t", 0),
                     "why": d.get("why", ""), "fresh": now - d.get("t", 0) <= FRESH_S,
                     "pending": (d.get("pend") or {}).get("v", "")} for k, d in self.state["devices"].items()]
            return {"home": dict(self.home), "state": self.state["status"]["state"], "since": self.state["status"]["since"],
                    "armed": self.armed, "devices": sorted(devs, key=lambda x: -x["last"]), "rules": self.rules(),
                    "history": list(reversed(self.state["history"]))}


# --------------------------------------------------------------------------- status helpers
STATE_WORDS = {"home": "Home", "away": "Away", "unknown": "Not known yet"}


def state_word(state: str) -> str:
    """A friendly word for the household state, for a watch / home card."""
    key = str(state or "unknown").lower()
    return STATE_WORDS.get(key, key.title())


def when_label(when: str) -> str:
    """A friendly label for a rule's trigger."""
    return {"arrive": "When you get home", "leave": "When you leave home"}.get(str(when), str(when or "unknown").title())


def rules_for(rules: list[dict[str, Any]], when: str) -> list[dict[str, Any]]:
    """The automation rules for one trigger ('arrive' / 'leave')."""
    return [r for r in (rules or []) if r.get("when") == when]


def rules_summary(rules: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts of on / off arrive and leave rules, plus a one-liner."""
    rows = rules or []
    on = sum(1 for r in rows if r.get("on"))
    return {"total": len(rows), "on": on, "off": len(rows) - on,
            "arrive": sum(1 for r in rows if r.get("when") == "arrive" and r.get("on")),
            "leave": sum(1 for r in rows if r.get("when") == "leave" and r.get("on")),
            "text": f"{on} of {len(rows)} rules on"}


def view_line(view: dict[str, Any]) -> str:
    """One-line presence status for a watch glance: household state, armed and active phones."""
    v = view or {}
    fresh = [d for d in (v.get("devices") or []) if d.get("fresh")]
    home = sum(1 for d in fresh if d.get("state") == "home")
    bits = [f"Household: {state_word(v.get('state'))}"]
    armed = v.get("armed") or {}
    if armed.get("on"):
        bits.append("armed")
    bits.append(f"{home}/{len(fresh)} phone(s) home")
    return " · ".join(bits)
