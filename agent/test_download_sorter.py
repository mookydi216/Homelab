"""Tests for download_sorter.py - run: python test_download_sorter.py"""
from __future__ import annotations

import os
import tempfile
import zipfile
from pathlib import Path

import download_sorter as ds


def _setup():
    d = Path(tempfile.mkdtemp())
    dl, movies, music, books, shows = d / "dl", d / "Movies", d / "Music", d / "Books", d / "TV Shows"
    for x in (dl, movies, music, books, shows):
        x.mkdir()
    lib = {"movie": movies, "music": music, "book": books, "series": shows}
    s = ds.Sorter(d / "state.json", lambda: lib, {"/downloads": str(dl)})
    return d, dl, lib, s


def _put(p: Path, data: bytes = b"x") -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


class FakeQ:
    def __init__(self, torrents, files):
        self.t, self.f = torrents, files

    def torrents(self):
        return self.t

    def files(self, h):
        return [{"name": n} for n in self.f[h]]


def test_guessing():
    assert ds.guess_movie("The.Matrix.1999.1080p.BluRay.x264-GRP") == ("The Matrix", 1999)
    assert ds.guess_movie("Dune Part Two (2024) [2160p]") == ("Dune Part Two", 2024)
    for bad in ("Breaking.Bad.S01E01.720p", "Some Random Thing"):
        try:
            ds.guess_movie(bad)
            raise AssertionError(bad)
        except ds.Unsure:
            pass
    assert ds.guess_music("Pink Floyd - The Wall (1979) [FLAC]", []) == ("Pink Floyd", "The Wall")
    assert ds.guess_book("Andy Weir - Project Hail Mary.epub", []) == ("Andy Weir", "Project Hail Mary")
    assert ds.kind_of_files([Path("a.mkv"), Path("a.srt"), Path("sample.mkv")]) == "movie"
    assert ds.kind_of_files([Path("01.flac"), Path("02.flac"), Path("cover.jpg")]) == "music"
    assert ds.kind_of_files([Path("b.m4b")]) == "book" and ds.kind_of_files([Path("a.mkv"), Path("b.mkv")]) == ""


def test_movie_hardlinked_with_subtitles():
    d, dl, lib, s = _setup()
    _put(dl / "movies" / "The.Matrix.1999.1080p" / "The.Matrix.1999.1080p.mkv", b"v" * 100)
    _put(dl / "movies" / "The.Matrix.1999.1080p" / "Subs" / "English.srt")
    _put(dl / "movies" / "The.Matrix.1999.1080p" / "Subs" / "Portuguese.srt")
    _put(dl / "movies" / "The.Matrix.1999.1080p" / "sample.mkv")
    t = {"hash": "a" * 40, "name": "The.Matrix.1999.1080p", "save_path": "/downloads/movies", "category": "movies", "done": True}
    names = ["The.Matrix.1999.1080p/The.Matrix.1999.1080p.mkv", "The.Matrix.1999.1080p/Subs/English.srt",
             "The.Matrix.1999.1080p/Subs/Portuguese.srt", "The.Matrix.1999.1080p/sample.mkv"]
    sorted_ = []
    new = s.run_once(FakeQ([t], {t["hash"]: names}), sorted_.extend)
    assert new[0]["state"] == "sorted" and sorted_
    m = lib["movie"] / "The Matrix (1999)"
    film = m / "The Matrix (1999).mkv"
    assert film.exists() and os.path.samefile(film, dl / "movies" / "The.Matrix.1999.1080p" / "The.Matrix.1999.1080p.mkv")  # a hard link
    assert (m / "The Matrix (1999).en.srt").exists() and (m / "The Matrix (1999).pt.srt").exists() and not (m / "sample.mkv").exists()
    assert (dl / "movies" / "The.Matrix.1999.1080p" / "The.Matrix.1999.1080p.mkv").exists()  # never moved: seeding goes on
    assert s.run_once(FakeQ([t], {t["hash"]: names})) == []  # looked at once


