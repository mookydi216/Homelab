"""Targeted tests for DL-12: jitter/backoff in loops and coalesced, scoped book prioritization."""
from __future__ import annotations

import os
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

_TMP = Path(tempfile.mkdtemp(prefix="homelab-dl12-"))
_CFG = _TMP / "config.toml"
_CFG.write_text('name = "TestServer"\ntoken = "testtoken"\n', encoding="utf-8")
os.environ.setdefault("HOMELAB_AGENT_CONFIG", str(_CFG))
os.environ["HOMELAB_FILES_INDEX"] = "0"

import routes_downloads as rd  # noqa: E402
import routes_inbox as ri  # noqa: E402
import torrents as tr  # noqa: E402


class _StopLoop(Exception):
    pass


def _fake_clock(count: int) -> tuple[list[float], SimpleNamespace]:
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) >= count:
            raise _StopLoop

    return sleeps, SimpleNamespace(sleep=sleep)


def test_sorter_loop_backs_off_and_recovers(monkeypatch: Any) -> None:
    sleeps, clock = _fake_clock(5)
    monkeypatch.setattr(rd, "time", clock)
    monkeypatch.setattr(rd, "random", SimpleNamespace(uniform=lambda _a, _b: 1.0))
    monkeypatch.setattr(rd, "sorter", SimpleNamespace(enabled=True))
    results = [OSError("qbit down"), OSError("qbit down"), OSError("qbit down"), {}]

    def run() -> Any:
        out = results.pop(0)
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(rd, "run_now", run)
    try:
        rd._loop()
    except _StopLoop:
        pass
    assert sleeps[0] >= 60, "startup is jittered"
    assert sleeps[1:4] == [rd.EVERY * 2, rd.EVERY * 4, rd.EVERY * 8], "failures back off exponentially"
    assert sleeps[4] == rd.EVERY, "a successful poll resets the delay"


def test_inbox_loop_jitters_and_backs_off(monkeypatch: Any) -> None:
    sleeps, clock = _fake_clock(4)
    monkeypatch.setattr(ri, "time", clock)
    monkeypatch.setattr(ri, "random", SimpleNamespace(uniform=lambda _a, _b: 1.0))
    attempts: list[int] = []

    def check() -> None:
        attempts.append(1)
        if len(attempts) < 3:
            raise OSError("qbit down")

    monkeypatch.setattr(ri, "_check_finished", check)
    try:
        ri._loop()
    except _StopLoop:
        pass
    assert sleeps[0] >= 60
    assert sleeps[1:3] == [240.0, 480.0]
    assert sleeps[3] == 120.0, "recovery returns to the normal 2-minute poll"


def test_books_priority_scopes_the_query_and_coalesces_adds(monkeypatch: Any) -> None:
    q = tr.Qbit("http://127.0.0.1:1", "", "")
    queries: list[dict[str, Any]] = []
    prioritized: list[str] = []

    def fake_torrents(**kwargs: Any) -> list[dict[str, Any]]:
        queries.append(kwargs)
        return [{"hash": "a" * 40, "progress": 0.2}, {"hash": "b" * 40, "progress": 1.0}]

    def fake_call(path: str, form: dict[str, Any] | None = None, **_: Any) -> bytes:
        prioritized.append(str((form or {}).get("hashes", "")))
        return b"Ok."

    monkeypatch.setattr(tr, "time", SimpleNamespace(sleep=lambda _s: None))
    q.torrents = fake_torrents  # type: ignore[assignment]
    q.call = fake_call  # type: ignore[assignment]
    q._books_first()
    assert queries == [{"category": "books", "sort": "added_on", "reverse": True, "limit": 10}]
    assert prioritized == ["a" * 40], "only the unfinished new book is prioritized"

    made: list[Any] = []

    class FakeThread:
        def __init__(self, target: Any, **_: Any) -> None:
            self.target = target
            made.append(self)

        def start(self) -> None:
            pass

    monkeypatch.setattr(tr, "threading", SimpleNamespace(Thread=FakeThread))
    q._schedule_books_first()
    q._schedule_books_first()
    assert len(made) == 1, "a burst of book adds shares one priority pass"
    made[0].target()
    assert q._priority_pending is False


def test_a_restarted_qbittorrent_does_not_make_old_downloads_new(monkeypatch: Any, tmp_path: Any) -> None:
    import jobs_done
    said: list[str] = []
    monkeypatch.setattr(jobs_done, "done", lambda _id, text, *a, **k: said.append(text))
    monkeypatch.setattr(ri, "STATE", tmp_path / "inbox.json")
    monkeypatch.setattr(ri, "_st", {"done": {"old": 1.0}, "ready": {}})
    rows = [{"hash": "old", "name": "Old film", "done": True, "size": 3 * 1024**3}]
    monkeypatch.setattr(ri, "_torrents", lambda: rows)
    ri._check_finished()
    monkeypatch.setattr(ri, "_torrents", lambda: [])     # just started: its list is still empty
    ri._check_finished()
    monkeypatch.setattr(ri, "_torrents", lambda: [*rows, {"hash": "new", "name": "New film", "done": True, "size": 3 * 1024**3}])
    ri._check_finished()
    assert said == ["Download finished: New film"] and list(ri._st["ready"]) == ["new"]
