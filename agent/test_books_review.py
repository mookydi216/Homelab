"""Faults found in the 2026-12-23 review of the books / audiobook / manga code. Offline; everything is in temp folders.
Run: python test_books_review.py"""
from __future__ import annotations

import asyncio
import contextlib
import http.server
import io
import json
import os
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TMP = Path(tempfile.mkdtemp(prefix="books-review-"))
(TMP / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n')
os.environ["HOMELAB_AGENT_CONFIG"] = str(TMP / "config.toml")
os.environ["HOMELAB_FILES_INDEX"] = "0"

import server_app  # noqa: E402

server_app.load_routes()
import anilist  # noqa: E402
import audio_join  # noqa: E402
import audio_missing as am  # noqa: E402
import audiobook_cap  # noqa: E402
import book_covers  # noqa: E402
import book_reading_plan as brp  # noqa: E402
import books_convert  # noqa: E402
import libgen  # noqa: E402
import manga  # noqa: E402
import manga_care  # noqa: E402
import manga_sources  # noqa: E402
import manga_text  # noqa: E402
import routes_library as rl  # noqa: E402

JPEG = b"\xff\xd8\xff" + b"x" * 70_000
UUID = "00000000-0000-0000-0000-0000000000aa"


@contextlib.contextmanager
def manga_world(following: dict | None = None):
    root = Path(tempfile.mkdtemp(dir=TMP))
    st = {"following": following or {}, "recent": {}, "likes": {}, "last_check": 0, "last_error": "",
          "catchup": manga._catchup_default()}
    with mock.patch.multiple(manga, _st=st, directory=lambda: root, _save=lambda: None, _low_disk=lambda *a: False,
                             _rescan=lambda: None, _rescan_added=lambda: None, _rescan_after_check=lambda: None,
                             learn_names=lambda: 0, phone_nums=lambda e: set()), \
            mock.patch.object(manga_sources, "search_sites", lambda q, n=8: []):
        manga.invalidate_disk_cache()
        yield SimpleNamespace(root=root, st=st)


# ------------------------------------------------------------------ audiobooks
def test_first_search_result_can_be_grabbed() -> None:
    grabbed = []
    work = {"title": "Dune", "work_key": "dune", "keys": ["dune"]}
    with mock.patch.multiple(am, LEDGER=TMP / "first.json", _auto_works=lambda *a: ({"b": work}, {"b"}, {}), _audio_present=lambda b: False,
                             _auto_title=lambda w: "Dune", _pick_audio=lambda rows, keys: rows[0], disk_ok=lambda n=0: True):
        am._run_auto("j", ["b"], lambda q: {"token": "t", "items": [{"n": 0, "title": "Dune"}]}, grabbed.append, object(), {})
    assert [g["n"] for g in grabbed] == [0]


def test_two_jobs_do_not_wipe_each_others_ledger() -> None:
    with mock.patch.object(am, "LEDGER", TMP / "ledger.json"):
        am._load_ledger()                       # a copy held by the slower job
        am._record("one", "added", "daily")
        am._record("two", "failed")
        assert set(am._load_ledger()["entries"]) == {"one", "two"}
        ledger = am._load_ledger()
        ledger["entries"]["left"] = {"state": "queued", "at": time.time(), "job_id": "j"}
        am._save_ledger(ledger)
        am._release_queued("j")
        assert set(am._load_ledger()["entries"]) == {"one", "two"}
    old = {"state": "queued", "at": time.time() - am.JOB_TTL - 1}
    assert not am._ledger_blocks(old, time.time()) and am._ledger_blocks({**old, "at": time.time()}, time.time())


def test_upper_case_mp3_stays_an_mp3() -> None:
    cmd = audiobook_cap.command(Path("a.MP3"), Path("b.MP3"), cover=False)
    assert "libmp3lame" in cmd and "mp4" not in cmd


def test_deleting_a_cleaned_up_audiobook_keeps_it_in_the_trash() -> None:
    books, joined = TMP / "del" / "books", TMP / "del" / "joined"
    books.mkdir(parents=True)
    joined.mkdir()
    (joined / "gid.m4b").write_bytes(b"the only copy")
    (joined / "gid.json").write_text(json.dumps({"consolidated": True, "parts": [], "item": {"title": "A: Book"}}))
    with mock.patch.object(rl.library, "dirs", {**rl.library.dirs, "books": [books]}):
        moved = rl._trash_joined(joined, "gid", joined / "gid.m4b")
    assert [Path(m).read_bytes() for m in moved] == [b"the only copy"] and Path(moved[0]).parent == books / ".trash"
    assert audio_join.only_copy(joined, "gid") == "" and not (joined / "gid.m4b").exists()


# ------------------------------------------------------------------ books
def test_page_names_with_and_without_numbers_sort() -> None:
    assert sorted(["cover.jpg", "10.jpg", "2.jpg"], key=books_convert._page_key)[:2] == ["2.jpg", "10.jpg"]


def test_rtf_emoji() -> None:
    f = TMP / "e.rtf"
    f.write_text(r"{\rtf1 Hi \u-10179?\u-8704? there\par}")
    text = books_convert.rtf_blocks(f)[0][1]
    text.encode("utf-8")
    assert "\U0001f600" in text


def test_epub_cover_with_an_encoded_name() -> None:
    f = TMP / "c.epub"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OPS/c.opf"/></rootfiles></container>')
        z.writestr("OPS/c.opf", '<package xmlns="http://www.idpf.org/2007/opf"><metadata><meta name="cover" content="i"/></metadata><manifest><item id="i" href="capa%C3%A7.jpg" media-type="image/jpeg"/></manifest></package>')
        z.writestr("OPS/capaç.jpg", b"picture")
    assert book_covers.raw_cover(f) == b"picture"


def test_a_wrong_model_answer_ends_the_job() -> None:
    f = TMP / "book.txt"
    f.write_text("One paragraph.\n\nAnother one.")
    plans = brp.ReadingPlans(TMP / "plans")
    reply = io.BytesIO(json.dumps({"response": "[1, 2]"}).encode())
    with mock.patch.multiple(brp, available=lambda b: True, has_model=lambda m, b: True), \
            mock.patch("urllib.request.urlopen", lambda *a, **k: contextlib.nullcontext(reply)):
        plans._jobs["j"] = {"id": "j", "iid": "x", "status": "queued", "pct": 0.0, "error": "", "started": 0}
        plans._run("j", "x", f, "txt")
    assert plans._jobs["j"]["status"] in ("done", "error")


def test_an_empty_mirror_does_not_hide_the_others() -> None:
    row = {"format": "epub", "title": "T", "md5": "m"}

    def parse(page: str, base: str, limit: int = 40) -> list:
        return [row] if "good" in base else []

    def urlopen(req, timeout=0):  # noqa: ANN001, ANN202, ARG001
        time.sleep(0.3 if "good" in req.full_url else 0)
        return contextlib.nullcontext(io.BytesIO(b""))
    libgen._cache.clear()
    with mock.patch.multiple(libgen, MIRRORS=("https://empty.test", "https://good.test"), parse=parse), \
            mock.patch("urllib.request.urlopen", urlopen):
        assert libgen.search("some book") == [row]


def test_one_deleted_author_does_not_stop_the_others() -> None:
    def get(q: str, v: dict) -> dict:
        if v["i"] == 1:
            raise anilist.Gone("gone")
        return {"Staff": {"staffMedia": {"nodes": [{"id": 9, "title": {"english": "New"}}]}}}
    state = {"authors": {"1": {"name": "A", "seen": []}, "2": {"name": "B", "seen": []}}, "news": []}
    with mock.patch.multiple(anilist, state=lambda: state, _change=lambda fn: fn(state)):
        assert anilist.check_authors(get)["line"] == "1 new"


def test_reading_state_updates_do_not_get_lost() -> None:
    f = TMP / "state" / "state.json"

    def add(n: int) -> None:
        rl._state_change(f, lambda s: s.setdefault("pos", {}).update({str(n): {"i": n}}))
    threads = [threading.Thread(target=add, args=(n,)) for n in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(json.loads(f.read_text())["pos"]) == 12


def test_library_lists_need_the_accounts_permission() -> None:
    refused = rl.HTTPException(403, "no")
    calls = [rl.library_random, rl.library_folders, rl.library_find_name, rl.library_stats, rl.library_recent_items]
    with mock.patch.object(rl, "_check", mock.Mock(side_effect=refused)):
        for route in calls:
            try:
                asyncio.run(route(SimpleNamespace(headers={}), kind="books"))
                raise AssertionError(f"{route.__name__} answered")
            except rl.HTTPException as e:
                assert e.status_code == 403


# ------------------------------------------------------------------ manga
class _CutOff(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Length", "100000")
        self.end_headers()
        self.wfile.write(JPEG[:1000] if self.path == "/cut" else JPEG[:3] + b"x" * 99_997)

    def log_message(self, *a) -> None:  # noqa: ANN002
        pass


def test_half_a_page_is_not_a_page() -> None:
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _CutOff)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        with mock.patch.object(manga, "_throttle", lambda url="": None), mock.patch.object(manga.time, "sleep", lambda s: None):
            assert len(manga._fetch_bytes(base + "/whole")) == 100_000
            try:
                manga._fetch_bytes(base + "/cut")
                raise AssertionError("half a picture was accepted")
            except OSError as e:
                assert "cut off" in str(e)
    finally:
        srv.shutdown()


def test_pages_are_written_in_order_and_not_all_asked_at_once() -> None:
    running, most, lock = 0, 0, threading.Lock()
    started: list[int] = []

    def fetch(url: str) -> bytes:
        nonlocal running, most
        n = int(url)
        with lock:
            started.append(n)
            running += 1
            most = max(most, running)
        time.sleep(0.02 if n % 3 else 0.06)
        with lock:
            running -= 1
        return JPEG + str(n).encode()
    out = io.BytesIO()
    with mock.patch.object(manga, "_fetch_bytes", fetch), mock.patch.object(manga, "_page_workers", lambda: 8):
        with zipfile.ZipFile(out, "w") as z:
            manga._write_pages(z, [str(n) for n in range(40)])
    with zipfile.ZipFile(out) as z:
        assert z.namelist() == [f"{n:04d}.jpg" for n in range(1, 41)]
        assert [z.read(n)[len(JPEG):] for n in z.namelist()] == [str(n).encode() for n in range(40)]
    assert 1 < most <= 8

    def broken(url: str) -> bytes:
        started.append(int(url))
        if url == "2":
            raise OSError("gone")
        return JPEG
    started.clear()
    with mock.patch.object(manga, "_fetch_bytes", broken), zipfile.ZipFile(io.BytesIO(), "w") as z:
        try:
            manga._write_pages(z, [str(n) for n in range(200)])
            raise AssertionError("a missing page was accepted")
        except manga.MangaError as e:
            assert "page 3 of 200" in str(e) and len(started) < 20


def test_a_removed_series_does_not_come_back() -> None:
    with manga_world({UUID: {"title": "Gone", "chapters": [], "files": {}}}) as w:
        def pages(*a) -> list:  # noqa: ANN002
            del w.st["following"][UUID]             # removed on the phone while the chapter downloads
            return ["1"]
        rows = [{"id": f"c{n}", "chapter": str(n), "lang": "en"} for n in range(1, 4)]
        with mock.patch.multiple(manga, _pages_in_order=pages, _fetch_bytes=lambda u: JPEG, chapters=lambda *a, **k: rows,
                                 _chapter_language=lambda cid: "en"), mock.patch.object(manga_care, "note", lambda *a: None):
            manga._download_all(UUID)
        assert w.st["following"] == {} and list(w.root.iterdir()) == []


def test_one_bad_chapter_does_not_hide_the_rest() -> None:
    rows = [{"id": f"c{n}", "chapter": str(n), "lang": "en"} for n in range(9, 0, -1)]
    got = []

    def download(mid: str, c: dict, rescan: bool = True, lang: str = "") -> dict:
        if c["chapter"] == "9":
            raise manga.MangaError("no pages")
        got.append(c["chapter"])
        return {"iid": "", "name": ""}
    for run in (lambda: manga._check_one_series(UUID, 0.0), lambda: manga._download_all_now(UUID)):
        got.clear()
        with manga_world({UUID: {"title": "S", "chapters": [], "files": {}}}), \
                mock.patch.multiple(manga, chapters=lambda *a, **k: list(rows), download=download):
            run()
        assert got == [str(n) for n in range(8, 0, -1)]


def test_manual_check_counts_only_its_own_chapters() -> None:
    with manga_world({UUID: {"title": "S", "chapters": [], "files": {}}}) as w:
        w.st["catchup"]["fetched"] = 5000
        with mock.patch.multiple(manga, chapters=lambda *a, **k: [{"id": "c1", "chapter": "1", "lang": "en"}],
                                 download=lambda *a, **k: {}, settings=lambda: {"enabled": True}, _tune_soon=lambda: None):
            assert manga._manual_full_check() == {"checked": 1, "new": 1, "error": ""}


def test_language_is_looked_up_per_series() -> None:
    with manga_world({"a": {"title": "A", "files": {"1": {"name": "Ch 1.cbz", "lang": "ru"}}},
                      "b": {"title": "B", "files": {"2": {"name": "Ch 1.cbz", "lang": "en"}}}}) as w:
        for t in "AB":
            (w.root / t).mkdir()
            (w.root / t / "Ch 1.cbz").write_bytes(b"x")
        assert [manga.disk_chapters(t)[0]["lang"] for t in "AB"] == ["ru", "en"]
        assert {s["title"]: s["items"][0]["lang"] for s in manga._downloaded_now()["series"]} == {"A": "ru", "B": "en"}


def test_replaced_chapters_keep_their_number() -> None:
    old = [("5", "ru5"), ("6", "ru6")]
    entry = {"title": "S", "chapters": [c for _, c in old], "files": {c: {"name": f"Ch {n}.cbz", "lang": "ru"} for n, c in old}}
    feed = [{"id": f"en{n}", "attributes": {"chapter": n, "title": None, "translatedLanguage": "en"}} for n, _ in old]
    with manga_world({UUID: entry}) as w:
        (w.root / "S").mkdir()
        for n, _ in old:
            with zipfile.ZipFile(w.root / "S" / f"Ch {n}.cbz", "w") as z:
                z.writestr("0001.jpg", b"old")
        with mock.patch.multiple(manga, _english_feed=lambda mid: feed, _page_urls=lambda cid: ["1"], _chapter_language=lambda c: "en",
                                 _fetch_bytes=lambda u: JPEG, _prefetch_languages=lambda c: 0, BOOKS_STATE=TMP / "none"), \
                mock.patch.object(manga_care, "note", lambda *a: None):
            out = manga.migrate_non_english(dry=False, job="x")
        assert out["replaced"] == 2, out
        assert sorted(p.name for p in (w.root / "S").glob("*.cbz")) == ["Ch 5.cbz", "Ch 6.cbz"]
        assert all(manga._cbz_lang(p) == "en" for p in (w.root / "S").glob("*.cbz"))
        assert len(list((w.root / ".trash" / "S").glob("*.cbz"))) == 2


def test_full_quality_copy_keeps_the_language() -> None:
    f = TMP / "Ch 1.5.cbz"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("ComicInfo.xml", "<ComicInfo><LanguageISO>en</LanguageISO></ComicInfo>")
        z.writestr("0001.jpg", b"small")
    with mock.patch.object(manga, "_fetch_bytes", lambda u: JPEG):
        manga._rebuild(f, ["1", "2"])
    assert manga._cbz_lang_read(f) == "en" and len(zipfile.ZipFile(f).namelist()) == 3


def test_recommendations_search_by_tag_id() -> None:
    asked = []

    def get(path: str, params: dict | None = None, timeout: float = 20) -> dict:
        if path == "/manga":
            asked.append(params)
            return {"data": [{"id": "new", "attributes": {"title": {"en": "New"}}}]}
        if path.startswith("/statistics"):
            return {}
        return {"data": {"id": UUID, "attributes": {"title": {"en": "S"}, "tags": [{"id": "tag-1", "attributes": {"name": {"en": "Comedy"}}}]}}}
    with manga_world({UUID: {"title": "S"}}), mock.patch.object(manga, "_get", get):
        manga._REC_CACHE.update(t=0.0, items=[])
        rows = manga.recommend(5)
    assert asked[0]["includedTags[]"] == ["tag-1"] and rows[0]["why"] == "Because you like S"


def test_a_small_search_is_not_the_answer_to_a_big_one() -> None:
    site = lambda q, n: [manga_sources._row("weebcentral", str(i), f"Slime {i}", "u") for i in range(n)]  # noqa: E731
    manga_sources._SEARCH_CACHE.clear()
    with mock.patch.dict(manga_sources._SEARCH, {"weebcentral": site}, clear=True):
        assert len(manga_sources.search_all("slime", 1)) == 1
        assert len(manga_sources.search_all("slime", 10)) == 10


def test_two_pages_with_one_name_stay_two_pages() -> None:
    from PIL import Image
    f = TMP / "care.cbz"
    with zipfile.ZipFile(f, "w") as z:
        for name, fmt in (("1.jpg", "JPEG"), ("1.png", "PNG"), ("2.png", "PNG")):
            b = io.BytesIO()
            Image.effect_noise((400, 400), 60).convert("RGB").save(b, fmt, **({"quality": 100} if fmt == "JPEG" else {}))
            z.writestr(name, b.getvalue())
    assert manga_care.pack(f, write=False)["state"] == "ok"
    assert manga_care.pack(f)["state"] == "small"
    names = zipfile.ZipFile(f).namelist()
    assert len(set(names)) == 3, names


def test_a_text_program_that_never_starts_marks_nothing_as_read() -> None:
    root = TMP / "ocr"
    (root / "S").mkdir(parents=True)
    for n in range(5):
        (root / "S" / f"Ch {n}.cbz").write_bytes(b"x")
    prog = TMP / "ocr.sh"
    held = lambda by_hand: ""  # noqa: E731
    with mock.patch.multiple(manga_text, DB=TMP / "text.db", PY=prog):
        prog.write_text("#!/bin/sh\nexit 1\n")
        prog.chmod(0o755)
        assert "does not start" in manga_text.run(root, [], held=held)["line"]
        assert len(manga_text.todo(root, [])) == 5
        prog.write_text('#!/bin/sh\nread l; echo \'{"pages": [["hello"]]}\'\nread l; exit 1\n')   # dies on every second one
        assert manga_text.run(root, [], held=held)["done"] == 5
        assert manga_text.todo(root, []) == []
        assert len(manga_text.search("hello")) == 3


def test_release_dates_are_written_once() -> None:
    rows = [{"id": f"c{n}", "attributes": {"chapter": str(n), "title": f"T{n}", "translatedLanguage": "en",
                                           "publishAt": "2026-01-02T00:00:00"}} for n in range(30)]
    saves = []
    with manga_world({UUID: {"title": "S", "files": {f"c{n}": {"iid": f"i{n}", "name": "x"} for n in range(30)}}}), \
            mock.patch.multiple(manga, _feed_rows=lambda *a, **k: rows, _dates_cache={}), \
            mock.patch.object(manga.jsonfile, "save", lambda *a, **k: saves.append(1)):
        manga.chapters(UUID)
        assert manga.release_date("i7") == "2026-01-02"
    assert len(saves) == 1


if __name__ == "__main__":
    tests = [(k, v) for k, v in list(globals().items()) if k.startswith("test_") and callable(v)]
    for name, fn in tests:
        fn()
        print("ok", name)
    print(f"{len(tests)} tests passed")
