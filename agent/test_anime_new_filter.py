"""Task 4 (2026-11-29): downloaded-only New episodes, New anime rows, and no owned items in
Recommended / Popular / New (films, series, anime, manga, books and music).

Run with the agent's venv python: python -m pytest -q agent/test_anime_new_filter.py
"""
from __future__ import annotations

import asyncio
import os
import tempfile
import time
from pathlib import Path
from typing import Any

_TMP = Path(tempfile.mkdtemp(prefix="homelab-anime-new-tests-"))
_TMP.joinpath("config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n', encoding="utf-8")
os.environ.setdefault("HOMELAB_AGENT_CONFIG", str(_TMP / "config.toml"))
os.environ.setdefault("HOMELAB_ACCESS", str(_TMP / "access.json"))
os.environ.setdefault("HOMELAB_SECURITY", str(_TMP / "security.json"))
os.environ.setdefault("HOMELAB_PROFILES", str(_TMP / "profiles.json"))
os.environ.setdefault("HOMELAB_CLOUD", str(_TMP / "cloud"))
os.environ.setdefault("HOMELAB_FILES_INDEX", "0")

import pytest  # noqa: E402

import routes_anime  # noqa: E402
import routes_arr as ra  # noqa: E402
import routes_foryou as rf  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_indexes() -> Any:  # noqa: ANN401
    """Every test starts with empty short-lived owned indexes and recommendation caches."""
    ra._OWNED_CACHE.clear()
    rf._CACHE.clear()
    rf._REFRESHING.clear()
    yield
    ra._OWNED_CACHE.clear()
    rf._CACHE.clear()
    rf._REFRESHING.clear()


def _owned(ids: tuple[str, ...] = (), titles: tuple[str, ...] = (),
           words: tuple[frozenset[str], ...] = ()) -> dict[str, frozenset[Any]]:
    return {"ids": frozenset(ids), "titles": frozenset(titles), "words": frozenset(words)}


def _anime_row(key: int, title: str, episode: int = 3, aired: int = 1_700_000_000) -> dict[str, Any]:
    """Exactly the fields the phone's PopularDialog / New anime subtitle read."""
    return {"key": key, "title": title, "poster": f"https://posters/{key}.jpg", "year": 2024,
            "overview": "A new episode aired this week.", "genres": ["Fantasy", "Drama"], "kind": "anime",
            "episode": episode, "aired": aired, "popularity": 1000 - key}


# --------------------------------------------------------------------------- the shared filter
def test_without_owned_drops_arr_id_and_normalised_title_but_keeps_new_titles(monkeypatch: Any) -> None:  # noqa: ANN401
    monkeypatch.setattr(ra, "_owned_index", lambda kind: _owned(ids=("4242",), titles=("frieren",)))
    rows = [
        {"key": 4242, "title": "A Totally Different Name"},     # same id: already on the server
        {"title": "Frieren (2024)"},                            # same title, trailing year stripped
        {"name": "Frieren"},                                    # the name field is checked too
        {"key": 77, "title": "The Apothecary Diaries"},         # never owned: must survive
    ]
    out = ra.without_owned("anime", rows)
    assert [r.get("title") or r.get("name") for r in out] == ["The Apothecary Diaries"]


def test_owned_index_reads_radarr_and_jellyfin_ids(monkeypatch: Any) -> None:  # noqa: ANN401
    import jellyfin as jf_mod

    class FakeArr:
        def all(self) -> list[dict[str, Any]]:
            return [{"id": 5, "tmdbId": 101, "title": "Owned Film (2019)"}]

    class FakeJellyfin:
        def __init__(self, url: str, api_key: str, http: Any = None) -> None:  # noqa: ANN401
            assert url == "http://jellyfin.test"

        def items(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ANN401
            return {"items": [{"name": "Jellyfin Film (2020)"}]}

        def _user_id(self) -> str:
            return "user-1"

    class FakeHttp:
        def __init__(self, url: str, headers: dict[str, str], timeout: float = 60) -> None:
            pass

        def call(self, path: str, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            assert "ProviderIds" in path
            return {"Items": [{"ProviderIds": {"Tmdb": "999"}, "Name": "Jellyfin Film (2020)"}]}

    monkeypatch.setattr(ra, "client", lambda name: FakeArr())
    monkeypatch.setattr(ra.integrations, "get", lambda kind: {
        "url": "http://jellyfin.test", "api_key": "key"} if kind == "jellyfin" else None)
    monkeypatch.setattr(jf_mod, "Jellyfin", FakeJellyfin)
    monkeypatch.setattr(ra, "Http", FakeHttp)

    idx = ra._owned_index("movies")
    assert {"101", "999"} <= set(idx["ids"])
    assert {"owned film", "jellyfin film"} <= set(idx["titles"])
    kept = ra.without_owned("movies", [
        {"key": 999, "title": "Irrelevant Title"},
        {"title": "Owned Film"},
        {"title": "Jellyfin Film (2020)"},
        {"title": "Something New"},
    ])
    assert [r["title"] for r in kept] == ["Something New"]


def test_owned_index_reads_manga_books_and_music_shelves(monkeypatch: Any) -> None:  # noqa: ANN401
    import manga
    import server_app

    def fake_scan(kind: str, force: bool = False) -> list[dict[str, Any]]:
        if kind == "books":
            return [{"title": "The Hobbit"}, {"title": "Dune"}]
        if kind == "music":
            return [{"artist": "Owned Artist", "title": "Owned Album"}]
        return []

    monkeypatch.setattr(server_app.library, "scan", fake_scan)
    monkeypatch.setattr(ra, "_arr_owned_rows", lambda name: [
        {"foreignArtistId": "mb-1", "title": "Lidarr Artist"}] if name == "lidarr" else [])
    monkeypatch.setattr(manga, "_st", {"following": {"m-1": {"title": "Followed Manga"}}})
    monkeypatch.setattr(manga, "downloaded", lambda: {"series": [
        {"id": "m-2", "title": "Manga On Disk (2021)"}]})

    manga_rows = ra.without_owned("manga", [
        {"id": "m-1", "title": "Different Title"},
        {"id": "m-3", "title": "Manga On Disk"},
        {"id": "m-4", "title": "Unread Manga"},
    ])
    assert [r["title"] for r in manga_rows] == ["Unread Manga"]

    book_rows = ra.without_owned("books", [
        {"title": "Hobbit (2017)"},
        {"title": "Dune (1965)"},
        {"title": "A Brand New Book"},
    ])
    assert [r["title"] for r in book_rows] == ["A Brand New Book"]

    music_rows = ra.without_owned("music", [
        {"foreignArtistId": "mb-1", "title": "Another Name"},
        {"title": "Owned Artist - Live"},
        {"title": "Never Heard This"},
    ])
    assert [r["title"] for r in music_rows] == ["Never Heard This"]


def test_failed_shelves_fail_open(monkeypatch: Any) -> None:  # noqa: ANN401
    """A disconnected arr or a missing library file must not empty a suggestion list."""
    def offline(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        raise OSError("offline")

    def no_client(name: str) -> Any:  # noqa: ANN401
        raise OSError("offline")

    # Patch the integrations, not the helpers: the helpers' own try/except is what must fail open.
    monkeypatch.setattr(ra, "client", no_client)
    monkeypatch.setattr(ra.integrations, "get", lambda kind: {
        "url": "http://jellyfin.test", "api_key": "key"} if kind == "jellyfin" else None)
    monkeypatch.setattr(ra, "Http", offline)
    rows = [{"key": 1, "title": "Fresh Anime"}]
    assert ra.without_owned("anime", rows) == rows


# --------------------------------------------------------------------------- the endpoints
def test_anime_new_keeps_only_downloaded_episodes_and_drops_owned_airing(monkeypatch: Any) -> None:  # noqa: ANN401
    monkeypatch.setattr(ra, "_owned_index", lambda kind: _owned(titles=("owned anime",)))
    monkeypatch.setattr(routes_anime, "_all_series", lambda *a: [])
    monkeypatch.setattr(routes_anime, "_new_mine", lambda: [
        {"title": "Ready Anime", "has_file": True, "episode": 4, "aired": "2026-11-28T00:00:00Z"},
        {"title": "Getting It Anime", "has_file": False, "episode": 5, "aired": "2026-11-29T00:00:00Z"},
    ])
    monkeypatch.setattr(routes_anime, "_new_airing", lambda mine: [
        _anime_row(1, "Owned Anime"),
        _anime_row(2, "Brand New Anime"),
    ])

    out = asyncio.run(routes_anime.anime_new())
    assert [r["title"] for r in out["mine"]] == ["Ready Anime"]
    assert [r["title"] for r in out["airing"]] == ["Brand New Anime"]
    assert out["error"] == ""
    airing = out["airing"][0]
    assert set(("title", "poster", "year", "overview", "genres", "kind", "episode", "aired", "popularity")) <= set(airing)


def test_foryou_anime_new_serves_airing_rows_with_popular_dialog_fields(monkeypatch: Any) -> None:  # noqa: ANN401
    monkeypatch.setattr(ra, "_owned_index", lambda kind: _owned(titles=("owned anime",)))
    monkeypatch.setattr(routes_anime, "_new_airing", lambda mine: [
        _anime_row(1, "Owned Anime"),
        _anime_row(2, "New Anime", episode=7, aired=int(time.time()) - 2 * 86_400),
    ])
    old_popular = ra.POPULAR_CACHE.copy()
    ra.POPULAR_CACHE.clear()
    try:
        out = asyncio.run(rf.foryou("anime_new"))
        assert [r["title"] for r in out["items"]] == ["New Anime"]
        row = out["items"][0]
        assert row["why"] == "New this week"
        assert row["kind"] == "anime" and row["episode"] == 7 and row["popularity"] == 998
        assert row["poster"] and row["overview"] and row["year"] == 2024 and row["genres"] == ["Fantasy", "Drama"]
        # A tap's "Get this show" resolves the AniList key from the same cache the popular rows use.
        assert ra.popular_get("anime")[1][0]["key"] == 2
    finally:
        ra.POPULAR_CACHE.clear()
        ra.POPULAR_CACHE.update(old_popular)


def test_add_invalidation_drops_cached_recommendations_and_new_rows() -> None:
    """A title that just landed on the shelf must not linger in a six-hour cached list."""
    rf._CACHE["anime_new"] = (time.time(), [{"key": 1, "title": "Just Added"}])
    routes_anime._NEW_CACHE.update(at=time.time(), airing=[{"key": 1, "title": "Just Added"}])
    ra.invalidate_owned("anime")
    assert "anime_new" not in rf._CACHE
    assert routes_anime._NEW_CACHE["airing"] == []


def test_foryou_movies_filters_owned_rows(monkeypatch: Any) -> None:  # noqa: ANN401
    monkeypatch.setattr(ra, "_owned_index", lambda kind: _owned(ids=("101",), titles=("owned film",)))

    class FakeRadarr:
        class http:  # noqa: N801 - matching ra.client("radarr").http.call
            @staticmethod
            def call(path: str, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
                return [
                    {"title": "Owned Film", "tmdbId": 101},
                    {"title": "Owned Film (2019)", "tmdbId": 202},
                    {"title": "Fresh Film", "tmdbId": 303},
                ]

    monkeypatch.setattr(ra, "client", lambda name: FakeRadarr())
    out = rf._movies()
    assert [r["title"] for r in out] == ["Fresh Film"]
