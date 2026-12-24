"""Find-my-watch relay (Pillar 9).

A small store-and-forward so a phone can find a watch it is NOT paired to. The watch reports its
position + battery to the agent (over its own Wi-Fi or LTE); a finder phone — a completely separate
connection — reads the last known position and shows it on a map. Nothing talks directly between the
two devices: the agent is the meeting point, exactly like every other homelab feature.

Design goals the client leans on:
  * Little power / data. The watch decides WHEN to send (it only burns GPS when it has actually moved
    more than `min_move` metres, otherwise a tiny battery-only heartbeat). The server just stores the
    newest sample per device and hands back *directives* on every report so the watch knows the current
    interval, distance threshold, whether a viewer is currently watching, and whether a short "boost"
    (faster updates on demand) is in effect.
  * Silence. Either device can pause sharing; the watch obeys the flag and withholds its coordinates
    (still reporting battery so you know it is alive).
  * A viewer warning. When a finder phone fetches the position, we remember it for a few seconds; the
    watch sees `watched: true` on its next report and can warn its wearer.

Pure logic + a JSON state file, so it is fully unit-testable (the HTTP layer is a thin wrapper in
agent.py). The *decoy* location feature is deliberately NOT here: the watch fakes its own coordinates
locally and reports them as real, so to this relay and to the phone a decoy looks exactly like a
normal fix — which is the whole point.

Phones (find my phone) use the same relay: a phone reports only while its owner has switched "share this phone's
location" on (`consent`), and switching it off deletes the stored position. A phone can be put in *lost mode*
(a message on its screen, fast updates) and asked for one fresh fix; both are per phone, and none of the watch's
shared settings (silence, boost, locate) are touched by phones. Who may SEE phones is decided by the route layer.
"""

from __future__ import annotations

import math
import os
import time
from pathlib import Path
from typing import Any, Optional

import jsonfile

