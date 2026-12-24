"""Regression test for the shared `.tmp` race that broke book-state saves.

Two phone writes used to open the same `state.tmp`; the first `os.replace()` removed it while the
second was still writing, so every later save failed with FileNotFoundError. Writes now use unique
temp files plus a per-destination lock.
"""
from __future__ import annotations

import json
import threading

import jsonfile


def test_concurrent_writes_do_not_race(tmp_path):
    path = tmp_path / "state.json"
    errors: list[str] = []

    def writer(writer_id: int) -> None:
        try:
            for n in range(30):
                jsonfile.write(path, json.dumps({"writer": writer_id, "n": n}))
                assert jsonfile.load(path) is not None
        except BaseException as exc:  # pragma: no cover - failure is the point of the test
            errors.append(repr(exc))

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert isinstance(jsonfile.load(path), dict)
    assert not list(tmp_path.glob("*.tmp"))
