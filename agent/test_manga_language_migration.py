"""Owner 2026-11-29: the non-English chapter migration.

A fake MangaDex feed carries es / id / ru / en rows for the same chapter number. Only the English row may
be saved, the old CBZ is moved to .trash only after a verified English file exists, and reading progress
follows the new library id. Nothing here touches the live Manga folder or books-state.
"""
from __future__ import annotations

import json
import importlib
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any
import zipfile

import pytest

# Lazy import: manga imports server_config, which pins the agent token. Route test modules in this suite set
# their own config at collection time, so importing manga here would break them. See _lazy_manga below.
manga: Any = None


@pytest.fixture(autouse=True)
def _lazy_manga() -> None:
    global manga
    manga = importlib.import_module("manga")


MID = "00000000-0000-0000-0000-0000000000aa"


def _row(cid: str, lang: str, number: str) -> dict[str, Any]:
    return {"id": cid, "attributes": {"chapter": number, "translatedLanguage": lang,
                                      "title": None, "pages": 1}}


def _make_cbz(path: Path, lang: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("0001.jpg", b"\xff\xd8fake-jpeg")
        if lang:
            z.writestr("ComicInfo.xml", f"<ComicInfo><LanguageISO>{lang}</LanguageISO></ComicInfo>")


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, _lazy_manga: None) -> SimpleNamespace:
    root = tmp_path / "Manga"
    root.mkdir()
    books = tmp_path / "books-state"
    books.mkdir()
    monkeypatch.setattr(manga, "STATE", tmp_path / "manga.json")
    monkeypatch.setattr(manga, "_st", {"following": {}, "recent": {}, "last_check": 0.0,
                                       "last_error": "", "catchup": manga._catchup_default()})
    monkeypatch.setattr(manga, "settings", lambda: {"enabled": True, "language": "en", "data_saver": True,
                                                     "directory": str(root), "api": "https://api.mangadex.org"})
    monkeypatch.setattr(manga, "BOOKS_STATE", books)
    monkeypatch.setattr(manga, "_save", lambda: None)
    monkeypatch.setattr(manga, "_throttle", lambda: None)
    monkeypatch.setattr(manga, "_rescan", lambda: None)
    monkeypatch.setattr(manga, "_FEED_CACHE", {})
    monkeypatch.setattr(manga, "_FEED_NOTES", {})
    monkeypatch.setattr(manga, "_FEED_REFRESHING", set())
    monkeypatch.setattr(manga, "_LANG_CACHE", {})
    monkeypatch.setitem(sys.modules, "hot_cache", SimpleNamespace(want=lambda path: None))
    return SimpleNamespace(root=root, books=books, tmp=tmp_path)


def _seed_legacy(world: SimpleNamespace, number: str, name: str, cid: str, lang: str) -> None:
    # The reader keys state by the same library id disk_chapters() derives from the CBZ's relative path.
    old_iid = manga._library_iid(f"Test/{name}")
    _make_cbz(world.root / "Test" / name)               # saved before ComicInfo.xml existed
    manga._st["following"][MID] = {"title": "Test", "chapters": [cid],
                                   "files": {cid: {"name": name, "iid": old_iid, "at": 12345.0, "lang": lang}}}
    manga._st["recent"][f"{MID}:{number}"] = {"title": "Test", "chapter": number, "name": name,
                                              "iid": old_iid, "mid": MID, "chapter_id": cid,
                                              "at": 999.0, "notify": False}
    state = world.books / "_owner" / "state.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"pos": {old_iid: {"i": 3, "f": 0.5, "at": 1000}},
                                 "marks": {old_iid: [1, 2]},
                                 "prefs": {"read": {old_iid: True}}}), encoding="utf-8")


def _fake_api(monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]],
              langs: dict[str, str], pages: bool = True) -> list[tuple[str, Any]]:
    calls: list[tuple[str, Any]] = []

    def get(path: str, params: dict[str, Any] | None = None, timeout: float = 20.0) -> dict[str, Any]:
        p = dict(params or {})
        calls.append((path, p))
        if path.startswith("/chapter/"):
            cid = path.rsplit("/", 1)[-1]
            return {"data": {"id": cid, "attributes": {"translatedLanguage": langs.get(cid, "")}}}
        if path.startswith("/at-home/server/"):
            return {"baseUrl": "https://pages.test",
                    "chapter": {"hash": "h", "dataSaver": ["1.jpg"] if pages else []}}
        if path.endswith("/feed"):
            wanted = p.get("translatedLanguage[]") or []
            found = [r for r in rows if not wanted
                     or str((r.get("attributes") or {}).get("translatedLanguage")) in wanted]
            return {"data": found[: int(p.get("limit", 100))], "total": len(found)}
        raise AssertionError(f"unexpected API call {path}")
    monkeypatch.setattr(manga, "_get", get)
    monkeypatch.setattr(manga, "_fetch_bytes", lambda url: b"\xff\xd8\xff" + b"x" * 70_000)
    return calls


