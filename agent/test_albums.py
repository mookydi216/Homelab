"""Shared albums (F4): the store and the path checks. The routes are checked in test_agent_manager.py.
Run: python test_albums.py"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from albums import AlbumError, Albums, free_name, inside


def test_roles_members_and_leaving() -> None:
    with tempfile.TemporaryDirectory() as d:
        al = Albums(Path(d) / "albums.json")
        a = al.create("anna", "/Photos/Trip/")
        assert a["name"] == "Trip" and a["path"] == "Photos/Trip" and a["role"] == "owner"
        for bad in (lambda: al.create("anna", "Photos/Trip"), lambda: al.create("anna", "")):
            try:
                bad()
                raise AssertionError("refused")
            except AlbumError:
                pass
        aid = a["id"]
        al.set_member(aid, "anna", "bob", "read")
        al.set_member(aid, "anna", "carol", "write")
        for who, args in (("bob", ("bob", "dave", "read")), ("anna", ("anna", "anna", "read")), ("anna", ("anna", "bob", "admin"))):
            try:
                al.set_member(aid, *args)
                raise AssertionError(who)
            except (KeyError, AlbumError):
                pass
        assert (al.role(aid, "anna"), al.role(aid, "bob"), al.role(aid, "carol"), al.role(aid, "dave")) == ("owner", "read", "write", "")
        seen_by_bob = al.for_account("bob")
        assert len(seen_by_bob) == 1 and seen_by_bob[0]["role"] == "read"
        assert seen_by_bob[0]["path"] == "" and seen_by_bob[0]["members"] == []  # members don't see the owner's folder or the list
        assert {m["name"] for m in al.for_account("anna")[0]["members"]} == {"bob", "carol"}
        assert not al.remove_member(aid, "bob", "carol")  # only the owner removes others
        assert al.remove_member(aid, "bob", "bob") and al.role(aid, "bob") == ""  # leaving
        assert not al.delete(aid, "carol") and al.role(aid, "carol") == "write"
        al.create("bob", "Mine")
        al.forget_account("carol")
        assert al.role(aid, "carol") == ""
        al.forget_account("bob")
        assert [x["owner"] for x in al.list()] == ["anna"]
        assert al.delete(aid, "anna") and al.list() == []


def test_sees_changes_made_by_the_cli() -> None:
    with tempfile.TemporaryDirectory() as d:
        live = Albums(Path(d) / "albums.json")
        aid = live.create("anna", "Pics")["id"]
        live.set_member(aid, "anna", "bob", "read")
        Albums(Path(d) / "albums.json").forget_account("bob")  # agent.py account delete bob, another process
        st = os.stat(Path(d) / "albums.json")
        os.utime(Path(d) / "albums.json", ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        assert live.role(aid, "bob") == ""
        assert json.loads((Path(d) / "albums.json").read_text())["albums"][aid]["members"] == {}


def test_paths_stay_inside() -> None:
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "anna" / "Trip"
        (root / "day1").mkdir(parents=True)
        (root / "day1" / "a.jpg").write_bytes(b"a")
        (Path(d) / "anna" / "secret.txt").write_text("s")
        assert inside(root, "day1/a.jpg") == (root / "day1" / "a.jpg").resolve()
        for evil in ("../secret.txt", "day1/../../secret.txt", "..\\secret.txt", ".hidden", "day1/.x", "/../secret.txt"):
            try:
                inside(root, evil)
                raise AssertionError(evil)
            except AlbumError:
                pass
        try:
            os.symlink(Path(d) / "anna" / "secret.txt", root / "link.txt")
            try:
                inside(root, "link.txt")
                raise AssertionError("a link out of the album")
            except AlbumError:
                pass
        except (OSError, NotImplementedError):
            pass
        assert free_name(root / "day1", "a.jpg").name == "a (2).jpg"
        assert free_name(root / "day1", "../../x.jpg") == root / "day1" / "x.jpg"
        for bad in ("", ".env", "x.part", "a\nb"):
            try:
                free_name(root, bad)
                raise AssertionError(bad)
            except AlbumError:
                pass


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(tests)}/{len(tests)} album tests passed")
