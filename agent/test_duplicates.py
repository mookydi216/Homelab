"""Tests for duplicates.py - run: python test_duplicates.py"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import duplicates
from file_index import FileIndex
from file_manager import Root


def _setup():
    d = Path(tempfile.mkdtemp())
    a, b = d / "a", d / "b"
    a.mkdir()
    b.mkdir()
    big = os.urandom(300_000)
    (a / "movie.mkv").write_bytes(big)
    (b / "movie copy.mkv").write_bytes(big)
    (b / "deep").mkdir()
    (b / "deep" / "again.mkv").write_bytes(big)
    same_size = bytearray(big)
    same_size[150_000] ^= 1  # same size, same edges, different middle: not a duplicate
    (a / "almost.mkv").write_bytes(bytes(same_size))
    (a / "small.txt").write_bytes(b"x" * 10)
    (b / "small.txt").write_bytes(b"x" * 10)  # under min_size: ignored
    roots = [Root("a", "A", a), Root("b", "B", b)]
    idx = FileIndex(d / "idx.db", lambda: roots)
    idx.scan(full=True)
    resolve = lambda root, rel: next(r.path for r in roots if r.id == root) / rel  # noqa: E731
    f = duplicates.Finder(d / "dup.db", d / "idx.db", resolve, lambda: [str(d / "repo")])
    return d, f, idx


def test_exact_groups_and_resume():
    d, f, idx = _setup()
    st = f.scan(photos=False)
    assert st["phase"] == "done", st
    g = f.groups()
    exact = [x for x in g["groups"] if x["kind"] == "exact"]
    assert len(exact) == 1 and exact[0]["count"] == 3 and exact[0]["wasted"] == 600_000 and g["wasted"] == 600_000
    assert {(x["root"], x["path"]) for x in exact[0]["files"]} == {("a", "movie.mkv"), ("b", "movie copy.mkv"), ("b", "deep/again.mkv")}
    # a second scan hashes nothing again (all cached)
    calls = []
    orig = duplicates.full_hash
    duplicates.full_hash = lambda p, stop=None: calls.append(p) or orig(p, stop)
    try:
        f.scan(photos=False)
    finally:
        duplicates.full_hash = orig
    assert calls == []
    # a deleted copy disappears from the groups once the index knows
    (d / "b" / "deep" / "again.mkv").unlink()
    idx.scan(full=True)
    assert f.groups()["groups"][0]["count"] == 2


def test_trash_rules():
    d, f, idx = _setup()
    f.scan(photos=False)
    assert f.check_trash([("b", "movie copy.mkv")]) == []
    assert f.check_trash([("a", "small.txt")])  # not in a group
    every = [("a", "movie.mkv"), ("b", "movie copy.mkv"), ("b", "deep/again.mkv")]
    assert any("every copy" in p for p in f.check_trash(every))


def test_last_copy_is_checked_on_the_disk():
    d, f, idx = _setup()
    f.scan(photos=False)
    (d / "b" / "movie copy.mkv").unlink()
    (d / "b" / "deep" / "again.mkv").unlink()   # the index has not seen this yet
    assert any("every copy" in p for p in f.check_trash([("a", "movie.mkv")]))
    # two roots over the same folder: one file listed twice is not two copies
    d2 = Path(tempfile.mkdtemp())
    (d2 / "in").mkdir()
    (d2 / "in" / "one.bin").write_bytes(os.urandom(100_000))
    roots = {"all": d2, "in": d2 / "in"}
    FileIndex(d2 / "idx.db", lambda: [Root(k, k, p) for k, p in roots.items()]).scan(full=True)
    f2 = duplicates.Finder(d2 / "dup.db", d2 / "idx.db", lambda root, rel: roots[root] / rel, lambda: [])
    f2.scan(photos=False)
    assert f2.groups()["groups"][0]["count"] == 2
    assert f2.check_trash([("in", "one.bin")])



def test_excluded_paths_and_stop():
    d, f, idx = _setup()
    f2 = duplicates.Finder(d / "dup2.db", d / "idx.db", lambda root, rel: (d / root / rel), lambda: [str(d / "b")])
    f2.scan(photos=False)
    assert f2.groups()["groups"] == []  # everything in b is a "backup repo" here: never hashed
    f.stop_flag.set()
    orig = f.stop_flag.clear
    f.stop_flag.clear = lambda: None  # keep it set for this run
    try:
        assert f.scan(photos=False)["phase"].startswith("stopped")
    finally:
        f.stop_flag.clear = orig


def test_similar_photos():
    try:
        from PIL import Image
        import imagehash  # noqa: F401
    except ImportError:
        print("      (imagehash not installed: skipped)")
        return
    d = Path(tempfile.mkdtemp())
    from PIL import ImageDraw
    im = Image.new("RGB", (800, 600), (40, 90, 160))
    dr = ImageDraw.Draw(im)
    for i in range(12):
        dr.ellipse((i * 60, 80 + (i % 4) * 90, i * 60 + 140, 220 + (i % 4) * 90), fill=(20 * i % 256, 200 - 10 * i, 90 + 12 * i))
    dr.rectangle((500, 50, 760, 300), fill=(240, 230, 40))
    im.save(d / "p1.jpg", quality=95)
    im.resize((560, 420)).save(d / "p1-small.jpg", quality=80)
    other = Image.new("RGB", (800, 600), (250, 250, 250))
    ImageDraw.Draw(other).polygon([(0, 600), (400, 0), (800, 600)], fill=(10, 10, 10))
    other.save(d / "other.jpg", quality=95)
    roots = [Root("p", "P", d)]
    FileIndex(d / "idx.db", lambda: roots).scan(full=True)
    f = duplicates.Finder(d / "dup.db", d / "idx.db", lambda root, rel: d / rel, lambda: [])
    f.scan(photos=True)
    sim = [g for g in f.groups()["groups"] if g["kind"] == "similar"]
    assert len(sim) == 1 and {x["path"] for x in sim[0]["files"]} == {"p1.jpg", "p1-small.jpg"}


def test_similar_groups_banding():
    base = 0x0123456789ABCDEF
    items = [(f"{base:016x}", "a"), (f"{base ^ 0b1011:016x}", "b"), (f"{base ^ (1 << 63) ^ (1 << 40) ^ (1 << 20) ^ 1:016x}", "c"),
             (f"{base ^ 0xFFFF00000000:016x}", "far")]
    groups = similar_groups = duplicates.similar_groups(items)
    assert len(groups) == 1 and sorted(groups[0]) == ["a", "b", "c"], similar_groups


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} duplicate finder tests passed")
