"""Tests for the eighth batch of TestMode-only improvements. Run: python test_improvements_batch8.py"""
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

import drops
import duplicates
from file_index import FileIndex
from file_manager import Root


# --------------------------------------------------------------------------- duplicates
def test_duplicates_waste_text():
    assert duplicates.waste_text(0) == "0 B"
    assert duplicates.waste_text(512) == "512 B"
    assert duplicates.waste_text(2048) == "2.0 KB"
    assert duplicates.waste_text(5 * 1024 * 1024) == "5.0 MB"
    assert duplicates.waste_text(1.5 * 1024 ** 3) == "1.5 GB"


def _dup_finder():
    d = Path(tempfile.mkdtemp())
    a, b = d / "a", d / "b"
    a.mkdir(); b.mkdir()
    blob = os.urandom(200_000)
    (a / "movie.mkv").write_bytes(blob)
    (b / "movie copy.mkv").write_bytes(blob)
    roots = [Root("a", "A", a), Root("b", "B", b)]
    idx = FileIndex(d / "idx.db", lambda: roots)
    idx.scan(full=True)
    resolve = lambda root, rel: next(r.path for r in roots if r.id == root) / rel  # noqa: E731
    f = duplicates.Finder(d / "dup.db", d / "idx.db", resolve, lambda: [])
    f.scan(photos=False)
    return f


def test_duplicates_overview_top_group_keep_pick():
    f = _dup_finder()
    ov = f.overview()
    assert ov["groups"] == 1 and ov["exact"] == 1 and ov["similar"] == 0 and ov["files"] == 2
    assert ov["wasted"] == 200_000 and ov["wasted_text"] == "195.3 KB"
    assert ov["last_scan"] > 0 and ov["scan_age"] >= 0 and ov["running"] is False
    top = f.top(5)
    assert len(top) == 1 and top[0]["count"] == 2 and top[0]["wasted_text"] == "195.3 KB"
    gid = top[0]["id"]
    g = f.group(gid)
    assert g and g["kind"] == "exact" and len(g["files"]) == 2
    assert f.group("missing") is None
    pick = f.keep_pick(gid)
    assert pick and len(pick["remove"]) == 1 and pick["wasted"] == 200_000
    assert f.keep_pick("missing") is None
    keep_path = pick["keep"]["root"] + "/" + pick["keep"]["path"]
    remove_path = pick["remove"][0]["root"] + "/" + pick["remove"][0]["path"]
    assert len(keep_path) <= len(remove_path)


# --------------------------------------------------------------------------- drops
def _drops():
    d = Path(tempfile.mkdtemp())
    root = d / "cloud"

    async def scan(path: str) -> dict:
        return {"ok": True}

    dr = drops.Drops(d / "drops.json", lambda o: root / o, scan)
    now = time.time()
    dr.held = {
        "one": {"id": "one", "owner": "ada", "name": "setup.exe", "label": "Windows program", "size": 2048,
                "ip": "1.2.3.4", "scanned": True, "created": int(now - 120), "folder": "Inbox", "token": "t"},
        "two": {"id": "two", "owner": "ada", "name": "notes.txt", "label": "document (.txt)", "size": 100,
                "ip": "5.6.7.8", "scanned": False, "created": int(now - 3600), "folder": "Inbox", "token": "t"},
        "three": {"id": "three", "owner": "bob", "name": "movie.zip", "label": "zip archive", "size": 10 ** 7,
                  "ip": "9.9.9.9", "scanned": True, "created": int(now - 10), "folder": "Videos", "token": "t"},
    }
    return dr, now


def test_drops_human_age():
    now = 2_000_000_000.0
    assert drops.human_age(now, now) == "just now"
    assert drops.human_age(now - 600, now) == "10 min ago"
    assert drops.human_age(now - 7200, now) == "2 h ago"
    assert drops.human_age(now - 3 * 86400, now) == "3 days ago"


def test_drops_summary_sorted_by_type_describe_needs_attention():
    dr, now = _drops()
    s = dr.summary("ada")
    assert s["waiting"] == 2 and s["bytes"] == 2148 and s["unscanned"] == 1 and s["owners"] == 1
    assert "min ago" in s["oldest"]
    assert [d["id"] for d in dr.sorted("ada")] == ["two", "one"]
    assert [d["id"] for d in dr.sorted("ada", newest=True)] == ["one", "two"]
    types = {t["label"]: t["count"] for t in dr.by_type()}
    assert types["Windows program"] == 1 and types["zip archive"] == 1 and types["document (.txt)"] == 1
    desc = dr.describe(dr.held["two"], now)
    assert "notes.txt" in desc and "NOT virus-scanned" in desc and "from 5.6.7.8" in desc
    att = dr.needs_attention()
    assert len(att) == 1 and att[0]["id"] == "two"
    assert dr.needs_attention("bob") == []


# --------------------------------------------------------------------------- file index
def _index():
    d = Path(tempfile.mkdtemp())
    a = d / "a"
    (a / "Photos").mkdir(parents=True)
    (a / "Photos" / "cat.JPG").write_bytes(b"x" * 20)
    (a / "Photos" / "dog.png").write_bytes(b"x" * 30)
    (a / "song.mp3").write_bytes(b"x" * 100)
    (a / "empty.txt").write_bytes(b"")
    (a / "report.pdf").write_bytes(b"x" * 50)
    old = time.time() - 90 * 86400
    os.utime(a / "report.pdf", (old, old))
    roots = [Root("a", "A", a)]
    idx = FileIndex(d / "idx.db", lambda: roots)
    idx.scan(full=True)
    return idx


def test_file_index_largest_by_ext_older_empty_changed():
    idx = _index()
    largest = idx.largest(10)
    assert [x["name"] for x in largest[:2]] == ["song.mp3", "report.pdf"]
    assert len(idx.largest(1)) == 1
    assert {x["name"] for x in idx.by_ext("jpg")} == {"cat.JPG"}
    assert idx.by_ext("mp3")[0]["name"] == "song.mp3"
    assert idx.by_ext(".png", limit=1)[0]["name"] == "dog.png"
    older = idx.older_than(30)
    assert [x["name"] for x in older] == ["report.pdf"]
    assert [x["name"] for x in idx.empty_files()] == ["empty.txt"]
    assert idx.changed_since(3600) == 4
    assert idx.changed_since(3600, roots=["none"]) == 0


def test_file_index_name_counts_dirs_kinds_summary_line():
    idx = _index()
    base = Path(tempfile.mkdtemp())
    d = base / "cloud"
    d.mkdir()
    (d / "one").mkdir(); (d / "two").mkdir()
    for folder in ("one", "two"):
        (d / folder / "same.txt").write_bytes(b"x" * 10)
    (d / "one" / "big.bin").write_bytes(b"y" * 5000)
    roots = [Root("d", "D", d)]
    idx2 = FileIndex(base / "idx2.db", lambda: roots)  # db outside the root, so it isn't indexed
    idx2.scan(full=True)
    nc = idx2.name_counts()
    assert nc[0] == {"name": "same.txt", "count": 2}
    dirs = idx2.largest_dirs()
    assert dirs[0]["path"] == "one" and dirs[0]["files"] == 2 and dirs[0]["bytes"] == 5010
    kinds = {k["kind"]: k for k in idx2.kind_summary()}
    assert kinds["document"]["count"] == 2 and kinds["document"]["label"] == "Documents"
    line = idx.summary_line()
    assert "files" in line and "roots" in line and "B" in line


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
