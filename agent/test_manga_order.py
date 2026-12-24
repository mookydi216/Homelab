"""2026-12-01: source order Weeb Central -> MangaDex -> others, bad chapters skipped, duplicate follows merged,
Weeb Central's new image hosts accepted. Run: pytest -q test_manga_order.py"""
from __future__ import annotations

import manga
import manga_sources


def _search(q, n):
    return [{"id": "weebcentral:gp", "title": "The Genius Prince's Guide to Raising a Nation Out of Debt"},
            {"id": "mangakatana:gp", "title": "The Genius Prince's Guide to Raising a Nation Out of Debt"}]


def _chapters(rid, limit):
    n = {"weebcentral:gp": 6, "mangakatana:gp": 8}[rid]
    return [{"id": f"{rid}-{i}", "chapter": str(i), "lang": "en"} for i in range(1, n + 1)]


def test_weebcentral_is_found_first_and_cached():
    entry = {"title": "Sou da, Baikoku Shiyou", "title_en": "The Genius Prince's Guide to Raising a Nation Out of Debt"}
    assert manga._catalog_source("mdx", entry, search=_search, chapter_list=_chapters) == "weebcentral:gp"
    assert manga._catalog_source("mdx", entry, search=lambda *a: 1 / 0, chapter_list=_chapters) == "weebcentral:gp"


def test_a_bad_chapter_is_skipped_not_fatal(monkeypatch):
    got = []
    monkeypatch.setattr(manga, "_save", lambda: None)
    monkeypatch.setattr(manga, "_low_disk", lambda: False)

    def dl(mid, c, rescan=True, lang=""):
        if c["chapter"] == "1":
            raise manga_sources.SourceError("that chapter has no pages on Weeb Central")
        got.append(c["chapter"])
        return {}
    monkeypatch.setattr(manga, "download", dl)
    have = set()
    added, todo, err = manga._fill_from("m1", "weebcentral:gp", have, chapter_list=_chapters)
    assert added == 5 and todo == 6 and got == ["2", "3", "4", "5", "6"] and "1 chapter(s) skipped" in err


def test_five_failures_in_a_row_stop(monkeypatch):
    monkeypatch.setattr(manga, "_save", lambda: None)
    monkeypatch.setattr(manga, "_low_disk", lambda: False)
    monkeypatch.setattr(manga, "download", lambda *a, **k: (_ for _ in ()).throw(manga_sources.SourceError("down")))
    added, todo, err = manga._fill_from("m1", "weebcentral:gp", set(), chapter_list=_chapters)
    assert added == 0 and err.startswith("stopped after 5 failures")


def test_duplicate_follow_is_merged(monkeypatch):
    monkeypatch.setattr(manga, "_rescan_after_check", lambda: None)
    st = {"recent": {}, "following": {
        "dcc3f064-9eee-44c1-b409-f6df242a3496": {"title": "Heart Gear", "files": {}, "fill_source": "weebcentral:hg"},
        "weebcentral:hg": {"title": "Heart Gear", "files": {"weebcentral:c1": {"name": "Ch 1.cbz"}}},
        "weebcentral:other": {"title": "Something Else", "files": {}}}}
    monkeypatch.setattr(manga, "_st", st)
    monkeypatch.setattr(manga, "_save", lambda: None)
    assert len(manga.merge_duplicate_follows()) == 1
    assert "weebcentral:hg" not in st["following"] and "weebcentral:other" in st["following"]
    assert "weebcentral:c1" in st["following"]["dcc3f064-9eee-44c1-b409-f6df242a3496"]["files"]


def test_weebcentral_image_hosts():
    assert manga_sources.image_host_ok("scans.lastation.us")
    assert manga_sources.image_host_ok("official.lowee.us")
    assert manga_sources.image_host_ok("new.lastation.us")
    assert not manga_sources.image_host_ok("evil-lastation.us")
    assert not manga_sources.image_host_ok("example.com")


def test_weebcentral_step_reports_progress(monkeypatch):
    """X3 2026-12-02: during the Weeb Central step the series shows "n / total" instead of 0/0."""
    seen = {}

    def fill(mid, rid, have, on_progress=None):
        seen["cb"] = on_progress
        if on_progress:
            on_progress(3, 7)          # exactly what _fill_from does after each saved chapter
        return 3, 7, ""

    monkeypatch.setattr(manga, "_catalog_source", lambda mid, entry: "weebcentral:gp")
    monkeypatch.setattr(manga, "_fill_from", fill)
    monkeypatch.setattr(manga, "_save", lambda: None)
    monkeypatch.setattr(manga, "chapters", lambda mid, limit: (_ for _ in ()).throw(manga.MangaError("stop here")))
    monkeypatch.setattr(manga, "_st", {"following": {"m1": {"title": "T", "files": {}}}})
    monkeypatch.setattr(manga, "disk_chapters", lambda title: [])
    monkeypatch.setattr(manga, "_low_disk", lambda: False)
    monkeypatch.setattr(manga, "_dl_progress", {})

    manga._download_all_now("m1")
    assert callable(seen.get("cb"))
    assert seen["cb"] is not None          # the Weeb Central step got a progress callback


def test_new_chapter_check_uses_weebcentral_first(monkeypatch):
    """X4a 2026-12-02: the regular check sees Weeb Central's newest chapters, not only MangaDex (0 rows for
    Genius Prince), and still adds MangaDex-only chapters after it."""
    wc = [{"id": "weebcentral:wc-158", "chapter": "158", "lang": "en"},
          {"id": "weebcentral:wc-157", "chapter": "157", "lang": "en"},
          {"id": "weebcentral:wc-156", "chapter": "156", "lang": "en"}]
    md = [{"id": "md-10", "chapter": "10", "lang": "en"}]
    got = []

    def download(mid, c, rescan=True, lang=""):
        got.append(c["id"])
        return {"iid": c["id"], "name": f"Ch {c['chapter']}.cbz"}
    monkeypatch.setattr(manga, "settings", lambda: {"enabled": True})
    monkeypatch.setattr(manga, "_st", {"following": {"m1": {"title": "T", "chapters": [], "weebcentral_source": "weebcentral:gp"}},
                                       "recent": {}, "last_error": ""})
    monkeypatch.setattr(manga, "_save", lambda: None)
    monkeypatch.setattr(manga, "_catalog_source", lambda mid, entry: "weebcentral:gp")
    monkeypatch.setattr(manga.manga_sources, "chapters",
                        lambda rid, limit=0, offset=0: wc if rid == "weebcentral:gp" else [])
    monkeypatch.setattr(manga, "chapters", lambda mid, limit=0: md)
    monkeypatch.setattr(manga, "disk_chapters", lambda title: [{"chapter": "10"}])   # 10 already on disk
    monkeypatch.setattr(manga, "_row_language", lambda c: c.get("lang") or "")
    monkeypatch.setattr(manga, "download", download)
    monkeypatch.setattr(manga, "_rescan_after_check", lambda: None)
    out = manga.check_new("m1")
    assert out["new"] == 3
    assert got == ["weebcentral:wc-158", "weebcentral:wc-157", "weebcentral:wc-156"]
