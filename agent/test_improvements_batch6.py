"""Tests for the sixth batch of TestMode-only improvements. Run: python test_improvements_batch6.py"""
from __future__ import annotations

import tempfile
from pathlib import Path

import book_align
import cliptext
import clipboard
import memos


def test_cliptext_classify():
    assert cliptext.classify("https://example.com/a") == "url"
    assert cliptext.classify("a@example.com") == "email"
    assert cliptext.classify("+351 912 345 678") == "phone"
    assert cliptext.classify("def foo(x):\n    return x + 1  # code here") == "code"
    assert cliptext.classify("just some words") == "text"
    assert cliptext.classify("") == "text"
    assert cliptext.is_code("hello world") is False


def test_cliptext_urls_emails_hosts():
    t = "See https://a.example/x and https://a.example/y, mail bob@b.example.com"
    assert cliptext.urls(t) == ["https://a.example/x", "https://a.example/y"]
    assert cliptext.emails(t) == ["bob@b.example.com"]
    assert cliptext.hosts(t) == ["a.example", "b.example.com"]


def test_cliptext_word_preview_redact_summary():
    assert cliptext.word_count("one two three") == 3
    assert cliptext.preview("a\n\nb   c", 80) == "a b c"
    assert cliptext.preview("x" * 100, 10) == "xxxxxxxxx…"
    r = cliptext.redact("mail bob@example.com or +351 912 345 678")
    assert "bob@example.com" not in r and "[email]" in r
    s = cliptext.summary("https://a.example/x", 80)
    assert s["kind"] == "url" and s["urls"] == 1 and s["emails"] == 0


def test_clipboard_search_stats_export_import():
    c = clipboard.Clipboard(Path(tempfile.mkdtemp()) / "clip.enc", "token123")
    c.add("owner", "Milk and eggs", "phone")
    c.add("owner", "Meeting notes tomorrow", "watch")
    pinned = c.add("owner", "Pinned address", "phone", pin=True)
    assert len(c.search("owner", "milk")) == 1
    assert len(c.search("owner", "notes tomorrow")) == 1
    s = c.stats("owner")
    assert s["items"] == 3 and s["pinned"] == 1 and s["bytes"] > 0 and s["newest"] > 0
    txt = c.export_text("owner")
    assert "Pinned address" in txt and "Milk" not in txt
    # import into a fresh board
    c2 = clipboard.Clipboard(Path(tempfile.mkdtemp()) / "clip2.enc", "token123")
    out = c2.import_text("owner", txt)
    assert out["added"] == 1 and c2.stats("owner")["pinned"] == 1
    try:
        c2.import_text("owner", "not json")
        raise AssertionError("expected ValueError")
    except ValueError:
        pass


def test_book_align_helpers():
    pts = [{"p": 0, "t": 0.0, "lead": "one"}, {"p": 2, "t": 20.0, "lead": "three"},
           {"p": 4, "t": 40.0, "lead": "five", "interp": True}]
    al = {"version": 2, "duration": 50.0, "paragraphs": 5, "matched": 2, "points": pts}
    assert book_align.time_to_paragraph(al, 25) == 2
    assert book_align.paragraph_time(al, 2) == 20.0
    assert book_align.paragraph_time(al, 99) is None
    pos = book_align.position(al, 30)
    assert pos["paragraph"] == 2 and 0 <= pos["percent"] <= 100 and pos["left_s"] == 20.0
    q = book_align.quality(al)
    assert q["paragraphs"] == 5 and q["matched"] == 2 and q["interpolated"] == 1 and q["pct"] == 40.0
    seek = book_align.at_percent(al, 50)
    assert 0 <= seek <= 50


def test_memos_summary_by_state_transcript():
    d = Path(tempfile.mkdtemp())
    m = memos.Memos(d / "memos")
    notes = Path(tempfile.mkdtemp())
    m.add("owner", b"x" * 2000, "watch", lambda wav: {"text": "Hello world, this is a memo."}, notes, secs=12)
    s = m.summary("owner")
    assert s["total"] == 1 and s["states"]["done"] == 1 and s["seconds"] == 12.0
    assert len(m.by_state("done", "owner")) == 1
    assert len(m.by_state("pending", "owner")) == 0
    mid = m.list("owner")[0]["id"]
    assert "Hello" in m.transcript(mid)
    assert m.transcript("missing") == ""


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
