"""Owner 2026-11-29: at least five manga catalogs besides MangaDex, all English-only and namespaced.

These tests use fake HTML/JS so they never touch the network or a real library. Every source must keep its
own id space, accept only known image hosts, and survive one site's outage without hiding the others.
"""
from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

import pytest

ms: Any = None


@pytest.fixture(autouse=True)
def _lazy() -> None:
    global ms
    ms = importlib.import_module("manga_sources")


def test_six_sources_are_registered_and_namespaced() -> None:
    assert len(ms.SOURCES) >= 6
    for key in ("weebcentral", "mangakatana", "mangapill", "mangatown", "mangahere", "asura"):
        assert key in ms.SOURCES
        mid = ms.make_id(key, "abc123")
        assert ms.split_id(mid) == (key, "abc123")
        assert ms.is_external(mid)
    assert ms.split_id("00000000-0000-0000-0000-000000000000") is None
    assert not ms.is_external("00000000-0000-0000-0000-000000000000")


def test_referers_and_image_hosts_are_allowlisted() -> None:
    assert ms.referer_for("https://i1.mangakatana.com/token/x/0.jpg") == "https://mangakatana.com/"
    assert ms.referer_for("https://cdn.readdetectiveconan.com/file/mangap/3156/1.jpg") == "https://mangapill.com/"
    assert ms.referer_for("https://official.lowee.us/manga/Series/0001-001.png") == "https://weebcentral.com/"
    assert ms.referer_for("https://cdn.asurascans.com/asura-images/chapters/x/1/001.webp?v=1") == "https://asurascans.com/"
    assert ms.referer_for("https://example.test/not-a-manga.jpg") == ""
    html = "['https://official.lowee.us/ok.png','//tracker.test/bad.gif','https://evil.test/no.png']"
    assert ms._urls_from(html, "weebcentral") == ["https://official.lowee.us/ok.png"]


def test_search_skips_a_broken_source_and_keeps_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*a: Any, **k: Any) -> None:
        raise ms.SourceError("site is down")

    for site in list(ms._SEARCH):   # every catalog, also ones added later: this test must not reach the network
        monkeypatch.setitem(ms._SEARCH, site, broken)

    def alive(query: str, limit: int) -> list[dict[str, Any]]:
        return [ms._row("mangahere", "no_game_no_life", "No Game No Life", "https://www.mangahere.cc/manga/no_game_no_life/")]

    monkeypatch.setitem(ms._SEARCH, "mangahere", alive)
    ms._SEARCH_CACHE.clear()
    rows = ms.search_all("No Game No Life", 20)
    assert len(rows) == 1
    assert rows[0]["id"] == "mangahere:no_game_no_life"
    assert rows[0]["title"] == "No Game No Life"


def test_mangakatana_search_reads_the_result_list_only(monkeypatch: pytest.MonkeyPatch) -> None:
    html = ('<a href="https://mangakatana.com/manga/x/c1">First Chapter</a><div id="book_list"><div class="item">'
            '<div class="wrap_img"><a href="https://mangakatana.com/manga/no-game-no-life.10235">'
            '<img src="https://mangakatana.com/imgs/cover/a.jpg"></a></div>'
            '<h3 class="title"><a href="https://mangakatana.com/manga/no-game-no-life.10235">No Game No Life</a></h3>'
            '<a href="https://mangakatana.com/manga/no-game-no-life.10235/fc">First Chapter</a></div></div>')
    monkeypatch.setattr(ms, "_fetch", lambda *a, **k: (html, "https://mangakatana.com/?search=x"))
    rows = ms._katana_search("No Game No Life", 20)
    assert [(r["id"], r["title"], r["cover"]) for r in rows] == [
        ("mangakatana:no-game-no-life.10235", "No Game No Life", "https://mangakatana.com/imgs/cover/a.jpg")]


