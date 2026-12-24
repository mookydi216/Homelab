"""Tests for file_manager.py - run: python test_file_manager.py"""
from __future__ import annotations

import inspect
import os
import tempfile
from pathlib import Path

import file_manager as fm
from file_manager import Conflict, FileError, FileManager, NotFound, PathUnsafe, ReadOnly, Root


def _setup() -> tuple[FileManager, Path, Path]:
    d = Path(tempfile.mkdtemp())
    a, b = d / "a", d / "b"
    (a / "docs").mkdir(parents=True)
    b.mkdir()
    (a / "docs" / "note.txt").write_text("hello")
    (a / "pic.jpg").write_bytes(b"\xff\xd8x")
    (a / ".hidden").write_text("x")
    (d / "outside.txt").write_text("secret")
    roots = [Root("a", "A", a), Root("b", "B", b), Root("ro", "RO", d / "a", writable=False)]
    return FileManager(lambda: roots), a, b


def _raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc as e:
        return e
    raise AssertionError(f"{fn.__name__} did not raise {exc.__name__}")


def test_kinds():
    assert fm.kind_of("x.JPG") == "image" and fm.kind_of("a.flac") == "audio" and fm.kind_of("m.mkv") == "video"
    assert fm.kind_of("b.pdf") == "document" and fm.kind_of("z.7z") == "archive" and fm.kind_of("app.apk") == "apk"
    assert fm.kind_of("main.py") == "code" and fm.kind_of("README") == "other" and fm.kind_of("x", True) == "dir"


def test_path_safety():
    f, a, _ = _setup()
    for bad in ("../outside.txt", "docs/../../outside.txt", "/etc/passwd/../../x/..", "a\x00b"):
        _raises(PathUnsafe, f.resolve, "a", bad)
    # an absolute path is taken as relative to the root, never as the real /etc
    _, p, rel = f.resolve("a", "/docs/note.txt")
    assert p == (a / "docs" / "note.txt").resolve() and rel == "docs/note.txt"
    os.symlink(a.parent / "outside.txt", a / "link.txt")
    _raises(PathUnsafe, f.resolve, "a", "link.txt")
    os.symlink(a.parent, a / "up")
    _raises(PathUnsafe, f.resolve, "a", "up/outside.txt")
    _raises(PathUnsafe, f.resolve, "a", ".trash/x")
    _raises(NotFound, f.resolve, "nope", "")
    names = [e["name"] for e in f.list("a")["entries"]]
    assert "link.txt" not in names and "up" not in names  # links that lead out are not even listed


def test_list_sort_hidden():
    f, a, _ = _setup()
    (a / "big.bin").write_bytes(b"x" * 100)
    out = f.list("a")
    assert out["root"] == "a" and out["path"] == ""
    assert [e["name"] for e in out["entries"]] == ["docs", "big.bin", "pic.jpg"]  # folders first, hidden left out
    assert out["entries"][0]["kind"] == "dir" and out["entries"][2]["kind"] == "image"
    assert [e["name"] for e in f.list("a", sort="size", desc=True)["entries"]][1] == "big.bin"
    assert ".hidden" in [e["name"] for e in f.list("a", hidden=True)["entries"]]
    assert f.list("a", "docs")["entries"][0] == {"name": "note.txt", "dir": False, "size": 5, "mtime": f.list("a", "docs")["entries"][0]["mtime"], "kind": "document"}
    _raises(FileError, f.list, "a", "pic.jpg")


def test_chunked_write_resume():
    f, a, _ = _setup()
    assert f.write("a", "up/new.bin", 0, b"abc")["size"] == 3
    assert f.write("a", "up/new.bin", 3, b"def")["size"] == 6
    e = _raises(Conflict, f.write, "a", "up/new.bin", 2, b"zz")
    assert e.info == {"size": 6}
    assert (a / "up" / "new.bin").read_bytes() == b"abcdef"
    f.write("a", "up/new.bin", 0, b"Z", mtime=1_600_000_000)  # offset 0 starts over
    assert (a / "up" / "new.bin").read_bytes() == b"Z" and int((a / "up" / "new.bin").stat().st_mtime) == 1_600_000_000
    _raises(ReadOnly, f.write, "ro", "x.txt", 0, b"x")
    _raises(Conflict, f.write, "a", "docs", 0, b"x")
    seen = []
    f.write("b", "q.txt", 0, b"12345", room=lambda root, n: seen.append((root.id, n)))
    assert seen == [("b", 5)]


def test_mkdir_rename_move_copy():
    f, a, b = _setup()
    assert f.mkdir("a", "new/deep")["path"] == "new/deep" and (a / "new" / "deep").is_dir()
    assert f.rename("a", "docs/note.txt", "renamed.txt")["path"] == "docs/renamed.txt"
    _raises(FileError, f.rename, "a", "docs/renamed.txt", "../x")
    (a / "docs" / "other.txt").write_text("o")
    _raises(Conflict, f.rename, "a", "docs/renamed.txt", "other.txt")
    # move into another root's top (keeps the name), then copy back into a folder
    assert f.move("a", "docs/renamed.txt", "b", "")["path"] == "renamed.txt" and (b / "renamed.txt").exists()
    assert f.move("b", "renamed.txt", "a", "new", copy=True)["path"] == "new/renamed.txt"
    assert (b / "renamed.txt").exists() and (a / "new" / "renamed.txt").read_text() == "hello"
    _raises(Conflict, f.move, "b", "renamed.txt", "a", "new/renamed.txt")
    _raises(FileError, f.move, "a", "new", "a", "new/deep")  # a folder into itself
    assert f.move("a", "new", "b", "moved")["path"] == "moved" and (b / "moved" / "deep").is_dir()
    _raises(FileError, f.move, "a", "", "b", "x")


