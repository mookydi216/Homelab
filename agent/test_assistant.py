"""The habit-learning assistant (2026-11-30): learn, decide, act safely, undo, collect, nightly note."""
from __future__ import annotations

import time

import pytest

import assistant_actions as acts
from assistant_core import Assistant
from assistant_db import AssistantDB
from assistant_habits import Habits

DAY = 86400


def _at(days_ago: int, hour: int, minute: int = 0) -> float:
    """A timestamp `days_ago` days back at hour:minute local time, on the same weekday type as today."""
    t = time.localtime(time.time() - days_ago * DAY)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, hour, minute, 0, 0, 0, -1))


class FakeSvc:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.playing: list[dict] = []
        self.states: list[dict] = []
        self.torrents: list[dict] = []
        self.pos: dict = {}

    def jf_now_playing(self): return self.playing
    def books_state(self): return {"pos": self.pos}
    def reading_titles(self): return {"m1": ("read_manga", "Frieren"), "b1": ("read_book", "Dune")}
    def audiobook_titles(self): return {"a9": "Mostly Harmless"}
    def qb_torrents(self): return self.torrents
    def ha_states(self): return self.states
    def ha_state(self, e): return "off"
    def ha_call(self, *a): self.calls.append(("ha",) + a)
    def sonarr_series(self): return [{"id": 5, "title": "Frieren", "monitored": True,
                                      "statistics": {"episodeCount": 28, "episodeFileCount": 20}}]
    def sonarr_command(self, b): self.calls.append(("sonarr", b))
    def qb_top_priority(self, t): self.calls.append(("prio", t)); return 1
    def manga_download_all(self, mid): self.calls.append(("manga", mid)); return True
    def resolve(self, kind, name): return {"mid": "mid-1"} if kind == "manga" else {"name": "Lamp"}
    def pc_wake(self): self.calls.append(("wake",)); return True
    def llm(self, m): raise RuntimeError("no model")


@pytest.fixture()
def a(tmp_path):
    return Assistant(AssistantDB(tmp_path / "a.db"), FakeSvc(), tmp_path / "state.json")


