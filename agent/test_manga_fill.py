"""Gap fill from the extra catalogs (2026-11-30): exact title match, most chapters wins, only missing numbers."""
from __future__ import annotations

import manga


def _search(q, n):
    return [{"id": "mangakatana:slime", "title": "Tensei Shitara Slime Datta Ken"},
            {"id": "mangahere:slime", "title": "Tensei Shitara Slime Datta Ken"},
            {"id": "weebcentral:diaries", "title": "The Slime Diaries - That Time I Got Reincarnated as a Slime"},
            {"id": "weebcentral:other", "title": "Totally Different Manga"}]


def _chapters(rid, limit):
    count = {"mangakatana:slime": 5, "mangahere:slime": 8, "weebcentral:diaries": 50, "weebcentral:other": 99}[rid]
    return [{"id": f"{rid}-{i}", "chapter": str(i), "lang": "en"} for i in range(1, count + 1)]


def test_exact_title_and_most_chapters():
    entry = {"title": "Tensei Shitara Slime datta Ken", "title_en": "That Time I Got Reincarnated as a Slime"}
    src = manga._fill_source("mdx-uuid", entry, search=_search, chapter_list=_chapters)
    assert src == "mangahere:slime"                     # the spin-off and an unrelated title never match
    assert entry["fill_count"] == 8
    # cached: a second call does not search again
    assert manga._fill_source("mdx-uuid", entry, search=lambda *a: 1 / 0, chapter_list=_chapters) == src


def test_no_match_is_cached_as_empty():
    entry = {"title": "Nothing Like It"}
    assert manga._fill_source("mdx", entry, search=_search, chapter_list=_chapters) == ""
    assert entry["fill_source"] == ""


def test_external_series_never_fill():
    assert manga._fill_source("weebcentral:abc", {"title": "x"}, search=_search, chapter_list=_chapters) == ""


def test_fill_gaps_downloads_only_missing(monkeypatch):
    got = []
    monkeypatch.setattr(manga, "_st", {"following": {"m1": {"title": "Tensei Shitara Slime datta Ken",
                                                            "fill_source": "mangahere:slime",
                                                            "fill_checked": 9e12}}})
    monkeypatch.setattr(manga, "_save", lambda: None)
    monkeypatch.setattr(manga, "_low_disk", lambda: False)
    monkeypatch.setattr(manga.manga_sources, "chapters", _chapters)
    monkeypatch.setattr(manga, "download", lambda mid, c, rescan=True, lang="": got.append((mid, c["chapter"])) or {})
    have = {"1", "2", "05"}
    added, total, err = manga._fill_gaps("m1", have)
    assert (added, total, err) == (5, 5, "")
    assert [c for _, c in got] == ["3", "4", "6", "7", "8"]
    assert all(mid == "m1" for mid, _ in got)          # saved under the MangaDex follow = the same folder


def test_prefetch_languages_batches(monkeypatch):
    calls = []

    def fake_get(path, params=None):
        calls.append(len(params["ids[]"]))
        return {"data": [{"id": i, "attributes": {"translatedLanguage": "es" if i.endswith("7") else "en"}}
                         for i in params["ids[]"]]}
    monkeypatch.setattr(manga, "_get", fake_get)
    monkeypatch.setattr(manga, "_LANG_CACHE", {})
    ids = [f"c{i}" for i in range(250)]
    assert manga._prefetch_languages(ids + ids[:10]) == 250
    assert calls == [100, 100, 50]                      # 3 calls instead of 250
    assert manga._LANG_CACHE["c7"] == "es" and manga._LANG_CACHE["c8"] == "en"


def test_fill_gaps_falls_through_to_the_next_catalog_when_one_is_dead(monkeypatch):
    """2026-12-03: MangaHere 404 on every page must not leave the series short - MangaKatana gets the chapters."""
    got = []
    monkeypatch.setattr(manga, "_st", {"following": {"m1": {"title": "Tensei Shitara Slime datta Ken",
                                                            "fill_source": "mangahere:slime", "fill_checked": 9e12}}})
    monkeypatch.setattr(manga, "_save", lambda: None)
    monkeypatch.setattr(manga, "_low_disk", lambda: False)
    monkeypatch.setattr(manga.manga_sources, "chapters", _chapters)
    monkeypatch.setattr(manga.manga_sources, "search", _search)

    def dl(mid, c, rescan=True, lang=""):
        if c["id"].startswith("mangahere"):
            raise manga.manga_sources.SourceError("MangaHere: 404 Client Error")
        got.append(c["id"])
        return {}
    monkeypatch.setattr(manga, "download", dl)
    have = {"1"}
    added, total, err = manga._fill_gaps("m1", have)
    assert added == 4 and set(got) == {f"mangakatana:slime-{i}" for i in (2, 3, 4, 5)}   # katana only has 1-5
    assert "MangaHere" in err or "404" in err                                             # the dead source is still reported
