"""Tests for book_series_check.py - Task 8A reusable series check."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import book_series_check as bsc


class FakeLib:
    def __init__(self, rows: list[dict], files: dict[str, Path | str] | None = None):
        self._rows = rows
        self._files = {k: Path(v) for k, v in (files or {}).items()}

    def scan(self, kind: str, force: bool = False) -> list[dict]:
        assert kind == "books"
        return list(self._rows)

    def find(self, kind: str, iid: str) -> Path | None:
        assert kind == "books"
        return self._files.get(iid)


def make_epub(path: Path, *, title="", author="", series="", series_index="", extra_meta: str = "") -> Path:
    import xml.sax.saxutils as sx
    opf = f"""<?xml version='1.0' encoding='utf-8'?>
<package xmlns='http://www.idpf.org/2007/opf' version='3.0' unique-identifier='id'>
  <metadata xmlns:dc='http://purl.org/dc/elements/1.1/' xmlns:opf='http://www.idpf.org/2007/opf'>
    <dc:title>{sx.escape(title)}</dc:title>
    <dc:creator>{sx.escape(author)}</dc:creator>
    <meta name='calibre:series' content="{sx.escape(series, {'\"': '&quot;'})}"/>
    <meta name='calibre:series_index' content="{sx.escape(str(series_index), {'\"': '&quot;'})}"/>
    {extra_meta}
  </metadata>
</package>"""
    container = """<?xml version='1.0'?>
<container version='1.0' xmlns='urn:oasis:names:tc:opendocument:xmlns:container'>
  <rootfiles><rootfile full-path='OEBPS/content.opf' media-type='application/oebps-package+xml'/></rootfiles>
</container>"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("META-INF/container.xml", container)
        z.writestr("OEBPS/content.opf", opf)
        z.writestr("mimetype", "application/epub+zip")
    return path


def test_filename_bracket_series_and_mangled_chars():
    row = {
        "id": "b1",
        "name": "[Dungeon Crawler Carl _2 - Dungeon Crawler Carl _2] Carl&_039_s Doomsday Scenario{Matt Dinniman}(2020).epub",
        "title": "Carl&_039_s Doomsday Scenario",
        "folder": "Downloaded",
        "ext": "epub",
        "size": 100,
        "audio_size": 0,
    }
    report = bsc.collect(FakeLib([row]), saved={})
    r = report["rows"][0]
    assert r["proposed"]["series"] == "Dungeon Crawler Carl"
    assert r["proposed"]["number"] == 2
    assert "Carl's Doomsday Scenario" in r["proposed"]["title"]
    assert r["proposed"]["author"] == "Matt Dinniman"


def test_filename_series_book_n_pattern():
    row = {"id": "b2", "name": "The Restaurant at the End of the Universe_ Hitchhiker's Guide to the Galaxy, Book 2.epub",
           "title": "x", "folder": "", "ext": "epub", "size": 1, "audio_size": 0}
    r = bsc.collect(FakeLib([row]), saved={})["rows"][0]
    assert r["proposed"]["series"] == "Hitchhiker's Guide to the Galaxy"
    assert r["proposed"]["number"] == 2


def test_filename_paren_and_trailing_number():
    row1 = {"id": "p1", "name": "Something (Murderbot Diaries #3).epub", "title": "Something", "folder": "", "ext": "epub", "size": 1, "audio_size": 0}
    row2 = {"id": "p2", "name": "Rogue Protocol (3).epub", "title": "Rogue Protocol (3)", "folder": "", "ext": "epub", "size": 1, "audio_size": 0}
    report = bsc.collect(FakeLib([row1, row2]), saved={})
    assert report["rows"][0]["proposed"]["series"] == "Murderbot Diaries"
    assert report["rows"][0]["proposed"]["number"] == 3
    # Trailing number gives number; series may be unknown without more context.
    assert report["rows"][1]["proposed"]["number"] == 3


