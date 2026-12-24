"""Tests for the one-tap audiobook and full-series jobs (owner 2026-11-30).

Run: ~/.venvs/homelab-agent/bin/python -m pytest -q -p no:cacheprovider test_audio_auto.py
No site is contacted: search, grab, disk and the library are fakes. The job threads are real.
"""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from typing import Any

TMP = Path(tempfile.mkdtemp())
(TMP / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n')
for key, value in {
    "HOMELAB_AGENT_CONFIG": TMP / "config.toml",
    "HOMELAB_ACCESS": TMP / "access.json",
    "HOMELAB_SECURITY": TMP / "security.json",
    "HOMELAB_PROFILES": TMP / "profiles.json",
    "HOMELAB_CLOUD": TMP / "cloud",
    "HOMELAB_FILES_INDEX": "0",
}.items():
    os.environ[key] = str(value)

import pytest  # noqa: E402

import audio_missing as am  # noqa: E402
import server_app as agent  # noqa: E402

agent.load_routes()
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(agent.app)
agent.security.enroll_device("boss", "Boss", "manager")
agent.security.enroll_device("sidekick", "Sidekick", "user")
H = {"authorization": "Bearer testtoken", "x-device-id": "boss", "x-device-kind": "phone"}

ROW = {"id": "book1", "name": "Project Hail Mary -- Andy Weir -- 2021.epub",
       "title": "Project Hail Mary -- Andy Weir -- 2021", "ext": "epub", "size": 900000}
GOOD = {"n": 0, "title": "Project Hail Mary (Unabridged Audiobook) [Matt Dinniman].m4b",
        "size": 700 << 20, "seeders": 12, "indexer": "Example"}
SERIES = "Dungeon Crawler Carl"
AUTHOR = "Matt Dinniman"


class FakeLib:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def scan(self, kind: str, force: bool = False) -> list[dict[str, Any]]:
        assert kind == "books"
        return self.rows

    def find(self, kind: str, iid: str) -> None:
        return None

    def audio_for(self, path: Any) -> None:  # noqa: ANN401
        return None


def audio_search(query: str) -> dict[str, Any]:
    return {"token": "server-token", "items": [
        {"n": 3, "title": "Project Hail Mary Español", "size": 1 << 30, "seeders": 50},
        {"n": 4, "title": "Project Hail Mary Season 1", "size": 1 << 30, "seeders": 50},
        {"n": 5, "title": "Another Book audiobook", "size": 1 << 30, "seeders": 50},
        dict(GOOD, n=1, seeders=2),
        dict(GOOD, n=2, seeders=9),
    ]}


def series_search(query: str) -> list[dict[str, Any]]:
    if " 2 " not in query:
        return []
    return [{"md5": "a" * 32, "title": "The Dungeon Anarchist's Cookbook", "author": AUTHOR,
             "detail": f"{SERIES} 2 · English", "language": "English", "format": "pdf",
             "url": f"https://libgen.li/ads.php?md5={'b' * 32}"},
            {"md5": "c" * 32, "title": f"{SERIES} 2 - The Dungeon Anarchist's Cookbook",
             "author": AUTHOR, "detail": f"{SERIES} 2 · English", "language": "English", "format": "epub",
             "url": f"https://libgen.li/ads.php?md5={'c' * 32}"}]


def wait(jid: str) -> dict[str, Any]:
    for _ in range(400):
        status = am.auto_status(jid)
        if status["state"] == "done":
            return status
        time.sleep(0.01)
    raise AssertionError("job did not finish")


@pytest.fixture(autouse=True)
def clean_state(monkeypatch: Any) -> None:  # noqa: ANN401
    am.reset()
    monkeypatch.setattr(am, "LEDGER", TMP / "auto-ledger.json")
    (TMP / "auto-ledger.json").unlink(missing_ok=True)
    monkeypatch.setattr(am, "disk_ok", lambda *a: True)
    monkeypatch.setattr(am, "_audio_present", lambda bid: False)
    monkeypatch.setattr(am, "_library", lambda: FakeLib([]))


def test_pick_audio_skips_bad_releases_and_prefers_a_single_english_book() -> None:
    chosen = am._pick_audio(audio_search("q").get("items"), {"projecthailmary"})
    assert chosen is not None and chosen["n"] == 2  # the better-seeded M4B, not the Spanish/season rows
    assert am._series_numbers(
        [{"id": "a", "title": "Book 1", "series": SERIES, "number": 1},
         {"id": "b", "title": "Book 3", "series": SERIES, "number": 3}], None, SERIES) == [2, 4]
    picked = am._series_pick(series_search(f"{SERIES} 2 {AUTHOR}"), SERIES, AUTHOR, 2)
    assert picked is not None and picked["format"] == "epub"  # the PDF row is skipped


def test_auto_grabs_with_ebook_hint_and_reports_states(monkeypatch: Any) -> None:  # noqa: ANN401
    rows = [dict(ROW), dict(ROW, id="book2", title="Another Work -- Someone -- 2020",
                            audio_size=12345)]
    seen: list[dict[str, Any]] = []
    jid = am.start_auto(["book1", "book2"], search=audio_search,
                        grab=seen.append, lib=FakeLib(rows), saved={})
    status = wait(jid)
    assert status == {"state": "done", "done": 2, "total": 2, "items": [
        {"title": "Project Hail Mary -- Andy Weir -- 2021", "state": "grabbed"},
        {"title": "Another Work -- Someone -- 2020", "state": "had"}]}
    assert len(seen) == 1 and seen[0]["book_id"] == "book1" and seen[0]["n"] == 2
    assert "Project Hail Mary" in seen[0]["query"] and "Andy Weir" in seen[0]["query"]
    assert "server-token" not in repr(status) and "libgen" not in repr(status)


def test_auto_reports_none_failed_and_daily_cap(monkeypatch: Any) -> None:  # noqa: ANN401
    rows = [dict(ROW), dict(ROW, id="book2", title="Other Book -- Someone -- 2020")]
    no_result = {"token": "t", "items": [{"n": 0, "title": "Unrelated release", "size": 1 << 29}]}

    def flaky(query: str) -> dict[str, Any]:
        if "Other" in query:
            raise OSError("the site did not answer")
        return no_result

    jid = am.start_auto(["book1", "book2"], search=flaky, grab=lambda item: None,
                        lib=FakeLib(rows), saved={})
    assert [i["state"] for i in wait(jid)["items"]] == ["none", "failed"]

    monkeypatch.setattr(am, "MAX_GRABS_PER_DAY", 0)
    jid = am.start_auto(["book1"], search=audio_search, grab=lambda item: None,
                        lib=FakeLib([dict(ROW)]), saved={})
    assert [i["state"] for i in wait(jid)["items"]] == ["failed"]


def test_ledger_marks_an_audiobook_already_on_the_way_as_had() -> None:
    work = am.missing_works(FakeLib([dict(ROW)]), saved={})[0][0]
    ledger = am._load_ledger()
    ledger["entries"][work["work_key"]] = {"state": "added", "at": time.time()}
    am._save_ledger(ledger)
    jid = am.start_auto(["book1"], search=audio_search, grab=lambda item: None,
                        lib=FakeLib([dict(ROW)]), saved={})
    assert [i["state"] for i in wait(jid)["items"]] == ["had"]


def test_series_job_grabs_missing_volumes_and_starts_audio_for_new_books(monkeypatch: Any) -> None:  # noqa: ANN401
    rows = [{"id": "a1", "title": f"{SERIES} 1", "series": SERIES, "number": 1},
            {"id": "a3", "title": f"{SERIES} 3", "series": SERIES, "number": 3}]
    lib = FakeLib(rows)
    grabbed: list[str] = []
    audio_ids: list[list[str]] = []

    def grab(url: str) -> str:
        grabbed.append(url)
        lib.rows.append({"id": "new1", "title": f"{SERIES} 2", "series": SERIES, "number": 2})
        return url

    monkeypatch.setattr(am, "start_auto", lambda ids, **kw: audio_ids.append(list(ids)) or "auto-j")
    jid = am.start_series_auto(SERIES, AUTHOR, search=series_search, grab=grab, lib=lib, saved={})
    status = wait(jid)
    assert status["total"] == 2 and status["done"] == 2
    assert [i["state"] for i in status["items"]] == ["grabbed", "none"]
    assert grabbed == [f"https://libgen.li/ads.php?md5={'c' * 32}"]
    assert audio_ids == [["new1"]]


# --------------------------------------------------------------------------- HTTP surface

def test_routes_are_manager_only(monkeypatch: Any) -> None:  # noqa: ANN401
    monkeypatch.setattr(am, "start_auto", lambda ids: "j")
    monkeypatch.setattr(am, "start_series_auto", lambda name, author: "s")
    monkeypatch.setattr(am, "auto_status", lambda jid: {"state": "done", "done": 0, "total": 0, "items": []})
    profile = {**H, "x-profile-session": "account"}
    calls = [("post", "/v1/library/books/audio-auto", {"book_ids": ["book1"]}),
             ("get", "/v1/library/books/audio-auto/j", None),
             ("post", "/v1/library/books/series-auto", {"name": SERIES, "author": AUTHOR}),
             ("get", "/v1/library/books/series-auto/s", None)]
    for method, path, body in calls:
        kwargs = {"json": body} if body else {}
        assert getattr(c, method)(path, headers=profile, **kwargs).status_code == 403
    other = {"authorization": "Bearer testtoken", "x-device-id": "sidekick", "x-device-kind": "phone"}
    assert c.post("/v1/library/books/audio-auto", headers=other, json={"book_ids": []}).status_code == 403
    assert c.post("/v1/library/books/audio-auto", json={"book_ids": []}).status_code == 401


def test_routes_validate_bodies_and_map_errors(monkeypatch: Any) -> None:  # noqa: ANN401
    monkeypatch.setattr(am, "start_auto", lambda ids: "j")
    monkeypatch.setattr(am, "start_series_auto", lambda name, author: "s")
    monkeypatch.setattr(am, "auto_status", lambda jid: {"state": "done", "done": 0, "total": 0, "items": []})
    assert c.post("/v1/library/books/audio-auto", headers=H, json={"book_ids": ["/etc/passwd", "x" * 70]}).status_code == 400
    assert c.post("/v1/library/books/audio-auto", headers=H, json={"book_ids": "book1"}).status_code == 400
    assert c.post("/v1/library/books/audio-auto", headers=H, json={"book_ids": [], "url": "http://x"}).status_code == 400
    assert c.post("/v1/library/books/series-auto", headers=H, json={"name": SERIES, "author": AUTHOR}).status_code == 200
    assert c.post("/v1/library/books/series-auto", headers=H, json={"name": SERIES, "author": ""}).status_code == 400
    assert c.get("/v1/library/books/series-auto/nope", headers=H).status_code == 200

    def busy(ids: Any) -> None:  # noqa: ANN401
        raise RuntimeError("already running")

    monkeypatch.setattr(am, "start_auto", busy)
    assert c.post("/v1/library/books/audio-auto", headers=H, json={"book_ids": ["book1"]}).status_code == 409
