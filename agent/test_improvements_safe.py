"""Targeted tests for the safe review fixes (API/DL/MEDIA/MI items).

Run with the agent's venv python: python -m pytest -q agent/test_improvements_safe.py
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

_TMP = Path(tempfile.mkdtemp(prefix="homelab-safe-tests-"))
_TMP.joinpath("config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n', encoding="utf-8")
os.environ.setdefault("HOMELAB_AGENT_CONFIG", str(_TMP / "config.toml"))
os.environ.setdefault("HOMELAB_ACCESS", str(_TMP / "access.json"))
os.environ.setdefault("HOMELAB_SECURITY", str(_TMP / "security.json"))
os.environ.setdefault("HOMELAB_PROFILES", str(_TMP / "profiles.json"))
os.environ.setdefault("HOMELAB_CLOUD", str(_TMP / "cloud"))
os.environ.setdefault("HOMELAB_FILES_INDEX", "0")   # no background inbox/sorter loops in tests


# --------------------------------------------------------------------------- API-03 / API-OBS-01
def test_api03_overview_single_flight_and_scoped_timing():
    import routes_status as rs

    calls: list[int] = []

    def slow_overview() -> dict[str, object]:
        calls.append(1)
        time.sleep(0.05)
        return {"built": True}

    old_overview, old_ov, old_timing = rs.overview, rs._OV, dict(rs._OV_TIMING)
    rs.overview = slow_overview
    rs._OV = ((-99, -99), 0.0, {})
    async def concurrent() -> list[dict[str, object]]:
        return await asyncio.gather(*(rs._overview_shared() for _ in range(6)))

    try:
        results = asyncio.run(concurrent())
        assert len(calls) == 1, "concurrent /v1/sync callers share one overview build"
        assert all(r == {"built": True} for r in results)
        assert rs._OV_TIMING["build_ms"] >= 40, "build time is recorded separately from the long-poll wait"
    finally:
        rs.overview = old_overview
        rs._OV = old_ov
        rs._OV_TIMING.update(old_timing)


# --------------------------------------------------------------------------- API-06
def test_api06_for_you_cache_is_bounded_and_sims_expire():
    import routes_foryou as rf

    old_cache, old_max = rf._CACHE.copy(), rf.CACHE_MAX
    try:
        rf._CACHE.clear()
        rf.CACHE_MAX = 3
        for i in range(10):
            rf._cache_put(f"sim:movies:title{i}", [{"key": i}])
        assert len(rf._CACHE) == 3, "unbounded sim keys are capped"
        assert "sim:movies:title0" not in rf._CACHE and "sim:movies:title9" in rf._CACHE, "oldest entries are evicted"
        rf._CACHE["sim:tv:stale"] = (time.time() - rf.CACHE_TTL - 1, [{"key": "stale"}])
        assert rf._cache_get("sim:tv:stale") is None and "sim:tv:stale" not in rf._CACHE, "expired sims are swept"
    finally:
        rf._CACHE.clear()
        rf._CACHE.update(old_cache)
        rf.CACHE_MAX = old_max


def test_foryou_stale_list_answers_now_and_refreshes_once(monkeypatch: Any) -> None:  # noqa: ANN401
    """Owner report 2026-11-27: slow suggestion pages looked like a lost phone connection."""
    import routes_foryou as rf

    old_cache, old_refreshing = rf._CACHE.copy(), set(rf._REFRESHING)
    started, finished = threading.Event(), threading.Event()

    def slow() -> list[dict[str, int]]:
        started.set()
        time.sleep(0.08)
        finished.set()
        return [{"key": 2}]

    rf._CACHE.clear()
    rf._REFRESHING.clear()
    rf._CACHE["movies"] = (time.time() - rf.CACHE_TTL - 1, [{"key": 1}])
    monkeypatch.setattr(rf, "_movies", slow)
    try:
        began = time.monotonic()
        out = asyncio.run(rf.foryou("movies"))
        assert time.monotonic() - began < 0.06, "stale rows are not held behind a public API call"
        assert out == {"items": [{"key": 1}], "refreshing": True}
        assert started.wait(1) and finished.wait(2), "one background refresh actually runs"
        assert rf._CACHE["movies"][1] == [{"key": 2}], "the fresh list replaces the stale one"
    finally:
        finished.wait(2)
        rf._CACHE.clear()
        rf._CACHE.update(old_cache)
        rf._REFRESHING.clear()
        rf._REFRESHING.update(old_refreshing)


def test_api06_popular_anime_append_is_bounded():
    import routes_arr as ra

    old = ra.POPULAR_CACHE.copy()
    try:
        ra.POPULAR_CACHE.clear()
        ra.popular_merge("anime", [{"key": i} for i in range(250)])
        assert len(ra.POPULAR_CACHE["anime"][1]) == 200, "popular-add rows cannot grow forever"
    finally:
        ra.POPULAR_CACHE.clear()
        ra.POPULAR_CACHE.update(old)


# --------------------------------------------------------------------------- API-11
def test_api11_hot_cache_stats_are_thread_safe():
    import hot_cache as hc

    old = dict(hc._stats)
    try:
        hc._stats.update(copied=0, dropped=0, hits=0)
        workers = [threading.Thread(target=lambda: [hc._bump("hits") for _ in range(500)]) for _ in range(8)]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        assert hc.status()["hits"] == 4000, "concurrent readers cannot lose hot-cache stats"
    finally:
        hc._stats.clear()
        hc._stats.update(old)


# --------------------------------------------------------------------------- API-BUG-02
def test_api_bug02_chat_save_keeps_newer_snapshot_under_concurrency():
    import aichats

    old_base = aichats.BASE
    aichats.BASE = _TMP / "aichats-bug02"
    try:
        for i in range(20):
            cid = f"chat-{i}"
            gate = threading.Barrier(3)
            bodies = ({"id": cid, "at": 1000, "title": "stale"}, {"id": cid, "at": 2000, "title": "fresh"})

            def save(body: dict[str, object]) -> None:
                gate.wait()
                aichats.save_chat("owner", body)  # type: ignore[arg-type]

            threads = [threading.Thread(target=save, args=(body,)) for body in bodies]
            for t in threads:
                t.start()
            gate.wait()
            for t in threads:
                t.join()
            saved = json.loads((aichats.BASE / "owner" / f"{cid}.json").read_text(encoding="utf-8"))
            assert saved["title"] == "fresh", "an older concurrent save cannot win the timestamp race"
            assert saved["at"] == 2000
    finally:
        aichats.BASE = old_base


# --------------------------------------------------------------------------- INC-01 / INC-05 / MEDIA-11
def test_media11_unknown_audiobook_id_retries_per_id_and_invalidation_finds_new_files():
    import media_library as ml

    root = _TMP / "books-media11"
    root.mkdir(parents=True, exist_ok=True)
    lib = ml.Library(dirs={"books": [str(root)]})
    aid = ml.Library.make_id(root, "fresh.m4b")
    assert lib.find_audiobook(aid) is None   # prime the path cache and the negative entry

    calls: list[int] = []
    original = lib.audiobooks

    def counted(force: bool = False) -> list[dict[str, object]]:
        calls.append(int(force))
        return original(force)  # type: ignore[return-value]

    lib.audiobooks = counted  # type: ignore[method-assign]
    try:
        calls.clear()
        assert lib.find_audiobook("0" * 16) is None
        assert lib.find_audiobook("0" * 16) is None
        assert calls.count(1) == 1, "one bogus id gets one forced rescan, then a short per-id negative cache"
        calls.clear()
        (root / "fresh.m4b").write_bytes(b"audio")
        lib.invalidate("audiobooks")   # what a successful upload/download endpoint now does
        assert lib.find_audiobook(aid) == (root / "fresh.m4b").resolve()
    finally:
        lib.audiobooks = original  # type: ignore[method-assign]


def test_inc05_audio_owner_map_is_cached_by_scan_generation():
    import routes_library as rl

    old_owners, old_version, old_now = rl._OWNERS, rl.library.scan_version, rl._audio_owners_now
    version = [7]
    calls: list[int] = []
    try:
        rl.library.scan_version = lambda kind: version[0]  # type: ignore[method-assign]
        rl._audio_owners_now = lambda: calls.append(1) or {}  # type: ignore[assignment]
        rl._OWNERS = (-1, {})
        rl._audio_owners()
        rl._audio_owners()
        assert len(calls) == 1, "the same scan generation must not recompute owners on every request"
        version[0] = 8
        rl._audio_owners()
        assert len(calls) == 2, "a new scan generation invalidates the owner map"
    finally:
        rl._OWNERS = old_owners
        rl.library.scan_version = old_version  # type: ignore[method-assign]
        rl._audio_owners_now = old_now  # type: ignore[assignment]


# --------------------------------------------------------------------------- API-10
def test_api10_manga_disk_and_shelf_are_cached_then_invalidated():
    import manga

    root = _TMP / "manga-api10"
    series = root / "Series"
    series.mkdir(parents=True, exist_ok=True)
    (series / "Ch 1.cbz").write_bytes(b"cbz")
    old_settings, old_iid = manga.settings, manga._library_iid
    old_shelf, old_disk = manga._SHELF_CACHE, manga._DISK_CACHE.copy()
    old_now = manga._downloaded_now
    calls: list[str] = []
    shelf_builds: list[int] = []

    def counted_iid(rel: str, root: Path | None = None) -> str:
        calls.append(rel)
        return old_iid(rel, root)

    def counted_now() -> dict[str, object]:
        shelf_builds.append(1)
        return old_now()  # type: ignore[return-value]

    try:
        manga.settings = lambda: {"directory": str(root)}  # type: ignore[assignment]
        manga._library_iid = counted_iid  # type: ignore[assignment]
        manga._downloaded_now = counted_now  # type: ignore[assignment]
        manga._SHELF_CACHE = (0.0, {})
        manga._DISK_CACHE.clear()

        assert len(manga.disk_chapters("Series")) == 1
        assert len(manga.disk_chapters("Series")) == 1
        assert len(calls) == 1, "the same folder is not restatted on every chapter lookup"
        (series / "Ch 2.cbz").write_bytes(b"cbz")
        assert len(manga.disk_chapters("Series")) == 2
        assert len(calls) == 3, "a changed folder mtime invalidates the per-folder cache"

        shelf_builds.clear()
        first = manga.downloaded()
        assert len(shelf_builds) == 1, "the shelf is built once"
        manga.downloaded()
        manga.downloaded()
        assert len(shelf_builds) == 1, "a second shelf open uses the 30 s cache"
        assert manga.downloaded() == first
        manga.invalidate_shelf_cache()
        manga.downloaded()
        assert len(shelf_builds) == 2, "a download/remove invalidates the shelf cache"
    finally:
        manga.settings = old_settings  # type: ignore[assignment]
        manga._library_iid = old_iid  # type: ignore[assignment]
        manga._downloaded_now = old_now  # type: ignore[assignment]
        manga._SHELF_CACHE = old_shelf
        manga._DISK_CACHE.clear()
        manga._DISK_CACHE.update(old_disk)


# --------------------------------------------------------------------------- DL-10
def test_dl10_popular_single_flight():
    import routes_arr as ra

    old_fn, old_hit = ra._popular_movie_rows, ra.POPULAR_CACHE.get("movies")
    calls: list[int] = []

    def slow_rows() -> list[dict[str, object]]:
        calls.append(1)
        time.sleep(0.05)
        return [{"key": 1, "title": "One"}]

    async def concurrent() -> list[dict[str, object]]:
        return await asyncio.gather(*(ra.arr_popular("movies") for _ in range(4)))

    try:
        ra._popular_movie_rows = slow_rows  # type: ignore[assignment]
        ra.POPULAR_CACHE.pop("movies", None)
        results = asyncio.run(concurrent())
        assert len(calls) == 1, "concurrent Popular opens share one upstream refresh"
        assert all(r == {"items": [{"key": 1, "title": "One"}]} for r in results)
    finally:
        ra._popular_movie_rows = old_fn  # type: ignore[assignment]
        ra.POPULAR_CACHE.pop("movies", None)
        if old_hit is not None:
            ra.POPULAR_CACHE["movies"] = old_hit


# --------------------------------------------------------------------------- DL-01
def test_dl01_inbox_fans_out_and_keeps_partial_errors():
    import routes_inbox as ri

    old_t, old_a, old_cache = ri._torrents, ri._arr, ri._GATHER_CACHE
    order: list[float] = []

    def slow_torrents() -> list[dict[str, object]]:
        time.sleep(0.12)
        order.append(time.monotonic())
        return [{"hash": "abc", "name": "One", "done": True, "added_on": 10}]

    def slow_arr(name: str) -> list[dict[str, object]]:
        time.sleep(0.12)
        order.append(time.monotonic())
        if name == "sonarr":
            raise RuntimeError("down")
        return [{"id": 1, "title": name}]

    try:
        ri._torrents = slow_torrents  # type: ignore[assignment]
        ri._arr = slow_arr  # type: ignore[assignment]
        ri._GATHER_CACHE = (0.0, {})
        t0 = time.monotonic()
        out = asyncio.run(ri.gather_async())
        assert time.monotonic() - t0 < 0.30, "the four sources are polled together, not one after another"
        assert len(order) == 4 and max(order) - min(order) < 0.10
        assert out["errors"] == {"sonarr": "down"}, "one failed integration still returns the other three"
        assert len(out["items"]) == 3 and {i["src"] for i in out["items"]} == {"torrent", "radarr", "lidarr"}
    finally:
        ri._torrents = old_t  # type: ignore[assignment]
        ri._arr = old_a  # type: ignore[assignment]
        ri._GATHER_CACHE = old_cache


# --------------------------------------------------------------------------- DL-02
def test_dl02_qbit_login_is_single_flight_per_generation():
    import urllib.error

    import torrents as tr

    q = tr.Qbit("http://qbit.invalid", "admin", "pw")
    logins: list[int] = []
    expired = [False]
    guard = threading.Lock()

    def fake_send(path: str, form: Any = None, body: Any = None, ctype: str = "") -> bytes:  # noqa: ANN401
        if path == "/auth/login":
            with guard:
                logins.append(1)
                expired[0] = False   # the fresh cookie is accepted again
            time.sleep(0.02)   # make the original login race realistic
            return b"Ok."
        if expired[0]:
            raise urllib.error.HTTPError(path, 403, "session expired", None, None)
        return b"5.0"

    q._send = fake_send  # type: ignore[method-assign]

    def burst() -> list[str]:
        barrier = threading.Barrier(8)
        out: list[str] = []

        def one() -> None:
            barrier.wait()
            out.append(q.version())

        threads = [threading.Thread(target=one) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        assert not any(t.is_alive() for t in threads), "no caller is left waiting on a session lock"
        return out

    assert burst() == ["5.0"] * 8
    assert len(logins) == 1, "eight cold callers share one sign-in"

    expired[0] = True   # qBittorrent restarted: every cookie is now refused
    assert burst() == ["5.0"] * 8
    assert len(logins) == 2, "eight 403s share one re-login for that generation"