def test_real_dcc_bracket_no_number_uses_book_n_in_title():
    rows = [
        {"id": "7d7301413eebd3e4", "name": "[Dungeon Crawler Carl - Dungeon Crawler Carl] The Dungeon Anarchist&_039_s Cookbook_ Dungeon Crawler Carl Book 3{Matt Dinniman}(2021, Dandy.epub", "title": "x", "folder": "Downloaded", "ext": "epub", "size": 1, "audio_size": 0},
        {"id": "4674f02449f87419", "name": "[Dungeon Crawler Carl - Dungeon Crawler Carl] This Inevitable Ruin_ Dungeon Crawler Carl Book 7{Matt Dinniman}(2024, Dandy House){107257437}.epub", "title": "x", "folder": "Downloaded", "ext": "epub", "size": 1, "audio_size": 0},
    ]
    report = bsc.collect(FakeLib(rows), saved={})
    by_id = {r["id"]: r["proposed"] for r in report["rows"]}
    assert by_id["7d7301413eebd3e4"]["series"] == "Dungeon Crawler Carl"
    assert by_id["7d7301413eebd3e4"]["number"] == 3
    assert by_id["7d7301413eebd3e4"]["title"] == "The Dungeon Anarchist's Cookbook"
    assert by_id["4674f02449f87419"]["series"] == "Dungeon Crawler Carl"
    assert by_id["4674f02449f87419"]["number"] == 7
    assert by_id["4674f02449f87419"]["title"] == "This Inevitable Ruin"


def test_hitchhikers_known_title_matching_and_box_set_not_misclassified(tmp_path: Path):
    # Book 1: OPF has messy title and wrong series number, but known title should win.
    book1 = make_epub(tmp_path / "h1.epub", title="1. The Hitch Hikers Guide to Galaxy", author="Douglas Adams",
                      series="The Hitchhiker's Guide to the Galaxy", series_index="128")
    # Book 2: only OPF title/author identify it.
    book2 = make_epub(tmp_path / "h2.epub", title="The Restaurant at the End of the Universe", author="Douglas Adams")
    # Genuine 5-book box set - must not become "And Another Thing".
    box = make_epub(tmp_path / "box.epub", title="The Ultimate Hitchhiker's Guide to the Galaxy: Five Novels in One Outrageous Volume",
                    author="Douglas Adams", series="The Hitchhiker's Guide to the Galaxy", series_index="1")
    rows = [
        {"id": "964a388f1796dfde", "name": "The Hitch Hikers Guide to Galaxy.epub", "title": "x", "folder": "", "ext": "epub", "size": 1, "audio_size": 0},
        {"id": "h2id", "name": "restaurant.epub", "title": "restaurant", "folder": "", "ext": "epub", "size": 1, "audio_size": 0},
        {"id": "8011b30eb52a088c", "name": "Douglas Adams 5 Books Set.epub", "title": "x", "folder": "", "ext": "epub", "size": 1, "audio_size": 0},
    ]
    files = {"964a388f1796dfde": book1, "h2id": book2, "8011b30eb52a088c": box}
    report = bsc.collect(FakeLib(rows, files=files), saved={})
    by_id = {r["id"]: r["proposed"] for r in report["rows"]}
    assert by_id["964a388f1796dfde"]["series"] == "Hitchhiker's Guide to the Galaxy"
    assert by_id["964a388f1796dfde"]["number"] == 1
    assert by_id["964a388f1796dfde"]["title"] == "The Hitchhiker's Guide to the Galaxy"
    assert by_id["h2id"]["series"] == "Hitchhiker's Guide to the Galaxy"
    assert by_id["h2id"]["number"] == 2
    assert by_id["h2id"]["title"] == "The Restaurant at the End of the Universe"
    # Box set should remain a box set, not book 6.
    assert canonical_series(by_id["8011b30eb52a088c"]["series"]) == "Hitchhiker's Guide to the Galaxy" if False else by_id["8011b30eb52a088c"]["series"] in ("Hitchhiker's Guide to the Galaxy", "The Hitchhiker's Guide to the Galaxy")
    assert by_id["8011b30eb52a088c"]["number"] == 0
    assert "box set detected" in report["rows"][2]["reason"].lower() or "five novels" in by_id["8011b30eb52a088c"]["title"].lower()