def test_season_pack_filed_into_tv_shows_automatically():
    """Owner report 2026-11-26: 'Lost in Space (2018) S01-S03 REPACK ...' had no 'Move to series' choice."""
    d, dl, lib, s = _setup()
    name = "Lost in Space (2018) S01-S03 REPACK (1080p NF WEB-DL x265 10bit EAC3 Atmos 5.1 G"
    assert ds.guess_episode(name) == {"show": "Lost in Space", "seasons": [1, 2, 3]}
    assert ds.looks_like_series(name) and not ds.looks_like_series("The.Matrix.1999.1080p.BluRay")
    assert ds.guess_episode("Lost.in.Space.S01E01.mkv") == {"show": "Lost in Space", "season": 1, "episode": 1}
    assert ds.guess_episode("S03E08.mkv") == {"show": "", "season": 3, "episode": 8}
    folder = dl / "lost"
    for n, sub in (("Lost.in.Space.S01E01.mkv", "Lost in Space (2018) S01"),
                   ("Lost.in.Space.S02E03.mkv", "Lost in Space (2018) S02"),
                   ("S03E08.mkv", ""), ("Lost.in.Space.S01E01.srt", "Lost in Space (2018) S01")):
        _put(folder / sub / n)
    names = ["lost/Lost in Space (2018) S01/Lost.in.Space.S01E01.mkv",
             "lost/Lost in Space (2018) S02/Lost.in.Space.S02E03.mkv", "lost/S03E08.mkv",
             "lost/Lost in Space (2018) S01/Lost.in.Space.S01E01.srt"]
    t = {"hash": "7" * 40, "name": name, "save_path": "/downloads", "category": "", "done": True}
    r = s.handle(t, names)
    assert r["state"] == "sorted" and r["kind"] == "series"
    root = lib["series"] / "Lost in Space"
    assert (root / "Season 01" / "Lost.in.Space.S01E01.mkv").exists()
    assert (root / "Season 01" / "Lost.in.Space.S01E01.srt").exists()
    assert (root / "Season 02" / "Lost.in.Space.S02E03.mkv").exists()
    assert (root / "Season 03" / "S03E08.mkv").exists()
    assert (folder / "Lost in Space (2018) S01" / "Lost.in.Space.S01E01.mkv").exists()  # a hard link, seeding goes on


def test_unsure_tv_download_offers_move_to_series():
    d, dl, lib, s = _setup()
    name = "Lost in Space (2018) S01-S03 REPACK"
    t = {"hash": "8" * 40, "name": name, "save_path": "/not/where/qbit/says", "category": "", "done": True}
    r = s.handle(t, ["lost.mkv"])
    assert r["state"] == "unsure"
    actions = s.alerts()[0]["actions"]
    assert actions[0]["label"] == "Move to series" and actions[0]["body"] == {"kind": "series"}
    assert actions[0]["path"] == f"/v1/downloads/{'8' * 40}/sort"
    assert [a["label"] for a in actions[1:4]] == ["Sort as movie", "Sort as music", "Sort as book"]
    r = s.handle(t, ["lost.mkv"], "series")
    assert r["state"] == "unsure"   # still no files; the button itself is accepted, no crash


def test_music_and_epub_book():
    d, dl, lib, s = _setup()
    _put(dl / "Pink Floyd - The Wall (1979) [FLAC]" / "CD1" / "01 In the Flesh.flac")
    _put(dl / "Pink Floyd - The Wall (1979) [FLAC]" / "cover.jpg")
    t = {"hash": "b" * 40, "name": "Pink Floyd - The Wall (1979) [FLAC]", "save_path": "/downloads", "category": "", "done": True}
    r = s.handle(t, ["Pink Floyd - The Wall (1979) [FLAC]/CD1/01 In the Flesh.flac", "Pink Floyd - The Wall (1979) [FLAC]/cover.jpg"])
    assert r["state"] == "sorted" and r["kind"] == "music"
    assert (lib["music"] / "Pink Floyd" / "The Wall" / "CD1" / "01 In the Flesh.flac").exists() and (lib["music"] / "Pink Floyd" / "The Wall" / "cover.jpg").exists()
    epub = dl / "phm.epub"
    epub.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(epub, "w") as z:
        z.writestr("OEBPS/content.opf", '<package><metadata><dc:title>Project Hail Mary</dc:title><dc:creator>Andy Weir</dc:creator></metadata></package>')
    r = s.handle({"hash": "c" * 40, "name": "phm.epub", "save_path": "/downloads", "done": True}, ["phm.epub"])
    assert r["state"] == "sorted" and (lib["book"] / "Andy Weir" / "Project Hail Mary" / "phm.epub").exists()


