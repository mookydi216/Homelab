"""Tests for the torrent doctor (assistant_torrents) - run: pytest -q test_assistant_torrents.py"""

from __future__ import annotations

import assistant_torrents as at
from assistant_core import Assistant
from assistant_db import AssistantDB
from test_assistant_rules import NOON, Svc

H = 3600
D = 86400


def _t(h, state, idle, cat="sonarr", **kw):
    return {"hash": h, "name": f"T {h}", "state": state, "category": cat, "progress": 0.3,
            "last_activity": NOON - idle, "added_on": NOON - idle - 10, **kw}


def _names(ps):
    return sorted((p[0], p[1]["hash"]) for p in ps)


def test_retry_recheck_and_leave_stopped_alone() -> None:
    rows = [_t("a", "stalledDL", 2 * H), _t("b", "missingFiles", 5), _t("c", "stoppedDL", 10 * D),
            _t("d", "stalledDL", 10 * 60), _t("e", "downloading", 0, dlspeed=50000), _t("f", "stalledDL", 9 * D, progress=1.0, done=True)]
    st: dict = {}
    assert _names(at.proposals(rows, st, 4, NOON)) == [("torrent_recheck", "b"), ("torrent_retry", "a")]
    assert _names(at.proposals(rows, st, 4, NOON + H)) == [("torrent_retry", "d")]   # a, b: not again yet
    assert _names(at.proposals(rows, st, 4, NOON + 7 * H)) == [("torrent_retry", "a"), ("torrent_retry", "d")]


def test_jam_parks_dead_ones_and_gives_up_after_three_days() -> None:
    rows = [_t("a", "metaDL", 2 * D), _t("b", "stalledDL", 4 * D, cat="books"), _t("q", "queuedDL", 0),
            _t("r", "metaDL", 8 * D)]
    st: dict = {}
    got = _names(at.proposals(rows, st, 4, NOON))
    assert ("torrent_park", "a") in got and ("torrent_park", "b") in got
    assert ("torrent_remove", "b") in got and ("torrent_replace", "r") in got   # books by hand vs Sonarr
    # once parked (from the actions log) only the give-up card can come, and not again for a week
    again = _names(at.proposals(rows, st, 4, NOON + 7 * H, parked={"a", "b", "r"}))
    assert again == []
    later = _names(at.proposals(rows, st, 4, NOON + 8 * D, parked={"a", "b", "r"}))
    assert ("torrent_replace", "a") in later and ("torrent_remove", "b") in later


class TSvc(Svc):
    def __init__(self, rows) -> None:
        super().__init__()
        self.rows = rows

    def qb_torrents(self): return self.rows
    def qb_slots(self): return 4
    def qb_verb(self, verb, h): self.calls.append((verb, h))
    def foryou(self, kind): return []


def test_gate_parks_automatically_undo_starts_it(tmp_path) -> None:
    svc = TSvc([_t("a", "metaDL", 2 * D), _t("q", "queuedDL", 0)])
    a = Assistant(AssistantDB(tmp_path / "a.db"), svc, tmp_path / "s.json")
    a.decide(NOON)
    assert ("bottom", "a") in svc.calls
    act = next(x for x in a.db.actions(0) if x["action"] == "torrent_park")
    a.undo(act["id"])
    assert ("top", "a") in svc.calls
    assert a.db.auto_today() >= 0
