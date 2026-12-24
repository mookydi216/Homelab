"""Targeted tests for the restart-safe periodic manga catch-up (owner request 2026-11-27)."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="homelab-manga-catchup-"))
_CFG = _TMP / "config.toml"
_CFG.write_text('name = "TestServer"\ntoken = "testtoken"\n', encoding="utf-8")
os.environ.setdefault("HOMELAB_AGENT_CONFIG", str(_CFG))
os.environ.setdefault("HOMELAB_FILES_INDEX", "0")   # no background manga loop during collection
os.environ["HOMELAB_FILES_INDEX"] = "0"

import manga  # noqa: E402


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Path:
    state = _TMP / f"manga-{time.time_ns()}.json"
    monkeypatch.setattr(manga, "STATE", state)
    monkeypatch.setattr(manga, "_st", {"following": {}, "recent": {}, "last_check": 0.0,
                                       "last_error": "", "catchup": manga._catchup_default()})
    monkeypatch.setattr(manga, "_catchup_thread", None)
    monkeypatch.setattr(manga, "settings", lambda: {"enabled": True, "directory": str(_TMP / "Manga")})
    monkeypatch.setattr(manga, "disk_chapters", lambda title: [])
    monkeypatch.setattr(manga, "_rescan", lambda: None)
    monkeypatch.setattr(manga, "_low_disk", lambda: False)
    monkeypatch.setattr(manga, "learn_names", lambda: 0)                          # both ask real sites
    monkeypatch.setattr(manga.manga_sources, "search_sites", lambda q, n=8: [])
    monkeypatch.setitem(manga._catchup_fail_row, "n", 0)
    return state


def _follow(mid: str, title: str, added: float = 1.0) -> None:
    manga._st["following"][mid] = {"title": title, "added": added, "chapters": [], "files": {}}


def _rows(mid: str, count: int) -> list[dict[str, Any]]:
    return [{"id": f"{mid}-c{i}", "chapter": str(i), "title": f"Ch {i}"} for i in range(1, count + 1)]


def test_cold_chapter_feed_does_not_hold_the_phone(monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner report 2026-11-27: opening a chapter timed out while MangaDex was slow."""
    key = ("00000000-0000-0000-0000-000000000001", "en", 0, 0)
    old_cache, old_refreshing = dict(manga._FEED_CACHE), set(manga._FEED_REFRESHING)
    started, finished = threading.Event(), threading.Event()

    def slow_fetch(k: Any, mid: str, lang: str, want: int, offset: int) -> list[dict[str, Any]]:  # noqa: ANN401, ARG001
        started.set()
        time.sleep(0.08)
        manga._FEED_CACHE[k] = (time.monotonic(), [{"id": "fresh"}])
        finished.set()
        return [{"id": "fresh"}]

    monkeypatch.setattr(manga, "_feed_fetch", slow_fetch)
    manga._FEED_CACHE.clear()
    manga._FEED_REFRESHING.clear()
    try:
        began = time.monotonic()
        rows = manga._feed_rows(key[0], key[1], 0, 0, background_if_cold=True)
        assert rows == [], "a cold feed answers with saved chapters, without waiting for MangaDex"
        assert time.monotonic() - began < 0.06
        assert started.wait(1) and finished.wait(2), "the online list is fetched in the background"
        assert manga._FEED_CACHE[key][1] == [{"id": "fresh"}], "the next open has a fresh list"
    finally:
        finished.wait(2)
        manga._FEED_CACHE.clear()
        manga._FEED_CACHE.update(old_cache)
        manga._FEED_REFRESHING.clear()
        manga._FEED_REFRESHING.update(old_refreshing)


def _fake_download(calls: list[tuple[str, str]]) -> Any:  # noqa: ANN401
    def download(mid: str, chapter: dict[str, Any], rescan: bool = True) -> dict[str, str]:
        cid = str(chapter.get("id") or "")
        calls.append((mid, cid))
        manga._st["following"].setdefault(mid, {"chapters": []}).setdefault("chapters", []).append(cid)
        return {"name": f"{cid}.cbz", "iid": cid}
    return download


