"""Tests for the nineteenth batch of TestMode-only improvements. Run: python test_improvements_batch19.py"""
from __future__ import annotations

import access
import find_anything
import pages
import scan


# --------------------------------------------------------------------------- scan
def test_scan_verdict_helpers():
    assert scan.verdict_word({"ok": True}) == "clean"
    assert scan.verdict_word({"ok": False}) == "infected"
    assert scan.verdict_word({"ok": None}) == "not scanned"
    line = scan.verdict_line("a.exe", {"ok": False, "infected": "Eicar-Test"})
    assert "a.exe" in line and "infected" in line and "Eicar-Test" in line
    assert "clean" in scan.verdict_line("b.txt", {"ok": True})
    assert "no scanner" in scan.verdict_line("c", {"ok": None, "detail": "no scanner installed"})
    assert scan.scanner_label("defender") == "Windows Defender"
    assert scan.scanner_label("daemon") == "ClamAV (daemon)"
    assert scan.scanner_label("") == "none"


def test_scan_summary_threat_names():
    vs = [{"ok": True}, {"ok": False, "infected": "Virus.A"}, {"ok": False, "infected": "Virus.A"}, {"ok": None}]
    s = scan.scan_summary(vs)
    assert s == {"total": 4, "clean": 1, "infected": 2, "unscanned": 1, "text": "1 clean, 2 infected"}
    assert scan.scan_summary([])["text"] == "nothing scanned"
    assert scan.threat_names(vs) == ["Virus.A"]


# --------------------------------------------------------------------------- pages
def test_pages_host_page_lines():
    assert pages.host_of("https://example.com/a/b") == "example.com"
    assert pages.host_of("") == "?"
    meta = {"title": "A Page", "url": "https://example.com/a", "size": 2 * 1024 * 1024}
    line = pages.page_line(meta)
    assert "A Page" in line and "example.com" in line and "2.0 MB" in line
    assert "Untitled" in pages.page_line({})


def test_pages_saved_summary_match():
    now = 1_700_000_000
    assert pages.saved_ago({"saved": now}, now=now) == "today"
    assert pages.saved_ago({"saved": now - 86400}, now=now) == "yesterday"
    assert pages.saved_ago({"saved": now - 3 * 86400}, now=now) == "3 days ago"
    assert pages.saved_ago({}) == "unknown"
    ps = [{"size": 1024}, {"size": 2048}]
    s = pages.pages_summary(ps)
    assert s["count"] == 2 and s["bytes"] == 3072 and "2 saved pages" in s["text"]
    assert "0.0 MB" in pages.pages_summary([])["text"]
    found = pages.match_pages(ps, [])
    assert len(found) == 2
    rows = [{"title": "Cats and Dogs", "url": "https://a.com/1"}, {"title": "Birds", "url": "https://b.com/2"}]
    assert len(pages.match_pages(rows, ["cats", "dogs"])) == 1
    assert len(pages.match_pages(rows, ["cats", "fish"])) == 0


# --------------------------------------------------------------------------- access
def test_access_level_device_session_lines():
    assert access.level_word("view") == "view only"
    assert access.level_word("manage") == "manager"
    assert access.level_word("weird") == "weird"
    d = {"fp": "abcdef123456", "name": "Phone", "disabled": False}
    line = access.device_line(d)
    assert "Phone" in line and "abcdef12" in line and "enabled" in line
    assert "disabled" in access.device_line({"fp": "x", "disabled": True})
    sl = access.session_line({"fp": "abcdef123456", "level": "view", "left": 3600})
    assert "abcdef12" in sl and "view only" in sl and "60 min left" in sl
    assert access.audit_line({"k": "login", "name": "Phone", "x": "ok"}) == "login - Phone: ok"


def test_access_summary():
    devices = [{"disabled": False}, {"disabled": False}, {"disabled": True}]
    s = access.access_summary(devices, [{"fp": "a"}, {"fp": "b"}])
    assert s == {"devices": 3, "enabled": 2, "disabled": 1, "sessions": 2,
                 "text": "2 of 3 devices enabled, 2 connected"}


# --------------------------------------------------------------------------- find_anything
def test_find_kind_result_helpers():
    assert find_anything.kind_label("file") == "Files"
    assert find_anything.kind_label("book") == "Books"
    assert find_anything.kind_label("weird") == "Weird"
    line = find_anything.result_line({"kind": "file", "title": "notes.txt", "snippet": "hello there"})
    assert "Files" in line and "notes.txt" in line and "hello there" in line
    assert find_anything.result_line({}).startswith("Other")


def test_find_summary_order_score():
    groups = [{"items": [1, 2]}, {"items": [3]}]
    s = find_anything.groups_summary(groups)
    assert s == {"groups": 2, "hits": 3, "text": "3 results in 2 groups"}
    assert "0 results" in find_anything.groups_summary([])["text"]
    assert find_anything.ordered_kinds(["book", "file", "custom"]) == ["file", "book", "custom"]
    assert find_anything.score_text(95) == "exact"
    assert find_anything.score_text(60) == "strong"
    assert find_anything.score_text(25) == "partial"
    assert find_anything.score_text(5) == "weak"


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
