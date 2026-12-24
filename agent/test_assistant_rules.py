"""Tests for assistant_rules (phase 4 self-healing + disk forecast) - run: pytest -q test_assistant_rules.py"""

from __future__ import annotations

import time

import assistant_rules as rules
from assistant_core import Assistant
from assistant_db import AssistantDB
from test_assistant import FakeSvc


class Svc(FakeSvc):
    def __init__(self) -> None:
        super().__init__()
        self.boxes = [{"n": "jellyfin", "st": "running", "h": "unhealthy"},
                      {"n": "immich_machine_learning", "st": "paused", "h": "unhealthy"},
                      {"n": "sonarr", "st": "running", "h": "healthy"}]
        self.fc = [{"m": "/fast", "now": 92, "per_day": 0.8, "full_in_days": 9},
                   {"m": "/home", "now": 56, "per_day": 0.1, "full_in_days": 400}]

    def containers(self): return self.boxes
    def disk_forecast(self): return self.fc
    def docker_restart(self, n): self.calls.append(("restart", n)); return n
    def foryou(self, kind):
        return {"anime": [{"title": "Arrival", "why": "Popular"}, {"key": 9, "title": "Overlord II", "why": "Because you liked Overlord"},
                          {"key": 10, "title": "Overlord III", "why": "Because you liked Overlord"}]}.get(kind, [])
    def add_media(self, kind, key, title): self.calls.append(("add", kind, key, title)); return {"added": True}


NOON = time.mktime((2026, 11, 30, 12, 0, 0, 0, 0, -1))


def test_unhealthy_needs_ten_minutes_and_skips_paused(monkeypatch) -> None:
    monkeypatch.setattr(rules, "live_used_pct", lambda m: 94)
    st: dict = {}
    assert [p[0] for p in rules.proposals(Svc(), st, NOON) if p[0] != "download_pick"] == ["disk_full_soon"]
    later = rules.proposals(Svc(), st, NOON + 601)
    heal = [p for p in later if p[0] == "heal_container"]
    assert [p[1]["name"] for p in heal] == ["jellyfin"]          # the paused one is left alone
    svc = Svc()
    svc.boxes[0]["h"] = "healthy"
    rules.proposals(svc, st, NOON + 700)
    assert st["unhealthy_since"] == {}                            # recovered: the clock starts again


def test_disk_soon_one_card_only_when_really_full(monkeypatch) -> None:
    monkeypatch.setattr(rules, "live_used_pct", lambda m: {"/fast": 94, "/home": 52}.get(m))
    svc = Svc()
    svc.fc += [{"m": "/hdd", "now": 99, "per_day": 6, "full_in_days": 0}, {"m": "/mnt/newroot", "full_in_days": 3},
               {"m": "/home", "full_in_days": 2}]
    ps = [p for p in rules.proposals(svc, {}, NOON) if p[0] == "disk_full_soon"]
    assert len(ps) == 1 and ps[0][1]["mount"] == "/fast 94%"      # /hdd unknown live, /home only 52 %


def test_decide_restarts_once_and_suggests_disk(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(rules, "live_used_pct", lambda m: 94)
    svc = Svc()
    a = Assistant(AssistantDB(tmp_path / "a.db"), svc, tmp_path / "s.json")
    a.decide(NOON)
    a.decide(NOON + 601)
    a.decide(NOON + 1300)
    assert svc.calls.count(("restart", "jellyfin")) == 1          # once a day per container
    sugg = a.db.suggestions()
    assert [s["action"] for s in sugg if s["action"] == "disk_full_soon"] == ["disk_full_soon"]
    a.db.set_setting("autonomy", {"server": "off"})
    svc.calls.clear()
    a.decide(NOON + 86400 + 700)
    assert ("restart", "jellyfin") not in svc.calls               # the dial switches it off


def test_taste_picks_once_a_day_and_once_a_month() -> None:
    st: dict = {}
    picks = [p for p in rules.proposals(Svc(), st, NOON) if p[0] == "download_pick"]
    assert [p[1]["title"] for p in picks] == ["Overlord II"] and picks[0][3] == "Because you liked Overlord"
    assert not [p for p in rules.proposals(Svc(), st, NOON + 3600) if p[0] == "download_pick"]   # same day
    nxt = [p for p in rules.proposals(Svc(), st, NOON + 86400) if p[0] == "download_pick"]
    assert [p[1]["title"] for p in nxt] == ["Overlord III"]                                          # II was offered


def test_picks_are_always_a_question_and_yes_downloads(tmp_path) -> None:
    svc = Svc()
    a = Assistant(AssistantDB(tmp_path / "a.db"), svc, tmp_path / "s.json")
    a.decide(NOON)
    assert not [c for c in svc.calls if c[0] == "add"]                 # downloads area is "auto", still only asks
    s = next(x for x in a.db.suggestions() if x["action"] == "download_pick")
    a.accept(s["id"])
    assert ("add", "anime", 9, "Overlord II") in svc.calls


class LongSvc(Svc):
    def __init__(self) -> None:
        super().__init__()
        old = NOON - 100 * 86400
        self.hidden = {"movies": {"m1": {"title": "Dune", "at": old}, "m2": {"title": "Arrival", "at": old + 10},
                                  "m3": {"title": "New", "at": NOON - 5 * 86400}}}

    def longstore_hidden(self): return self.hidden
    def longstore_free(self, kind, key, title): self.calls.append(("free", kind, key)); return {"freed": title}


def test_long_storage_skips_liked_and_young_and_only_asks(tmp_path) -> None:
    import taste
    liked = taste.Taste([{"kind": "movie", "key": "m1", "title": "Dune", "rating": 1}])
    ps = [p for p in rules.proposals(LongSvc(), {}, NOON, liked) if p[0] == "free_longstore"]
    assert [p[1]["key"] for p in ps] == ["m2"]                     # Dune is liked, "New" is only 5 days in
    svc = LongSvc()
    a = Assistant(AssistantDB(tmp_path / "a.db"), svc, tmp_path / "s.json")
    a.db.set_setting("autonomy", {"server": "full"})
    a.decide(NOON)
    assert not [c for c in svc.calls if c[0] == "free"]             # even on Full it asks first
    s = next(x for x in a.db.suggestions() if x["action"] == "free_longstore")
    a.accept(s["id"])
    assert ("free", "movies", "m1") in svc.calls                    # no ratings in this db: oldest first


def test_kept_records(tmp_path) -> None:
    db = AssistantDB(tmp_path / "a.db")
    db.add_kept("movies", "m1", "Dune", {"ids": {"Tmdb": "438631"}, "size": 5})
    assert db.kept()[0]["info"]["ids"]["Tmdb"] == "438631"


def test_nightly_note_sees_screen_captions(tmp_path) -> None:
    class Cap(Svc):
        def screen_captions(self, since, limit=40): return ["A browser showing Stardew Valley wiki", "-"]
        def llm(self, m):
            self.prompt = m[0]["content"]
            return {"text": "- You read about Stardew Valley."}
    svc = Cap()
    a = Assistant(AssistantDB(tmp_path / "a.db"), svc, tmp_path / "s.json")
    note = a.nightly(force=True, now=NOON)
    assert "Stardew Valley wiki" in svc.prompt and note["stats"]["screens"] == ["A browser showing Stardew Valley wiki"]
