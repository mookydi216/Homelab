"""The follow list counts chapters that exist, and an outage is not "no site has it" (2026-12-19). Offline.
Run: python test_manga_saved_count.py"""
from __future__ import annotations
import os, sys, tempfile, time
from pathlib import Path
os.environ.setdefault("HOMELAB_FILES_INDEX", "0")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import manga  # noqa: E402
import manga_sources  # noqa: E402
import phone_storage  # noqa: E402

U = "11111111-2222-3333-4444-555555555555"
HELD: dict = {"ids": set(), "by": {}}


def fresh(**k):
    t = Path(tempfile.mkdtemp(prefix="homelab-count-")); (t / "Manga").mkdir()
    manga.directory = lambda: t / "Manga"
    manga.STATE = t / "manga.json"
    e = {"title": "Cuprum", "title_en": "Coppersmith", "chapters": [], "files": {}, "status": "reading", **k}
    manga._st.clear(); manga._st.update({"following": {U: e}, "recent": {}})
    manga._health.clear(); manga._health_loaded = True
    manga.invalidate_disk_cache()
    HELD.update(ids=set(), by={})
    phone_storage.held_manga = lambda: (HELD["ids"], HELD["by"])
    return t / "Manga" / "Cuprum", e


def count():
    return manga.following()[0]["chapters"]


def test_lost_files_are_not_counted():
    fresh(chapters=["a", "b"], files={"a": {"name": "Ch 1.cbz", "iid": "i1"}, "b": {"name": "Ch 2.cbz", "iid": "i2"}})
    assert count() == 0


def test_files_and_phone_chapters_count_once():
    folder, _ = fresh(files={"a": {"name": "Ch 1.cbz", "iid": "i1"}, "c": {"name": "Ch 3 - x.cbz", "iid": "i3"}})
    folder.mkdir()
    (folder / "Ch 1.cbz").write_bytes(b"x"); (folder / "Ch 2 - name.cbz").write_bytes(b"x"); (folder / "cover.jpg").write_bytes(b"x")
    assert count() == 2
    HELD["ids"] = {"i1", "i3"}                      # 1 is in both places, 3 only on the phone
    assert count() == 3
    (folder / "Ch 4.cbz").write_bytes(b"x"); os.utime(folder, ns=(1, 1))
    assert count() == 4


def test_outage_is_not_remembered():
    _, e = fresh()
    def dead(q, n): raise OSError("no internet")
    assert manga._fill_source(U, e, search=dead) == "" and "fill_source" not in e
    rows = lambda q, n: [{"id": "mangapill:1", "title": "Cuprum"}]
    assert manga._fill_source(U, e, search=rows, chapter_list=lambda r, n: (_ for _ in ()).throw(OSError())) == ""
    assert "fill_source" not in e
    assert manga._fill_source(U, e, search=rows, chapter_list=lambda r, n: [{"chapter": "1"}]) == "mangapill:1"


def test_empty_answer_is_asked_again_soon():
    _, e = fresh(fill_source="", fill_checked=time.time() - 3600)
    rows = lambda q, n: [{"id": "mangapill:1", "title": "Cuprum"}]
    one = lambda r, n: [{"chapter": "1"}]
    assert manga._fill_source(U, e, search=rows, chapter_list=one) == ""              # an hour old: kept
    e["fill_checked"] = time.time() - 7 * 3600
    assert manga._fill_source(U, e, search=rows, chapter_list=one) == "mangapill:1"
    e["fill_checked"] = time.time() - 7 * 3600                                        # a found site stays for a week
    assert manga._fill_source(U, e, search=lambda q, n: 1 / 0, chapter_list=one) == "mangapill:1"


def test_catch_up_uses_the_other_sites_without_holding_the_lock():
    import threading
    _, e = fresh()
    free = []
    def searching(mid, entry):
        t = threading.Thread(target=lambda: (manga._lock.acquire(), free.append(1), manga._lock.release())); t.start(); t.join(2)
        entry["fill_source"], entry["fill_checked"] = "mangapill:1", 1.0
        return "mangapill:1"
    keep = {n: getattr(manga, n) for n in ("chapters", "_fill_source", "_catalog_source", "_source_rows", "download", "_low_disk", "_rescan")}
    got = []
    try:
        manga.chapters = lambda mid, n: [{"id": "x1", "chapter": "1", "lang": "en"}]
        manga._fill_source, manga._catalog_source = searching, lambda mid, entry: ""
        manga._source_rows = lambda src, cl=None: {"1": {"chapter": "1"}, "2": {"chapter": "2"}}
        manga.download = lambda mid, c, **k: got.append(c["chapter"])
        manga._low_disk = lambda *a: False
        manga._rescan = lambda: None
        assert manga._catchup_series(U) == (True, "", 2) and got == ["1", "2"]
        assert free == [1] and manga._st["following"][U]["fill_source"] == "mangapill:1"
    finally:
        for n, v in keep.items():
            setattr(manga, n, v)


def test_a_cold_shelf_is_scanned_once_for_everybody():
    import threading
    folder, _ = fresh(files={"a": {"name": "Ch 1.cbz", "iid": "i1", "lang": "en"}}); folder.mkdir()
    (folder / "Ch 1.cbz").write_bytes(b"x")
    real, n = manga._downloaded_now, []
    def slow():
        n.append(1); time.sleep(0.3)
        return real()
    manga._downloaded_now = slow
    try:
        manga.invalidate_shelf_cache()
        out = []
        ts = [threading.Thread(target=lambda: out.append(manga.downloaded())) for _ in range(8)]
        [t.start() for t in ts]; [t.join() for t in ts]
        assert len(n) == 1 and len(out) == 8 and all(o["series"][0]["items"][0]["lang"] == "en" for o in out)
        manga.invalidate_shelf_cache(); manga.downloaded()
        assert len(n) == 2                                             # a change is seen at once
    finally:
        manga._downloaded_now = real


if __name__ == "__main__":
    ts = [v for k, v in list(globals().items()) if k.startswith("test_")]
    for t in ts:
        t(); print("ok ", t.__name__)
    print(f"{len(ts)}/{len(ts)} saved count tests passed")
