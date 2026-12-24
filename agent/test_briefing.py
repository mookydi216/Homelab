"""Tests for briefing.py - run: python test_briefing.py"""
from __future__ import annotations

import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import briefing as br

METEO = {"current": {"temperature_2m": 14.2, "weather_code": 2},
         "daily": {"temperature_2m_max": [19.6], "temperature_2m_min": [11.1], "precipitation_probability_max": [30], "weather_code": [61]}}
FACTS = {"disks": [{"m": "/", "p": 5.2}], "temp": 41.0, "drives": [{"m": "/", "ok": True}],
         "backups": [{"name": "Pen", "ok": True, "age_h": 7.0, "restore_ok": True}], "downloads": ["The Matrix"], "alerts": [], "documents": 2}


def test_build_and_text():
    urls = []
    b = br.build(FACTS, (38.7223, -9.1393), "Europe/Lisbon", lambda u: urls.append(u) or METEO)
    assert "latitude=38.72" in urls[0] and "longitude=-9.14" in urls[0]  # rounded before it leaves
    assert b["weather"] == {"now_c": 14.2, "min_c": 11.1, "max_c": 19.6, "rain_pct": 30, "sky": "light rain", "now_sky": b["weather"]["now_sky"]}
    t = b["text"]
    assert "light rain, 11-20 °C, rain 30%" in t and "disks / 5%" in t and "drives OK" in t and "Backup Pen: OK (7 h ago); restore test passed" in t
    assert "Filed downloads: The Matrix" in t and "New documents: 2" in t and "Open alerts: 0" in t
    bad = br.build({**FACTS, "drives": [{"m": "/data", "ok": False}]}, None, "Europe/Lisbon")
    assert bad["weather"] is None and "DRIVE PROBLEM: /data" in bad["text"]
    down = br.build(FACTS, (1.0, 2.0), "UTC", lambda u: (_ for _ in ()).throw(OSError("offline")))
    assert down["weather"] is None and down["weather_error"]


def test_schedule_and_alert():
    b = br.Briefing(Path(tempfile.mkdtemp()) / "b.json", {})
    lis = ZoneInfo("Europe/Lisbon")
    t0759 = datetime(2026, 11, 12, 7, 59, tzinfo=lis).timestamp()
    t0801 = datetime(2026, 11, 12, 8, 1, tzinfo=lis).timestamp()
    t1200 = datetime(2026, 11, 12, 12, 0, tzinfo=lis).timestamp()
    assert b.due(t0759) == "" and b.due(t0801) == "2026-11-12" and b.due(t1200) == ""  # missed by > 3 h: skipped, not sent at noon
    b.record("2026-11-12", br.build(FACTS, None, "Europe/Lisbon"), now=t0801)
    assert b.due(t0801 + 60) == ""
    al = b.alerts(now=t0801 + 60)
    assert al[0]["id"] == "brief:2026-11-12" and al[0]["x"].startswith("Good morning - ") and b.alerts(now=t0801 + 5 * 3600) == []
    b.update({"enabled": False})
    assert br.Briefing(b.path, {}).due(datetime(2026, 11, 13, 8, 1, tzinfo=lis).timestamp()) == ""


def test_settings_and_place():
    b = br.Briefing(Path(tempfile.mkdtemp()) / "b.json", {"time": "07:30"})
    assert b.settings()["time"] == "07:30" and b.settings()["tz"] == "Europe/Lisbon"
    for bad in ({"time": "25:00"}, {"tz": "Mars/Base"}, {"lat": 100}):
        try:
            b.update(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    assert b.place(lambda: (38.72231, -9.13931)) == (38.72, -9.14)
    b.update({"lat": 41.1496, "lon": -8.611})
    assert b.place(lambda: (0.0, 0.0)) == (41.15, -8.61) and b.place.__self__.settings()["lat"] == 41.15
    b.update({"lat": "", "lon": ""})
    assert b.place(lambda: None) is None


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} briefing tests passed")
