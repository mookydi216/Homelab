"""A4 SSD fast lane: opt-in prefetching and the 80 % /fast rule."""
from pathlib import Path

import hot_cache as h


class _Usage:
    def __init__(self, total: int, free: int) -> None:
        self.total, self.free, self.used = total, free, total - free


GB = 1024 ** 3


def test_prefetch_is_off_by_default_and_gated(monkeypatch, tmp_path):
    fast = tmp_path / "fast"
    fast.mkdir()
    monkeypatch.setattr(h, "ROOT", fast / "hot-library")
    monkeypatch.setattr(h, "_queue", [])
    monkeypatch.setattr(h, "_queued", set())
    monkeypatch.setattr(h, "BUDGET", GB)
    monkeypatch.setattr(h, "_run", lambda: None)     # the queue stays as it is
    src = tmp_path / "chapter.cbz"
    src.write_bytes(b"x")
    h.set_prefetch(False)
    h.want(src)
    assert h._queue == []            # off: no new copies
    h.set_prefetch(True)
    h.want(src)
    assert len(h._queue) == 1
    h.set_prefetch(False)


def test_keep_free_never_lets_fast_go_above_80_percent(monkeypatch, tmp_path):
    monkeypatch.setattr(h, "ROOT", tmp_path)
    monkeypatch.setattr(h.shutil, "disk_usage", lambda p: _Usage(100 * GB, 30 * GB))
    assert h._keep_free() == 20 * GB      # 20 % of the volume, not the old fixed 10 GB
    monkeypatch.setattr(h.shutil, "disk_usage", lambda p: _Usage(40 * GB, 30 * GB))
    assert h._keep_free() == h.KEEP_FREE  # small volume: keep the fixed floor instead
