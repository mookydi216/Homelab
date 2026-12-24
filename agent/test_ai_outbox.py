"""The AI sends files to the phone (2026-11-30): path checks, [[send:]] lines, shared outbox download."""
from __future__ import annotations

from pathlib import Path

import pytest

import ai_outbox
import chat_attachments


@pytest.fixture()
def box(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_attachments, "BASE", tmp_path / "att")
    monkeypatch.setattr(ai_outbox, "_STATE", tmp_path / "outbox.json")
    monkeypatch.setattr(ai_outbox, "ALLOWED_ROOTS", (tmp_path / "home",))
    (tmp_path / "home").mkdir()
    return tmp_path


def test_send_and_download_from_any_device(box):
    f = box / "home" / "app-release.apk"
    f.write_bytes(b"PK" + b"x" * 100)
    row = ai_outbox.send(str(f), "the new app")
    assert row["name"] == "app-release.apk" and row["size"] == 102
    assert row["mime"] == "application/vnd.android.package-archive"
    data, headers, status = chat_attachments.read("any-phone", row["aid"])
    assert data.startswith(b"PK") and status == 200
    with pytest.raises(ValueError):                       # a profile account never reads the owner's outbox
        chat_attachments.read("any-phone", row["aid"], shared=False)
    assert ai_outbox.recent()[0]["aid"] == row["aid"]
    assert ai_outbox.since(row["at"])[0]["aid"] == row["aid"]


def test_outside_home_and_relative_paths_are_refused(box):
    outside = box / "secret.txt"
    outside.write_text("no")
    for bad in (str(outside), "relative.txt", "", str(box / "home" / "missing.bin")):
        with pytest.raises(ValueError):
            ai_outbox.send(bad)


def test_send_lines_become_files_and_vanish(box):
    f = box / "home" / "photo.jpg"
    f.write_bytes(b"\xff\xd8jpeg")
    text = f"Here is your photo.\n[[send: {f}]]\nAnything else?"
    clean, rows, errors = ai_outbox.extract_sends(text)
    assert "[[send" not in clean and "Here is your photo." in clean and len(rows) == 1 and not errors
    fields = ai_outbox.as_job_fields(rows)
    assert fields["images"][0]["name"] == "photo.jpg" and fields["files"] == []
    _, _, errors = ai_outbox.extract_sends("[[send: /etc/passwd]]")
    assert errors


def test_uploads_never_land_in_the_outbox(box):
    up = chat_attachments.start("dev1", "a.txt", 3, "text/plain")
    with pytest.raises(ValueError):
        chat_attachments.chunk("dev2", up["aid"], 0, b"abc", 3, final=True)
