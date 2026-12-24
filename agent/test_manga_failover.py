"""A manga site that is down is replaced by the next best one (2026-12-18). Offline. Run: python test_manga_failover.py"""
from __future__ import annotations
import os, sys, tempfile
from pathlib import Path
os.environ.setdefault("HOMELAB_FILES_INDEX", "0")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import manga  # noqa: E402
import manga_sources  # noqa: E402

WC, U = "weebcentral:A", "11111111-2222-3333-4444-555555555555"
ORIG = {n: getattr(manga, n) for n in ("sources_for", "_feed_rows")}


def fresh(follow):
    t = Path(tempfile.mkdtemp(prefix="homelab-failover-")); (t / "Manga").mkdir()
    manga.directory = lambda: t / "Manga"
    manga.STATE = t / "manga.json"
    manga._st.clear(); manga._st.update({"following": follow, "recent": {}})
    manga._health.clear(); manga._health_loaded = True
    manga.invalidate_disk_cache()


def probe(bad):
    def p(s):
        if s in bad:
            raise OSError("404")
    return p


def entry(**k):
    return {"title": "Witch Hat Atelier", "names": ["Tongari Boushi no Atelier"], "mdx": U, "chapters": [], "files": {}, **k}


def test_down_needs_time_and_up_is_at_once():
    fresh({})
    assert manga.check_sources(probe({"weebcentral"}), 1001000)["down"] == []
    assert manga.check_sources(probe({"weebcentral"}), 1001100)["down"] == []           # a short hiccup
    assert manga.check_sources(probe({"weebcentral"}), 1001700)["down"] == ["weebcentral"]
    assert manga.source_down("weebcentral") and manga.sources_down()[0]["since"] == 1001000
    assert manga.check_sources(probe(set()), 1001800)["up"] == ["weebcentral"] and not manga.sources_down()


def test_our_own_outage_blames_nobody():
    fresh({})
    every = {"mangadex", *manga_sources.SOURCES}
    for now in (1001000, 1002000, 1009000):
        manga.check_sources(probe(every), now)
    assert not manga.sources_down()


def test_next_best_site_is_used_until_it_is_back():
    e = entry(); fresh({WC: e})
    asked = []
    manga_sources.chapters = lambda mid, *a: asked.append(mid) or [{"id": mid + "-1", "chapter": "1", "source": mid.split(":")[0]}]
    manga.sources_for = lambda t: {"items": [
        {"id": WC, "source": "weebcentral", "title": "Witch Hat Atelier", "count": 99},
        {"id": "mangapill:9", "source": "mangapill", "title": "Witch Hat Academy", "count": 80},      # another series
        {"id": "mangapill:7", "source": "mangapill", "title": "Witch Hat Atelier", "count": 70}]}
    manga.chapters(WC)
    for now in (1001000, 1001700):
        manga.check_sources(probe({"weebcentral"}), now)
    assert manga.chapters(WC)[0]["id"] == "mangapill:7-1"
    assert list(manga._st["following"]) == [WC]                                       # the follow is unchanged
    manga.check_sources(probe(set()), 1001800)
    manga.chapters(WC)
    assert asked[0] == asked[-1] == WC and set(asked[1:-1]) == {"mangapill:7"} and "backup_source" not in e


def test_backup_that_goes_down_is_replaced_and_mangadex_can_stand_in():
    e = entry(backup_source="mangapill:7", backup_for="weebcentral", backup_at=9e9); fresh({WC: e})
    manga._health.update(weebcentral={"down": True}, mangapill={"down": True})
    manga.sources_for = lambda t: {"items": [{"id": U, "source": "mangadex", "title": "Tongari Boushi no Atelier", "count": 5}]}
    manga._feed_rows = lambda mid, *a, **k: [{"id": "c", "attributes": {"chapter": "3", "translatedLanguage": "en"}}] if mid == U else []
    assert manga.chapters(WC)[0]["chapter"] == "3"


def test_no_other_site_says_so_and_nothing_is_remembered_as_missing():
    e = entry(); fresh({WC: e, U: {"title": "X", "chapters": [], "files": {}}})
    manga._health.update(weebcentral={"down": True})
    manga.sources_for = lambda t: {"items": []}
    try:
        manga.chapters(WC)
        raise AssertionError("expected an error")
    except manga.MangaError as x:
        assert "Weeb Central is down" in str(x)
    x = manga._st["following"][U]
    assert manga._catalog_source(U, x) == "" and "weebcentral_checked" not in x
    manga._health.clear()
    assert manga._catalog_source(U, x, search=lambda *a: 1 / 0) == "" and "weebcentral_checked" not in x


def test_gaps_are_filled_from_the_backup_site():
    e = entry(fill_source="weebcentral:A", fill_checked=9e12); fresh({U: e})
    assert manga._fill_source(U, e) == "weebcentral:A"
    manga._health.update(weebcentral={"down": True})
    manga.sources_for = lambda t: {"items": [{"id": "mangapill:7", "source": "mangapill", "title": "Witch Hat Atelier", "count": 70}]}
    assert manga._fill_source(U, e) == "mangapill:7" and e["fill_source"] == "weebcentral:A"


def test_a_site_that_only_lists_chapters_is_not_used():
    e = entry(); fresh({WC: e}); manga._health.update(weebcentral={"down": True})
    have = {"mangapill:7": 95, "mangakatana:7": 100}
    manga_sources.chapters = lambda mid, *a: [{"id": f"{mid}-{n}", "chapter": str(n)} for n in range(1, have[mid] + 1)]
    manga._feed_rows = lambda *a, **k: []          # MangaDex says 100 but nothing is readable
    manga.sources_for = lambda t: {"items": [{"id": U, "source": "mangadex", "title": t, "count": 100}] + [
        {"id": i, "source": i.split(":")[0], "title": t, "count": n} for i, n in have.items()]}
    assert manga._backup_source(WC, e) == "mangapill:7"       # nearly complete and the better translation
    have["mangapill:7"] = 20; e.pop("backup_at")
    assert manga._backup_source(WC, e) == "mangakatana:7"     # far behind: the complete one


def test_one_empty_search_is_not_an_outage():
    old = manga_sources._SEARCH["asura"]
    try:
        manga_sources._SEARCH["asura"] = lambda q, n: [{"title": "x"}] if q == "academy" else []
        manga._probe_source("asura")
        manga_sources._SEARCH["asura"] = lambda q, n: []
        try:
            manga._probe_source("asura")
            raise SystemExit("an always empty site passed")
        except manga.MangaError:
            pass
    finally:
        manga_sources._SEARCH["asura"] = old


if __name__ == "__main__":
    ts = [v for k, v in list(globals().items()) if k.startswith("test_")]
    for t in ts:
        t(); print("ok ", t.__name__)
    print(f"{len(ts)}/{len(ts)} manga failover tests passed")
