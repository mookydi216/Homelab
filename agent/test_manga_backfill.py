"""Bounded all-series manga backfill (owner 2026-11-26: "make downloads faster by multitasking").

Run: /home/user/.venvs/homelab-agent/bin/python -m pytest -q test_manga_backfill.py
"""

from __future__ import annotations

import os
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("HOMELAB_FILES_INDEX", "0")

import manga  # noqa: E402


def test_backfill_fans_out_but_stays_bounded(monkeypatch) -> None:  # noqa: ANN001
    ids = [f"series-{i}" for i in range(5)]
    monkeypatch.setattr(manga, "STATE", Path(tempfile.mkdtemp()) / "manga.json")
    monkeypatch.setattr(manga, "_st", {"following": {i: {"title": f"Series {i}"} for i in ids},
                                       "recent": {}, "last_check": 0, "last_error": ""})
    monkeypatch.setattr(manga, "_dl_progress", {})
    monkeypatch.setattr(manga, "_backfill", {"running": False, "series": 0, "done": 0,
                                              "current": "", "stopped": "", "started": 0.0})
    monkeypatch.setattr(manga, "_low_disk", lambda: False)

    lock = threading.Lock()
    active = 0
    peak = 0
    seen: list[str] = []

    def fake_download(mid: str) -> None:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            seen.append(mid)
        time.sleep(0.05)
        with lock:
            active -= 1

    monkeypatch.setattr(manga, "_download_all", fake_download)

    first = manga.start_backfill_all()
    assert first["running"] is True and first["series"] == len(ids)
    # A second tap while the sweep is live must not start a second pool.
    assert manga.start_backfill_all()["running"] is True

    end = time.time() + 10
    while manga.backfill_status()["running"] and time.time() < end:
        time.sleep(0.01)
    status = manga.backfill_status()
    assert status["running"] is False
    assert status["done"] == len(ids)
    assert sorted(seen) == sorted(ids)
    assert peak <= manga._dl_series()
    assert peak > 1, "the all-series sweep must actually overlap series"


def test_backfill_stops_before_starting_when_disk_is_low(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(manga, "STATE", Path(tempfile.mkdtemp()) / "manga.json")
    monkeypatch.setattr(manga, "_st", {"following": {"one": {"title": "One"}},
                                       "recent": {}, "last_check": 0, "last_error": ""})
    monkeypatch.setattr(manga, "_dl_progress", {})
    monkeypatch.setattr(manga, "_backfill", {"running": False, "series": 0, "done": 0,
                                              "current": "", "stopped": "", "started": 0.0})
    monkeypatch.setattr(manga, "_low_disk", lambda: True)
    called: list[str] = []
    monkeypatch.setattr(manga, "_download_all", lambda mid: called.append(mid))

    manga.start_backfill_all()
    end = time.time() + 5
    while manga.backfill_status()["running"] and time.time() < end:
        time.sleep(0.01)
    status = manga.backfill_status()
    assert status["running"] is False and status["done"] == 0
    assert status["stopped"]
    assert called == []
