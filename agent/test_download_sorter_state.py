"""Targeted tests for DL-05: locked sorter state, retries and the manual-sort lock."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

_TMP = Path(tempfile.mkdtemp(prefix="homelab-sorter-state-"))
_CFG = _TMP / "config.toml"
_CFG.write_text('name = "TestServer"\ntoken = "testtoken"\n', encoding="utf-8")
os.environ.setdefault("HOMELAB_AGENT_CONFIG", str(_CFG))
os.environ["HOMELAB_FILES_INDEX"] = "0"

import download_sorter as ds  # noqa: E402


def _sorter(tmp_path: Path) -> ds.Sorter:
    dl = tmp_path / "dl"
    dl.mkdir(exist_ok=True)
    lib = {"movie": tmp_path / "Movies", "music": tmp_path / "Music", "book": tmp_path / "Books",
           "series": tmp_path / "TV"}
    return ds.Sorter(tmp_path / "state.json", lambda: lib, {"/downloads": str(dl)})


def test_unsure_record_is_retried_after_backoff_and_can_be_forgotten(tmp_path: Path) -> None:
    s = _sorter(tmp_path)
    h = "1" * 40
    t = {"hash": h, "name": "No clear name", "save_path": "/downloads", "category": "", "done": True}
    rec = s.handle(t, ["mystery.bin"])

    assert rec["state"] == "unsure" and rec["attempts"] == 1
    assert s.seen(h) is True, "a fresh failure is not retried in a hot loop"
    s.data["items"][h]["next_try"] = time.time() - 1
    assert s.seen(h) is False, "after the backoff the same download is eligible again"

    s.forget(h)
    assert s.seen(h) is False and h not in s.items()


def test_concurrent_auto_and_manual_updates_leave_a_complete_state_file(tmp_path: Path) -> None:
    s = _sorter(tmp_path)
    hashes = [f"{i:040x}" for i in range(1, 13)]

    def worker(i: int) -> None:
        if i % 2:
            s.set_enabled(i % 3 != 0)
        else:
            h = hashes[i]
            s.handle({"hash": h, "name": f"Imported {i}", "save_path": "/downloads",
                      "category": "radarr", "done": True}, [])

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not any(t.is_alive() for t in threads)

    saved = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert set(saved["items"]) == set(hashes[::2]), "no concurrent write lost another record"
    assert isinstance(saved["enabled"], bool)
    assert len(s.items()) == len(saved["items"])


def test_manual_sort_takes_the_route_busy_lock() -> None:
    import routes_downloads as rd

    h = "a" * 40
    held: list[bool] = []

    class FakeBusy:
        def __enter__(self) -> None:
            held.append(True)

        def __exit__(self, *args: Any) -> None:  # noqa: ANN401
            held.append(False)

    class FakeQ:
        def torrents(self) -> list[dict[str, Any]]:
            return [{"hash": h, "name": "A film (2020)"}]

        def files(self, _: str) -> list[dict[str, str]]:
            return [{"name": "a.mkv"}]

    class FakeSorter:
        def handle(self, _t: dict[str, Any], _names: list[str], _kind: str,
                   _over: dict[str, Any]) -> dict[str, str]:
            assert held[-1] is True, "the manual sort must hold _busy while writing sorter state"
            return {"hash": h, "state": "unsure"}

    old = (rd._busy, rd._qbit, rd.sorter)
    try:
        rd._busy = FakeBusy()  # type: ignore[assignment]
        rd._qbit = lambda: FakeQ()  # type: ignore[assignment]
        rd.sorter = FakeSorter()  # type: ignore[assignment]
        out = asyncio.run(rd.downloads_sort(h, {"kind": "movie"}))
        assert out["state"] == "unsure" and held == [True, False]
    finally:
        rd._busy, rd._qbit, rd.sorter = old
