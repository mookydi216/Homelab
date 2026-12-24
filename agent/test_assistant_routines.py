import datetime as dt
import time

import assistant_routines as ar


def _ts(days_ago, hour, now):
    t = time.localtime(now - days_ago * 86400)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, hour, 5, 0, 0, 0, -1))


def test_routine_found_when_repeated_same_weekday_hour():
    now = time.time()
    ev = [{"kind": "watched", "subject": "Frieren", "ts": _ts(d, 21, now)} for d in (7, 14, 21)] + [{"kind": "watched", "subject": "Once", "ts": _ts(3, 9, now)}]
    got = ar.discover_routines(ev, now)
    assert len(got) == 1 and "Frieren" in got[0]["text"] and got[0]["count"] == 3 and "watch" in got[0]["text"]
    assert ar.discover_routines(ev[:2], now) == []                       # twice is not a routine


def test_week_plan_lists_dated_items_todos_and_queue():
    today = dt.date(2026, 12, 6)
    plan = ar.week_plan([{"date": "2026-12-08", "why": "test", "text": "Physics test"}, {"date": "2027-01-01", "why": "x", "text": "far"}],
                        [{"task": "buy resistors"}, {"task": "old", "done": True}], [], [{"task": "dub_radar"}], today)
    assert any("Physics" in l for l in plan["lines"]) and not any("far" in l for l in plan["lines"])
    assert "To do: buy resistors" in plan["lines"] and any("waiting" in l for l in plan["lines"])


def test_the_kinds_the_log_really_writes_are_routines():
    now = time.time()
    ev = [{"kind": k, "subject": s, "ts": _ts(d, 21, now)} for d in (7, 14, 21)
          for k, s in (("watch", "Frieren"), ("listen", "Dune"), ("place_enter", "school"), ("read_book", "0123456789abcdef"))]
    text = " ".join(r["text"] for r in ar.discover_routines(ev, now))
    assert "watch Frieren" in text and "listen to Dune" in text and "arrive at school" in text and "0123456789" not in text
