"""Tests for cloud.py — run: python test_cloud.py"""
from __future__ import annotations

import io
import tempfile
import zipfile

from cloud import CloudStore, PathUnsafe, QuotaExceeded


def _store() -> CloudStore:
    return CloudStore(tempfile.mkdtemp())


def test_write_read_list():
    s = _store()
    s.write("alice", "notes/todo.txt", b"buy milk")
    assert s.read("alice", "notes/todo.txt") == b"buy milk"
    top = s.list("alice")
    assert any(e["name"] == "notes" and e["dir"] for e in top)
    inner = s.list("alice", "notes")
    assert inner[0]["name"] == "todo.txt" and inner[0]["size"] == 8


def test_path_traversal_blocked():
    s = _store()
    for bad in ("../bob/secret", "..", "a/../../x", "../../etc/passwd"):
        try:
            s.write("alice", bad, b"x"); assert False, f"should block {bad}"
        except PathUnsafe:
            pass
    # a leading slash is coerced to INSIDE the sandbox (safe), not the real filesystem root
    s.write("alice", "/etc/passwd", b"x")
    assert s.read("alice", "etc/passwd") == b"x"


def test_profiles_isolated():
    s = _store()
    s.write("alice", "a.txt", b"A")
    s.write("bob", "b.txt", b"B")
    assert [e["name"] for e in s.list("alice")] == ["a.txt"]
    assert [e["name"] for e in s.list("bob")] == ["b.txt"]


def test_quota_enforced():
    s = _store()
    s.write("alice", "f1", b"x" * 400, quota=1000)
    s.write("alice", "f2", b"x" * 500, quota=1000)
    try:
        s.write("alice", "f3", b"x" * 200, quota=1000); assert False
    except QuotaExceeded:
        pass
    # replacing a file counts only the delta
    s.write("alice", "f1", b"y" * 100, quota=1000)  # frees 300
    assert s.used_bytes("alice") == 600
    # quota 0 = unlimited
    s.write("alice", "big", b"z" * 100000, quota=0)


def test_delete_keeps_copy_and_restore():
    s = _store()
    s.write("alice", "docs/keep.txt", b"important")
    token = s.delete("alice", "docs/keep.txt")
    # gone from the normal tree...
    assert not any(e["name"] == "keep.txt" for e in s.list("alice", "docs"))
    # ...but still in the trash (a copy is kept)
    assert any(t["token"] == token for t in s.trash("alice"))
    s.restore("alice", token)
    assert s.read("alice", "docs/keep.txt") == b"important"


def test_trash_not_listed_or_reachable():
    s = _store()
    s.write("alice", "x", b"1")
    s.delete("alice", "x")
    assert not any(e["name"] == ".trash" for e in s.list("alice"))
    try:
        s.write("alice", ".trash/evil", b"x"); assert False
    except PathUnsafe:
        pass


def test_move():
    s = _store()
    s.write("alice", "a.txt", b"data")
    s.move("alice", "a.txt", "sub/b.txt")
    assert s.read("alice", "sub/b.txt") == b"data"


def test_zip_folder_roundtrip():
    s = _store()
    s.write("alice", "proj/one.txt", b"one")
    s.write("alice", "proj/sub/two.txt", b"two")
    blob = s.zip_folder("alice", "proj")
    names = set(zipfile.ZipFile(io.BytesIO(blob)).namelist())
    assert names == {"one.txt", "sub/two.txt"}
    # expand it into a new folder for 'bob' (the receiving end of a compressed send)
    r = s.unzip_into("bob", "incoming", blob)
    assert r["files"] == 2
    assert s.read("bob", "incoming/sub/two.txt") == b"two"


def test_unzip_zip_slip_blocked():
    s = _store()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../escape.txt", b"nope")
    try:
        s.unzip_into("alice", "dir", buf.getvalue()); assert False
    except PathUnsafe:
        pass


def test_unzip_quota_enforced():
    s = _store()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("big.bin", b"x" * 5000)
    try:
        s.unzip_into("alice", "d", buf.getvalue(), quota=1000); assert False
    except QuotaExceeded:
        pass


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} cloud tests passed")
