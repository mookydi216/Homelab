"""Manga follower: search, follow/initial download, new-chapter check, CBZ + alert, unfollow.
Runs offline with a mocked MangaDex client. Run: python test_manga.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import zipfile
from pathlib import Path

os.environ.setdefault("HOMELAB_FILES_INDEX", "0")
HERE = str(Path(__file__).resolve().parent)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import manga  # noqa: E402

MID = "11111111-2222-3333-4444-555555555555"
TMP = tempfile.mkdtemp(prefix="homelab-manga-")

# Isolate state and storage from the live agent.
_real_settings = manga.settings


def fake_settings():
    s = _real_settings()
    s["directory"] = TMP
    s["initial_chapters"] = 3
    s["data_saver"] = True       # the test's fake image URL is the dataSaver one
    return s


manga.settings = fake_settings
manga.STATE = Path(TMP) / "manga.json"
manga._st.clear()
manga._st.update({"following": {}, "recent": {}, "last_check": 0, "last_error": ""})

CHAPTERS = []


def fake_get(path, params=None, timeout=20):
    if path == "/manga":
        return {"data": [{"id": MID, "attributes": {
            "title": {"en": "Test Manga"}, "year": 2020, "status": "ongoing", "lastChapter": "12",
            "description": {"en": "A test series."}},
            "relationships": [{"type": "cover_art", "attributes": {"fileName": "abc.jpg"}}]}]}
    if path == "/manga/" + MID:
        return {"data": {"id": MID, "attributes": {
            "title": {"en": "Test Manga"}, "lastChapter": "12", "year": 2020, "status": "ongoing",
            "description": {"en": "A test series."},
            "tags": [{"attributes": {"name": {"en": "Adventure"}}}, {"attributes": {"name": {"en": "Fantasy"}}}]},
            "relationships": [
                {"type": "cover_art", "attributes": {"fileName": "abc.jpg"}},
                {"type": "author", "attributes": {"name": "Someone"}}]}}
    if path.startswith("/statistics/manga/"):
        return {"statistics": {MID: {"rating": {"average": 4.5}, "follows": 123,
                                     "chapter": {"total": 12}}}}
    if path.endswith("/feed"):
        return {"data": [{"id": f"chapter-{c}", "attributes": {
            "chapter": str(c), "title": f"Chapter {c}", "translatedLanguage": "en",
            "publishAt": "2026-11-20T00:00:00+00:00"}} for c in CHAPTERS]}
    if path.startswith("/at-home/server/"):
        return {"baseUrl": "https://example.test", "chapter": {"hash": "h",
                "data": ["1.png"], "dataSaver": ["1.jpg"]}}
    if path.startswith("/chapter/"):
        return {"data": {"id": path.rsplit("/", 1)[-1], "attributes": {"translatedLanguage": "en"}}}
    if path.startswith("/manga/"):
        return {"data": {}}
    raise AssertionError(f"unexpected path {path}")


def fake_bytes(url):
    assert url.endswith("/1.jpg"), url  # dataSaver selected
    return b"\xff\xd8\xff" + b"x" * 70_000


manga._get = fake_get
manga._fetch_bytes = fake_bytes
manga._low_disk = lambda *a: False       # /tmp can be smaller than the 5 GB it wants free
# Owner 2026-11-29: search also asks the five extra catalogs. This offline test mocks only MangaDex, so keep
# those adapters out of it (test_manga_sources.py covers them) instead of letting it reach the network.
manga.manga_sources.search = lambda q, limit=20: []


def wait_for(what, limit=5.0):
    """The first import now runs in a background thread (all chapters), so wait for it."""
    end = time.time() + limit
    while time.time() < end:
        if what():
            return True
        time.sleep(0.02)
    return bool(what())


def main() -> None:
    # 1. search -> safe result cards
    hits = manga.search("test manga", 5)
    assert len(hits) == 1 and hits[0]["id"] == MID
    assert hits[0]["title"] == "Test Manga" and hits[0]["cover"].endswith("/abc.jpg.512.jpg")

    # 2. follow -> initial chapters downloaded as CBZ into the manga folder
    CHAPTERS[:] = [3, 2, 1]
    manga.follow(MID, "Test Manga", hits[0]["cover"])
    # Following now returns at once; the background worker downloads every chapter.
    def ready():
        p = manga.download_progress(MID)
        return p.get("total", 0) > 0 and p.get("done", 0) >= p["total"]
    assert wait_for(ready), "background chapter download did not finish"
    entry = manga._st["following"][MID]
    assert len(entry["chapters"]) == 3
    folder = Path(TMP) / "Test Manga"
    saved = sorted(folder.glob("*.cbz"))
    assert len(saved) == 3
    with zipfile.ZipFile(saved[0]) as z:
        names = z.namelist()
        assert [n for n in names if n != "ComicInfo.xml"] == ["0001.jpg"]
        assert b"<LanguageISO>en</LanguageISO>" in z.read("ComicInfo.xml")
    print(f"follow + initial CBZ download: OK ({len(saved)} chapters)")

    # 3. the library id matches media_library's own formula (forward slashes)
    from media_library import Library
    rel = f"Test Manga/{saved[0].name}"
    assert Library.make_id(Path(TMP), rel) == manga._library_iid(rel)

    # 4. a new chapter -> downloaded and listed on the Manga page, but no phone alert
    CHAPTERS.insert(0, 4)
    out = manga.check_new(MID)
    assert out == {"checked": 1, "new": 1}, out
    assert len(manga._st["following"][MID]["chapters"]) == 4
    assert manga.alerts() == []  # owner: "To read" series stay quiet in /v1/sync
    assert len(list(folder.glob("*.cbz"))) == 4
    assert manga.check_new(MID)["new"] == 0
    # 2026-11-23 (owner): only real new releases are "New" - the first download of the series is not.
    assert len(manga.recent()) == 1 and manga.recent()[0]["chapter"] == "4", manga.recent()
    # Owner request: arrivals are listed on the Manga page and NEVER become phone warnings, even for a
    # series tagged Reading (that used to send two identical alerts when MangaDex had two ids for a chapter).
    assert manga.set_status(MID, "reading")["status"] == "reading"
    CHAPTERS.insert(0, 5)
    assert manga.check_new(MID)["new"] == 1
    assert manga.alerts() == []
    manga.set_status(MID, "to_read")
    assert manga.alerts() == []
    print("new chapter download + no phone warnings: OK")

    # 4c. a reupload with a different chapter id but the same number is already on disk: skip it, no 404.
    CHAPTERS.insert(0, "3b")
    assert manga.check_new(MID)["new"] == 0
    assert manga.settings()["last_error"] == "", manga.settings()["last_error"]
    assert manga._chapter_key("Ch 086.10") == "86.1"
    try:
        manga._page_urls("file:some-library-id")
        raise AssertionError("a local CBZ was accepted as an online chapter")
    except manga.MangaNotFound:
        pass
    print("duplicate chapter number + local CBZ 404 guard: OK")

    # 4d. one malformed MangaDex count must not turn a chapter list into a 500.
    bad_mid = "33333333-4444-5555-6666-777777777777"
    manga._st["following"][bad_mid] = {"title": "Bad Counts", "cover": "", "added": 0,
                                       "chapters": [], "files": {}}
    real_get = manga._get
    manga._get = lambda path, params=None, timeout=20: {
        "data": [{"id": "bad-chapter", "attributes": {"chapter": "7", "pages": "lots",
                 "translatedLanguage": "en", "publishAt": "2026-11-20T00:00:00+00:00"}}],
        "total": "unknown"}
    manga._FEED_CACHE.clear()
    try:
        rows = manga.chapters(bad_mid, 20)
        assert rows and rows[0]["pages"] == 0, rows
    finally:
        manga._get = real_get
        manga._st["following"].pop(bad_mid, None)
    print("malformed chapter counts are tolerated: OK")

    # 4b. one-shot smart migration: many statuses, one state write, no overwriting a chosen status.
    migrate_mid = "22222222-3333-4444-5555-666666666666"
    manga._st["following"][migrate_mid] = {"title": "Old Follow", "cover": "", "added": 0,
                                           "chapters": [], "files": {}}
    migrated = manga.set_status_many({MID: "reading", migrate_mid: "to_read", "missing": "read"})
    assert migrated["changed"] == 1, migrated
    assert manga._st["following"][MID]["status"] == "to_read"       # owner's current choice wins
    assert manga._st["following"][migrate_mid]["status"] == "to_read"
    manga._st["following"].pop(migrate_mid, None)
    print("one-shot status migration: OK")

    # 5. unfollow keeps the files but stops the checks
    manga.unfollow(MID)
    assert manga.following() == []
    assert len(list(folder.glob("*.cbz"))) == 5

    # 6. the source must be HTTPS
    try:
        manga.save_settings({"api": "http://example.test"})
        raise AssertionError("http source was accepted")
    except manga.MangaError:
        pass
    print("unfollow + https-only source: OK")

    # 7. details + recommendations (search results get a cover, rating and a reason)
    d = manga.details(MID)
    assert d["rating"] == 4.5 and d["follows"] == 123 and d["total_chapters"] == 12
    assert d["tags"] == ["Adventure", "Fantasy"] and "Someone" in d["author"]
    other = "99999999-2222-3333-4444-555555555555"
    manga._st["following"][other] = {"title": "Other", "cover": "", "added": 0, "chapters": [], "files": {}}
    manga._REC_CACHE.update(t=0, items=[])
    rec = manga.recommend(5)
    assert rec and rec[0]["id"] == MID and rec[0]["why"] == "Popular on MangaDex"
    print("details + recommendations: OK")


if __name__ == "__main__":
    main()
