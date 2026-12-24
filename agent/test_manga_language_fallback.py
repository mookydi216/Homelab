"""Owner 2026-11-29: manga downloads are English-only. No other-language fallback, ever."""
from __future__ import annotations

from pathlib import Path
import importlib
import sys
from types import SimpleNamespace
from typing import Any
import zipfile

import pytest

# Do NOT import manga at collection time: it imports server_config, and later route test modules need to set
# their own HOMELAB_AGENT_CONFIG before that module is cached (they pin the agent token at import).
manga: Any = None


@pytest.fixture(autouse=True)
def _lazy_manga() -> None:
    global manga
    manga = importlib.import_module("manga")


MID = "00000000-0000-0000-0000-0000000000aa"


@pytest.fixture
def clean(monkeypatch: pytest.MonkeyPatch, _lazy_manga: None) -> None:
    monkeypatch.setattr(manga, "_st", {"following": {MID: {"title": "Test", "chapters": [], "files": {}}},
                                       "recent": {}, "last_check": 0.0, "last_error": "",
                                       "catchup": manga._catchup_default()})
    monkeypatch.setattr(manga, "settings", lambda: {"enabled": True, "language": "en", "data_saver": True,
                                                    "directory": "", "api": "https://api.mangadex.org"})
    monkeypatch.setattr(manga, "disk_chapters", lambda title: [])
    monkeypatch.setattr(manga, "_save", lambda: None)
    monkeypatch.setattr(manga, "_throttle", lambda: None)
    monkeypatch.setattr(manga, "_FEED_CACHE", {})
    monkeypatch.setattr(manga, "_FEED_NOTES", {})
    monkeypatch.setattr(manga, "_FEED_REFRESHING", set())


def _row(cid: str, lang: str, chapter: str = "1") -> dict[str, Any]:
    return {"id": cid, "attributes": {"chapter": chapter, "translatedLanguage": lang, "title": None, "pages": 5}}


def _fake_get(calls: list[dict[str, Any]], pages: dict[str, list[dict[str, Any]]]):
    def get(path: str, params: dict[str, Any] | None = None, timeout: float = 20.0) -> dict[str, Any]:
        p = dict(params or {})
        calls.append(p)
        key = "preferred" if p.get("translatedLanguage[]") else "unfiltered"
        rows = pages.get(key, [])
        return {"data": rows[: p.get("limit", 100)], "total": len(rows)}
    return get


