"""Tests for the seventh batch of TestMode-only improvements. Run: python test_improvements_batch7.py"""
from __future__ import annotations

import tempfile
import time
from pathlib import Path

import albums
import locator
import quick_notes
import reminders


def test_albums_owner_memberships_can():
    a = albums.Albums(Path(tempfile.mkdtemp()) / "albums.json")
    mine = a.create("ada", "photos", "Ada's Photos")
    a.set_member(mine["id"], "ada", "bob", "write")
    a.set_member(mine["id"], "ada", "cleo", "read")
    theirs = a.create("bob", "shared", "Bob's Album")
    a.set_member(theirs["id"], "bob", "ada", "read")
    assert [x["name"] for x in a.for_owner("ada")] == ["Ada's Photos"]
    assert [x["name"] for x in a.memberships("ada")] == ["Bob's Album"]
    assert a.can(mine["id"], "ada", "owner") is True
    assert a.can(mine["id"], "bob", "write") is True
    assert a.can(mine["id"], "bob", "owner") is False
    assert a.can(mine["id"], "nobody", "read") is False
    assert a.can("unknown", "ada", "read") is False


def test_albums_search_summary():
    a = albums.Albums(Path(tempfile.mkdtemp()) / "albums.json")
    x = a.create("ada", "photos/holiday", "Holiday")
    a.set_member(x["id"], "ada", "bob", "write")
    a.create("ada", "docs", "Documents")
    a.create("bob", "music", "Music")
    assert [r["name"] for r in a.search("holiday")] == ["Holiday"]
    assert {r["name"] for r in a.search("ada")} == {"Holiday", "Documents"}
    assert a.search("") == a.list()
    s = a.summary()
    assert s["albums"] == 3 and s["members"] == 1 and s["write"] == 1 and s["owners"] == 2
    s2 = a.summary("ada")
    assert s2["albums"] == 2 and s2["owners"] == 1


def test_reminders_due_text():
    now = 1_800_000_000.0
    assert reminders.due_text({"done": True}, now) == "done"
    assert reminders.due_text({}, now) == "no date"
    assert reminders.due_text({"due": now - 10}, now) == "overdue"
    assert "min" in reminders.due_text({"due": now + 600}, now)
    assert "h" in reminders.due_text({"due": now + 7200}, now)
    assert reminders.due_text({"due": now + 30 * 3600}, now) in ("due today", "tomorrow")
    far = reminders.due_text({"due": now + 10 * 86400}, now)
    assert len(far) == 10 and far[4] == "-" and far[7] == "-"  # an ISO date like 2027-01-25


def test_reminders_next_search_export_import():
    r = reminders.Reminders(Path(tempfile.mkdtemp()) / "reminders.json")
    now = time.time()
    r.add("Buy milk", "10m", "home, errands")
    two = r.add("Call Ada", "2h", "work")
    three = r.add("Pay bills", "1d", "home")
    r.complete(three["id"])
    nxt = r.next(now)
    assert nxt and nxt["text"] == "Buy milk"
    assert {x["text"] for x in r.search("home")} == {"Buy milk"}
    assert {x["text"] for x in r.search("home", True)} == {"Buy milk", "Pay bills"}
    assert r.search("milk errands")[0]["id"] == r.list()["reminders"][0]["id"]
    txt = r.export_text()
    assert "Call Ada" in txt and "Pay bills" in txt
    r2 = reminders.Reminders(Path(tempfile.mkdtemp()) / "r2.json")
    out = r2.import_text(txt)
    assert out["added"] == 3 and out["total"] == 3
    assert r2.import_text(txt)["added"] == 0
    out2 = r2.import_text(txt, replace=True)
    assert out2["added"] == 3 and out2["total"] == 3
    try:
        r2.import_text("not json")
        raise AssertionError("expected ReminderError")
    except reminders.ReminderError:
        pass


def test_quick_notes_recent_pinned_word_count():
    n = quick_notes.Notes(Path(tempfile.mkdtemp()))
    a = n.add("First", "one two three", "alpha")
    b = n.add("Second", "a longer body with six words here", "beta")
    n.pin(b["id"])
    assert [x["id"] for x in n.recent()] == [b["id"], a["id"]]
    assert [x["id"] for x in n.pinned()] == [b["id"]]
    wc = n.word_count(b["id"])
    assert wc["words"] == 7 and wc["chars"] > 0 and wc["read_s"] >= 1
    try:
        n.word_count("000000000000")
        raise AssertionError("expected NotFound")
    except quick_notes.NotFound:
        pass


def test_quick_notes_export_import_json():
    n = quick_notes.Notes(Path(tempfile.mkdtemp()))
    a = n.add("Keep", "body one", "tag")
    n.add("Toss", "body two")
    n.delete(  # move one to trash
        [x["id"] for x in n.list()["notes"] if x["title"] == "Toss"][0]
    )
    blob = n.export_json()
    assert "Keep" in blob and "Toss" in blob and '"trash"' in blob
    fresh = quick_notes.Notes(Path(tempfile.mkdtemp()))
    out = fresh.import_json(blob)
    assert out["added"] == 1 and out["total"] == 1
    assert fresh.get(a["id"])["title"] == "Keep"
    assert fresh.import_json(blob)["added"] == 0
    out2 = fresh.import_json(blob, replace=True)
    assert out2["added"] == 1 and out2["total"] == 1
    try:
        fresh.import_json("not json")
        raise AssertionError("expected NoteError")
    except quick_notes.NoteError:
        pass


def test_locator_summary_battery_low_distance_viewers():
    d = Path(tempfile.mkdtemp()) / "locator.json"
    loc = locator.Locator(d)
    now = time.time()
    loc.report("watch1", {"lat": 38.7, "lon": -9.1, "batt": 15, "chg": False}, "Watch", now=now)
    loc.view("phone1", "Phone", now=now)
    s = loc.summary(now)
    assert s["watches"] == 1 and s["stale"] == 0 and s["watched"] is True and s["viewers"] == 1
    bat = loc.battery("watch1", now)
    assert bat["level"] == 15 and bat["hint"] == "low" and bat["charging"] is False
    try:
        loc.battery("nope", now)
        raise AssertionError("expected KeyError")
    except KeyError:
        pass
    low = loc.low_battery(20, now)
    assert [x["id"] for x in low] == ["watch1"]
    near = loc.distance_from(38.7, -9.1, "watch", now)
    assert near and near["id"] == "watch1" and near["metres"] < 2
    far = loc.distance_from(0, 0, "phone", now)
    assert far is None
    assert loc.clear_viewers()["cleared"] == 1
    assert loc.summary(now)["watched"] is False


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL {fn.__name__}: {type(e).__name__}: {e}")
            raise
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} improvement tests passed")
