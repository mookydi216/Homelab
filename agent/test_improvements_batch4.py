"""Tests for the fourth batch of TestMode-only improvements. Run: python test_improvements_batch4.py"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import book_covers
import briefing
import custom_sites
import dns_dash
import textfmt


def test_truncate():
    assert textfmt.truncate("hello world", 20) == "hello world"
    assert textfmt.truncate("one two three four", 11) == "one two…"
    assert textfmt.truncate("supercalifragilistic", 8) == "superca…"
    assert len(textfmt.truncate("a b c d e f", 6)) <= 6
    assert textfmt.truncate(None, 10) == ""


def test_slug():
    assert textfmt.slug("Ada's Books!") == "ada-s-books"
    assert textfmt.slug("  Hello___World  ") == "hello-world"
    assert textfmt.slug("") == "item"
    assert textfmt.slug("a" * 100, 10) == "aaaaaaaaaa"


def test_bullets_and_join_words():
    b = textfmt.bullets(["one", " two ", "", "three"])
    assert "• one" in b and "• two" in b and "• three" in b and "" not in b.split("\n")
    assert "+1 more" in textfmt.bullets(["a", "b", "c"], 2)
    assert textfmt.join_words(["one"]) == "one"
    assert textfmt.join_words(["a", "b"]) == "a and b"
    assert textfmt.join_words(["a", "b", "c"]) == "a, b and c"
    assert textfmt.join_words([]) == ""


def test_one_line_join_lines_mask_first_words():
    assert textfmt.one_line("a\n\nb  c") == "a b c"
    assert textfmt.join_lines("one\n\ntwo\nthree") == "one · two · three"
    assert textfmt.mask("abcdefgh", 2) == "ab••••gh"
    assert textfmt.mask("abc", 2) == "•••"
    assert textfmt.first_words("one two three four five", 3) == "one two three"


def test_briefing_temperature_and_weather_line():
    assert "hot" in briefing.temperature(35)
    assert "warm" in briefing.temperature(25)
    assert "mild" in briefing.temperature(18)
    assert "cool" in briefing.temperature(8)
    assert "cold" in briefing.temperature(-2)
    assert briefing.temperature("x") == "not available"
    w = {"sky": "clear", "min_c": 10, "max_c": 20, "rain_pct": 30}
    line = briefing.weather_line(w)
    assert "clear" in line and "10-20 °C" in line and "rain 30%" in line
    assert briefing.weather_line(None) == "Weather: not available"
    assert briefing.weather_line({}) == "Weather: not available"


def test_briefing_last_clear():
    d = Path(tempfile.mkdtemp())
    b = briefing.Briefing(d / "briefing.json", {})
    assert b.last() == {}
    b.record("2026-11-20", {"text": "line one\nline two", "t": 1})
    assert b.last()["day"] == "2026-11-20"
    assert b.clear()["cleared"] is True
    assert b.last() == {}
    assert b.clear()["cleared"] is False


def test_custom_sites_check_summary():
    ok = custom_sites.check({"name": "Test", "search_url": "https://example.org/s?q={q}"})
    assert ok["ok"] is True and ok["site"]["name"] == "Test"
    bad = custom_sites.check({"name": "", "search_url": "https://example.org/s?q={q}"})
    assert bad["ok"] is False and bad["error"]
    bad2 = custom_sites.check({"name": "X", "search_url": "http://example.org/?q={q}"})
    assert bad2["ok"] is False


def test_custom_sites_export_import(monkeypatch=None):
    old = custom_sites.PATH
    custom_sites.PATH = Path(tempfile.mkdtemp()) / "sites.json"
    try:
        a = custom_sites.save({"name": "One", "search_url": "https://a.example/?q={q}"})
        custom_sites.save({"name": "Two", "search_url": "https://b.example/?q={q}"})
        txt = custom_sites.export_text()
        assert len(json.loads(txt)) == 2
        custom_sites.PATH.unlink()
        out = custom_sites.import_text(txt)
        assert out["total"] == 2 and out["added"] == 2 and not out["skipped"]
        assert {s["id"] for s in custom_sites.load()} == {a["id"], "two"}
        # importing again does not duplicate
        assert custom_sites.import_text(txt)["total"] == 2
        # replace mode + malformed backup
        assert custom_sites.import_text(txt, replace=True)["total"] == 2
        try:
            custom_sites.import_text("not json")
            raise AssertionError("expected ValueError")
        except ValueError:
            pass
    finally:
        custom_sites.PATH = old


def test_book_covers_kind_and_size():
    # PNG: 2x3
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8 + (2).to_bytes(4, "big") + (3).to_bytes(4, "big") + b"\x00" * 20
    assert book_covers.image_kind(png) == "png"
    assert book_covers.image_size(png) == (2, 3)
    # GIF: 4x5
    gif = b"GIF89a" + (4).to_bytes(2, "little") + (5).to_bytes(2, "little") + b"\x00" * 10
    assert book_covers.image_kind(gif) == "gif"
    assert book_covers.image_size(gif) == (4, 5)
    # WebP VP8X: 6x7 => stored w-1, h-1 in 24-bit fields at offsets 24 and 27
    vp8x = b"RIFF" + b"\x00" * 4 + b"WEBPVP8X" + b"\x00" * 12
    vp8x = vp8x[:24] + (5).to_bytes(3, "little") + (6).to_bytes(3, "little") + b"\x00" * 10
    assert book_covers.image_kind(vp8x) == "webp"
    assert book_covers.image_size(vp8x) == (6, 7)
    # JPEG SOF0: 8x9
    jpg = b"\xff\xd8\xff\xc0" + (11).to_bytes(2, "big") + b"\x08" + (9).to_bytes(2, "big") + (8).to_bytes(2, "big") + b"\x00" * 10
    assert book_covers.image_kind(jpg) == "jpeg"
    assert book_covers.image_size(jpg) == (8, 9)
    assert book_covers.image_kind(b"not a picture") == ""
    assert book_covers.image_size(b"not a picture") == (0, 0)


def test_dns_dash_helpers():
    assert dns_dash.block_pct({"queries": 100, "blocked": 34}) == 34.0
    assert dns_dash.block_pct({"queries": 0, "blocked": 5}) == 0.0
    assert dns_dash.block_pct({}) == 0.0
    line = dns_dash.summary_line({"queries": 3456, "blocked": 1175, "enabled": True})
    assert "34%" in line and "1,175" in line and "on" in line
    assert "paused" in dns_dash.summary_line({"queries": 10, "blocked": 1, "enabled": False})
    top = dns_dash.top_line([{"domain": "ads.example.com", "count": 120}, {"domain": "cdn.x.io", "count": 88}], 2)
    assert top == "ads.example.com 120, cdn.x.io 88"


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
