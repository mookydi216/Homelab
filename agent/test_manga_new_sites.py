"""Atsu, King of Shojo, MangaHub, Roliascan, Cocomic (2026-12-20). Offline. Run: python test_manga_new_sites.py"""
from __future__ import annotations
import json, os, sys
from pathlib import Path
os.environ.setdefault("HOMELAB_FILES_INDEX", "0")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import manga  # noqa: E402
import manga_sources as M  # noqa: E402

NEW = ("atsu", "kingofshojo", "mangahub", "roliascan", "cocomic")


def nums(rows):
    return [c["chapter"] for c in rows]


def fails(fn, *a):
    try:
        fn(*a)
    except M.SourceError as e:
        return str(e)
    raise AssertionError("should have failed")


def test_every_site_is_complete():
    for s in NEW:
        assert all(s in d for d in (M.SOURCES, M._SEARCH, M._DETAIL, M._CHAPTERS, M._PAGES, manga.TRANSLATION_QUALITY)), s
    assert M.referer_for("https://imgx.mghcdn.com/a/1.jpg") == "https://mangahub.io/"
    assert not M.image_host_ok("evil-atsu.moe") and not M.image_host_ok("x.ibb.co")


def test_numbers():
    assert [M._num_text(x) for x in (12, 12.0, 12.5, "131-5", "007", "1.50")] == ["12", "12", "12.5", "131.5", "7", "1.5"]


def test_a_page_on_an_unknown_server_fails_the_chapter():
    ok = "https://cdn.kingofshojo.com/1.webp"
    assert M._page_list("kingofshojo", [ok, "//i.ibb.co/2.webp"]) == [ok, "https://i.ibb.co/2.webp"]
    assert "unknown image server" in fails(M._page_list, "kingofshojo", [ok, "https://127.0.0.1/2.webp"])
    assert "no pages" in fails(M._page_list, "kingofshojo", [])


def test_atsu():
    ch = [{"id": "b", "scanlationMangaId": "big", "number": 2}, {"id": "a", "scanlationMangaId": "big", "number": 1},
          {"id": "x", "scanlationMangaId": "small", "number": 2}, {"id": "c", "scanlationMangaId": "small", "number": 2.5}]
    doc = {"id": "Z", "title": "Sousou no Frieren", "englishTitle": "Frieren", "otherNames": ["The Slayer"], "isAdult": True}
    pages = [{"number": 1, "image": "/static/pages/b/2.avif"}, {"number": 0, "image": "/static/pages/b/1.avif"}]
    M._json = lambda s, url, *a, **k: ({"chapters": ch} if "allChapters" in url else
                                       {"readChapter": {"pages": pages}} if "read" in url else {"hits": [{"document": doc}]})
    rows = M.chapters("atsu:Z")
    assert nums(rows) == ["1", "2", "2.5"] and rows[1]["id"] == "atsu:Z:b"       # the fuller group wins
    assert len(M.shuffled_page_urls("atsu:Z:b")) == 2   # 2026-12-23: only for manga._ordered_pages, which checks the order
    try:                                  # 2026-12-22: its page order is checked first, so they are never handed out as they come
        M.page_urls("atsu:Z:b")
        raise AssertionError("atsu pages must be refused")
    except M.SourceError:
        pass
    assert M._atsu_pages("Z:b") == [f"https://cdn.atsu.moe/static/pages/b/{n}.avif" for n in (1, 2)]
    assert M._atsu_search("the slayer", 5)[0]["site_exact"] and "site_exact" not in M._atsu_search("slayer", 5)[0]
    M.MATURE = False
    assert M._atsu_search("frieren", 5) == []
    M.MATURE = True


def test_king():
    page = ('<div id="chapterlist"><li data-num="2"><div class="eph-num"><a href="https://kingofshojo.com/x-chapter-2/">'
            '<span class="chapternum">Chapter 2</span></a></div></li><li data-num="1"><div class="eph-num">'
            '<a href="https://kingofshojo.com/x-chapter-1/"></a></div></li><li data-num="3"><div class="eph-num"><a></a></div></li></div>')
    reader = 'a ts_reader.run({"sources":[{"images":[]},{"images":["http:\\/\\/i.ibb.co\\/1.jpg"]}]});</script>'
    M._fetch = lambda url, *a, **k: (reader if "chapter" in url else page, url)
    rows = M.chapters("kingofshojo:x")
    assert nums(rows) == ["1", "2"] and rows[1]["id"] == "kingofshojo:x-chapter-2"
    assert M.page_urls(rows[0]["id"]) == ["https://i.ibb.co/1.jpg"]


