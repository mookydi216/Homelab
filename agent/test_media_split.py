"""Authority lists that keep ordinary series out of Anime and anime out of Series.

Run: /home/user/.venvs/homelab-agent/bin/python -m pytest -q test_media_split.py
"""

from __future__ import annotations

import asyncio
from typing import Any

import routes_anime


class FakeSonarr:
    def __init__(self, rows: list[dict[str, Any]] | None = None, fails: bool = False) -> None:
        self.rows, self.fails = rows or [], fails

    def all(self) -> list[dict[str, Any]]:
        if self.fails:
            raise OSError("Sonarr offline")
        return self.rows


def test_split_uses_the_anime_tag_not_a_genre_guess() -> None:
    rows = [
        {"id": 1, "title": "Attack on Titan", "tags": ["anime", "watched"]},
        {"id": 2, "title": "Breaking Bad", "tags": ["watched"]},
        {"id": 3, "title": "Vinland Saga (2019)", "tags": ["anime-sub"]},
        {"id": 4, "title": "  ", "tags": ["anime"]},
    ]
    anime, series = routes_anime._split_titles(rows)
    assert anime == {"attack on titan", "vinland saga 2019"}
    assert series == {"breaking bad"}


def test_media_split_route_returns_both_sets(monkeypatch: Any) -> None:
    rows = [
        {"id": 1, "title": "Bobiverse: The Series", "tags": []},
        {"id": 2, "title": "Frieren", "tags": ["ANIME"]},
    ]
    routes_anime._forget_series()
    monkeypatch.setattr(routes_anime, "_sonarr", lambda: FakeSonarr(rows))
    got = asyncio.run(routes_anime.media_split())
    assert got["available"] is True
    assert got["anime"] == ["frieren"]
    assert got["series"] == ["bobiverse the series"]


def test_media_split_fails_open_when_sonarr_is_offline(monkeypatch: Any) -> None:
    routes_anime._forget_series()
    monkeypatch.setattr(routes_anime, "_sonarr", lambda: FakeSonarr(fails=True))

    def no_database() -> None:
        raise OSError("no saved library either")
    monkeypatch.setattr(routes_anime, "_db_series", no_database)
    got = asyncio.run(routes_anime.media_split())
    assert got == {"anime": [], "series": [], "available": False}