def test_mangakatana_exact_hit_redirect_is_one_series_not_its_share_links(monkeypatch: pytest.MonkeyPatch) -> None:
    # 2026-12-06 owner screenshot: "Bus for Two" listed Facebook, Twitter and First Chapter as series.
    html = ('<h1 class="heading">Futari Bus</h1><div class="cover"><img src="https://mangakatana.com/imgs/c.jpg"></div>'
            '<div class="summary"><p>Shunpei rides the same bus every day.</p></div>'
            '<a href="https://mangakatana.com/manga/futari-bus.27683&t=Futari">Facebook</a>'
            '<a href="https://mangakatana.com/manga/futari-bus.27683&text=Futari">Twitter</a>'
            '<a href="https://mangakatana.com/manga/futari-bus.27683/fc">First Chapter</a>')
    monkeypatch.setattr(ms, "_fetch", lambda *a, **k: (html, "https://mangakatana.com/manga/futari-bus.27683"))
    rows = ms._katana_search("Bus for Two", 20)
    assert [(r["id"], r["title"]) for r in rows] == [("mangakatana:futari-bus.27683", "Futari Bus")]
    assert rows[0]["synopsis"] == "Shunpei rides the same bus every day."


def test_site_banners_and_warnings_are_never_a_title_or_description() -> None:
    for t in ("Facebook", "Twitter", "First Chapter", "Mature content warning"):
        assert ms.junk_title(t)
    assert not ms.junk_title("Sousou no Frieren")
    assert ms.clean_desc("Click images below, Turn to Right direction Change") == ""
    assert ms.clean_desc("Due to recent updates in manga reading communities, we have decided to discontinue "
                         "supporting manhwa on this site. We have removed all manhwas from the site.") == ""
    assert ms.clean_desc("Frieren is an elf mage... more") == "Frieren is an elf mage"


def test_mangatown_removed_series_is_an_error_not_a_fake_page(monkeypatch: pytest.MonkeyPatch) -> None:
    html = "<title>x Search Results</title><p>Click images below, Turn to Right direction Change</p>"
    monkeypatch.setattr(ms, "_get", lambda *a, **k: html)
    with pytest.raises(ms.SourceError):
        ms._town_detail("imouto_no_tomodachi")