def test_no_english_chapters_does_not_query_or_return_other_languages(clean: None,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(manga, "_get", _fake_get(calls, {
        "preferred": [], "unfiltered": [_row("ru1", "ru", "10"), _row("es1", "es-la", "9")]}))
    assert manga.chapters(MID) == []
    note = manga.chapter_note(MID)
    assert "No downloadable English chapters" in note
    assert "Russian" not in note and "Spanish" not in note
    assert len(calls) == 1, "an unfiltered fallback query must never happen"
    assert calls[0].get("translatedLanguage[]") == ["en"]


def test_legacy_per_series_language_is_ignored(clean: None, monkeypatch: pytest.MonkeyPatch) -> None:
    manga._st["following"][MID]["language"] = "ru"
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(manga, "_get", _fake_get(calls, {"preferred": [_row("en1", "en")], "unfiltered": []}))
    assert [r["id"] for r in manga.chapters(MID)] == ["en1"]
    assert calls[0].get("translatedLanguage[]") == ["en"]


def test_non_english_rows_in_a_stale_cache_are_not_downloadable(clean: None,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manga, "_FEED_CACHE", {(MID, "en", 0, 0): (0.0, [_row("ru1", "ru")])})
    assert manga.chapters(MID) == []


def test_manual_language_change_is_refused_without_touching_saved_files(clean: None) -> None:
    manga._st["following"][MID].update({"chapters": ["ru1"], "files": {"ru1": {"name": "old ru.cbz"}}})
    with pytest.raises(manga.MangaError, match="English-only"):
        manga.set_language(MID, "ru")
    entry = manga._st["following"][MID]
    assert entry["chapters"] == ["ru1"]
    assert entry["files"]["ru1"]["name"] == "old ru.cbz"


def test_settings_cannot_enable_another_language(clean: None) -> None:
    with pytest.raises(manga.MangaError, match="English-only"):
        manga.save_settings({"language": "ru"})


def test_preferred_language_skips_the_extra_query(clean: None, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(manga, "_get", _fake_get(calls, {"preferred": [_row("en1", "en")], "unfiltered": []}))
    assert [r["id"] for r in manga.chapters(MID)] == ["en1"]
    assert manga.chapter_note(MID) == ""
    assert len(calls) == 1


def test_chapter_reply_carries_the_empty_reason(clean: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manga, "_get", _fake_get([], {"preferred": [], "unfiltered": [_row("ru1", "ru")]}))
    first = manga.chapters_view(MID)
    assert first["chapters"] == []   # cold lists stay fast; the feed fills in the background
    assert first["note"]             # either "Loading…" or the finished explanation
    for _ in range(50):
        if manga._FEED_CACHE.get((MID, "en", 0, 0)):
            break
        import time as _time
        _time.sleep(0.02)
    reply = manga.chapters_view(MID)
    assert reply["chapters"] == []
    assert "No downloadable English chapters" in reply["note"]


def test_source_outage_does_not_look_like_zero_chapters(clean: None, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(path: str, params: dict[str, Any] | None = None, timeout: float = 20.0) -> dict[str, Any]:
        raise manga.MangaError("the manga source isn't answering (check the internet connection)")
    monkeypatch.setattr(manga, "_get", broken)
    assert manga.chapters(MID) == []
    assert "isn't answering" in manga.chapter_note(MID)


# --- language is written, stored and sent back to the phone -----------------------------------------

@pytest.fixture
def storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, _lazy_manga: None) -> Path:
    """Isolated Manga folder + books-state; nothing can touch the live library."""
    root = tmp_path / "Manga"
    root.mkdir()
    monkeypatch.setattr(manga, "STATE", tmp_path / "manga.json")
    monkeypatch.setattr(manga, "_st", {"following": {MID: {"title": "Test", "chapters": [], "files": {}}},
                                       "recent": {}, "last_check": 0.0, "last_error": "",
                                       "catchup": manga._catchup_default()})
    monkeypatch.setattr(manga, "settings", lambda: {"enabled": True, "language": "en", "data_saver": True,
                                                     "directory": str(root), "api": "https://api.mangadex.org"})
    monkeypatch.setattr(manga, "BOOKS_STATE", tmp_path / "books-state")
    monkeypatch.setattr(manga, "_save", lambda: None)
    monkeypatch.setattr(manga, "_throttle", lambda: None)
    monkeypatch.setattr(manga, "_rescan", lambda: None)
    monkeypatch.setattr(manga, "_rescan_after_check", lambda: None)
    monkeypatch.setattr(manga, "_FEED_CACHE", {})
    monkeypatch.setattr(manga, "_FEED_NOTES", {})
    monkeypatch.setattr(manga, "_FEED_REFRESHING", set())
    monkeypatch.setattr(manga, "_LANG_CACHE", {})
    monkeypatch.setattr(manga, "_CBZ_LANG_CACHE", {})
    monkeypatch.setattr(manga, "_LANG_PATH", tmp_path / "cbz-lang-cache.json")
    monkeypatch.setitem(sys.modules, "hot_cache", SimpleNamespace(want=lambda path: None))
    return root


def _pages_get(monkeypatch: pytest.MonkeyPatch, langs: dict[str, str], pages: bool = True) -> list[tuple[str, Any]]:
    """Fake MangaDex: /chapter/{id} gives the language, /at-home gives one page, /feed is empty."""
    calls: list[tuple[str, Any]] = []

    def get(path: str, params: dict[str, Any] | None = None, timeout: float = 20.0) -> dict[str, Any]:
        calls.append((path, dict(params or {})))
        if path.startswith("/chapter/"):
            cid = path.rsplit("/", 1)[-1]
            return {"data": {"id": cid, "attributes": {"translatedLanguage": langs.get(cid, "")}}}
        if path.startswith("/at-home/server/"):
            return {"baseUrl": "https://pages.test",
                    "chapter": {"hash": "h", "dataSaver": ["1.jpg"] if pages else []}}
        if path.endswith("/feed"):
            return {"data": [], "total": 0}
        raise AssertionError(f"unexpected API call {path}")
    monkeypatch.setattr(manga, "_get", get)
    monkeypatch.setattr(manga, "_fetch_bytes", lambda url: b"\xff\xd8\xff" + b"x" * 70_000)
    return calls


def test_download_persists_lang_in_record_and_comicinfo(storage: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _pages_get(monkeypatch, {"en1": "en"})
    got = manga.download(MID, {"id": "en1", "chapter": "7", "title": "English", "lang": "en"}, rescan=False)
    path = storage / got["path"]
    assert got["lang"] == "en" and path.is_file()
    assert manga._st["following"][MID]["files"]["en1"]["lang"] == "en"
    with zipfile.ZipFile(path) as z:
        assert "<LanguageISO>en</LanguageISO>" in z.read("ComicInfo.xml").decode()
        assert "0001.jpg" in z.namelist()
    assert manga._cbz_lang(path) == "en"
    assert any(p == "/chapter/en1" for p, _ in calls), "even a client's 'en' claim is verified on MangaDex"
    disk = manga.disk_chapters("Test")
    assert len(disk) == 1 and disk[0]["lang"] == "en"
    rows = manga.chapters(MID)
    assert len(rows) == 1 and rows[0]["lang"] == "en" and rows[0]["have"] is True


def test_unknown_language_is_verified_then_refused(storage: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _pages_get(monkeypatch, {"es1": "es-la"})
    for chapter in ({"id": "es1", "chapter": "7", "lang": "es-la"},
                    {"id": "es1", "chapter": "7"},                 # old client: verify on MangaDex
                    {"id": "es1", "chapter": "7", "lang": "en"}):   # a lying client is not enough
        with pytest.raises(manga.MangaError, match="English-only"):
            manga.download(MID, chapter, rescan=False)
    assert any(p == "/chapter/es1" for p, _ in calls)
    assert list(storage.glob("*/*.cbz")) == []
    assert manga._st["following"][MID]["files"] == {}


def test_cbz_lang_is_safe_on_broken_or_unlabelled_files(storage: Path) -> None:
    bad = storage / "bad.cbz"
    bad.write_bytes(b"not a zip")
    assert manga._cbz_lang(bad) == ""
    plain = storage / "plain.cbz"
    with zipfile.ZipFile(plain, "w") as z:
        z.writestr("0001.jpg", b"page")
    assert manga._cbz_lang(plain) == ""


def test_disk_rows_use_the_record_then_comicinfo(storage: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    _pages_get(monkeypatch, {})
    folder = storage / "Test"
    folder.mkdir()
    name = "Ch 9 - Old.cbz"
    with zipfile.ZipFile(folder / name, "w") as z:
        z.writestr("0001.jpg", b"page")
    manga._st["following"][MID]["files"]["legacy"] = {"name": name, "iid": "old", "at": 1.0, "lang": "ru"}
    manga.invalidate_disk_cache()
    assert manga.disk_chapters("Test")[0]["lang"] == "ru"
    with zipfile.ZipFile(folder / name, "w") as z:
        z.writestr("0001.jpg", b"page")
        z.writestr("ComicInfo.xml", "<ComicInfo><LanguageISO>en</LanguageISO></ComicInfo>")
    manga.invalidate_disk_cache()
    assert manga.disk_chapters("Test")[0]["lang"] == "ru", "2026-12-02: no zip is opened while the record knows"
    manga._st["following"][MID]["files"].clear()
    manga.invalidate_disk_cache()
    assert manga.disk_chapters("Test")[0]["lang"] == "en"
    assert manga.chapters(MID)[0]["lang"] == "en"


def test_all_download_loops_refuse_non_english_rows(clean: None, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_row("es7", "es-la", "7"), _row("id7", "id", "7"), _row("ru7", "ru", "7"),
            _row("en7", "en", "7")]
    rows = [{**r, "chapter": "7"} for r in rows]          # chapters() always gives the number on top
    monkeypatch.setattr(manga, "chapters", lambda mid, limit=0, offset=0: list(rows))
    monkeypatch.setattr(manga, "disk_chapters", lambda title: [])
    monkeypatch.setattr(manga, "_low_disk", lambda: False)
    monkeypatch.setattr(manga, "_rescan", lambda: None)
    calls: list[str] = []

    def fake_download(mid: str, chapter: dict[str, Any], rescan: bool = True) -> dict[str, str]:
        calls.append(str(chapter.get("id")))
        return {"name": str(chapter.get("id")) + ".cbz", "iid": str(chapter.get("id"))}
    monkeypatch.setattr(manga, "download", fake_download)
    monkeypatch.setattr(manga.manga_sources, "search_sites", lambda q, n=8: [])
    monkeypatch.setattr(manga, "_rescan_added", lambda: None)
    monkeypatch.setattr(manga, "_rescan_after_check", lambda: None)

    manga._download_all_now(MID)
    assert calls == ["en7"], calls
    calls.clear()

    ok, err, got = manga._catchup_series(MID)
    assert (ok, err, got) == (True, "", 1) and calls == ["en7"]
    calls.clear()

    assert manga.check_new(MID)["new"] == 1 and calls == ["en7"]