def test_king_pictures_behind_the_wordpress_proxy():
    assert M._king_img("https://i3.wp.com/kingofshojo.com/a.webp") == "https://kingofshojo.com/a.webp"
    assert M._king_img("https://cdn.kingofshojo.com/a.webp") == "https://cdn.kingofshojo.com/a.webp"


def test_hub():
    asked = []

    def reply(s, url, *a, body=None, **k):
        asked.append(body["query"])
        if "pages" in body["query"]:
            return {"data": {"chapter": {"pages": json.dumps({"p": "x/1/", "i": ["1.jpg", "2.jpg"]})}}}
        return {"data": {"manga": {"chapters": [{"number": 10}, {"number": 1.5, "title": "T"}, {"number": 1}]}}}
    M._json = reply
    rows = M.chapters('mangahub:a"b')
    assert nums(rows) == ["1", "1.5", "10"] and 'slug:"a\\"b"' in asked[0]         # a quote cannot change the query
    assert M.page_urls("mangahub:x:1") == ["https://imgx.mghcdn.com/x/1/1.jpg", "https://imgx.mghcdn.com/x/1/2.jpg"]
    M._json = lambda *a, **k: {"errors": [{"message": "busy"}]}
    assert "busy" in fails(M.chapters, "mangahub:x")


def test_rolia():
    ch = [{"id": "9", "chapter": "2", "language": "en"}, {"id": "8", "chapter": "1", "title": "N/A", "language": "en"},
          {"id": "7", "chapter": "3", "language": "fr"}]
    res = {"results": [{"id": 5, "slug": "a-b", "title": "A &amp; B", "alt_titles": ["Other | Third Name"]}]}
    M._json = lambda s, url, *a, **k: {"chapters": ch} if "manga-chapters" in url else (
        {"images": ["http://mangataro.yachts/1.webp"]} if "content" in url else res)
    row = M._rolia_search("third name", 5)[0]
    assert row["id"] == "roliascan:5-a-b" and row["title"] == "A & B" and row["site_exact"]
    rows = M.chapters(row["id"])
    assert nums(rows) == ["1", "2"] and rows[0]["title"] == "Chapter 1"
    assert M.page_urls(rows[0]["id"]) == ["https://mangataro.yachts/1.webp"]


def test_cocomic():
    li = '<li class="wp-manga-chapter {}"><a href="https://cocomic.co/manga/x/{}/">{}</a></li>'
    html = (li.format("premium premium-block", "chapter-3", "Chapter 3") + li.format("free-chap", "chapter-2-5", "Chapter 2.5 [END]")
            + li.format("free-chap", "volume-1-chapter-1", "Volume 1 Chapter 1"))

    class R:
        text = html
        def raise_for_status(self): pass
    old, M.requests.post = M.requests.post, lambda *a, **k: R()
    try:
        rows = M.chapters("cocomic:x")
    finally:
        M.requests.post = old
    assert nums(rows) == ["1", "2.5"] and rows[1]["id"] == "cocomic:x:chapter-2-5"
    M._fetch = lambda url, *a, **k: ('<img src="/logo.png"><img src="https://cdn2.cocomic.co/1.webp" data-page="1">', url)
    assert M.page_urls(rows[1]["id"]) == ["https://cdn2.cocomic.co/1.webp"]


def test_filling_sees_every_site_but_search_shows_one():
    old = dict(M._SEARCH)
    try:
        for s in M._SEARCH:
            M._SEARCH[s] = lambda q, n, s=s: [M._row(s, "1", "Heart Gear", "")] if s in ("weebcentral", "mangahere", *NEW) else []
        assert [r["source"] for r in M.search_all("heart gear", 8)] == ["weebcentral"]
        assert {r["source"] for r in M.search_sites("heart gear", 8)} == {"weebcentral", *NEW} - M.BAD_ORDER    # not the slow MangaHere
        count = {"weebcentral": 3, "mangahub": 9}
        M.chapters = lambda mid, *a: [{"chapter": str(i)} for i in range(count.get(mid.split(":")[0], 1))]
        e = {"title": "Heart Gear"}
        manga.source_down = lambda s: False
        assert manga._catalog_source("u", e) == "weebcentral:1" and manga._fill_source("u", e) == "mangahub:1"
    finally:
        M._SEARCH.update(old)


if __name__ == "__main__":
    real = {n: getattr(M, n) for n in ("_json", "_fetch", "chapters")}
    tests = [v for k, v in list(globals().items()) if k.startswith("test_")]
    for t in tests:
        for n, f in real.items():
            setattr(M, n, f)
        t()
    print(f"{len(tests)}/{len(tests)} new manga site tests passed")
