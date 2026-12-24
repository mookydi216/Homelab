"""Anime episode Play / Continue-watching tests (owner report 2026-11-27).

Sonarr knows which episodes exist; Jellyfin owns the stream and the exact resume second. The details
page must show Play only for files on disk, and must not hang when Jellyfin is slow or offline.

Run with the agent's venv python: python -m pytest -q agent/test_anime_episode_play.py
"""
from __future__ import annotations

import asyncio
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

_TMP = Path(tempfile.mkdtemp(prefix="homelab-anime-play-tests-"))
_TMP.joinpath("config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n', encoding="utf-8")
os.environ.setdefault("HOMELAB_AGENT_CONFIG", str(_TMP / "config.toml"))
os.environ.setdefault("HOMELAB_ACCESS", str(_TMP / "access.json"))
os.environ.setdefault("HOMELAB_SECURITY", str(_TMP / "security.json"))
os.environ.setdefault("HOMELAB_PROFILES", str(_TMP / "profiles.json"))
os.environ.setdefault("HOMELAB_CLOUD", str(_TMP / "cloud"))
os.environ.setdefault("HOMELAB_FILES_INDEX", "0")


def test_attach_jf_episodes_matches_season_episode_and_only_files_on_disk() -> None:
    import routes_arr as ra

    out = {"episodes": [
        {"season_number": 1, "episode_number": 2, "has_file": True, "title": "On disk"},
        {"season_number": 1, "episode_number": 3, "has_file": False, "title": "Wanted"},
        {"season_number": "2", "episode_number": "1", "has_file": True, "title": "Absolute"},
        {"season_number": None, "episode_number": 5, "has_file": True, "title": "No season"},
    ]}
    rows = [
        {"id": "jf-1", "season": 1, "episode": 2, "resume_s": 123.5,
         "backdrop": "/v1/jellyfin/image/jf-1?type=Backdrop"},
        {"id": "jf-ignore", "season": 1, "episode": 3, "resume_s": 9},
        {"id": "jf-2", "season": 2, "episode": 1, "resume_s": 0},
        {"id": "", "season": 5, "episode": 5, "resume_s": 7},
        {"id": "jf-bad", "season": "x", "episode": 5, "resume_s": 7},
    ]
    ra._attach_jf_episodes(out, rows)
    assert out["episodes"][0]["play_id"] == "jf-1"
    assert out["episodes"][0]["resume_s"] == 123.5
    assert out["episodes"][0]["preview"] == "/v1/jellyfin/image/jf-1?type=Backdrop"
    assert "play_id" not in out["episodes"][1]   # no file: nothing to play
    assert out["episodes"][2]["play_id"] == "jf-2"
    assert "play_id" not in out["episodes"][3]   # malformed season never guesses a match


def test_details_adds_play_id_and_resume_for_sonarr(monkeypatch: Any) -> None:  # noqa: ANN401
    import routes_arr as ra

    def details(app: str, key: str, q: str) -> dict[str, Any]:
        assert (app, key, q) == ("sonarr", "7", "")
        return {"title": "Frieren", "episodes": [
            {"season_number": 1, "episode_number": 4, "has_file": True},
            {"season_number": 1, "episode_number": 5, "has_file": False},
        ]}

    monkeypatch.setattr(ra, "_arr_details", details)
    monkeypatch.setattr(ra, "_jf_episode_rows", lambda title: [
        {"id": "jf-ep4", "season": 1, "episode": 4, "resume_s": 642.25}])
    out = asyncio.run(ra.arr_details("sonarr", "7", ""))
    assert out["episodes"][0]["play_id"] == "jf-ep4"
    assert out["episodes"][0]["resume_s"] == 642.25
    assert "play_id" not in out["episodes"][1]


def test_slow_jellyfin_never_blocks_the_details_page(monkeypatch: Any) -> None:  # noqa: ANN401
    import routes_arr as ra

    started, release = threading.Event(), threading.Event()

    def slow(title: str) -> list[dict[str, Any]]:
        started.set()
        release.wait(0.5)
        return [{"id": "jf-late", "season": 1, "episode": 1, "resume_s": 1}]

    monkeypatch.setattr(ra, "_arr_details", lambda app, key, q: {"title": "Show", "episodes": [
        {"season_number": 1, "episode_number": 1, "has_file": True}]})
    monkeypatch.setattr(ra, "_jf_episode_rows", slow)
    monkeypatch.setattr(ra, "_JF_PLAY_TIMEOUT", 0.02)
    async def call() -> tuple[dict[str, Any], float]:
        t0 = time.monotonic()
        out = await ra.arr_details("sonarr", "1", "")
        return out, time.monotonic() - t0

    try:
        out, elapsed = asyncio.run(call())
        assert elapsed < 0.5, "the endpoint itself returns without waiting for the slow Jellyfin worker"
        assert started.is_set()
        assert "play_id" not in out["episodes"][0]
    finally:
        release.set()   # the timed-out worker is not cancelled; let it finish cleanly


def test_jf_episode_rows_uses_a_short_bounded_http_client(monkeypatch: Any) -> None:  # noqa: ANN401
    import jellyfin as jf_mod
    import routes_arr as ra

    captured: dict[str, Any] = {}

    class FakeJellyfin:
        def __init__(self, url: str, api_key: str, http: Any = None) -> None:  # noqa: ANN401
            captured["http"] = http

        def items(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ANN401
            captured["kwargs"] = kwargs
            return {"items": [{"id": "jf-7", "season": 3, "episode": 4, "resume_s": 8.0,
                               "series": "A Long Anime Title"}]}

    monkeypatch.setattr(ra.integrations, "get", lambda kind: {
        "url": "http://jellyfin.test", "api_key": "key"} if kind == "jellyfin" else None)
    monkeypatch.setattr(jf_mod, "Jellyfin", FakeJellyfin)
    rows = ra._jf_episode_rows("A Long Anime Title")
    assert rows[0]["id"] == "jf-7"
    assert captured["http"].timeout <= 5
    assert "Series" in captured["kwargs"]["types"] and "Episode" in captured["kwargs"]["types"]
    assert captured["kwargs"]["q"] == "A Long Anime Title"


def test_jellyfin_short_tail_query_finds_the_show_and_rejects_others(monkeypatch: Any) -> None:  # noqa: ANN401
    import jellyfin as jf_mod
    import routes_arr as ra

    title = "Secrets of the Silent Witch"
    assert any(q.lower() == "silent witch" for q in ra._jf_queries(title))
    assert len(set(ra._jf_queries(title))) == len(ra._jf_queries(title))
    assert ra._jf_series_match({"series": title}, title)
    assert not ra._jf_series_match({"series": "Some Other Show"}, title)

    calls: list[str] = []
    episode = {"id": "jf-tail", "series": title, "season": 1, "episode": 1, "resume_s": 64.0}

    class FakeJellyfin:
        def __init__(self, url: str, api_key: str, http: Any = None) -> None:  # noqa: ANN401
            pass

        def items(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ANN401
            q = str(kwargs.get("q") or "")
            calls.append(q)
            if q.lower() == "silent witch":
                return {"items": [episode, {"id": "wrong", "series": "A Different Show",
                                             "season": 1, "episode": 1}]}
            return {"items": []}

    monkeypatch.setattr(ra.integrations, "get", lambda kind: {
        "url": "http://jellyfin.test", "api_key": "key"} if kind == "jellyfin" else None)
    monkeypatch.setattr(jf_mod, "Jellyfin", FakeJellyfin)
    assert ra._jf_episode_rows(title) == [episode]
    assert any(q.lower() == "silent witch" for q in calls)
    assert len(calls) <= 4   # bounded retries: a slow Jellyfin still cannot hold the details page


def test_series_lookup_lists_every_episode_not_just_the_name_match(monkeypatch: Any) -> None:  # noqa: ANN401
    """Owner 2026-11-28: E1-E13 were on disk but only E5 had Play/preview."""
    import jellyfin as jf_mod
    import routes_arr as ra

    title = "Secrets of the Silent Witch"
    series_id = "series-1"
    children = [{"id": f"jf-{n}", "name": f"Episode {n}", "series": title, "season": 1, "episode": n,
                 "type": "Episode", "backdrop": f"/v1/jellyfin/image/jf-{n}?type=Backdrop"} for n in range(1, 14)]
    calls: list[dict[str, Any]] = []

    class FakeJellyfin:
        def __init__(self, url: str, api_key: str, http: Any = None) -> None:  # noqa: ANN401
            pass

        def items(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ANN401
            calls.append(kwargs)
            if kwargs.get("parent") == series_id:
                assert kwargs.get("types") == "Episode"
                return {"items": children}
            if kwargs.get("q"):
                return {"items": [{"id": series_id, "name": title, "type": "Series"}]}
            return {"items": []}

    monkeypatch.setattr(ra.integrations, "get", lambda kind: {
        "url": "http://jellyfin.test", "api_key": "key"} if kind == "jellyfin" else None)
    monkeypatch.setattr(jf_mod, "Jellyfin", FakeJellyfin)

    rows = ra._jf_episode_rows(title)
    assert [r["id"] for r in rows] == [f"jf-{n}" for n in range(1, 14)]
    assert len(calls) <= 4, "one series search plus one parent listing, never a per-episode crawl"

    out = {"episodes": [{"season_number": 1, "episode_number": n, "has_file": True} for n in range(1, 14)]}
    ra._attach_jf_episodes(out, rows)
    assert all(e.get("play_id") for e in out["episodes"])
    assert all(e.get("preview", "").startswith("/v1/jellyfin/image/") for e in out["episodes"])


def test_series_without_children_falls_back_to_name_matches(monkeypatch: Any) -> None:  # noqa: ANN401
    import jellyfin as jf_mod
    import routes_arr as ra

    class FakeJellyfin:
        def __init__(self, url: str, api_key: str, http: Any = None) -> None:  # noqa: ANN401
            pass

        def items(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ANN401
            if kwargs.get("parent"):
                return {"items": []}
            if kwargs.get("q"):
                return {"items": [
                    {"id": "series-empty", "name": "Some Show", "type": "Series"},
                    {"id": "jf-match", "name": "Some Show E1", "series": "Some Show", "season": 1, "episode": 1,
                     "type": "Episode"}]}
            return {"items": []}

    monkeypatch.setattr(ra.integrations, "get", lambda kind: {
        "url": "http://jellyfin.test", "api_key": "key"} if kind == "jellyfin" else None)
    monkeypatch.setattr(jf_mod, "Jellyfin", FakeJellyfin)
    assert [r["id"] for r in ra._jf_episode_rows("Some Show")] == ["jf-match"]


def test_offline_jellyfin_returns_no_rows(monkeypatch: Any) -> None:  # noqa: ANN401
    import routes_arr as ra

    monkeypatch.setattr(ra.integrations, "get", lambda kind: None)
    assert ra._jf_episode_rows("Anime") == []
