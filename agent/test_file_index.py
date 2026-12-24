"""Tests for file_index.py - run: python test_file_index.py"""
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

from file_index import FileIndex
from file_manager import Root


def _setup() -> tuple[FileIndex, Path, list[Root]]:
    d = Path(tempfile.mkdtemp())
    a = d / "a"
    (a / "Photos" / "2024").mkdir(parents=True)
    (a / "Photos" / "2024" / "Beach_Day.JPG").write_bytes(b"x" * 10)
    (a / "Photos" / "cat.png").write_bytes(b"x" * 20)
    (a / "song 100%.mp3").write_bytes(b"x" * 30)
    (a / "report_final.pdf").write_bytes(b"x" * 40)
    (a / "node_modules" / "junk").mkdir(parents=True)
    (a / "node_modules" / "junk" / "beach.js").write_text("x")
    (a / ".git").mkdir()
    (a / ".git" / "beach").write_text("x")
    (a / ".trash" / "1_x").mkdir(parents=True)
    (a / ".trash" / "1_x" / "beach.jpg").write_text("x")
    roots = [Root("a", "A", a)]
    return FileIndex(d / "idx.db", lambda: roots), a, roots


def test_scan_and_search():
    idx, a, _ = _setup()
    idx.scan(full=True)
    r = idx.search("beach")
    assert r["total"] == 1 and r["results"][0] == {"root": "a", "path": "Photos/2024/Beach_Day.JPG", "name": "Beach_Day.JPG", "dir": False,
                                                   "size": 10, "mtime": r["results"][0]["mtime"], "kind": "image"}
    assert idx.search("100%")["total"] == 1 and idx.search("_")["total"] == 2  # LIKE wildcards are matched literally
    assert idx.search("day beach")["total"] == 1 and idx.search("beach zzz")["total"] == 0
    assert {x["path"] for x in idx.search("", kinds=["image"])["results"]} == {"Photos/2024/Beach_Day.JPG", "Photos/cat.png"}
    assert idx.search("", min_size=25)["total"] == 2 and idx.search("", max_size=15, kinds=["image"])["total"] == 1
    assert idx.search("photos")["results"][0]["dir"] is True
    assert idx.search("", roots=["other"])["total"] == 0
    page = idx.search("", limit=2, offset=1)
    assert len(page["results"]) == 2 and page["offset"] == 1


def test_by_name():
    idx, a, _ = _setup()
    idx.scan(full=True)
    found = idx.by_name(["beach_day.jpg", "REPORT_FINAL.PDF", "Photos", "nope"])
    assert set(found) == {"beach_day.jpg", "report_final.pdf"} and found["beach_day.jpg"][0]["path"] == "Photos/2024/Beach_Day.JPG"
    assert idx.by_name([]) == {}


def test_stats_recent():
    idx, a, _ = _setup()
    old = time.time() - 3600
    os.utime(a / "report_final.pdf", (old, old))
    idx.scan(full=True)
    s = idx.stats()
    assert s["kinds"]["image"] == {"count": 2, "bytes": 30} and s["kinds"]["audio"]["count"] == 1 and s["files"] == 4 and s["bytes"] == 100
    assert s["roots"]["a"] == {"files": 4, "bytes": 100} and idx.root_bytes() == {"a": 100}
    rec = idx.recent(10)["results"]
    assert rec[-1]["name"] == "report_final.pdf" and all(not x["dir"] for x in rec)
    assert [x["name"] for x in idx.recent(10, kinds=["document"])["results"]] == ["report_final.pdf"]


def test_incremental_and_refresh():
    idx, a, roots = _setup()
    idx.scan(full=True)
    (a / "Photos" / "2024" / "new.heic").write_bytes(b"y")
    (a / "song 100%.mp3").unlink()
    idx.scan()  # quick pass: only changed folders are read again
    assert idx.search("new")["total"] == 1 and idx.search("song")["total"] == 0
    import shutil
    shutil.rmtree(a / "Photos")
    idx.refresh_dir(roots[0], "")
    assert idx.search("beach")["total"] == 0 and idx.search("cat")["total"] == 0  # a removed folder takes its tree along
    (a / "x.txt").write_text("x")
    idx.refresh_dir(roots[0], "")
    assert idx.search("x.txt")["total"] == 1
    assert idx.status()["entries"] >= 2 and idx.state["error"] == ""


def test_build_output_skipped():
    d = Path(tempfile.mkdtemp())
    (d / "app" / "build" / "gen").mkdir(parents=True)
    (d / "app" / "build.gradle.kts").write_text("x")
    (d / "app" / "build" / "gen" / "R.java").write_text("x")
    (d / "notes" / "build").mkdir(parents=True)  # a folder called build that is not build output stays
    (d / "notes" / "build" / "plan.txt").write_text("x")
    idx = FileIndex(d / "idx.db", lambda: [Root("r", "R", d)])
    idx.scan(full=True)
    assert idx.search("R.java")["total"] == 0 and idx.search("plan")["total"] == 1


def test_root_removed_or_missing():
    idx, a, roots = _setup()
    idx.scan(full=True)
    roots.clear()
    idx.scan()
    assert idx.stats()["files"] == 0
    roots.append(Root("gone", "Gone", a / "does-not-exist"))
    idx.scan()
    assert idx.state["error"] == ""


def test_many_files_fast():
    d = Path(tempfile.mkdtemp())
    for i in range(50):
        sub = d / f"dir{i}"
        sub.mkdir()
        for j in range(200):
            (sub / f"file_{i}_{j}.txt").touch()
    idx = FileIndex(d / "idx.db", lambda: [Root("r", "R", d)])
    t0 = time.time()
    idx.scan(full=True)
    first = time.time() - t0
    t0 = time.time()
    idx.scan()
    quiet = time.time() - t0
    t0 = time.time()
    r = idx.search("file_7_19")
    q = time.time() - t0
    assert r["total"] == 11 and q < 0.5, (r["total"], q)  # file_7_19, file_7_190..199
    assert quiet < first, (quiet, first)
    print(f"      10k files: first scan {first:.2f}s, quiet rescan {quiet:.3f}s, search {q * 1000:.1f}ms")


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} file index tests passed")