def _habit(db: AssistantDB, kind: str, subject: str, hour: int, days: int = 14) -> None:
    for d in range(1, days + 1):
        db.add_event(kind, subject, "", "test", ts=_at(d * 7 // 7, hour) - (d - 1) * 0)  # one per day at that hour
        db.add_event("app", f"noise{d}", "", "test", ts=_at(d, (hour + 6) % 24))


def test_learns_a_time_habit_and_explains_it(tmp_path):
    db = AssistantDB(tmp_path / "h.db")
    for d in range(1, 15):
        db.add_event("watch", "Frieren", "", "t", ts=_at(d, 21))
    h = Habits().learn(db.events(0, limit=10000))
    now = _at(0, 21, 5)
    top = h.predict(now)[0]
    assert top["subject"] == "Frieren" and top["confidence"] >= 0.7
    assert "21:00" in top["why"]
    assert not [p for p in h.predict(_at(0, 9)) if p["subject"] == "Frieren" and p["confidence"] > 0.5]


def test_watch_habit_only_offers_to_continue_never_fetches(a):
    # 2026-12-06 (owner): Sonarr already downloads followed shows, so a habit is a "Continue" card, not a search.
    for d in range(1, 15):
        a.db.add_event("watch", "Frieren", "", "t", ts=_at(d, 21))
    out = a.decide(now=_at(0, 21, 5))
    assert out["done"] == 0 and out["suggested"] == 1
    assert not [c for c in a.svc.calls if c[0] in ("sonarr", "prio")]
    s = a.db.suggestions()[0]
    assert s["action"] == "continue_watch" and s["args"]["title"] == "Frieren"


def test_home_area_only_suggests_and_quiet_hours_block(a):
    for d in range(1, 15):
        a.db.add_event("light_on", "light.lamp", "on", "t", ts=_at(d, 20))
    out = a.decide(now=_at(0, 20, 2))
    assert out["done"] == 0 and out["suggested"] == 1         # home = "suggest" by default
    s = a.db.suggestions()[0]
    assert s["action"] == "light" and s["args"]["entity"] == "light.lamp"
    r = a.accept(s["id"])                                     # owner says yes -> it runs
    assert r["ok"] and ("ha", "light", "turn_on", {"entity_id": "light.lamp"}) in a.svc.calls
    a.undo(r["id"])                                           # undo restores "off"
    assert ("ha", "light", "turn_off", {"entity_id": "light.lamp"}) in a.svc.calls
    for d in range(1, 15):
        a.db.add_event("light_on", "light.night", "on", "t", ts=_at(d, 3))
    assert a.decide(now=_at(0, 3, 1))["suggested"] == 0       # 01:00-07:00 quiet hours


def test_area_off_paused_and_low_trust(a):
    for d in range(1, 15):
        a.db.add_event("watch", "Frieren", "", "t", ts=_at(d, 21))
    a.db.set_setting("autonomy", {"media": "off"})
    assert a.decide(now=_at(0, 21, 5)) == {"done": 0, "suggested": 0}
    a.db.set_setting("autonomy", {"media": "auto"})
    a.db.set_setting("paused", True)
    assert a.decide(now=_at(0, 21, 5)) == {"done": 0, "suggested": 0}
    a.db.set_setting("paused", False)
    for _ in range(5):                                        # owner undid many media actions -> it only suggests
        aid = a.db.add_action("prepare_series", {"title": "x"}, "media", 0.9, "", {}, True, "k")
        a.db.mark_action(aid, undone=True)
    out = a.decide(now=_at(0, 21, 5))
    assert out["done"] == 0 and out["suggested"] == 1


def test_manga_habit_never_downloads_chapters(a):
    # 2026-12-06 (owner): "stop recommending downloading chapters as that is automatic"
    for d in range(1, 15):
        a.db.add_event("read_manga", "Frieren", "", "t", ts=_at(d, 22))
    out = a.decide(now=_at(0, 22, 1))
    assert out["done"] == 0
    assert ("manga", "mid-1") not in a.svc.calls
    assert [s["action"] for s in a.db.suggestions()] == ["continue_read"]


def test_collectors_turn_changes_into_events(a):
    a.collect()                                               # first poll only remembers the current state
    a.svc.playing = [{"user": "me", "series": "Frieren", "title": "Ep 3", "device": "TV"}]
    a.svc.states = [{"entity_id": "light.lamp", "state": "on"}]
    a.state["ha"] = {"light.lamp": "off"}
    a.state["book_at"] = 1.0
    a.svc.pos = {"m1": {"at": time.time() * 1000, "f": 0.5}, "b1": {"at": 0.5}}
    a.svc.torrents = [{"hash": "h1", "name": "Show S01E01", "added_on": time.time(), "progress": 1, "category": "sonarr"}]
    a.state["qb_added"] = 1.0
    a.collect()
    kinds = sorted(e["kind"] for e in a.db.events())
    assert kinds == ["download_added", "download_done", "light_on", "read_manga", "watch"]
    a.collect()                                               # nothing new -> no duplicates
    assert len(a.db.events()) == 5


def test_nightly_note_without_a_model_and_forget(a):
    for d in range(0, 5):
        a.db.add_event("watch", "Frieren", "", "t", ts=time.time() - 3600 * (d + 1))
    note = a.nightly(force=True)
    assert "watch" in note["text"] and a.db.notes()[0]["day"] == note["day"]
    a.db.forget()
    assert a.db.events() == [] and a.db.notes() == []


def test_catalog_mapping():
    assert acts.from_prediction({"kind": "watch", "subject": "X"}, lambda k, n: None) == ("continue_watch", {"title": "X"})
    # 2026-12-06: a followed manga downloads by itself; the habit never proposes fetching it
    assert acts.from_prediction({"kind": "read_manga", "subject": "Y"}, lambda k, n: {"mid": "m1"}) == ("continue_read", {"title": "Y"})
    assert acts.from_prediction({"kind": "read_manga", "subject": "Y"}, lambda k, n: None) == ("continue_read", {"title": "Y"})
    assert acts.from_prediction({"kind": "sensor", "subject": "z"}, lambda k, n: None) is None
    assert all(a.risk in ("safe", "ask", "never") for a in acts.CATALOG.values())


def test_ratings_like_dislike_clear(a):
    a.db.rate("movie", "jf1", "Dune", 1)
    a.db.rate("manga", "m1", "Frieren", -1)
    assert a.db.rating("movie", "jf1") == 1 and a.db.rating("manga", "m1") == -1
    a.db.rate("movie", "jf1", "Dune", 0)
    assert a.db.rating("movie", "jf1") == 0 and len(a.db.ratings()) == 1
    assert [e["kind"] for e in a.db.events()].count("rating") == 3
    with pytest.raises(ValueError):
        a.db.rate("spaceship", "x", "y", 1)


def test_watch_listening_becomes_listen_events(tmp_path):
    svc = FakeSvc()
    a = Assistant(AssistantDB(tmp_path / "a.db"), svc, tmp_path / "state.json")
    a.state["book_at"] = 1.0                                  # not the first run
    now = time.time() * 1000
    svc.pos = {"b1": {"f": 0.4, "ms": 600000, "at": now}, "a9": {"f": 0.1, "ms": 1000, "at": now}, "m1": {"f": 0.5, "at": now}}
    a._c_reading()
    ev = {(e["kind"], e["subject"]) for e in a.db.events(0)}
    assert ("listen", "Dune") in ev and ("listen", "Mostly Harmless") in ev and ("read_manga", "Frieren") in ev


def test_note_with_many_screen_captions_can_be_read_back(a):
    a.db.add_note("2026-12-22", "text", {"counts": {"watch": 3}, "screens": ["a long caption " * 20] * 40})
    assert a.db.notes()[0]["stats"] == {"counts": {"watch": 3}}
    a.db._exec("UPDATE notes SET stats=?", ('{"counts": {"wat',))       # a row cut by an older version
    assert a.db.notes()[0]["stats"] == {}


def test_two_taps_accept_once_and_the_card_stays_away(a):
    sid = a.db.add_suggestion("pc_wake", {}, "power", 0.6, "why", "k")
    a.accept(sid)
    with pytest.raises(ValueError):
        a.accept(sid)
    assert a.svc.calls == [("wake",)]
    assert a.db.add_suggestion("pc_wake", {}, "power", 0.6, "why", "k") is None
    assert a.db.action(1)["action"] == "pc_wake" and a.db.action(99) is None


def test_listening_is_a_habit(a):
    for d in range(1, 8):
        a.db.add_event("listen", "Dune", "", "t", ts=_at(d, 21))
    assert any(p["kind"] == "listen" for p in a.learn(force=True).predict(_at(0, 21)))


def test_an_unchanged_state_is_not_written_again(a):
    a.collect()
    a.state_path.unlink()
    a.collect()
    assert not a.state_path.exists()
