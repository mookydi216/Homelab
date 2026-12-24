"""Audiobooks that do not share the e-book's file name (owner 2026-11-26).
Run: python test_audio_match.py"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import audio_match as am
import media_library as ml


def idx(names: list[str], size: int = 1234) -> dict[str, list[tuple[Path, str, int]]]:
    out: dict[str, list[tuple[Path, str, int]]] = {}
    for i, name in enumerate(names):
        p = Path("/audios") / name
        out[str(i)] = [(p, name.rsplit(".", 1)[-1], size + i)]
    return out


def test_title_keys_ignore_release_clutter() -> None:
    assert am.compact("The Cyberiad") == am.compact("cyberiad") == "cyberiad"
    assert am.compact("Mickey 7") == am.compact("Mickey7") == "mickey7"
    assert "mickey7" in am.candidates("Mickey7--A Novel")
    assert am.compact("All These Worlds (3)") == "alltheseworlds"
    assert am.compact("01-01-Introduction") == "0101introduction"   # a chapter, never a title
    assert "servicemodel" in am.candidates("Adrian Tchaikovsky - Service Model [67vbr].m4b")
    assert "andyweir" in am.candidates("Andy Weir - Project Hail Mary.m4b")


def test_pair_author_first_and_title_first_without_crossing_authors() -> None:
    books = [
        {"id": "b1", "title": "Service Model -- Adrian Tchaikovsky -- Tor -- hash -- Anna's Archive"},
        {"id": "b2", "title": "Project Hail Mary (Andy Weir) (z-librarysk, 1lib_260606_145927"},
        {"id": "b3", "title": "The Fall Of Hyperion -- Dan Simmons -- 1990 -- hash"},
        {"id": "b4", "title": "All These Worlds -- Dennis E. Taylor -- hash"},
    ]
    audios = idx(["Adrian Tchaikovsky - Service Model.m4b", "Andy Weir - Project Hail Mary.m4b",
                  "Fall of Hyperion.m4b", "All These Worlds (3) - AI narration.m4b",
                  "Andy Weir - Artemis.m4b", "01-01-Introduction.mp3"])
    got = am.pair(books, audios)
    owners = {p.name: bid for bid, rows in got.items() for _, p, _, _ in rows}
    assert owners["Adrian Tchaikovsky - Service Model.m4b"] == "b1"   # author first
    assert owners["Andy Weir - Project Hail Mary.m4b"] == "b2"        # messy parentheses on the book
    assert owners["Fall of Hyperion.m4b"] == "b3"                    # leading article
    assert owners["All These Worlds (3) - AI narration.m4b"] == "b4"
    assert "Andy Weir - Artemis.m4b" not in owners                   # author must not match a title
    assert "01-01-Introduction.mp3" not in owners                    # chapter files stay bare
    assert next(l for rows in got.values() for l, p, _, _ in rows if p.name.endswith("AI narration.m4b")) == "AI narration"


def test_wanted_hint_links_a_messy_release_to_its_book(tmp_path=None) -> None:
    books = [{"id": "b9", "title": "Mickey7--A Novel -- Edward Ashton -- hash"}]
    audios = idx(["MHZ.9781668098932.Mickey7.Unabridged.m4b"])
    assert am.pair(books, audios) == {}     # the release name alone is not enough
    hint = {"b9": {"title": "Mickey7 A Novel Edward Ashton", "at": 1}}
    got = am.pair(books, audios, wanted=hint)
    assert [p.name for rows in got.values() for _, p, _, _ in rows] == ["MHZ.9781668098932.Mickey7.Unabridged.m4b"]
    # 'unabridged' is a variant word, not a title word, so the hint has to be the search term.
    assert am.compact("MHZ.9781668098932.Mickey7.Unabridged") == "mhz9781668098932mickey7"


def test_joined_chapter_folder_title_links_to_its_ebook() -> None:
    """HG#6's joined audio has chapter names, not the book name; its folder carries the title."""
    books = [{"id": "b6", "title": "And Another Thing..."}]
    audios = idx(["And Another Thing Disc 1/01-04-Maybe Trillian didn't.mp3"])
    got = am.pair(books, audios)
    owners = {p.name: bid for bid, rows in got.items() for _, p, _, _ in rows}
    assert owners["01-04-Maybe Trillian didn't.mp3"] == "b6"
    # A generic folder must never become a title match.
    generic = idx(["Audio/01-01-Introduction.mp3"])
    assert am.pair(books, generic) == {}


