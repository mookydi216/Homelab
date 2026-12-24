"""H5: notes edited recently are scanned into the calendar once (tmp dirs only)."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="homelab-calnotes-"))
_TMP.joinpath("config.toml").write_text('name = "T"\ntoken = "t"\n', encoding="utf-8")
for k, v in {"HOMELAB_AGENT_CONFIG": "config.toml", "HOMELAB_ACCESS": "access.json", "HOMELAB_SECURITY": "security.json",
             "HOMELAB_PROFILES": "profiles.json", "HOMELAB_CLOUD": "cloud"}.items():
    os.environ.setdefault(k, str(_TMP / v))
os.environ.setdefault("HOMELAB_FILES_INDEX", "0")

import routes_life as rl  # noqa: E402
import server_app  # noqa: E402


def test_notes_scan_once_and_alert(monkeypatch):
    notes = _TMP / "notes"
    notes.mkdir(exist_ok=True)
    monkeypatch.setattr(server_app, "NOTES_DIR", notes)
    monkeypatch.setattr(rl, "CAL", _TMP / "cal.json")
    monkeypatch.setattr(rl, "_NOTES_SEEN", _TMP / "seen.json")
    import datetime as dt
    d = (dt.date.today() + dt.timedelta(days=1)).isoformat()
    (notes / "a.md").write_text("Physics test tomorrow\n")
    first = rl.scan_recent_notes()
    assert first >= 1
    assert rl.scan_recent_notes() == 0                 # same file, same mtime: read once
    assert any("Coming up" in a["x"] for a in rl._calendar_alerts())


def test_memory_notebook_scrubs_secrets_and_finds(monkeypatch):
    monkeypatch.setattr(rl, "MEMORY", _TMP / "memory.json")
    (_TMP / "memory.json").unlink(missing_ok=True)
    a = rl.memory_add("The router admin password: hunter2hunter2 lives in the drawer", "home")
    assert "hunter2" not in a["text"] and "[removed]" in a["text"]
    rl.memory_add("Dentist is Dr Silva, 3rd floor", "health")
    assert [r["text"] for r in rl.memory_find("dentist")][0].startswith("Dentist")
    assert rl.memory_find("nothing-here-xyz") == []


def test_same_message_twice_is_one_date_and_many_notes_are_all_read(monkeypatch):
    import asyncio
    monkeypatch.setattr(rl, "CAL", _TMP / "cal2.json")
    monkeypatch.setattr(rl, "_NOTES_SEEN", _TMP / "seen2.json")
    for _ in range(2):
        assert asyncio.run(rl.calendar_scan({"text": "maths test tomorrow"}))["found"]
    assert len(rl._load(rl.CAL)) == 1
    notes = _TMP / "many"
    notes.mkdir()
    monkeypatch.setattr(server_app, "NOTES_DIR", notes)
    for i in range(7):
        (notes / f"n{i}.md").write_text("physics test tomorrow\n")
    assert [rl.scan_recent_notes(limit=4) for _ in range(3)] == [4, 3, 0]


def test_diary_ignores_the_flood_of_sensor_rows():
    import time
    import routes_assistant
    routes_assistant.db.add_event("watch", "Dune")
    routes_assistant.db.add_event("sensors", "x")
    assert rl._diary_facts(time.strftime("%Y-%m-%d"))["watched"] == ["Dune"]
