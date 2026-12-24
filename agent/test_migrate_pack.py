"""migrate_pack.py: the incremental copy and the export/import round trip (not fleet_export.py,
already tested on its own; not data_roots(), which needs a live server_app)."""
from __future__ import annotations

import tempfile
from pathlib import Path

import migrate_pack as mp


def test_copy_tree_incremental_then_skips_unchanged() -> None:
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        src = d / "src"
        (src / "sub").mkdir(parents=True)
        (src / "a.txt").write_text("hello")
        (src / "sub" / "b.txt").write_text("world!!")
        dst = d / "dst"
        copied, skipped = mp.copy_tree_incremental(src, dst)
        assert copied == 2 and skipped == 0
        assert (dst / "a.txt").read_text() == "hello"
        assert (dst / "sub" / "b.txt").read_text() == "world!!"
        # unchanged on a second pass
        copied2, skipped2 = mp.copy_tree_incremental(src, dst)
        assert copied2 == 0 and skipped2 == 2
        # a changed-size file is re-copied; an added file is picked up
        (src / "a.txt").write_text("hello there")
        (src / "c.txt").write_text("new")
        copied3, skipped3 = mp.copy_tree_incremental(src, dst)
        assert copied3 == 2 and skipped3 == 1
        assert (dst / "a.txt").read_text() == "hello there"
        assert (dst / "c.txt").read_text() == "new"


def test_same_size_but_newer_is_copied() -> None:
    import os
    with tempfile.TemporaryDirectory() as t:
        src, dst = Path(t) / "src", Path(t) / "dst"
        src.mkdir()
        (src / "mesh.db").write_text("page one")
        mp.copy_tree_incremental(src, dst)
        (src / "mesh.db").write_text("page two")   # a database keeps its size when it is edited
        os.utime(src / "mesh.db", (2_000_000_000, 2_000_000_000))
        assert mp.copy_tree_incremental(src, dst) == (1, 0) and (dst / "mesh.db").read_text() == "page two"
        (dst / "mesh.db").write_text("page 333")
        os.utime(dst / "mesh.db", (2_100_000_000, 2_100_000_000))
        assert mp.copy_tree_incremental(src, dst) == (0, 1)   # never an older one over a newer one



def test_copy_tree_incremental_missing_source_is_a_noop() -> None:
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        assert mp.copy_tree_incremental(d / "nope", d / "dst") == (0, 0)
        assert not (d / "dst").exists()


def test_export_then_import_round_trip() -> None:
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        old_cloud = d / "old-server" / "cloud"
        old_notes = d / "old-server" / "notes"
        (old_cloud / "me").mkdir(parents=True)
        (old_cloud / "me" / "photo.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * 20)
        (old_notes).mkdir(parents=True)
        (old_notes / "todo.md").write_text("- buy milk")
        drive = d / "drive"

        manifest = mp.export_data({"cloud": old_cloud, "notes": old_notes}, drive)
        assert manifest["categories"]["cloud"]["copied"] == 1
        assert manifest["categories"]["notes"]["copied"] == 1
        assert (drive / mp.MANIFEST_NAME).is_file()
        assert (drive / "data" / "cloud" / "me" / "photo.jpg").is_file()

        new_cloud = d / "new-server" / "cloud"
        new_notes = d / "new-server" / "notes"
        # the new server already has unrelated content of its own - must survive untouched
        (new_cloud / "me").mkdir(parents=True)
        (new_cloud / "me" / "other.jpg").write_bytes(b"different")

        result = mp.import_data({"cloud": new_cloud, "notes": new_notes}, drive)
        assert result["categories"]["cloud"]["copied"] == 1
        assert result["categories"]["notes"]["copied"] == 1
        assert (new_cloud / "me" / "photo.jpg").read_bytes() == (old_cloud / "me" / "photo.jpg").read_bytes()
        assert (new_cloud / "me" / "other.jpg").read_bytes() == b"different"  # untouched
        assert (new_notes / "todo.md").read_text() == "- buy milk"
        assert result["unknown_on_this_server"] == []


def test_import_reports_categories_this_server_has_no_matching_root_for() -> None:
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        old_retro = d / "old" / "retro"
        (old_retro / "roms").mkdir(parents=True)
        (old_retro / "roms" / "game.zip").write_bytes(b"rom")
        drive = d / "drive"
        mp.export_data({"cloud": d / "old" / "cloud", "retro": old_retro}, drive)
        assert (drive / "data" / "retro" / "roms" / "game.zip").is_file()
        result = mp.import_data({"cloud": d / "new" / "cloud"}, drive)  # this server has no "retro" root
        assert "retro" in result["unknown_on_this_server"]
        assert "retro" not in result["categories"]