def test_series_number_reads_the_volume_but_not_years_or_chapters() -> None:
    assert am.series_number("Carl's Doomsday Scenario Dungeon Crawler Carl, Book 2") == 2
    assert am.series_number("DungeonCrawlerCarlBook4_ep7") == 4
    assert am.series_number("This Inevitable Ruin꞉ Dungeon Crawler Carl, Book 7 [B0DK282SYV]") == 7
    assert am.series_number("Some Series Vol. 12 (retail)") == 12
    assert am.series_number("Dungeon Crawler Carl [B0DM67WR2V]") is None   # no volume marker
    assert am.series_number("Project Hail Mary (2017)") is None           # a year, not a volume
    assert am.series_number("01-04-Maybe Trillian didn't") is None        # a chapter, not a volume


def test_hint_does_not_cross_series_volumes() -> None:
    """Owner 2026-12-01: Book 1 of Dungeon Crawler Carl must not borrow Books 2-8's audio.

    A loose "Dungeon Crawler Carl" hint used to match every volume because the word "dungeon"
    appears in all of them; the saved volume number now keeps each release on its own book.
    """
    books = [
        {"id": "b1", "title": "Dungeon Crawler Carl"},
        {"id": "b2", "title": "Carl's Doomsday Scenario"},
        {"id": "b8", "title": "A Parade of Horribles"},
    ]
    audios = idx([
        "Dungeon Crawler Carl Dungeon Crawler Carl, Book 1.m4b",
        "Carl's Doomsday Scenario Dungeon Crawler Carl, Book 2.m4b",
        "A Parade of Horribles - Dungeon Crawler Carl, Book 8.m4b",
    ])
    saved = {"b1": {"title": "Dungeon Crawler Carl", "number": 1},
             "b2": {"title": "Carl's Doomsday Scenario", "number": 2},
             "b8": {"title": "A Parade of Horribles", "number": 8}}
    hint = {"b1": {"title": "Dungeon Crawler Carl", "at": 1},
            "b2": {"title": "Carl's Doomsday Scenario", "at": 1},
            "b8": {"title": "A Parade of Horribles", "at": 1}}
    got = am.pair(books, audios, saved=saved, wanted=hint)
    owners = {p.name: bid for bid, rows in got.items() for _, p, _, _ in rows}
    assert owners["Dungeon Crawler Carl Dungeon Crawler Carl, Book 1.m4b"] == "b1"
    assert owners["Carl's Doomsday Scenario Dungeon Crawler Carl, Book 2.m4b"] == "b2"
    assert owners["A Parade of Horribles - Dungeon Crawler Carl, Book 8.m4b"] == "b8"
    assert [p.name for _, p, _, _ in got.get("b1", [])] == ["Dungeon Crawler Carl Dungeon Crawler Carl, Book 1.m4b"]
    # A release with no volume marker is still allowed to attach to a numbered book.
    loose = idx(["Dungeon Crawler Carl [B0DM67WR2V].m4b"])
    got2 = am.pair(books, loose, saved=saved, wanted=hint)
    assert [p.name for rows in got2.values() for _, p, _, _ in rows] == ["Dungeon Crawler Carl [B0DM67WR2V].m4b"]


