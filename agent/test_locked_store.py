"""2026-12-06: the locked place - encrypted at rest, per-device unlock, seekable reads for video."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

import locked_store as ls


def store(tmp_path: Path) -> ls.LockedStore:
    return ls.LockedStore(tmp_path / "Private", idle_s=60, rounds=1000)


def test_setup_unlock_and_wrong_password(tmp_path: Path) -> None:
    s = store(tmp_path)
    with pytest.raises(ls.LockedError):
        s.setup("short", "dev1")
    s.setup("correct horse", "dev1")
    assert s.unlocked("dev1") and not s.unlocked("dev2")
    s.lock()
    assert not s.unlocked("dev1")
    assert not s.unlock("wrong password", "dev1")
    assert s.unlock("correct horse", "dev1")
    meta = (tmp_path / "Private" / "meta.json").read_text()
    assert "correct horse" not in meta


def test_files_are_encrypted_on_disk_and_read_from_any_offset(tmp_path: Path) -> None:
    s = store(tmp_path)
    s.setup("correct horse", "dev1")
    plain = os.urandom(300_001) + b"SECRET-MARKER"
    src = tmp_path / "Downloads" / "clip.mp4"
    src.parent.mkdir()
    src.write_bytes(plain)
    row = s.add_file("dev1", src)
    assert not src.exists() and row["kind"] == "video" and row["size"] == len(plain)
    blob = (tmp_path / "Private" / "data" / (row["id"] + ".bin")).read_bytes()
    assert b"SECRET-MARKER" not in blob and b"clip.mp4" not in (tmp_path / "Private" / "index.bin").read_bytes()
    for off, n in ((0, 10), (17, 100), (299_999, 50), (len(plain) - 5, 100)):
        data, total = s.read("dev1", row["id"], off, n)
        assert total == len(plain) and data == plain[off:off + n]
    with pytest.raises(ls.LockedError):
        s.read("dev2", row["id"], 0, 10)          # another device has not unlocked
    assert [r["name"] for r in s.list("dev1")] == ["clip.mp4"]
    s.remove("dev1", row["id"])
    assert s.list("dev1") == [] and list((tmp_path / "Private" / ".trash").iterdir())


def test_idle_timeout_forgets_the_key(tmp_path: Path) -> None:
    s = ls.LockedStore(tmp_path / "P", idle_s=0, rounds=1000)
    s.setup("correct horse", "dev1")
    import time
    time.sleep(0.01)
    assert not s.unlocked("dev1") and s._key is None
