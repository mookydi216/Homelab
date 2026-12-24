"""API-11: hot-cache trimming uses a maintained LRU index instead of a full parse/sort per copy."""
from __future__ import annotations

import json
from pathlib import Path

import hot_cache as hc


def _seed(root: Path, names: list[str], used: list[float]) -> list[Path]:
    srcs = []
    for name, when in zip(names, used):
        src = root.parent / f"{name}.cbz"
        src.write_bytes(b"x" * 100)
        copy = hc._copy_of(src)
        meta = hc._meta_of(src)
        copy.write_bytes(b"x" * 100)
        meta.write_text(json.dumps({"src": str(src), "size": 100, "mtime": 1,
                                    "at": when, "used": when}), encoding="utf-8")
        srcs.append(src)
    return srcs


def test_trim_reuses_index_and_evicts_oldest(monkeypatch, tmp_path):
    root = tmp_path / "hot"
    root.mkdir()
    monkeypatch.setattr(hc, "ROOT", root)
    srcs = _seed(root, ["a", "b", "c"], [100.0, 200.0, 300.0])
    monkeypatch.setattr(hc, "BUDGET", 10_000)
    monkeypatch.setattr(hc, "_index", {})
    monkeypatch.setattr(hc, "_index_bytes", 0)
    monkeypatch.setattr(hc, "_index_loaded", False)

    calls = []
    real_entries = hc._entries

    def counting_entries():
        calls.append(1)
        return real_entries()

    monkeypatch.setattr(hc, "_entries", counting_entries)
    hc._trim(100)
    assert len(calls) == 1, "the first trim loads the index once"
    hc._trim(100)
    assert len(calls) == 1, "an under-budget trim must not parse every metadata file again"
    assert all(hc._copy_of(s).exists() for s in srcs)

    monkeypatch.setattr(hc, "BUDGET", 250)
    hc._trim(100)
    assert len(calls) == 1, "eviction from the maintained index still needs no full scan"
    assert not hc._copy_of(srcs[0]).exists(), "oldest copy goes first"
    assert not hc._copy_of(srcs[1]).exists()
    assert hc._copy_of(srcs[2]).exists(), "newest copy stays"
    assert hc.status()["files"] == 1
    assert hc.status()["bytes"] == 100