DEFAULT_INTERVAL_S = 300        # normal heartbeat: a fix at most every 5 minutes
DEFAULT_MIN_MOVE_M = 20         # don't spend GPS unless the watch moved at least this far
DEFAULT_BOOST_INTERVAL_S = 15   # while "boosted", update this often
MIN_INTERVAL_S = 10
MAX_INTERVAL_S = 3600
MAX_BOOST_S = 1800              # a boost can last at most 30 minutes, then it lapses on its own
LOCATE_TTL_S = 600              # an unanswered "locate now" request lapses after 10 minutes
VIEWER_FRESH_S = 45             # a viewer seen within this many seconds counts as "watching now"
STALE_S = 900                   # a position older than this is shown as stale
CHECK_GAP_S = 60                # one viewer looking again within this long counts as the same "check"
CHECKS_KEEP = 200               # how many past checks are remembered


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two lat/lon points, in metres."""
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


class Locator:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.state: dict[str, Any] = {"reporters": {}, "viewers": {}, "settings": {}}
        if self.path.exists():
            self.state.update(jsonfile.load(self.path, {}))
        self.state.setdefault("reporters", {})
        self.state.setdefault("viewers", {})
        self.state.setdefault("settings", {})
        self.state.setdefault("phones", {})  # phone id -> {"lost": {...} | None, "locate_req": t}
        self.state.setdefault("checks", [])  # who looked at the watch's position: [{"seq", "id", "name", "ts"}], oldest first
        self.state.setdefault("check_seq", 0)
        s = self.state["settings"]
        s.setdefault("interval_s", DEFAULT_INTERVAL_S)
        s.setdefault("min_move_m", DEFAULT_MIN_MOVE_M)
        s.setdefault("boost_until", 0.0)
        s.setdefault("boost_interval_s", DEFAULT_BOOST_INTERVAL_S)
        s.setdefault("silenced", False)
        s.setdefault("locate_req", 0.0)

    def _save(self) -> None:
        jsonfile.save(self.path, self.state, indent=2)

    # ------------------------------------------------------------------ settings

    @property
    def settings(self) -> dict[str, Any]:
        return self.state["settings"]

    def set_settings(self, interval_s: Optional[float] = None, min_move_m: Optional[float] = None,
                     silenced: Optional[bool] = None) -> dict[str, Any]:
        s = self.state["settings"]
        if interval_s is not None:
            s["interval_s"] = int(max(MIN_INTERVAL_S, min(MAX_INTERVAL_S, float(interval_s))))
        if min_move_m is not None:
            s["min_move_m"] = int(max(0, min(5000, float(min_move_m))))
        if silenced is not None:
            s["silenced"] = bool(silenced)
            if s["silenced"]:
                s["boost_until"] = 0.0  # silencing cancels any boost
        self._save()
        return self.public_settings()

    def public_settings(self) -> dict[str, Any]:
        s = self.state["settings"]
        return {"interval_s": s["interval_s"], "min_move_m": s["min_move_m"], "silenced": bool(s["silenced"])}

    def boost(self, seconds: float, now: Optional[float] = None) -> float:
        """Finder phone asks for faster updates for a short while. Returns the new boost_until."""
        now = time.time() if now is None else now
        secs = max(0.0, min(MAX_BOOST_S, float(seconds)))
        self.state["settings"]["boost_until"] = now + secs
        self._save()
        return self.state["settings"]["boost_until"]

    def request_locate(self, now: Optional[float] = None) -> None:
        """Finder asks for ONE fresh, high-accuracy fix right now (cheaper than a boost). The watch
        learns about it at once through its long-poll (agent.py /v1/locator/wait)."""
        self.state["settings"]["locate_req"] = time.time() if now is None else now
        self._save()

    def locate_pending(self, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        req = float(self.state["settings"].get("locate_req", 0.0))
        return req > 0 and now - req < LOCATE_TTL_S

    def _boost_remaining(self, now: float) -> int:
        return max(0, int(self.state["settings"].get("boost_until", 0.0) - now))

    # ------------------------------------------------------------------ the watch reports

    def report(self, device_id: str, data: dict[str, Any], name: str = "",
               now: Optional[float] = None, kind: str = "watch") -> dict[str, Any]:
        """Store one sample from a watch and return directives telling it how to behave next.

        `data` may carry `lat`/`lon`/`acc` (a real fix), `batt`/`chg` (battery), and `silenced`
        (the wearer paused sharing on the watch itself). A heartbeat with battery but no coordinates
        is normal and cheap — it keeps the phone's "last seen" fresh without spending GPS.
        """
        now = time.time() if now is None else now
        device_id = (device_id or "").strip()
        if not device_id:
            raise ValueError("a device id is required")
        phone = kind == "phone"
        if phone and not data.get("consent"):  # sharing switched off on the phone: forget where it was
            self.state["reporters"].pop(device_id, None)
            self._save()
            return {**self.phone_directives(device_id, now), "sharing": False}
        prev = self.state["reporters"].get(device_id, {})
        entry: dict[str, Any] = {
            "kind": "phone" if phone else "watch",
            "name": (name or prev.get("name") or ("Phone" if phone else "Watch")),
            "ts": now,
            "batt": _clamp_int(data.get("batt", prev.get("batt")), 0, 100),
            "chg": bool(data.get("chg", prev.get("chg", False))),
        }
        has_fix = data.get("lat") is not None and data.get("lon") is not None
        if has_fix:
            lat = _as_float(data.get("lat"))
            lon = _as_float(data.get("lon"))
            if lat is None or lon is None or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
                raise ValueError("lat/lon out of range")
            moved = None
            if prev.get("lat") is not None and prev.get("lon") is not None:
                moved = haversine_m(prev["lat"], prev["lon"], lat, lon)
            entry.update(lat=lat, lon=lon, fix_ts=now,
                         acc=_as_float(data.get("acc")) or 0.0,
                         moved_m=(round(moved, 1) if moved is not None else None))
        else:
            # Heartbeat (or silenced): keep the last known position but mark that this sample had none.
            for k in ("lat", "lon", "fix_ts", "acc"):
                if k in prev:
                    entry[k] = prev[k]
            entry["moved_m"] = None
        # The watch can report that the wearer silenced sharing on the device itself; mirror it so the
        # finder sees "paused" and other viewers/devices agree.
        if phone:
            if has_fix:
                self._phone(device_id)["locate_req"] = 0.0
            self.state["reporters"][device_id] = entry
            self._save()
            return self.phone_directives(device_id, now)
        if "silenced" in data:
            self.state["settings"]["silenced"] = bool(data["silenced"])
        if has_fix or data.get("silenced"):
            self.state["settings"]["locate_req"] = 0.0  # the request is answered (or refused by silence)
        self.state["reporters"][device_id] = entry
        self._save()
        return self.directives(exclude_viewer=device_id, now=now)

    # ------------------------------------------------------------------ phones: lost mode + locate now

    def _phone(self, device_id: str) -> dict[str, Any]:
        return self.state["phones"].setdefault(device_id, {"lost": None, "locate_req": 0.0})

    def set_lost(self, device_id: str, on: bool, message: str = "", by: str = "", now: Optional[float] = None) -> dict[str, Any] | None:
        """Lost mode on/off for one phone. The phone shows `message` on its screen and reports every few seconds."""
        now = time.time() if now is None else now
        p = self._phone(device_id)
        p["lost"] = {"on": True, "msg": " ".join(str(message).split())[:200], "by": str(by)[:40], "t": int(now)} if on else None
        self._save()
        return p["lost"]

    def request_phone_locate(self, device_id: str, now: Optional[float] = None) -> None:
        self._phone(device_id)["locate_req"] = time.time() if now is None else now
        self._save()

    def phone_directives(self, device_id: str, now: Optional[float] = None) -> dict[str, Any]:
        """What a reporting phone needs: how often to report, and whether it is lost or asked for a fix now."""
        now = time.time() if now is None else now
        p = self.state["phones"].get(device_id) or {}
        lost = p.get("lost")
        locate = 0 < float(p.get("locate_req") or 0) and now - float(p["locate_req"]) < LOCATE_TTL_S
        s = self.state["settings"]
        return {"interval": int(s["boost_interval_s"] if lost else s["interval_s"]), "min_move": 0 if lost else int(s["min_move_m"]),
                "lost": lost, "locate": locate, "watched": self.is_watched(exclude=device_id, now=now), "sharing": True}

    def phones(self, now: Optional[float] = None) -> list[dict[str, Any]]:
        """The phones that share their location, newest first, each with its lost-mode state."""
        now = time.time() if now is None else now
        out = [{**self._public_reporter(did, e, now), "lost": (self.state["phones"].get(did) or {}).get("lost")}
               for did, e in self.state["reporters"].items() if e.get("kind") == "phone"]
        return sorted(out, key=lambda x: x["ts"], reverse=True)

    def is_phone(self, device_id: str) -> bool:
        return (self.state["reporters"].get(device_id) or {}).get("kind") == "phone"

    def directives(self, exclude_viewer: str = "", now: Optional[float] = None) -> dict[str, Any]:
        """What a reporting watch needs to know: effective interval, distance threshold, whether a
        finder is watching right now, and the remaining boost. The watch bypasses the distance filter
        while boosted (that is exactly the "ask for updates more often for a short while" feature)."""
        now = time.time() if now is None else now
        s = self.state["settings"]
        boost = self._boost_remaining(now)
        interval = s["boost_interval_s"] if boost > 0 else s["interval_s"]
        return {
            "interval": int(interval),
            "min_move": 0 if boost > 0 else int(s["min_move_m"]),
            "silenced": bool(s["silenced"]),
            "boost": boost,
            "locate": self.locate_pending(now),
            "watched": self.is_watched(exclude=exclude_viewer, now=now),
            "check_seq": int(self.state["check_seq"]),   # the watch fetches /v1/locator/checks when this grows
            # who is looking, so the watch can say so in a notification (R12)
            "viewers": [v["name"] for v in self.viewers(now=now) if v["id"] != exclude_viewer],
        }

    # ------------------------------------------------------------------ the finder phone reads

    def view(self, viewer_id: str = "", viewer_name: str = "", now: Optional[float] = None,
             with_phones: bool = False) -> dict[str, Any]:
        """A finder fetches the latest position(s). Records the viewer (so the watch can warn) and
        returns every watch plus the current settings and boost (and the sharing phones, if allowed)."""
        now = time.time() if now is None else now
        if viewer_id:
            self.state["viewers"][viewer_id] = {"name": viewer_name or "Phone", "ts": now}
            self._prune_viewers(now)
            self._log_check(viewer_id, viewer_name or "Phone", now)
            self._save()
        watches = [self._public_reporter(did, e, now) for did, e in self.state["reporters"].items() if e.get("kind", "watch") == "watch"]
        watches.sort(key=lambda w: w["ts"], reverse=True)
        return {
            **({"phones": self.phones(now)} if with_phones else {}),
            "watches": watches,
            "watch": watches[0] if watches else None,  # convenience: the most recent reporter
            "settings": self.public_settings(),
            "boost": self._boost_remaining(now),
            "locate_pending": self.locate_pending(now),
            "server_time": int(now),
        }

    # ------------------------------------------------------------------ who looked, and when

    def _log_check(self, viewer_id: str, name: str, now: float) -> None:
        """One entry per look: the same viewer fetching again within CHECK_GAP_S is the same check (a map refreshing every few seconds)."""
        checks: list[dict[str, Any]] = self.state["checks"]
        last = next((c for c in reversed(checks) if c["id"] == viewer_id), None)
        if last is not None and now - last["ts"] < CHECK_GAP_S:
            last["ts_last"] = now
            return
        self.state["check_seq"] += 1
        checks.append({"seq": self.state["check_seq"], "id": viewer_id, "name": name, "ts": int(now)})
        del checks[:-CHECKS_KEEP]

    def checks(self, after: int = 0, limit: int = 50) -> dict[str, Any]:
        """The newest `limit` checks with seq > `after`, newest first, plus the latest seq (the watch compares it to what it has seen)."""
        rows = [c for c in self.state["checks"] if c["seq"] > after]
        return {"seq": int(self.state["check_seq"]), "checks": [{"seq": c["seq"], "id": c["id"], "name": c["name"], "ts": c["ts"]}
                                                                for c in reversed(rows[-max(1, min(CHECKS_KEEP, limit)):])]}

    def clear_checks(self) -> None:
        self.state["checks"] = []
        self._save()

    def _public_reporter(self, did: str, e: dict[str, Any], now: float) -> dict[str, Any]:
        age = int(now - e.get("ts", now))
        out: dict[str, Any] = {
            "id": did, "name": e.get("name", "Watch"),
            "batt": e.get("batt"), "chg": bool(e.get("chg", False)),
            "ts": int(e.get("ts", now)), "age": age, "stale": age > STALE_S,
        }
        if e.get("lat") is not None and e.get("lon") is not None:
            out.update(lat=e["lat"], lon=e["lon"], acc=e.get("acc", 0.0),
                       fix_age=int(now - e.get("fix_ts", e.get("ts", now))))
        return out

    def is_watched(self, exclude: str = "", within: float = VIEWER_FRESH_S,
                   now: Optional[float] = None) -> bool:
        """Is some finder (other than `exclude`) looking right now?"""
        now = time.time() if now is None else now
        for vid, v in self.state["viewers"].items():
            if vid == exclude:
                continue
            if now - v.get("ts", 0) <= within:
                return True
        return False

    def viewers(self, within: float = VIEWER_FRESH_S, now: Optional[float] = None) -> list[dict[str, Any]]:
        now = time.time() if now is None else now
        return [{"id": vid, "name": v.get("name", "Phone"), "age": int(now - v.get("ts", 0))}
                for vid, v in self.state["viewers"].items() if now - v.get("ts", 0) <= within]

    def _prune_viewers(self, now: float) -> None:
        cutoff = now - max(VIEWER_FRESH_S, 300)
        self.state["viewers"] = {k: v for k, v in self.state["viewers"].items() if v.get("ts", 0) > cutoff}

    def forget(self, device_id: str) -> None:
        self.state["reporters"].pop(device_id, None)
        self.state["phones"].pop(device_id, None)
        self._save()

    # ------------------------------------------------------------------ overview cards

    def summary(self, now: Optional[float] = None) -> dict[str, Any]:
        """One status card: how many watches / phones share, how many are stale, boost and viewer state."""
        now = time.time() if now is None else now
        phones = self.phones(now)
        watches = [self._public_reporter(did, e, now) for did, e in self.state["reporters"].items() if e.get("kind", "watch") == "watch"]
        return {"watches": len(watches), "phones": len(phones),
                "stale": sum(1 for w in watches + phones if w.get("stale")),
                "boost_s": self._boost_remaining(now), "silenced": bool(self.state["settings"].get("silenced")),
                "watched": self.is_watched(now=now), "viewers": len(self.viewers(now=now)),
                "locating": self.locate_pending(now)}

    def battery(self, device_id: str, now: Optional[float] = None) -> dict[str, Any]:
        """A battery card for one device: level, charging and a plain hint ('low', 'charging', ...)."""
        now = time.time() if now is None else now
        e = self.state["reporters"].get(device_id)
        if not e:
            raise KeyError(device_id)
        lvl, chg = e.get("batt"), bool(e.get("chg", False))
        hint = "charging" if chg else "low" if lvl is not None and lvl <= 20 else "ok" if lvl is not None else "unknown"
        return {"id": device_id, "name": e.get("name", "Device"), "level": lvl, "charging": chg, "hint": hint,
                "age": int(now - e.get("ts", now))}

    def low_battery(self, below: int = 20, now: Optional[float] = None) -> list[dict[str, Any]]:
        """Devices with a low battery and not charging, for a 'needs a charge' card."""
        now = time.time() if now is None else now
        out = []
        for did, e in self.state["reporters"].items():
            lvl = e.get("batt")
            if lvl is not None and lvl <= below and not e.get("chg"):
                out.append({"id": did, "name": e.get("name", "Device"), "level": lvl,
                            "kind": e.get("kind", "watch"), "age": int(now - e.get("ts", now))})
        return sorted(out, key=lambda x: x["level"])

    def distance_from(self, lat: float, lon: float, kind: str = "watch", now: Optional[float] = None) -> dict[str, Any] | None:
        """How far a finder's map point is from the newest watch / phone fix (for a 'nearby' hint)."""
        matches = [(did, e) for did, e in self.state["reporters"].items()
                   if e.get("kind", "watch") == kind and e.get("lat") is not None and e.get("lon") is not None]
        if not matches:
            return None
        did, e = max(matches, key=lambda kv: kv[1].get("ts", 0))
        metres = haversine_m(lat, lon, e["lat"], e["lon"])
        return {"id": did, "name": e.get("name", "Device"), "metres": round(metres, 1),
                "km": round(metres / 1000, 2), "age": int((time.time() if now is None else now) - e.get("ts", 0))}

    def clear_viewers(self) -> dict[str, Any]:
        """Forget who is currently watching (the watch stops warning the wearer until a new look)."""
        n = len(self.state["viewers"])
        self.state["viewers"] = {}
        self._save()
        return {"cleared": n}


def _as_float(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _clamp_int(v: Any, lo: int, hi: int) -> Optional[int]:
    f = _as_float(v)
    if f is None:
        return None
    return int(max(lo, min(hi, f)))