def test_catchup_fetches_every_chapter_of_every_series(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _follow("a", "Old series")
    _follow("b", "Older series", added=0.5)
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(manga, "chapters", lambda mid, limit=0, offset=0: _rows(mid, 25 if mid == "a" else 30))
    monkeypatch.setattr(manga, "download", _fake_download(calls))

    manga._catchup_work()

    assert len(calls) == 55, "chapters older than the latest 20 are fetched too"
    assert {mid for mid, _ in calls} == {"a", "b"}
    state = manga.catchup_status()
    assert state["done"] is True and set(state["completed"]) == {"a", "b"}
    assert state["pending"] == [] and state["next"] == [] and state["low_disk"] == ""
    assert manga._st["recent"] == {}, "catch-up never advertises a volume on the New shelf"


def test_catchup_resumes_after_restart_without_redoing_completed_series(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _follow("a", "Done series")
    _follow("b", "Retry series")
    calls: list[tuple[str, str]] = []
    down = [True]

    def chapters(mid: str, limit: int = 0, offset: int = 0) -> list[dict[str, Any]]:
        if mid == "b" and down[0]:
            raise OSError("source down")
        return _rows(mid, 5)

    monkeypatch.setattr(manga, "chapters", chapters)
    monkeypatch.setattr(manga, "download", _fake_download(calls))
    manga._catchup_work()

    stopped = manga.catchup_status()
    assert stopped["completed"] == ["a"] and stopped["pending"] == ["b"]
    assert stopped["next_at"] > time.time(), "an outage backs off instead of spinning"

    manga._st = json.loads(env.read_text(encoding="utf-8"))  # simulate the agent restarting
    manga._st["catchup"]["next_at"] = 0.0                    # ... after the backoff window has elapsed
    down[0] = False
    calls.clear()
    manga._catchup_work()

    assert len(calls) == 5 and all(mid == "b" for mid, _ in calls), "only the unfinished series is retried"
    assert manga.catchup_status()["done"] is True


def test_catchup_low_disk_stop_is_saved_and_resumed(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _follow("a", "First series")
    _follow("b", "Second series")
    calls: list[tuple[str, str]] = []
    resumed = [False]
    monkeypatch.setattr(manga, "chapters", lambda mid, limit=0, offset=0: _rows(mid, 4))
    monkeypatch.setattr(manga, "download", _fake_download(calls))

    def low_disk() -> bool:
        state = manga.catchup_status()
        return not resumed[0] and state["current"] == "" and state["pending"] == ["b"]

    monkeypatch.setattr(manga, "_low_disk", low_disk)
    monkeypatch.setattr(manga, "_check_workers", lambda: 1)   # 2026-12-22: series are looked at together now; one at a time here
    manga._catchup_work()

    stopped = manga.catchup_status()
    assert stopped["low_disk"] and stopped["pending"] == ["b"] and stopped["completed"] == ["a"]
    assert stopped["next_at"] > time.time()

    manga._st = json.loads(env.read_text(encoding="utf-8"))
    manga._st["catchup"]["next_at"] = 0.0
    resumed[0] = True
    monkeypatch.setattr(manga, "_low_disk", lambda: False)
    calls.clear()
    manga._catchup_work()

    assert len(calls) == 4 and all(mid == "b" for mid, _ in calls)
    assert manga.catchup_status()["done"] is True and manga.catchup_status()["low_disk"] == ""


def test_catchup_source_error_backs_off_without_spinning(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _follow("a", "Offline series")
    calls: list[tuple[str, str]] = []

    def chapters(mid: str, limit: int = 0, offset: int = 0) -> list[dict[str, Any]]:
        raise OSError("source down")

    monkeypatch.setattr(manga, "chapters", chapters)
    monkeypatch.setattr(manga, "download", _fake_download(calls))
    manga._catchup_work()

    state = manga.catchup_status()
    assert state["pending"] == ["a"] and state["failures"].get("a") == 3, "three failures in a row pause the pass"
    assert state["next_at"] > time.time() and state["last_error"] == "source down"
    assert calls == [], "no download is attempted when the feed itself failed"

    assert manga.start_catchup("test")["worker"] is False, "a backoff window must not spawn another worker"
    assert manga._catchup_thread is None


def test_safe_names_are_single_filesystem_components() -> None:
    for raw in ("Hello/Goodbye", "Hello\\Goodbye", "  ../Escape  ", "A: B?"):
        safe = manga._safe(raw)
        assert "/" not in safe and "\\" not in safe and ".." not in safe, (raw, safe)
        assert safe.strip() == safe and safe


def test_chapter_title_with_slash_writes_one_cbz(monkeypatch: pytest.MonkeyPatch) -> None:
    dest = _TMP / f"slash-{time.time_ns()}"
    monkeypatch.setattr(manga, "_fetch_bytes", lambda url: b"\xff\xd8\xff" + b"x" * 70_000)
    name = manga._make_cbz("Series", {"chapter": "39", "title": "Hello/Goodbye"}, ["https://pages.test/1"], dest)
    assert (dest / name).is_file(), "the slash must not turn the chapter into a missing subfolder"
    assert list(dest.glob("*.part")) == []


def test_manual_all_check_runs_full_catchup_not_latest_twenty(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _follow("a", "Old series")
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(manga, "chapters", lambda mid, limit=0, offset=0: _rows(mid, 25))
    monkeypatch.setattr(manga, "download", _fake_download(calls))

    def forbidden(scope: str = "") -> dict[str, int]:
        raise AssertionError("Check now for all series must use the full catch-up, not check_new()")

    monkeypatch.setattr(manga, "check_new", forbidden)
    job = manga.start_check("")       # exactly what POST /v1/manga/check calls
    deadline = time.time() + 15
    while time.time() < deadline:
        status = manga.check_status(str(job["job"]))
        if status and status.get("done"):
            break
        time.sleep(0.05)
    assert status and status["done"] and status["error"] == "", status
    assert status["checked"] == 1 and status["new"] == 25
    assert len(calls) == 25, "chapters 1..25 are fetched; the old check only saw the latest 20"