def test_remembered_hint_survives_the_json_round_trip() -> None:
    """The grab route calls remember(); a hint it wrote must not be filtered out on the next scan."""
    import tempfile
    old_file = am.HINT_FILE
    try:
        with tempfile.TemporaryDirectory() as t:
            am.HINT_FILE = Path(t) / "audio-wanted.json"
            am.remember("b9", "Mickey7 A Novel Edward Ashton")
            hints = am._load_hints()
            assert hints["b9"]["book"] == "b9"
            books = [{"id": "b9", "title": "Mickey7--A Novel -- Edward Ashton -- hash"}]
            audios = idx(["MHZ.9781668098932.Mickey7.Unabridged.m4b"])
            got = am.pair(books, audios, wanted=hints)
            assert [p.name for rows in got.values() for _, p, _, _ in rows] == [
                "MHZ.9781668098932.Mickey7.Unabridged.m4b"]
    finally:
        am.HINT_FILE = old_file


def test_joined_audio_replaces_the_individual_chapter_versions() -> None:
    """Once a chapter set is joined, the e-book offers one audiobook, not one 'version' per MP3."""
    import audio_join
    import book_meta
    old_meta, old_hints = book_meta.all, am._load_hints
    book_meta.all = lambda: {}
    am._load_hints = lambda: {}
    try:
        with tempfile.TemporaryDirectory() as t:
            root = (Path(t) / "books").resolve()
            joined = Path(t) / "joined"
            folder_rel = "Hyperion Audio/And Another Thing Disc 1"
            folder = root / folder_rel
            folder.mkdir(parents=True)
            joined.mkdir()
            book = root / "And Another Thing... -- Eoin Colfer -- 6.epub"
            book.write_bytes(b"ebook")
            parts = []
            for n in range(1, 4):
                part = folder / f"01-0{n}-Chapter {n}.mp3"
                part.write_bytes(b"x" * (100 + n))
                parts.append(part)
            lib = ml.Library({"books": [str(root)]})
            gid = lib.make_id(root, folder_rel + "/And Another Thing Disc 1.joined")
            out = joined / f"{gid}.mp3"   # audio_join keeps the source family: MP3 parts -> MP3 join
            out.write_bytes(b"y" * 1000)
            (joined / f"{gid}.json").write_text(json.dumps({
                "sig": audio_join._sig(parts), "title": "And Another Thing Disc 1",
                "parts": [str(p) for p in parts]}), encoding="utf-8")
            lib.join_dir = joined

            rows = lib.scan("books", force=True)
            assert len(rows) == 1
            row = rows[0]
            assert row["audio_ext"] == "mp3" and row["audio_size"] == 1000
            assert len(row["audio_variants"]) == 1 and row["audio_variants"][0]["key"] == ""
            assert lib.audio_for(book).resolve() == out.resolve()
            audio = lib.audiobooks(force=True)
            assert len(audio) == 1 and audio[0]["id"] == gid and audio[0]["parts"] == 3
            assert audio[0]["book"] == row["id"]
    finally:
        book_meta.all = old_meta
        am._load_hints = old_hints


def test_scan_and_audiobook_list_share_the_link() -> None:
    import book_meta
    old_meta = book_meta.all
    old_hints = am._load_hints
    book_meta.all = lambda: {}                         # no live metadata in the test
    am._load_hints = lambda: {}
    try:
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / "books"
            (root / "Author").mkdir(parents=True)
            (root / "Service Model -- Adrian Tchaikovsky -- Tor -- hash.azw3").write_bytes(b"book")
            (root / "Author" / "Adrian Tchaikovsky - Service Model.m4b").write_bytes(b"audio")
            lib = ml.Library({"books": [str(root)]})
            rows = lib.scan("books", force=True)
            assert len(rows) == 1 and rows[0]["audio_size"] == 5
            assert rows[0]["audio_ext"] == "m4b"
            book_id = rows[0]["id"]
            assert lib.audio_for(lib.find("books", book_id)).name.endswith(".m4b")
            audio = lib.audiobooks(force=True)
            assert len(audio) == 1 and audio[0]["has_book"] and audio[0]["book"] == book_id
    finally:
        book_meta.all = old_meta
        am._load_hints = old_hints
