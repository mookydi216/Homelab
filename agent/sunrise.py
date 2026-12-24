"""Sunrise alarm (2026-12-20, owner's pick 9): the chosen lamps go from a deep red glow to warm white before waking up. Either at a fixed time
on chosen days, or before the next alarm set on the phone (the phone tells the server)."""

from __future__ import annotations

import datetime as dt
import threading
import time
from typing import Any

import jsonfile
from server_config import CONFIG_PATH

STATE = CONFIG_PATH.parent / "sunrise.json"
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_lock = threading.Lock()
_run: dict[str, Any] = {"at": 0.0, "stop": False}


def state() -> dict[str, Any]:
    return {"on": False, "time": "07:00", "days": list(DAYS[:5]), "minutes": 25, "lamps": [], "phone": True, "alarm": 0, "done": 0, "top": 100, **(jsonfile.load(STATE, {}) or {})}


def save(on: bool, at: str, days: str, minutes: Any, lamps: str, phone: bool, known: dict[str, str]) -> dict[str, Any]:  # noqa: ANN401
    """known: lamp id -> name. `lamps` = names with commas between them; empty = every lamp."""
    try:
        at = dt.datetime.strptime(at.strip() or "07:00", "%H:%M").strftime("%H:%M")
        n = int(minutes or 25)
    except ValueError:
        raise ValueError("Write the time as 07:00 and the minutes as a number.") from None
    if not 1 <= n <= 90:
        raise ValueError("Choose 1 to 90 minutes.")
    ds = [d[:3] for d in days.lower().replace(",", " ").split()] or list(DAYS)
    if set(ds) - set(DAYS):
        raise ValueError("Days are mon tue wed thu fri sat sun.")
    by = {v.lower(): k for k, v in known.items()}
    want = [x.strip() for x in lamps.split(",") if x.strip()]
    wrong = [x for x in want if x.lower() not in by]
    if wrong:
        raise ValueError(f"There is no lamp called {wrong[0]}. The names are: {', '.join(known.values()) or 'none yet'}.")
    if on and not known:
        raise ValueError("Add a lamp first (Server › Smart home › Lights).")
    with _lock:
        jsonfile.save(STATE, {**state(), "on": on, "time": at, "days": [d for d in DAYS if d in ds], "minutes": n, "lamps": [by[x.lower()] for x in want], "phone": phone})
    return {"message": line(known)}


def phone_alarm(ms: int) -> dict[str, Any]:
    """The phone's next alarm, 0 = none."""
    with _lock:
        s = state()
        if s["alarm"] != int(ms) // 1000:
            jsonfile.save(STATE, {**s, "alarm": max(0, int(ms) // 1000)})
    return {"ok": True}


def next_wake(now: float, s: dict[str, Any] | None = None) -> float:
    """When to be bright. The phone's alarm goes before the fixed time when it is set and within the next day."""
    s = s or state()
    if s["phone"] and now < s["alarm"] < now + 86400:
        return float(s["alarm"])
    t = dt.datetime.fromtimestamp(now)
    h, m = map(int, s["time"].split(":"))
    for d in range(8):
        x = (t + dt.timedelta(days=d)).replace(hour=h, minute=m, second=0, microsecond=0)
        if x.timestamp() > now and DAYS[x.weekday()] in s["days"]:
            return x.timestamp()
    return 0.0


def look(f: float, top: int = 100) -> tuple[int, str]:
    """(brightness %, colour) at part f (0..1) of the sunrise. Slow at first: the eye notices small steps in the dark."""
    f = max(0.0, min(1.0, f))
    stops = ((0.0, (255, 40, 0)), (.35, (255, 90, 10)), (.7, (255, 150, 60)), (1.0, (255, 214, 170)))
    for (a, ca), (b, cb) in zip(stops, stops[1:]):
        if f <= b:
            k = (f - a) / (b - a)
            rgb = [round(x + (y - x) * k) for x, y in zip(ca, cb)]
            break
    return max(1, round(top * f ** 1.8)), "#%02x%02x%02x" % tuple(rgb)


def tick(home: Any, now: float | None = None) -> str:  # noqa: ANN401
    """Once a minute. Starts the sunrise in its own thread."""
    now = now or time.time()
    s = state()
    if not s["on"] or _run["at"]:
        return ""
    wake = next_wake(now, s)
    if not wake or s["done"] == int(wake) or now < wake - s["minutes"] * 60:
        return ""
    with _lock:
        jsonfile.save(STATE, {**state(), "done": int(wake)})
    threading.Thread(target=shine, args=(home, wake, s), name="sunrise", daemon=True).start()
    return "started"


def shine(home: Any, wake: float, s: dict[str, Any], sleep: Any = time.sleep, clock: Any = time.time) -> int:  # noqa: ANN401
    """Stops when the owner turns a lamp off meanwhile (checked on the lamps that can tell)."""
    _run.update(at=wake, stop=False)
    start, steps, lit = wake - s["minutes"] * 60, 0, False
    try:
        while not _run["stop"]:
            f = (clock() - start) / (s["minutes"] * 60)
            bri, col = look(f, s["top"])
            for d in home.list()["devices"]:
                if s["lamps"] and d["id"] not in s["lamps"]:
                    continue
                if lit and d["state"].get("on") is False:
                    return steps
                try:
                    home.set(d["id"], bri=bri, color=col)
                except Exception:  # noqa: BLE001 - a lamp without colour
                    try:
                        home.set(d["id"], bri=bri)
                    except Exception:  # noqa: BLE001 - a lamp that is unplugged: the others go on
                        pass
            steps += 1
            lit = steps > 1
            if f >= 1:
                break
            sleep(20)
        return steps
    finally:
        _run["at"] = 0.0


def stop() -> dict[str, Any]:
    _run["stop"] = True
    return {"message": "Stopped." if _run["at"] else "No sunrise is running."}


def line(known: dict[str, str], now: float | None = None) -> str:
    s = state()
    w = next_wake(now or time.time(), s)
    if not s["on"] or not w:
        return "The sunrise alarm is off."
    src = "the phone's alarm" if s["phone"] and w == s["alarm"] else "the fixed time"
    return f"Next: {time.strftime('%a %H:%M', time.localtime(w - s['minutes'] * 60))}, full light at {time.strftime('%H:%M', time.localtime(w))} ({src})."


def page(known: dict[str, str]) -> dict[str, Any]:
    s = state()
    return {"line": line(known), "lamps": ", ".join(known.get(x, "?") for x in s["lamps"]) or "every lamp", "known": ", ".join(known.values()) or "no lamps added yet", "running": "yes" if _run["at"] else "no",
            "plan": f"{s['time']} on {' '.join(s['days'])}, {s['minutes']} minutes", "phone": time.strftime("%a %H:%M", time.localtime(s["alarm"])) if s["alarm"] > time.time() else "no alarm set"}
