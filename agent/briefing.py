"""The morning briefing: one short message at a set time (default 08:00 Europe/Lisbon) with the weather where the owner
is, how the server is (disks, drives, temperature), whether the backups and the restore test are fine, what downloads
were filed since yesterday, the open alerts and the documents Paperless took in.

It goes out the way alerts do: at the set time it becomes an alert ("brief:<date>", shown for 4 hours), so a sleeping
phone is woken by the usual push and email / Telegram send it when they are on. The weather comes from open-meteo.com
(no key); the place is [briefing] lat/lon in config.toml / the settings, else the phone's last position, rounded to
about 1 km before it leaves the server.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import jsonfile

import textfmt

WMO = {0: "clear", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog", 51: "light drizzle", 53: "drizzle",
       55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain", 71: "light snow",
       73: "snow", 75: "heavy snow", 80: "showers", 81: "showers", 82: "heavy showers", 95: "thunderstorm", 96: "thunderstorm", 99: "thunderstorm"}
SHOW_HOURS = 4


def weather(lat: float, lon: float, tz: str, fetch: Callable[[str], dict[str, Any]] | None = None) -> dict[str, Any]:
    q = urllib.parse.urlencode({"latitude": round(lat, 2), "longitude": round(lon, 2), "timezone": tz, "forecast_days": 1,
                                "current": "temperature_2m,weather_code",
                                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code"})
    url = "https://api.open-meteo.com/v1/forecast?" + q

    def get(u: str) -> dict[str, Any]:
        with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "homelab-agent"}), timeout=10) as r:  # noqa: S310
            return json.loads(r.read(200_000))
    d = (fetch or get)(url)
    daily, cur = d.get("daily") or {}, d.get("current") or {}
    first = lambda k: (daily.get(k) or [None])[0]  # noqa: E731
    code = first("weather_code")
    return {"now_c": cur.get("temperature_2m"), "min_c": first("temperature_2m_min"), "max_c": first("temperature_2m_max"),
            "rain_pct": first("precipitation_probability_max"), "sky": WMO.get(int(code), "") if code is not None else "",
            # 2026-12-08 (owner: "the background shows rain but it isn't raining"): what it is like right now, not the
            # day's worst - the phone's sky uses this one
            "now_sky": WMO.get(int(cur["weather_code"]), "") if cur.get("weather_code") is not None else ""}


def temperature(c: Any) -> str:
    """A temperature with a plain-language hint, for a watch / notification ("12 °C, cool")."""
    try:
        v = float(c)
    except (TypeError, ValueError):
        return "not available"
    word = "hot" if v >= 30 else "warm" if v >= 22 else "mild" if v >= 14 else "cool" if v >= 5 else "cold"
    return f"{v:.0f} °C, {word}"


def weather_line(w: dict[str, Any] | None) -> str:
    """The single weather line used by `text()` and by a standalone weather card."""
    if not w or w.get("min_c") is None:
        return "Weather: not available"
    line = f"Weather: {w.get('sky') or 'unknown'}, {w['min_c']:.0f}-{w['max_c']:.0f} °C"
    return line + (f", rain {w['rain_pct']}%" if w.get("rain_pct") else "")


def text(b: dict[str, Any]) -> str:
    lines = []
    w = b.get("weather")
    if w:
        lines.append(weather_line(w))
    h = b["health"]
    disks = ", ".join(f"{d.get('n') or d['m']} {d['p']:.0f}%" for d in h["disks"][:4])
    lines.append(f"Server: disks {disks or '-'}" + (f", {h['temp']:.0f} °C" if h.get("temp") is not None else "") +
                 (", drives OK" if h["smart_ok"] else f", DRIVE PROBLEM: {', '.join(h['smart_bad'])}"))
    for bk in b["backups"]:
        lines.append(f"Backup {bk['name']}: " + ("OK" if bk["ok"] else "NOT OK") + (f" ({bk['age_h']:.0f} h ago)" if bk.get("age_h") is not None else "")
                     + (f"; restore test {'passed' if bk['restore_ok'] else 'FAILED' if bk['restore_ok'] is False else 'not run'}" if "restore_ok" in bk else ""))
    if b["downloads"]:
        lines.append(f"Filed downloads: {', '.join(b['downloads'][:5])}" + (f" (+{len(b['downloads']) - 5})" if len(b["downloads"]) > 5 else ""))
    if b.get("documents"):
        lines.append(f"New documents: {b['documents']}")
    lines.append(f"Open alerts: {len(b['alerts'])}" + (f" - {b['alerts'][0]}" if b["alerts"] else ""))
    return "\n".join(lines)


def disk_health_line(disks: list[dict[str, Any]] | None, limit: int = 4) -> str:
    """The fullest disks as a compact warning, e.g. 'sda 91% FULL, sdb 62%'."""
    rows = sorted((d for d in (disks or []) if isinstance(d, dict)), key=lambda d: -(float(d.get("p") or 0)))
    out = ", ".join(f"{d.get('m') or d.get('dev', '?')} {float(d.get('p') or 0):.0f}%"
                    + (" FULL" if float(d.get("p") or 0) >= 90 else "")
                    for d in rows[: max(1, int(limit))])
    return out or "no disks reported"


def backup_worst(backups: list[dict[str, Any]] | None) -> str:
    """The worst state across backups: 'all OK', 'never restored', 'restore failed' or 'backup failed'."""
    rows = [b for b in (backups or []) if isinstance(b, dict)]
    if any(not b.get("ok") for b in rows):
        return "backup failed"
    if any(b.get("restore_ok") is False for b in rows):
        return "restore failed"
    if any(b.get("restore_ok") is None for b in rows):
        return "never restored"
    return "all OK"


def needs_attention(b: dict[str, Any]) -> list[str]:
    """Plain-language things to fix from a briefing: bad drive, full disk, failed backup / restore, open alerts."""
    out: list[str] = []
    h = b.get("health") or {}
    if not h.get("smart_ok", True):
        out.append("drive problem: " + ", ".join(h.get("smart_bad") or []))
    for d in (h.get("disks") or []):
        p = float(d.get("p") or 0)
        if p >= 90:
            out.append(f"disk {d.get('n') or d.get('m') or d.get('dev', '?')} almost full ({p:.0f}%)")
    for bk in (b.get("backups") or []):
        if not bk.get("ok"):
            out.append(f"backup {bk.get('name', '?')} failed")
        elif bk.get("restore_ok") is False:
            out.append(f"restore test failed for {bk.get('name', '?')}")
    if b.get("alerts"):
        out.append(f"{len(b['alerts'])} open alert(s)")
    return out


def status_word(b: dict[str, Any]) -> str:
    """One-word summary for a home card: 'problem', 'attention' or 'all clear'."""
    needs = needs_attention(b)
    if any(("failed" in x or "problem" in x) for x in needs):
        return "problem"
    return "attention" if needs else "all clear"


def brief_summary(b: dict[str, Any]) -> dict[str, Any]:
    """A tiny status card for a watch / notification: status, weather, worst backup and things to fix."""
    w = b.get("weather")
    weather = ("weather not available" if not w or w.get("min_c") is None else
               f"{w.get('sky') or 'sky'}, {w['min_c']:.0f}-{w['max_c']:.0f} °C")
    return {"status": status_word(b), "weather": weather,
            "backups": backup_worst(b.get("backups")), "disks": disk_health_line((b.get("health") or {}).get("disks")),
            "attention": needs_attention(b), "alerts": len(b.get("alerts") or [])}


class Briefing:
    def __init__(self, path: str | Path, defaults: dict[str, Any]) -> None:
        self.path = Path(path)
        self.s: dict[str, Any] = {"enabled": True, "time": "08:00", "tz": "Europe/Lisbon", "lat": None, "lon": None,
                                  **{k: v for k, v in defaults.items() if k in ("enabled", "time", "tz", "lat", "lon")},
                                  **(jsonfile.load(self.path, {}) or {})}
        self.s.setdefault("last", None)

    def _save(self) -> None:
        jsonfile.save(self.path, self.s, indent=1, private=False)

    def settings(self) -> dict[str, Any]:
        return {k: self.s.get(k) for k in ("enabled", "time", "tz", "lat", "lon")}

    def update(self, body: dict[str, Any]) -> dict[str, Any]:
        if "enabled" in body:
            self.s["enabled"] = bool(body["enabled"])
        if "time" in body:
            t = str(body["time"]).strip()
            try:
                datetime.strptime(t, "%H:%M")
            except ValueError:
                raise ValueError("time as HH:MM, e.g. 08:00") from None
            self.s["time"] = t
        if "tz" in body:
            try:
                ZoneInfo(str(body["tz"]))
            except Exception:  # noqa: BLE001
                raise ValueError("an IANA time zone, e.g. Europe/Lisbon") from None
            self.s["tz"] = str(body["tz"])
        for k, lim in (("lat", 90), ("lon", 180)):
            if k in body:
                v = body[k]
                if v in (None, ""):
                    self.s[k] = None
                else:
                    v = float(v)
                    if not -lim <= v <= lim:
                        raise ValueError(f"{k} out of range")
                    self.s[k] = round(v, 2)
        self._save()
        return self.settings()

    def place(self, phone_fix: Callable[[], tuple[float, float] | None]) -> tuple[float, float] | None:
        if self.s.get("lat") is not None and self.s.get("lon") is not None:
            return float(self.s["lat"]), float(self.s["lon"])
        fix = phone_fix()
        return (round(fix[0], 2), round(fix[1], 2)) if fix else None

    def due(self, now: float | None = None) -> str:
        """The date (YYYY-MM-DD, in its time zone) when a briefing is due now and not sent yet, else ""."""
        if not self.s.get("enabled"):
            return ""
        tz = ZoneInfo(self.s.get("tz") or "Europe/Lisbon")
        local = datetime.fromtimestamp(now or time.time(), tz)
        hh, mm = (int(x) for x in self.s.get("time", "08:00").split(":"))
        at = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        day = local.strftime("%Y-%m-%d")
        last = self.s.get("last") or {}
        if local >= at and local < at + timedelta(hours=3) and last.get("day") != day:
            return day
        return ""

    def record(self, day: str, b: dict[str, Any], now: float | None = None) -> None:
        self.s["last"] = {"day": day, "t": int(now or time.time()), "text": b["text"], "briefing": b}
        self._save()

    def last(self) -> dict[str, Any]:
        """The last briefing sent, or {} when none has gone out yet."""
        return dict(self.s.get("last") or {})

    def clear(self) -> dict[str, Any]:
        """Forget the last briefing (stops its alert being shown again)."""
        had = bool(self.s.get("last"))
        self.s["last"] = None
        self._save()
        return {"cleared": had}

    def alerts(self, now: float | None = None) -> list[dict[str, Any]]:
        last = self.s.get("last") or {}
        if last and (now or time.time()) - last.get("t", 0) < SHOW_HOURS * 3600:
            return [{"id": f"brief:{last['day']}", "x": "Good morning - " + textfmt.join_lines(last["text"]), "kind": "briefing",
                     "actions": [{"label": "Open", "method": "GET", "path": "/v1/briefing/last", "body": {}}]}]
        return []


def build(facts: dict[str, Any], place: tuple[float, float] | None, tz: str, fetch: Callable[[str], dict[str, Any]] | None = None) -> dict[str, Any]:
    """facts = {disks: [{m, p}], temp, drives: [{m, ok, ...}], backups: [{name, ok, age_h, restore_ok}], downloads: [names],
    alerts: [texts], documents: n}"""
    b: dict[str, Any] = {"t": int(time.time()), "place": {"lat": place[0], "lon": place[1]} if place else None, "weather": None}
    if place:
        try:
            b["weather"] = weather(place[0], place[1], tz, fetch)
        except Exception as e:  # noqa: BLE001 - the rest of the briefing still goes out
            b["weather_error"] = str(e)[:120]
    bad = [d.get("m") or d.get("dev", "?") for d in facts.get("drives", []) if not d.get("ok", True)]
    b["health"] = {"disks": facts.get("disks", []), "temp": facts.get("temp"), "smart_ok": not bad, "smart_bad": bad}
    b["backups"] = facts.get("backups", [])
    b["downloads"] = facts.get("downloads", [])
    b["alerts"] = facts.get("alerts", [])
    b["documents"] = facts.get("documents", 0)
    b["text"] = text(b)
    return b