def test_delete_trash_restore():
    f, a, _ = _setup()
    (a / "docs" / "docs").mkdir()
    (a / "docs" / "docs" / "inner.txt").write_text("i")
    t = f.delete("a", "docs/docs")["token"]
    assert not (a / "docs" / "docs").exists()
    assert f.list("a")["entries"][0]["name"] == "docs"  # .trash never listed
    tr = f.trash("a")
    assert tr["items"][0]["path"] == "docs/docs" and tr["items"][0]["size"] == 1
    assert f.restore("a", t)["path"] == "docs/docs" and (a / "docs" / "docs" / "inner.txt").read_text() == "i"
    assert f.trash("a")["items"] == []
    f.delete("a", "pic.jpg")
    assert f.empty_trash("a")["freed"] == 3 and not (a / ".trash").exists()
    _raises(PathUnsafe, f.restore, "a", "../x")
    _raises(FileError, f.delete, "a", "")


def test_restore_cloud_style_token():
    """A file the cloud API trashed (token = <ms>_<name>, item at its old path) restores here too."""
    f, a, _ = _setup()
    (a / ".trash" / "1700000000000_note.txt" / "docs").mkdir(parents=True)
    (a / ".trash" / "1700000000000_note.txt" / "docs" / "note.txt").write_text("old")
    (a / "docs" / "note.txt").unlink()
    assert f.trash("a")["items"][0]["path"] == "docs/note.txt"
    assert f.restore("a", "1700000000000_note.txt")["path"] == "docs/note.txt"


def test_build_roots_defaults_and_config(monkeypatch):
    monkeypatch.setitem(__import__("sys").modules, "game_clips", type("Clips", (), {"folder": staticmethod(lambda: None)}))
    monkeypatch.setattr(fm, "drive_roots", lambda home: [])  # the host's own /fast and USB pens are not part of this test
    home = Path(tempfile.mkdtemp())
    lib = {"books": [home / "Books"], "music": [home / "M1", home / "M2"], "movies": []}
    r = fm.build_roots(None, library=lib, cloud=[("anna", home / "c" / "anna"), ("bob", home / "c" / "bob")],
                       retro=home / "retro", paperless=home / "pl", home=home)
    assert [x.id for x in r] == ["cloud:anna", "cloud:bob", "books", "music-1", "music-2", "projects", "retro", "downloads", "paperless"]
    assert r[0].account == "anna" and r[0].kind == "cloud" and r[5].path == home / "projects"
    one = fm.build_roots(None, library={}, cloud=[("anna", home)], retro=None, paperless=None, home=home)
    assert one[0].name == "Cloud" and [x.id for x in one] == ["cloud:anna", "projects", "downloads"]
    cfg = fm.build_roots([{"name": "Stuff", "path": str(home)}, {"path": "@cloud"}, {"name": "Stuff", "path": "/tmp", "writable": False}],
                         library=lib, cloud=[("anna", home)], retro=None, paperless=None, home=home)
    assert [x.id for x in cfg] == ["stuff", "cloud:anna", "stuff-2"] and cfg[2].writable is False
    view = FileManager(lambda: cfg, home=str(home)).roots_view()
    assert view["roots"][0]["path_hint"] == "~" and view["roots"][0]["total"] > 0 and view["disks"][0]["roots"]


def test_parse_range():
    assert fm.parse_range("bytes=0-9", 100) == (0, 9)
    assert fm.parse_range("bytes=90-", 100) == (90, 99)
    assert fm.parse_range("bytes=-10", 100) == (90, 99)
    assert fm.parse_range("bytes=50-500", 100) == (50, 99)
    assert fm.parse_range("bytes=200-", 100) is None and fm.parse_range("items=1-2", 100) is None


def test_folder_info_size_and_last_change():
    f, a, _ = _setup()
    (a / "docs" / "sub").mkdir()
    (a / "docs" / "sub" / "deep.bin").write_bytes(b"x" * 10)
    info = f.folder_info("a", "docs")
    assert info["name"] == "docs" and info["dir"] is True and info["root"] == "a" and info["path"] == "docs"
    assert info["size"] == 15 and info["files"] == 2 and info["dirs"] == 1
    assert info["mtime"] == int((a / "docs" / "sub" / "deep.bin").stat().st_mtime)   # last change inside, not the folder's own
    _raises(FileError, f.folder_info, "a", "pic.jpg")   # a file is not a folder


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v) and not inspect.signature(v).parameters]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} file manager tests passed")


def test_drive_roots_only_real_mounts(tmp_path):
    media = tmp_path / "media"
    (media / "NotMounted").mkdir(parents=True)  # a plain folder there is not a drive
    assert fm.drive_roots(tmp_path, fast=tmp_path / "nofast", media=(media, tmp_path / "missing")) == []
    r = fm.build_roots(None, library={}, cloud=[], retro=None, paperless=None, home=tmp_path)
    assert all(x.kind == "drive" for x in r if x.id.startswith(("drive:", "usb:")))
