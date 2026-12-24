import time

import pytest

import clipboard as cb
import memos as mm


def test_clipboard_flow_and_isolation(tmp_path):
    c = cb.Clipboard(tmp_path / "c.enc", "token-1")
    a = c.add("_owner", "hello", "phone")
    assert c.add("_owner", "hello", "watch")["id"] == a["id"]  # same text: refreshed, not duplicated
    c.add("_owner", "second", "pc")
    assert [i["x"] for i in c.list("_owner")] == ["second", "hello"] and c.list("anna") == []
    with pytest.raises(ValueError):
        c.add("_owner", "  ")
    with pytest.raises(ValueError):
        c.add("_owner", "x" * (cb.MAX_BYTES + 1))
    assert c.newest("_owner")["x"] == "second"
    assert c.delete("_owner", a["id"]) and not c.delete("_owner", a["id"])


def test_expiry_cap_and_encrypted_pins(tmp_path):
    p = tmp_path / "c.enc"
    c = cb.Clipboard(p, "token-1")
    now = time.time()
    c.add("w", "old", now=now - 2 * cb.TTL)
    keep = c.add("w", "secret-pinned", pin=True, now=now - 2 * cb.TTL)
    assert [i["x"] for i in c.list("w", now)] == ["secret-pinned"]
    assert b"secret-pinned" not in p.read_bytes() and b"secret" not in p.read_bytes()  # not readable on disk
    assert cb.Clipboard(p, "token-1").list("w", now)[0]["x"] == "secret-pinned"
    assert cb.Clipboard(p, "other-token").list("w", now) == []  # another token cannot read it
    for i in range(cb.MAX_ITEMS + 5):
        c.add("w", f"item {i}")
    assert len(c.list("w")) == cb.MAX_ITEMS + 1  # the cap spares pinned items
    c.pin("w", keep["id"], False)
    assert len(c.list("w")) == cb.MAX_ITEMS  # unpinned: the old item is now expired
    # 2026-12-07: the whole week of history is kept across restarts (still encrypted on disk)
    assert p.exists() and b"item 3" not in p.read_bytes()
    assert len(cb.Clipboard(p, "token-1").list("w")) == cb.MAX_ITEMS


WAV = b"RIFF" + b"\0" * 2000


def test_memo_becomes_a_note(tmp_path):
    m = mm.Memos(tmp_path / "memos")
    notes = tmp_path / "notes"
    memo = m.add("_owner", WAV, "watch", lambda w: {"text": "Buy milk and eggs. Also call Anna."}, notes, secs=7, now=1_700_000_000)
    assert memo["state"] == "done" and memo["note"].startswith("memo-")
    body = (notes / (memo["note"] + ".md")).read_text()
    assert body.startswith("# Buy milk and eggs") and "Also call Anna" in body and "from watch" in body
    assert (tmp_path / "memos" / f"{memo['id']}.wav").exists()
    assert mm.Memos(tmp_path / "memos").list()[0]["id"] == memo["id"]


def test_memo_pending_then_retry(tmp_path):
    m = mm.Memos(tmp_path / "memos")
    notes = tmp_path / "notes"

    def off(w):
        raise OSError("speech to text is switched off")
    memo = m.add("_owner", WAV, "watch", off, notes)
    assert memo["state"] == "pending" and "switched off" in memo["error"] and not notes.exists()
    done = m.retry(memo["id"], lambda w: {"text": "Hello there"}, notes)
    assert done["state"] == "done" and len(list(notes.glob("*.md"))) == 1
    with pytest.raises(ValueError):
        m.add("_owner", b"x", "watch", off, notes)
    assert m.delete(memo["id"]) and not list((tmp_path / "memos").glob("*.wav"))


def test_memo_is_listed_before_the_slow_transcription(tmp_path):
    import memos
    m = memos.Memos(tmp_path / "memos")
    seen = []
    m.add("_owner", WAV, "watch", lambda w: seen.append(memos.Memos(tmp_path / "memos").waiting()) or {"text": "Hello"}, tmp_path / "notes")
    assert len(seen[0]) == 1