def test_murderbot_known_titles_and_rapport_unnumbered(tmp_path: Path):
    # Rapport is a short story, not in 8-book order; do not assign a wrong number.
    rapport = make_epub(tmp_path / "rapport.epub", title="Rapport: Friendship, Solidarity, Communion, Empathy",
                        author="Martha Wells", series="The Murderbot Diaries", series_index="7.5")
    rows = [
        {"id": "ec802e3c1f420ff0", "name": "All Systems Red (The Murderbot Diaries) -- Martha Wells -- 2017 -- Tom Doherty Associates.fb2", "title": "All Systems Red (The Murderbot Diaries) -- Martha Wells", "folder": "", "ext": "fb2", "size": 1, "audio_size": 0},
        {"id": "1fced29d707dc5c3", "name": "All Systems Red (The Murderbot Diaries) -- Martha Wells -- 2017 -- Tom Doherty Associates -- Anna’s Archive.fb2", "title": "All Systems Red (The Murderbot Diaries) -- Martha Wells", "folder": "", "ext": "fb2", "size": 1, "audio_size": 0},
        {"id": "29adbd73cc7be210", "name": "Artificial Condition_ The Murderbot Diaries -- Martha Wells.azw3", "title": "Artificial Condition_ The Murderbot Diaries -- Martha Wells", "folder": "", "ext": "azw3", "size": 1, "audio_size": 0},
        {"id": "60e8aa73cbe91a61", "name": "Fugitive Telemetry_ 6 (The Murderbot Diaries) -- Martha Wells.azw3", "title": "Fugitive Telemetry_ 6 (The Murderbot Diaries) -- Martha Wells", "folder": "", "ext": "azw3", "size": 1, "audio_size": 0},
        {"id": "8ecb49d67c68fbe8", "name": "Rogue Protocol_ The Murderbot Diaries -- Martha Wells.azw3", "title": "Rogue Protocol_ The Murderbot Diaries -- Martha Wells", "folder": "", "ext": "azw3", "size": 1, "audio_size": 0},
        {"id": "68381d6fd03997e9", "name": "Platform Decay (The Murderbot Diaries) -- Martha Wells.epub", "title": "Platform Decay (The Murderbot Diaries) -- Martha Wells", "folder": "", "ext": "epub", "size": 1, "audio_size": 0},
        {"id": "53a59c7d0ba4d34a", "name": "Rapport -- Martha Wells.epub", "title": "Rapport", "folder": "", "ext": "epub", "size": 1, "audio_size": 0},
    ]
    files = {"53a59c7d0ba4d34a": rapport}
    report = bsc.collect(FakeLib(rows, files=files), saved={})
    by_id = {r["id"]: r["proposed"] for r in report["rows"]}
    assert by_id["ec802e3c1f420ff0"]["series"] == "Murderbot Diaries"
    assert by_id["ec802e3c1f420ff0"]["number"] == 1
    assert by_id["1fced29d707dc5c3"]["number"] == 1
    assert by_id["29adbd73cc7be210"]["number"] == 2
    assert by_id["60e8aa73cbe91a61"]["number"] == 6
    assert by_id["8ecb49d67c68fbe8"]["number"] == 3
    assert by_id["68381d6fd03997e9"]["number"] == 8
    assert by_id["53a59c7d0ba4d34a"]["series"] == "Murderbot Diaries"
    assert by_id["53a59c7d0ba4d34a"]["number"] == ""  # not in 8-book order


def test_duplicate_not_grouped_when_titles_explicitly_different():
    rows = [
        {"id": "43e54fba29376f99", "name": "[The Culture 5 - The Culture 5] Excession{Iain Banks}.epub", "title": "Excession", "folder": "", "ext": "epub", "size": 514640, "audio_size": 0},
        {"id": "87b54c5963e02c31", "name": "[The Culture 5 - The Culture 5] Inversions{Banks, Iain M}.epub", "title": "Inversions", "folder": "", "ext": "epub", "size": 323279, "audio_size": 0},
    ]
    report = bsc.collect(FakeLib(rows), saved={})
    assert report["duplicates"] == []


def test_epub_opf_overrides_and_fills(tmp_path: Path):
    epub = make_epub(tmp_path / "book.epub", title="All Systems Red", author="Martha Wells",
                     series="The Murderbot Diaries", series_index="1")
    row = {"id": "e1", "name": "random-name.epub", "title": "random-name", "folder": "", "ext": "epub", "size": 10, "audio_size": 0}
    report = bsc.collect(FakeLib([row], files={"e1": epub}), saved={})
    p = report["rows"][0]["proposed"]
    assert p["title"] == "All Systems Red"
    assert p["author"] == "Martha Wells"
    assert p["series"] == "Murderbot Diaries"
    assert p["number"] == 1