def test_music_from_archive_metadata_sidecar():
    """Owner report 2026-11-21: Voyager1 has no tags and no 'Artist - Album' name, but its _meta.xml does."""
    d, dl, lib, s = _setup()
    folder = dl / "Voyager1"
    _put(folder / "Voyager-1_Launch_Commentary.mp3", b"m" * 20)
    _put(folder / "Voyager1_meta.xml",
         b'<metadata><mediatype>audio</mediatype><title>Voyager 1</title><creator>NASA</creator></metadata>')
    assert ds.guess_music("Voyager1", [folder / "Voyager-1_Launch_Commentary.mp3"]) == ("NASA", "Voyager 1")
    r = s.handle({"hash": "e" * 40, "name": "Voyager1", "save_path": "/downloads", "category": "", "done": True},
                 ["Voyager1/Voyager-1_Launch_Commentary.mp3", "Voyager1/Voyager1_meta.xml"])
    assert r["state"] == "sorted" and r["kind"] == "music"
    assert (lib["music"] / "NASA" / "Voyager 1" / "Voyager-1_Launch_Commentary.mp3").exists()
    assert (lib["music"] / "NASA" / "Voyager 1" / "Voyager1_meta.xml").exists()


def test_unsure_then_sorted_by_hand():
    d, dl, lib, s = _setup()
    _put(dl / "weird_clip.mkv")
    t = {"hash": "d" * 40, "name": "weird_clip.mkv", "save_path": "/downloads", "category": "", "done": True}
    r = s.handle(t, ["weird_clip.mkv"])
    assert r["state"] == "unsure" and (dl / "weird_clip.mkv").exists()
    al = s.alerts()
    assert al[0]["id"] == "sort:" + "d" * 12 and [a["body"].get("kind") for a in al[0]["actions"]][:3] == ["movie", "music", "book"]
    assert al[0]["actions"][0]["path"] == f"/v1/downloads/{'d' * 40}/sort"
    r = s.handle(t, ["weird_clip.mkv"], "movie", {"title": "Weird Clip", "year": 2020, "force": True})
    assert r["state"] == "sorted" and (lib["movie"] / "Weird Clip (2020)" / "Weird Clip (2020).mkv").exists() and s.alerts() == []
    s.handle({**t, "hash": "e" * 40}, ["weird_clip.mkv"])
    assert s.ignore("e" * 40) and s.alerts() == []


def test_never_overwrites_and_in_library():
    d, dl, lib, s = _setup()
    _put(dl / "Up.2009.mkv", b"new")
    _put(lib["movie"] / "Up (2009)" / "Up (2009).mkv", b"older and different")
    r = s.handle({"hash": "f" * 40, "name": "Up.2009.mkv", "save_path": "/downloads", "category": "movies", "done": True}, ["Up.2009.mkv"])
    assert r["files"][0]["how"] == "exists-different" and (lib["movie"] / "Up (2009)" / "Up (2009).mkv").read_bytes() == b"older and different"
    s2 = ds.Sorter(d / "s2.json", lambda: lib, {"/movies": str(lib["movie"])})
    _put(lib["movie"] / "Cars.2006" / "Cars.2006.mkv")
    r = s2.handle({"hash": "1" * 40, "name": "Cars.2006", "save_path": "/movies", "category": "movies", "done": True}, ["Cars.2006/Cars.2006.mkv"])
    assert r["state"] == "in_library" and not (lib["movie"] / "Cars (2006)").exists()
    assert s.host_path("/downloads/movies/x") == dl / "movies" / "x" and s.host_path("/other/x") == Path("/other/x")


def test_m4a_audiobook_vs_music():
    """Owner request 2026-11-20: .m4a audiobooks are books, .m4a albums stay music."""
    assert ds.kind_of_files([Path("b.m4b")]) == "book"
    assert ds.kind_of_files([Path("The Hobbit - Unabridged.m4a")]) == "book"        # the name says so
    assert ds.kind_of_files([Path("01 - In the Flesh.m4a"), Path("02 - The Wall.m4a")]) == "music"
    assert ds.kind_of_files([Path("01 In the Flesh.flac"), Path("02 The Wall.flac")]) == "music"
    assert ds.kind_of_files([Path("Dune (2021).mkv"), Path("Dune.m4a")]) == "movie"   # one video wins, as before
    assert ds.guess_book("Andy Weir - Project Hail Mary.m4a", []) == ("Andy Weir", "Project Hail Mary")
    assert ds.looks_like_audiobook([]) is False and ds.looks_like_audiobook([Path("a.mp3")]) is False
    # ffprobe cannot open a fake file -> no duration, no tag, no name hint: never a book
    assert ds.looks_like_audiobook([Path("01 - Intro.m4a")]) is False


def test_app_managed_categories_are_left_alone():
    import download_sorter as ds
    assert ds.managed_by("radarr") == "Radarr" and ds.managed_by("lazylibrarian-audio") == "LazyLibrarian"
    assert ds.managed_by("movies") == "" and ds.managed_by("") == ""


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} download sorter tests passed")
