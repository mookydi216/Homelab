"""Tests for the seventeenth batch of TestMode-only improvements. Run: python test_improvements_batch17.py"""
from __future__ import annotations

import annas
import books_convert
import home
import profiles


# --------------------------------------------------------------------------- profiles
def test_profiles_perm_words_and_text():
    assert profiles.perm_word("view") == "View"
    assert profiles.perm_word("ai_full") == "Claude (full)"
    assert profiles.perm_word("weird") == "Weird"
    assert profiles.perms_text(["view"]) == "View"
    assert profiles.perms_text(["view", "cloud"]) == "View and Cloud"
    assert profiles.perms_text(["view", "cloud", "media"]) == "View, Cloud and Gallery"
    assert profiles.perms_text([]) == "no permissions"


def test_profiles_quota_profile_presets():
    gb = 1024 ** 3
    line = profiles.quota_line({"quota": 10 * gb, "used": 2 * gb, "dual": True, "duress": True})
    assert "2.0 GB used of 10.0 GB" in line and "mirrored" in line and "duress" in line
    assert "no limit" in profiles.quota_line({"quota": 0, "used": 500})
    assert profiles.profile_line({"name": "Ada", "perms": ["view", "cloud"]}) == "Ada - View and Cloud"
    choices = profiles.preset_choices()
    ids = {c["id"] for c in choices}
    assert "cloud" in ids and "family" in ids and "local-ai" in ids
    assert all(c["text"] and c["perms"] for c in choices)


# --------------------------------------------------------------------------- books_convert
def test_books_format_words_targets():
    assert books_convert.format_word(".pdf") == "PDF"
    assert books_convert.format_word(".epub") == "EPUB"
    assert books_convert.format_word(".cbz") == "Comic ZIP"
    assert books_convert.format_word(".xyz") == "XYZ"
    assert books_convert.target_label(".epub") == "an EPUB"
    assert books_convert.target_label(".pdf") == "a PDF"
    assert books_convert.needs_conversion("book.djvu") is True
    assert books_convert.needs_conversion("book.pdf") is False
    assert books_convert.needs_conversion("book.mobi", force=True) is True
    assert books_convert.needs_conversion("book.mobi", force=False) is False


def test_books_conversion_lines_source_kind():
    assert "already readable" in books_convert.conversion_line("book.pdf", None)
    assert "failed" in books_convert.conversion_line("book.djvu", None)
    assert "converted to PDF" in books_convert.conversion_line("book.djvu", "/x/book.pdf")
    assert books_convert.source_kind("book.pdf") == "none"
    assert books_convert.source_kind("notes.md") == "built-in"
    assert books_convert.source_kind("comic.cbr") == "archive"
    assert books_convert.source_kind("old.lit") == "Calibre"


# --------------------------------------------------------------------------- annas
def test_annas_book_file_helpers():
    assert annas.is_book_file("book.pdf") is True
    assert annas.is_book_file("book.epub") is True
    assert annas.is_book_file("movie.mp4") is False
    assert annas.is_book_file("noext") is False
    assert annas.ext_label("book.PDF") == "PDF"
    assert annas.ext_label("noext") == "FILE"
    assert "400 MB" in annas.size_cap_text()
    assert "PDF" in annas.result_line({"title": "A Book.pdf"})
    assert annas.result_line({"title": "No Extension"}) == "No Extension"
    assert annas.results_summary([{}, {}]) == {"count": 2, "text": "2 results"}
    assert annas.results_summary([]) == {"count": 0, "text": "no results"}


# --------------------------------------------------------------------------- home
def test_home_type_brightness_helpers():
    assert home.type_word("zigbee2mqtt") == "Zigbee"
    assert home.type_word("wled") == "WLED light"
    assert home.type_word("weird") == "WEIRD"
    assert home.brightness_text(255) == "100%"
    assert home.brightness_text(128) == "50%"
    assert home.brightness_text(0.5) == "50%"
    assert home.brightness_text(255, on=False) == "off"


def test_home_device_summary_helpers():
    dev = {"name": "Lamp", "type": "wled", "room": "Living"}
    line = home.device_line(dev, {"on": True})
    assert "Lamp" in line and "Living" in line and "WLED light" in line and "on" in line
    assert "state unknown" in home.device_line(dev, {})
    devices = {"d1": dev, "d2": {"name": "Plug", "type": "tasmota", "room": ""}}
    grouped = home.devices_by_room(devices)
    assert set(grouped) == {"Living", "Unassigned"} and grouped["Living"] == ["Lamp"]
    s = home.home_summary(devices)
    assert s["devices"] == 2 and s["rooms"] == 2 and s["by_type"]["WLED light"] == 1
    assert "2 devices in 2 rooms" == s["text"]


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