def test_details_fn_used_only_when_unresolved(tmp_path: Path):
    calls = []

    def details_fn(q):
        calls.append(q)
        return {"title": "Resolved", "author": "A", "categories": ["series:Murderbot Diaries"]}

    # Unresolved: no series/number
    row = {"id": "d1", "name": "Unknown Book.epub", "title": "Unknown Book", "folder": "", "ext": "epub", "size": 1, "audio_size": 0}
    report = bsc.collect(FakeLib([row]), saved={}, details_fn=details_fn)
    assert calls  # was called
    assert report["rows"][0]["proposed"]["series"] == "Murderbot Diaries"

    calls.clear()
    # Resolved by filename - should not call details_fn
    row2 = {"id": "d2", "name": "[Dungeon Crawler Carl 1 - Dungeon Crawler Carl 1] Dungeon Crawler Carl.epub",
            "title": "x", "folder": "", "ext": "epub", "size": 1, "audio_size": 0}
    bsc.collect(FakeLib([row2]), saved={}, details_fn=details_fn)
    assert calls == []


def test_known_orders_and_missing_volumes():
    rows = [
        {"id": "h1", "name": "The Hitchhiker's Guide to the Galaxy.epub", "title": "The Hitchhiker's Guide to the Galaxy", "folder": "", "ext": "epub", "size": 1, "audio_size": 0},
        {"id": "h2", "name": "[Hitchhiker's Guide to the Galaxy 2] The Restaurant at the End of the Universe.epub", "title": "x", "folder": "", "ext": "epub", "size": 1, "audio_size": 0},
    ]
    report = bsc.collect(FakeLib(rows), saved={})
    missing = {m["series"]: m for m in report["missing"]}
    assert "Hitchhiker's Guide to the Galaxy" in missing
    miss_nums = missing["Hitchhiker's Guide to the Galaxy"]["missing_numbers"]
    assert 1 not in miss_nums  # present by title match
    assert 2 not in miss_nums
    assert 3 in miss_nums and 6 in miss_nums


def test_young_zaphod_no_number():
    row = {"id": "z1", "name": "Young Zaphod Plays It Safe.epub", "title": "Young Zaphod Plays It Safe", "folder": "", "ext": "epub", "size": 1, "audio_size": 0}
    p = bsc.collect(FakeLib([row]), saved={})["rows"][0]["proposed"]
    assert p["series"] == "Hitchhiker's Guide to the Galaxy"
    assert p["number"] == ""


def test_bobiverse_folder_spelling():
    row = {"id": "bob1", "name": "We Are Legion.epub", "title": "We Are Legion", "folder": "bobyverse/We Are Legion", "ext": "epub", "size": 1, "audio_size": 0}
    p = bsc.collect(FakeLib([row]), saved={})["rows"][0]["proposed"]
    assert p["series"] == "Bobiverse"


def test_forgotten_colony_box_set():
    row = {"id": "fc", "name": "Forgotten Colony The Complete Series.epub", "title": "Forgotten Colony: The Complete Series", "folder": "", "ext": "epub", "size": 1, "audio_size": 0}
    p = bsc.collect(FakeLib([row]), saved={})["rows"][0]["proposed"]
    assert p["series"] == "Forgotten Colony"
    assert p["number"] == 0
    assert p["title"] == "Forgotten Colony 1-5 (complete)"


def test_duplicates_same_series_number_suggest_keep():
    rows = [
        {"id": "d1", "name": "All Systems Red.epub", "title": "All Systems Red", "folder": "", "ext": "epub", "size": 100, "audio_size": 0},
        {"id": "d2", "name": "All Systems Red (2).epub", "title": "All Systems Red", "folder": "", "ext": "mobi", "size": 200, "audio_size": 5000},
    ]
    # Force same proposed series/number through saved metadata.
    saved = {
        "d1": {"title": "All Systems Red", "author": "Martha Wells", "series": "Murderbot Diaries", "number": 1},
        "d2": {"title": "All Systems Red", "author": "Martha Wells", "series": "Murderbot Diaries", "number": 1},
    }
    report = bsc.collect(FakeLib(rows), saved=saved)
    assert len(report["duplicates"]) == 1
    dup = report["duplicates"][0]
    assert set(dup["ids"]) == {"d1", "d2"}
    assert dup["suggest_keep"] == "d2"  # has audio attached
    assert "audio attached > EPUB > larger file" in dup["suggest_keep_reason"]


