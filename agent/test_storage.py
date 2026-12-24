"""Tests for storage.py — run: python test_storage.py  (or python -m pytest test_storage.py)."""
from __future__ import annotations

import tempfile
import time
from pathlib import Path

from storage import DriveGuard, Mirror, needs_copy


def _tmp() -> Path:
    return Path(tempfile.mkdtemp())


def test_mirror_copies_new_files():
    src, dst = _tmp(), _tmp()
    (src / "a").mkdir()
    (src / "a" / "one.txt").write_text("hello")
    (src / "two.bin").write_bytes(b"\x00\x01\x02")
    m = Mirror([(str(src), str(dst))])
    assert len(m.plan()) == 2
    r = m.run(verify=True)
    assert r["copied"] == 2 and not r["errors"]
    assert (dst / "a" / "one.txt").read_text() == "hello"
    assert (dst / "two.bin").read_bytes() == b"\x00\x01\x02"
    # second run copies nothing (already mirrored)
    assert m.run()["copied"] == 0


def test_mirror_updates_changed_file():
    src, dst = _tmp(), _tmp()
    f = src / "f.txt"
    f.write_text("v1")
    m = Mirror([(str(src), str(dst))])
    m.run()
    assert (dst / "f.txt").read_text() == "v1"
    time.sleep(1.1)
    f.write_text("v2-longer")
    assert needs_copy(f, dst / "f.txt")
    m.run()
    assert (dst / "f.txt").read_text() == "v2-longer"


def test_mirror_delete_extra_optional():
    src, dst = _tmp(), _tmp()
    (src / "keep.txt").write_text("k")
    (dst / "stale.txt").write_text("old")
    m = Mirror([(str(src), str(dst))])
    m.run(delete_extra=False)
    assert (dst / "stale.txt").exists(), "default must KEEP extra mirror files"
    r = m.run(delete_extra=True)
    assert r["removed"] == 1 and not (dst / "stale.txt").exists()


def test_mirror_survives_a_dead_source():
    src, dst = _tmp(), _tmp()
    (dst / "photo.jpg").write_text("the only copy")
    r = Mirror([(str(src), str(dst)), (str(src / "gone"), str(dst))]).run(delete_extra=True)
    assert r["removed"] == 0 and len(r["errors"]) == 2 and (dst / "photo.jpg").exists()
    # a source that breaks off halfway leaves the old copy and no scraps
    import storage
    (src / "photo.jpg").write_text("new version")
    real = storage.shutil.copy2

    def broken(a, b):
        Path(b).write_text("ne")
        raise OSError("read error")
    storage.shutil.copy2 = broken
    try:
        r = Mirror([(str(src), str(dst))]).run()
    finally:
        storage.shutil.copy2 = real
    assert r["errors"] and [(p.name, p.read_text()) for p in dst.iterdir()] == [("photo.jpg", "the only copy")]


def test_frozen_mount_is_not_a_name_prefix():
    g = DriveGuard()
    g.frozen.add("sda")
    assert g.frozen_mount("/mnt/a/x", {"sda": "/mnt/a"}) and not g.frozen_mount("/mnt/ab/x", {"sda": "/mnt/a"})



def test_guard_flags_failed_smart():
    g = DriveGuard()
    warns = g.evaluate([{"dev": "/dev/sda", "m": "BigDisk", "ok": 0}])
    assert g.is_frozen("/dev/sda")
    assert warns and "SMART" in warns[0]["reason"]


def test_guard_reallocated_and_wear_and_heat():
    g = DriveGuard(reallocated_limit=1, wear_limit=90, temp_limit=60)
    g.evaluate([{"dev": "a", "ok": 1, "rs": 5}])
    assert g.is_frozen("a")
    g2 = DriveGuard()
    g2.evaluate([{"dev": "b", "ok": 1, "wear": 95}])
    assert g2.is_frozen("b")
    g3 = DriveGuard()
    g3.evaluate([{"dev": "c", "ok": 1, "t": 70}])
    assert g3.is_frozen("c")


def test_guard_healthy_not_frozen():
    g = DriveGuard()
    warns = g.evaluate([{"dev": "ok1", "ok": 1, "rs": 0, "wear": 10, "t": 35}])
    assert not warns and not g.frozen


def test_guard_freezes_whole_group_together():
    # the 2TB + 750GB mirror pair must freeze together when either fails
    g = DriveGuard(groups=[["/dev/sdb", "/dev/sdc"]])
    g.evaluate([{"dev": "/dev/sdb", "m": "2TB", "ok": 0}, {"dev": "/dev/sdc", "m": "750GB", "ok": 1}])
    assert g.is_frozen("/dev/sdb") and g.is_frozen("/dev/sdc"), "partner must freeze too"
    assert "partner" in g.reasons["/dev/sdc"]


def test_guard_frozen_mount_and_thaw():
    g = DriveGuard()
    root = _tmp()
    g.evaluate([{"dev": "d1", "ok": 0}])
    g.frozen.add("d1")
    assert g.frozen_mount(root / "sub" / "file", {"d1": str(root)})
    assert not g.frozen_mount("/somewhere/else", {"d1": str(root)})
    g.thaw("d1")
    assert not g.is_frozen("d1")


def test_guard_warns_once_per_drive():
    g = DriveGuard()
    snap = [{"dev": "x", "ok": 0}]
    assert len(g.evaluate(snap)) == 1
    assert len(g.evaluate(snap)) == 0, "already-frozen drive must not warn again every tick"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} storage tests passed")
