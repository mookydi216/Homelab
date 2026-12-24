"""Tests for taste.py (owner's 👍/👎) - run: pytest -q test_taste.py"""

from __future__ import annotations

import time
from pathlib import Path

import taste
from assistant_db import AssistantDB


def _t() -> taste.Taste:
    now = time.time()
    return taste.Taste([
        {"kind": "movie", "key": "jf1", "title": "Dune (2021)", "rating": 1, "ts": now - 10},
        {"kind": "series", "key": "jf2", "title": "Lost in Space", "rating": -1, "ts": now},
        {"kind": "anime", "key": "jf3", "title": "Frieren: Beyond Journey's End", "rating": 1, "ts": now},
        {"kind": "book", "key": "b9", "title": "Mostly Harmless", "rating": 0, "ts": now},
    ])


def test_disliked_by_title_and_kind() -> None:
    t = _t()
    assert t.disliked("tv", title="Lost in Space (2018)")
    assert t.disliked(title="lost in space")
    assert not t.disliked("movies", title="Lost in Space")  # a series 👎 says nothing about a film
    assert not t.disliked("books", key="b9")                # rating 0 = cleared


def test_protected_by_key_or_title() -> None:
    t = _t()
    assert t.protected("movies", key="jf1")
    assert t.protected("movies", key="radarr-77", title="Dune")
    assert t.protected("tv", key="jf3")  # anime live in the series library
    assert not t.protected("tv", key="jf2")


def test_apply_drops_dislikes_and_boosts_lookalikes() -> None:
    rows = [{"key": 1, "title": "Arrival"}, {"key": 2, "title": "Lost in Space"}, {"key": 3, "title": "Dune Part Two"},
            {"key": 4, "title": "Dune"}]
    asked: list[str] = []

    def similar(title: str) -> list[dict]:
        asked.append(title)
        return [{"title": "Dune Part Two"}, {"title": "Dune"}]
    out = _t().apply(rows, "tv")
    assert [r["key"] for r in out] == [1, 3, 4]          # tv: Lost in Space 👎 gone
    out = _t().apply(rows, "movies", similar)
    assert out[0]["title"] == "Dune Part Two" and out[0]["why"] == "Because you liked Dune (2021)"
    assert [r["key"] for r in out] == [3, 1, 2, 4]       # the liked film itself is not "because of itself"
    assert asked == ["Dune (2021)"]
    assert _t().apply(rows, "movies", lambda _t: None) == rows  # no cached look-alikes yet: order unchanged


def test_db_ratings_feed_taste(tmp_path: Path) -> None:
    db = AssistantDB(tmp_path / "a.db")
    db.rate("manga", "md-1", "Boarding School Juliet", -1)
    t = taste.Taste.load(db.ratings)
    assert t.disliked("manga", title="Boarding School Juliet")
    assert t.apply([{"title": "Boarding School Juliet"}, {"title": "Slime"}], "manga") == [{"title": "Slime"}]
