"""2026-12-08: the weekly report's text and timing (pure; no server)."""
from datetime import datetime
from zoneinfo import ZoneInfo

import weekly as wk


def test_text_lines():
    lines = wk.text({"downloads": ["A", "B", "C", "D"], "chapters_read": 14, "books_read": 1, "kwh": 12.34, "eur": 2.71,
                     "backups": [{"name": "Photos", "ok": True}, {"name": "Docs", "ok": False}], "alerts": []})
    assert lines[0] == "Downloaded: 4 items (A, B, C and 1 more)."
    assert lines[1] == "Read: 14 manga chapters and 1 book opened."
    assert lines[2] == "Power: 12.3 kWh (about €2.71)."
    assert lines[3] == "Backups: Docs did not run or failed."
    assert lines[4] == "Problems: none open."


def test_empty_week():
    assert wk.text({}) == ["Downloaded: nothing new this week.", "Read: nothing this week.", "Problems: none open."]


def test_due_sunday_evening_once(tmp_path):
    w = wk.Weekly(tmp_path / "w.json")
    tz = ZoneInfo("Europe/Lisbon")
    sun = datetime(2026, 12, 13, 19, 5, tzinfo=tz).timestamp()
    assert w.due(sun) == "2026-W50"
    assert w.due(datetime(2026, 12, 13, 18, 0, tzinfo=tz).timestamp()) == ""
    assert w.due(datetime(2026, 12, 12, 19, 5, tzinfo=tz).timestamp()) == ""
    w.record("2026-W50", ["x"], now=sun)
    assert w.due(sun + 60) == ""
    assert w.alerts(now=sun + 3600)[0]["id"] == "brief:week-2026-W50"
    assert w.alerts(now=sun + 13 * 3600) == []