def _feed(number: str = "7") -> list[dict[str, Any]]:
    return [_row("es1", "es-la", number), _row("id1", "id", number),
            _row("ru1", "ru", number), _row("en1", "en", number)]


def _langs() -> dict[str, str]:
    return {"es1": "es-la", "id1": "id", "ru1": "ru", "en1": "en"}


def test_dry_run_reports_without_downloading_or_moving(world: SimpleNamespace,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_legacy(world, "7", "Ch 7 - Spanish.cbz", "es1", "es-la")
    calls = _fake_api(monkeypatch, _feed(), _langs())
    report = manga.migrate_non_english(dry=True)
    assert report["state"] == "done" and report["dry"] is True
    assert report["total"] == 1 and report["done"] == 1 and report["replaced"] == 0
    assert report["items"][0]["state"] == "would replace" and report["items"][0]["english"] == "en1"
    assert (world.root / "Test" / "Ch 7 - Spanish.cbz").is_file()
    assert not list((world.root / ".trash").glob("**/*.cbz")) if (world.root / ".trash").exists() else True
    assert manga._st["following"][MID]["files"]["es1"]["name"] == "Ch 7 - Spanish.cbz"
    assert not any(p.startswith("/at-home/server/") for p, _ in calls), "a dry run downloads nothing"


def test_migration_replaces_verified_english_and_carries_progress(world: SimpleNamespace,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_legacy(world, "7", "Ch 7 - Spanish.cbz", "es1", "es-la")
    calls = _fake_api(monkeypatch, _feed(), _langs())
    report = manga.migrate_non_english(dry=False)
    assert report["state"] == "done" and report["replaced"] == 1 and report["no_english"] == 0
    assert report["failed"] == 0 and report["items"][0]["state"] == "replaced"
    assert (world.root / ".trash" / "Test" / "Ch 7 - Spanish.cbz").is_file()
    assert not (world.root / "Test" / "Ch 7 - Spanish.cbz").exists()
    assert any(p.startswith("/at-home/server/en1") for p, _ in calls), "the English chapter is downloaded"

    files = manga._st["following"][MID]["files"]
    assert list(files) == ["en1"] and manga._st["following"][MID]["chapters"] == ["en1"]
    record = files["en1"]
    assert record["lang"] == "en" and record["at"] == 12345.0
    new_iid = record["iid"]
    saved = world.root / "Test" / record["name"]
    assert manga._cbz_lang(saved) == "en"
    with zipfile.ZipFile(saved) as z:
        assert z.testzip() is None and "0001.jpg" in z.namelist()
    recent = manga._st["recent"][f"{MID}:7"]
    assert recent["iid"] == new_iid and recent["chapter_id"] == "en1" and recent["at"] == 999.0

    state = json.loads((world.books / "_owner" / "state.json").read_text())
    assert state["pos"][new_iid] == {"i": 3, "f": 0.5, "at": 1000}
    assert state["marks"][new_iid] == [1, 2] and state["prefs"]["read"][new_iid] is True
    assert report["items"][0]["progress_carried"] == 1
    disk = manga.disk_chapters("Test")
    assert len(disk) == 1 and disk[0]["lang"] == "en"


def test_no_english_release_is_trashed_and_listed(world: SimpleNamespace,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_legacy(world, "7", "Ch 7 - Spanish.cbz", "es1", "es-la")
    _fake_api(monkeypatch, _feed()[:3], _langs())   # es / id / ru only
    report = manga.migrate_non_english(dry=False)
    assert report["state"] == "done" and report["no_english"] == 1 and report["replaced"] == 0
    assert report["items"][0]["state"] == "no English release yet"
    assert report["no_english_rows"] == [{"series": "Test", "chapter": "7", "lang": "es-la",
                                          "trash": ".trash/Test/Ch 7 - Spanish.cbz"}]
    assert (world.root / ".trash" / "Test" / "Ch 7 - Spanish.cbz").is_file()
    assert manga._st["following"][MID]["files"] == {} and manga._st["recent"] == {}


def test_failed_english_verification_keeps_the_old_chapter(world: SimpleNamespace,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_legacy(world, "7", "Ch 7 - Spanish.cbz", "es1", "es-la")
    _fake_api(monkeypatch, _feed(), _langs())
    monkeypatch.setattr(manga, "_verified_en_cbz", lambda path: False)
    report = manga.migrate_non_english(dry=False)
    assert report["failed"] == 1 and report["replaced"] == 0
    assert report["items"][0]["state"] == "failed"
    assert (world.root / "Test" / "Ch 7 - Spanish.cbz").is_file(), "the old file is never deleted"
    assert manga._st["following"][MID]["files"]["es1"]["name"] == "Ch 7 - Spanish.cbz"
    assert list(manga._st["following"][MID]["chapters"]) == ["es1"]


def test_migration_job_status_is_pollable(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_legacy(world, "7", "Ch 7 - Spanish.cbz", "es1", "es-la")
    _fake_api(monkeypatch, _feed(), _langs())
    started = manga.start_language_migration(dry=True)
    assert started.get("job") and started["state"] in ("running", "done")
    deadline = 10.0
    import time as _time
    end = _time.monotonic() + deadline
    status = started
    while _time.monotonic() < end:
        status = manga.language_migration_status(started["job"])
        if status.get("state") == "done":
            break
        _time.sleep(0.01)
    assert status["state"] == "done" and status["total"] == 1 and status["items"][0]["state"] == "would replace"
    assert (world.root / "Test" / "Ch 7 - Spanish.cbz").is_file()
    assert manga.language_migration_status("unknown") == {}


def test_routes_pass_language_and_expose_migration_status(monkeypatch: pytest.MonkeyPatch) -> None:
    import server_app as agent  # noqa: PLC0415
    import routes_manga  # noqa: PLC0415, F401 - registers the routes on agent.app
    from fastapi.testclient import TestClient  # noqa: PLC0415

    # server_config is imported by manga at collection time, before this module sets HOMELAB_AGENT_CONFIG;
    # use the token the app actually loaded instead of assuming the temp config won the import race.
    H = {"authorization": f"Bearer {agent.TOKEN}"}
    monkeypatch.setattr(agent.security, "devices", lambda: [])
    client = TestClient(agent.app)
    seen: dict[str, Any] = {}

    def fake_download(mid: str, chapter: dict[str, Any], rescan: bool = True,
                      lang: str = "") -> dict[str, str]:
        seen.update(mid=mid, chapter=chapter, rescan=rescan, lang=lang)
        return {"name": "x.cbz", "iid": "i", "path": "Test/x.cbz", "lang": "en"}
    monkeypatch.setattr(manga, "download", fake_download)

    r = client.post(f"/v1/manga/{MID}/download", headers=H,
                    json={"id": "en1", "chapter": "7", "title": "X", "lang": " EN "})
    assert r.status_code == 200 and seen["lang"] == "en" and seen["chapter"]["lang"] == "en"
    assert seen["rescan"] is True
    seen.clear()
    assert client.post(f"/v1/manga/{MID}/download", headers=H,
                       json={"id": "ru1", "lang": "ru"}).status_code == 400 and seen == {}
    assert client.post(f"/v1/manga/{MID}/download", headers=H, json={"id": "en1"}).status_code == 200
    assert seen["lang"] == "", "an old client is checked by manga.download() instead"
    assert client.post(f"/v1/manga/{MID}/download", json={"id": "en1"}).status_code == 401

    monkeypatch.setattr(manga, "start_language_migration",
                        lambda dry: {"job": "j1", "state": "running", "dry": bool(dry)})
    monkeypatch.setattr(manga, "language_migration_status", lambda jid="": (
        {"job": jid or "j1", "state": "done", "dry": True} if jid in ("", "j1") else {}))
    r = client.post("/v1/manga/language/migrate", headers=H, json={"dry": True})
    assert r.status_code == 200 and r.json()["job"] == "j1"
    assert client.get("/v1/manga/language/status", headers=H).json()["state"] == "done"
    assert client.get("/v1/manga/language/status/j1", headers=H).json()["job"] == "j1"
    assert client.get("/v1/manga/language/migrate/j1", headers=H).status_code == 200
    assert client.get("/v1/manga/language/status/nope", headers=H).status_code == 404
    assert client.post("/v1/manga/language/migrate", headers=H, json={"dry": True}).status_code == 200
    assert client.post("/v1/manga/language/migrate", json={"dry": True}).status_code == 401
