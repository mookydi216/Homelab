"""API-09: the chat list reads small sidecars instead of parsing every conversation body."""
from __future__ import annotations

import json

import aichats


def test_list_uses_sidecar_and_backfills_legacy_chats(monkeypatch, tmp_path):
    monkeypatch.setattr(aichats, "BASE", tmp_path / "aichats")
    saved = aichats.save_chat("owner", {
        "id": "new", "at": 2000, "title": "Fresh", "model": "m", "mode": "chat",
        "messages": [{"role": "user", "text": "x" * 10000}],
    })
    assert saved["at"] == 2000

    meta = aichats._meta_of(aichats._file("owner", "new"))
    assert meta.exists() and meta.suffix == ".meta"
    assert "messages" not in json.loads(meta.read_text(encoding="utf-8"))

    # A corrupt conversation body is irrelevant to the list once the sidecar exists.
    aichats._file("owner", "new").write_text("{corrupt", encoding="utf-8")
    rows = aichats.list_chats("owner")
    assert rows == [{"id": "new", "title": "Fresh", "at": 2000, "model": "m",
                     "mode": "chat", "pin": None}]

    legacy = aichats._file("owner", "legacy")
    legacy.write_text(json.dumps({"id": "legacy", "at": 1000, "title": "Old",
                                  "messages": [{"role": "user", "text": "hello"}]}),
                      encoding="utf-8")
    rows = aichats.list_chats("owner")
    assert [r["id"] for r in rows] == ["new", "legacy"]
    assert aichats._meta_of(legacy).exists(), "old chats are backfilled once"

    aichats.delete_chat("owner", "new")
    aichats.delete_chat("owner", "legacy")
    assert not legacy.exists()
    assert not aichats._meta_of(legacy).exists()
    assert aichats.list_chats("owner") == []
