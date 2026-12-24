"""calendar_store.py: reading .ics files."""
import pytest

import calendar_store as cs


@pytest.fixture(autouse=True)
def _files(tmp_path, monkeypatch):
    monkeypatch.setattr(cs, "STATE", tmp_path / "events.json")
    monkeypatch.setattr(cs, "FOUND", tmp_path / "found.json")


def _event(i, extra=""):
    return f"BEGIN:VEVENT\r\nUID:e{i}@x\r\nSUMMARY:Lesson {i}\r\nDTSTART:20270312T143000\r\nDTEND:20270312T153000\r\n{extra}END:VEVENT\r\n"


def test_a_big_calendar_comes_in_whole():
    n = cs.SYNC_MAX + 50
    assert cs.read_ics("".join(_event(i) for i in range(n)))["message"].startswith(f"{n} events read")
    assert len(cs._load()["events"]) == n


def test_reminders_in_weeks_and_days():
    alarm = "BEGIN:VALARM\r\nTRIGGER:-P{}\r\nEND:VALARM\r\n"
    cs.read_ics(_event(1, alarm.format("1W")) + _event(2, alarm.format("1DT2H")) + _event(3, alarm.format("T15M")))
    assert [cs._load()["events"][f"e{i}@x"]["remind"] for i in (1, 2, 3)] == [10080, 1560, 15]