def test_duplicate_prefers_epub_over_larger_non_epub():
    rows = [
        {"id": "a", "name": "Book.epub", "title": "Book", "folder": "", "ext": "epub", "size": 100, "audio_size": 0},
        {"id": "b", "name": "Book.mobi", "title": "Book", "folder": "", "ext": "mobi", "size": 9999, "audio_size": 0},
    ]
    saved = {
        "a": {"title": "Book", "author": "X", "series": "S", "number": 1},
        "b": {"title": "Book", "author": "X", "series": "S", "number": 1},
    }
    dup = bsc.collect(FakeLib(rows), saved=saved)["duplicates"][0]
    assert dup["suggest_keep"] == "a"


def test_summary_counts():
    rows = [
        {"id": "1", "name": "[Dungeon Crawler Carl 1] Dungeon Crawler Carl.epub", "title": "x", "folder": "", "ext": "epub", "size": 1, "audio_size": 0},
        {"id": "2", "name": "No Series Book.epub", "title": "No Series Book", "folder": "", "ext": "epub", "size": 1, "audio_size": 0},
    ]
    report = bsc.collect(FakeLib(rows), saved={})
    s = bsc.summary(report)
    assert s["total"] == 2
    assert s["with_series"] == 1
    assert s["without_series"] == 1
    assert s["changed"] >= 1
    assert s["duplicates"] == 0
    assert isinstance(s["missing_series_volumes"], int)


def test_check_file_returns_proposal(tmp_path: Path):
    epub = make_epub(tmp_path / "x.epub", title="T", author="A", series="Dungeon Crawler Carl", series_index="3")
    out = bsc.check_file(None, epub)
    assert out["title"] == "T"
    assert out["author"] == "A"
    assert out["series"] == "Dungeon Crawler Carl"
    assert out["number"] == 3
    assert out["file"] == "x.epub"


def test_collect_report_shape():
    row = {"id": "id1", "name": "Book.epub", "title": "Book", "folder": "F", "ext": "epub", "size": 5, "audio_size": 0}
    report = bsc.collect(FakeLib([row]), saved={})
    assert set(report.keys()) == {"rows", "duplicates", "missing", "summary"}
    r = report["rows"][0]
    assert {"id", "file", "folder", "ext", "size", "audio_size", "current", "proposed", "reason", "changed"} <= set(r.keys())
    assert {"title", "author", "series", "number"} <= set(r["current"].keys())
    assert {"title", "author", "series", "number"} <= set(r["proposed"].keys())


def test_second_pass_series_aliases_and_order_corrections():
    rows = [
        {"id": "r1", "name": "[Culture 9 - Culture 9] Culture 9 Surface Detail.epub", "title": "Surface Detail", "folder": "", "ext": "epub", "size": 1, "audio_size": 0},
        {"id": "r2", "name": "Old Man&_039_s War 6_The End of all Things.epub", "title": "The End of All Things", "folder": "", "ext": "epub", "size": 1, "audio_size": 0},
        {"id": "r3", "name": "[Rama 2] Clarke, Arthur C. - Rama II.epub", "title": "Rama II", "folder": "", "ext": "epub", "size": 1, "audio_size": 0},
        {"id": "r4", "name": "Red Seas Under Red Skies.epub", "title": "Red Seas Under Red Skies", "folder": "", "ext": "epub", "size": 1, "audio_size": 0},
        {"id": "r5", "name": "Off to Be the Wizard - 2 - Spell or High Water.epub", "title": "Spell or High Water", "folder": "", "ext": "epub", "size": 1, "audio_size": 0},
    ]
    by_id = {r["id"]: r["proposed"] for r in bsc.collect(FakeLib(rows), saved={})["rows"]}
    assert (by_id["r1"]["series"], by_id["r1"]["number"]) == ("The Culture", 9)
    assert (by_id["r2"]["series"], by_id["r2"]["number"]) == ("Old Man's War", 6)
    assert (by_id["r3"]["series"], by_id["r3"]["number"]) == ("Rama", 2)
    assert (by_id["r4"]["series"], by_id["r4"]["number"]) == ("Gentleman Bastard", 2)
    assert (by_id["r5"]["series"], by_id["r5"]["number"]) == ("Magic 2.0", 2)