def test_search_drops_or_matches_and_keeps_one_row_per_series(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = {
        "weebcentral": [ms._row("weebcentral", "W1", "Sousou no Frieren", "u")],
        "mangahere": [ms._row("mangahere", "tea", "Tea for Two", "u"), ms._row("mangahere", "f", "Sousou no Frieren", "u")],
    }
    for k in list(ms._SEARCH):
        monkeypatch.setitem(ms._SEARCH, k, (lambda key: lambda q, l: rows.get(key, []))(k))
    ms._SEARCH_CACHE.clear()
    out = ms.search_all("Sousou no Frieren", 20)
    assert [r["id"] for r in out] == ["weebcentral:W1"]
    ms._SEARCH_CACHE.clear()
    assert [r["title"] for r in ms.search_all("Bus for Two", 20)] == []


def test_packed_mangahere_js_yields_real_page_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    reader = '<script>var comicid = 12439; var chapterid = 203203; var imagecount = 1;</script>'
    packed = ("function dm5imagefun(){var pix=\"//zjcdn.mangahere.org/store/manga/12439/001.0/compressed\";"
              "var pvalue=[\"/ino_game_no_life_001_000.jpg\"];"
              "pvalue[0]=\"//zjcdn.mangahere.org/store/manga/12439/001.0/compressed\"+pvalue[0];return pvalue}")
    replies = [reader, packed]
    monkeypatch.setattr(ms, "_get", lambda *a, **k: replies.pop(0))
    assert ms._here_pages("no_game_no_life:1") == [
        "https://zjcdn.mangahere.org/store/manga/12439/001.0/compressed/ino_game_no_life_001_000.jpg"]


def test_mangapill_pages_only_accept_known_cdns(monkeypatch: pytest.MonkeyPatch) -> None:
    html = ('<img data-src="https://cdn.readdetectiveconan.com/file/mangap/3156/10001000/1.jpg">'
            '<img src="https://evil.test/tracker.png">')
    monkeypatch.setattr(ms, "_get", lambda *a, **k: html)
    assert ms._pill_pages("3156-10001000") == [
        "https://cdn.readdetectiveconan.com/file/mangap/3156/10001000/1.jpg"]


def test_asura_search_detail_chapters_and_pages_use_the_json_api(monkeypatch: pytest.MonkeyPatch) -> None:
    replies = [
        json.dumps({"data": [{"slug": "solo-leveling", "title": "Solo Leveling", "chapter_count": 201,
                              "cover": "https://cdn.asurascans.com/cover.webp",
                              "description": "<p>Hunter story</p>"}]}),
        json.dumps({"series": {"slug": "solo-leveling", "title": "Solo Leveling", "chapter_count": 201,
                               "cover": "https://cdn.asurascans.com/cover.webp",
                               "genres": ["Action"], "description": "<p>Hunter story</p>"}}),
        json.dumps({"data": [{"number": 2, "title": "Second"}, {"number": 1, "title": "First"}]}),
        json.dumps({"data": {"chapter": {"pages": [
            {"url": "https://cdn.asurascans.com/a/001.webp?v=1"},
            {"url": "https://tracker.test/bad.png"},
        ]}}}),
    ]
    monkeypatch.setattr(ms, "_get", lambda *a, **k: replies.pop(0))

    rows = ms._asura_search("Solo Leveling", 20)
    assert rows[0]["id"] == "asura:solo-leveling"
    assert rows[0]["chapters"] == "201"
    assert rows[0]["synopsis"] == "Hunter story"

    detail = ms._asura_detail("solo-leveling")
    assert detail["total_chapters"] == "201"
    assert detail["languages"] == ["en"]

    chapters = ms._asura_chapters("solo-leveling", 0, 0)
    assert [(c["id"], c["chapter"]) for c in chapters] == [
        ("asura:solo-leveling:1", "1"), ("asura:solo-leveling:2", "2")]

    assert ms._asura_pages("solo-leveling:1") == ["https://cdn.asurascans.com/a/001.webp?v=1"]


def test_asura_premium_chapters_are_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = json.dumps({"data": [{"number": 3, "title": "Paid", "is_premium": True},
                                   {"number": 2, "title": "Free"}]})
    monkeypatch.setattr(ms, "_get", lambda *a, **k: payload)
    assert [c["chapter"] for c in ms._asura_chapters("solo-leveling", 0, 0)] == ["2"]


def test_unknown_source_is_a_friendly_error() -> None:
    with pytest.raises(ms.SourceError):
        ms.details("00000000-0000-0000-0000-000000000000")
    with pytest.raises(ms.SourceError):
        ms.page_urls("unknown:chapter")


def test_download_before_follow_files_under_the_catalog_title(monkeypatch: pytest.MonkeyPatch) -> None:
    """A chapter tapped straight from search must not land in a generic `Manga` folder."""
    manga = importlib.import_module("manga")
    monkeypatch.setattr(manga, "_st", {"following": {}, "last_error": ""})
    monkeypatch.setattr(manga, "details", lambda mid: {"title": "No Game No Life"})
    monkeypatch.setattr(manga, "_chapter_language", lambda cid: "en")
    monkeypatch.setattr(manga, "_page_urls", lambda cid: ["https://example.test/1.jpg"])
    seen: dict[str, Any] = {}

    def fake_cbz(series: str, chapter: dict[str, Any], urls: list[str], dest: Any, lang: str = "en") -> str:
        seen["series"] = series
        seen["dest"] = dest
        return "Ch 1.cbz"

    monkeypatch.setattr(manga, "_make_cbz", fake_cbz)
    monkeypatch.setattr(manga, "_library_iid", lambda path: "abc")
    monkeypatch.setattr(manga, "_rescan", lambda: None)
    monkeypatch.setattr(manga, "_save", lambda: None)
    monkeypatch.setattr(manga, "directory", lambda: Path("/tmp"))
    out = manga.download("mangatown:no_game_no_life", {"id": "x", "chapter": "1", "lang": "en"})
    assert seen["series"] == "No Game No Life"
    assert str(seen["dest"]).endswith("No Game No Life")
    assert out["lang"] == "en"
