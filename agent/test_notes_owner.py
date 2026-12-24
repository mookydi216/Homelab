"""N1: the owner's web UI account shares one notes box with the phone, watch and Find anything."""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("HOMELAB_FILES_INDEX", "0")

import routes_web_ui as rw  # noqa: E402


class Req:
    def __init__(self, account: bool = True) -> None:
        self.headers = {"x-profile-session": "ps-123"} if account else {}


def test_owner_account_and_device_share_notes_box(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(rw, "NOTES_DIR", tmp_path)
    monkeypatch.setattr(rw, "OWNER_ACCOUNT", "owner")
    monkeypatch.setattr(rw, "owner_accounts", lambda: {"owner"})
    monkeypatch.setattr(rw, "profile_session", lambda request: "owner")

    assert rw.notes_dir(Req(account=False)) == tmp_path     # phone / watch (no profile session)
    assert rw.notes_dir(Req()) == tmp_path                  # web UI signed in as the owner
    assert rw.notes_dir_for_name("owner") == tmp_path     # voice memo / sync by name

    monkeypatch.setattr(rw, "owner_accounts", lambda: {"manager"})
    monkeypatch.setattr(rw, "profile_session", lambda request: "manager")
    assert rw.notes_dir(Req()) == tmp_path                  # a manager profile is the owner too


def test_other_account_keeps_its_own_folder(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(rw, "NOTES_DIR", tmp_path)
    monkeypatch.setattr(rw, "owner_accounts", lambda: {"owner"})
    monkeypatch.setattr(rw, "profile_session", lambda request: "anna / school")
    monkeypatch.setattr(rw, "_needs", lambda name, perm: None)
    folder = rw.notes_dir(Req())
    assert folder == tmp_path / "accounts" / "anna___school"
    assert rw.notes_dir_for_name("anna") == tmp_path / "accounts" / "anna"


def test_merge_keeps_newer_note_and_the_other_version(monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "notes" / "accounts" / "owner"
    target = tmp_path / "notes"
    source.mkdir(parents=True)
    (source / "_img").mkdir()
    old = source / "note-1.md"
    new = target / "note-1.md"
    old.write_text("# Older web note", encoding="utf-8")
    new.write_text("# Newer phone note", encoding="utf-8")
    os.utime(old, (1_600_000_000, 1_600_000_000))
    os.utime(new, (1_700_000_000, 1_700_000_000))
    (source / "note-2.md").write_text("# Only on the web", encoding="utf-8")
    (source / "_img" / "photo.png").write_bytes(b"png")

    result = rw.merge_note_folder(source, target, stamp="20261201")

    assert result["copied"] == 2 and result["conflicts"] == 1
    assert new.read_text(encoding="utf-8") == "# Newer phone note"
    conflict = target / "note-1.conflict-20261201.md"
    assert conflict.exists() and conflict.read_text(encoding="utf-8") == "# Older web note"
    assert (target / "note-2.md").exists() and (target / "_img" / "photo.png").exists()
    assert not source.exists()
    assert (target / "accounts" / "owner.merged-20261201" / "note-1.md").exists()
