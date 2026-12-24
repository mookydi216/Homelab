"""Tests for the third batch of TestMode-only improvements. Run: python test_improvements_batch3.py"""
from __future__ import annotations

import tempfile
import time
import types
from pathlib import Path

import converter
import download_sorter
import file_manager as fm
import humans
import media_library
import quick_notes
import reminders
import system_health
import tunnel_guard
import vm


def test_humans_sizes():
    assert humans.size(0) == "0 B" and humans.size(-5) == "0 B" and humans.size("x") == "0 B"
    assert humans.size(840) == "840 B"
    assert humans.size(1536) == "1.5 KB"
    assert humans.size(2 * 1024 ** 3) == "2.0 GB"


def test_humans_duration():
    assert humans.duration(45) == "45 s"
    assert humans.duration(420) == "7 min"
    assert humans.duration(7500) == "2 h 5 min"
    assert humans.duration(90000) == "1 d 1 h"
    assert humans.duration(None) == "0 s"


def test_humans_ago_number_initials():
    now = time.time()
    assert humans.ago(now - 10, now) == "just now"
    assert humans.ago(now - 240, now) == "4 min ago"
    assert humans.ago(now - 7200, now) == "2 h ago"
    assert humans.ago(0, now) == "never"
    assert humans.number(1234567) == "1,234,567"
    assert humans.number(12.5) == "12.5"
    assert humans.initials("Ada Lovelace") == "AL"
    assert humans.initials("Homelab") == "HO"
    assert humans.initials("") == "?"


def test_notes_stats_filter_duplicate():
    n = quick_notes.Notes(Path(tempfile.mkdtemp()) / "notes")
    a = n.add("Shopping", "Milk", "home, errands")
    n.add("Idea", "Shelf", "work")
    s = n.stats()
    assert s["total"] == 2 and s["tags"] == 3 and s["pinned"] == 0 and s["trashed"] == 0
    assert len(n.filter("home,errands")["notes"]) == 1
    assert len(n.filter("home,work", mode="any")["notes"]) == 2
    assert len(n.filter("home,work", mode="all")["notes"]) == 0
    cp = n.duplicate(a["id"])
    assert cp["title"] == "Shopping (copy)" and n.stats()["total"] == 3


def test_reminders_upcoming_and_tags():
    r = reminders.Reminders(Path(tempfile.mkdtemp()) / "reminders.json")
    now = time.time()
    r.add("Soon", "10m", "home")
    r.add("Later", "3h", "work")
    r.add("Overdue", "2020-01-01", "home")
    soon = [x["text"] for x in r.upcoming(30, now)]
    assert soon == ["Soon"]
    assert [x["text"] for x in r.upcoming(240, now)] == ["Soon", "Later"]
    assert {x["tag"] for x in r.tags()} == {"home", "work"}
    done = r.add("Finished", "", "")["id"]
    r.complete(done)
    assert r.clear_done()["removed"] == 1 and r.summary()["done"] == 0


def test_library_random_and_folders():
    d = Path(tempfile.mkdtemp())
    for name in ("a.epub", "b.epub"):
        (d / name).write_bytes(b"x")
    (d / "sub").mkdir()
    (d / "sub" / "c.pdf").write_bytes(b"y")
    lib = media_library.Library({"books": [str(d)]})
    pick = lib.random_pick("books", 2, seed=42)
    assert pick["count"] == 2 and len({x["name"] for x in pick["items"]}) == 2
    again = lib.random_pick("books", 2, seed=42)
    assert [x["name"] for x in pick["items"]] == [x["name"] for x in again["items"]]
    g = lib.group_by_folder("books")
    assert sum(x["count"] for x in g["groups"]) == 3


def test_converter_speed_filter():
    targets = converter.targets("mp3", {"ffmpeg": True})
    assert "speed" in [t.get("op") for t in targets]
    c = converter.Converter.__new__(converter.Converter)
    c._probe = lambda src: {"duration": 100.0, "streams": []}
    cmds: list[list[str]] = []
    c._exec = lambda j, cmd, *a: cmds.append(cmd)
    j = types.SimpleNamespace(op="speed", to="mp3", options={"speed": 3}, stage="")
    c._ffmpeg_audio(j, Path("."), Path("in.mp3"), Path("out.mp3"))
    joined = " ".join(cmds[-1])
    assert "atempo=2.0" in joined and "atempo=1.500" in joined
    j = types.SimpleNamespace(op="speed", to="mp3", options={"speed": 0.5}, stage="")
    c._ffmpeg_audio(j, Path("."), Path("in.mp3"), Path("out.mp3"))
    assert "atempo=0.500" in " ".join(cmds[-1])


def test_tunnel_describe():
    old = tunnel_guard.snapshot()
    try:
        tunnel_guard.set_allowed(["books", "documents"])
        books = tunnel_guard.describe("books")
        assert books["on"] is True and books["default"] is True and books["why"]
        vids = tunnel_guard.describe("videos")
        assert vids["on"] is False and "terms" in vids["why"]
    finally:
        tunnel_guard.restore(old)


def test_system_uptime():
    u = system_health.uptime()
    assert isinstance(u, dict)


def test_vm_list_snapshots():
    d = Path(tempfile.mkdtemp())
    v = vm.LinuxVM(d / "vm")
    v.folder.mkdir(parents=True)
    (v.folder / "snap-one-100.qcow2").write_bytes(b"a" * 10)
    (v.folder / "old-200-linux.qcow2").write_bytes(b"b" * 5)
    rows = v.list_snapshots()
    assert rows["count"] == 2 and {r["kind"] for r in rows["snapshots"]} == {"snapshot", "old disk"}
    assert rows["snapshots"][0]["size"] in (10, 5)


def test_file_manager_largest():
    d = Path(tempfile.mkdtemp())
    (d / "small.txt").write_bytes(b"x")
    (d / "big.bin").write_bytes(b"y" * 5000)
    (d / "sub").mkdir()
    (d / "sub" / "mid.bin").write_bytes(b"z" * 100)
    f = fm.FileManager(lambda: [fm.Root("r", "R", d)])
    rows = f.largest("r")
    assert [r["path"] for r in rows["files"]] == ["big.bin", "sub/mid.bin", "small.txt"]
    assert rows["bytes"] == 5000 + 100 + 1


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL {fn.__name__}: {type(e).__name__}: {e}")
            raise
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} improvement tests passed")
