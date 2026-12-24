"""Task 8A: the reusable series check route and its safe apply mode.

Run: ~/.venvs/homelab-agent/bin/python -m pytest -q -p no:cacheprovider agent/test_book_series_apply.py
No site, live server, real books folder or agent state is touched: config, library, metadata,
books-state and audio hints all point at a temp directory.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

TMP = Path(tempfile.mkdtemp(prefix="homelab-series-"))
(TMP / "config.toml").write_text('name = "SeriesTest"\ntoken = "seriestoken"\n')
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

import audio_match  # noqa: E402
import book_meta  # noqa: E402
import book_series_check  # noqa: E402
import jsonfile  # noqa: E402
import media_library as ml  # noqa: E402
import routes_library as rl  # noqa: E402
import server_app  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

server_app.load_routes()
client = TestClient(server_app.app)

BOOK1 = "[Murderbot Diaries 1 - Murderbot Diaries 1] All Systems Red{Martha Wells}.epub"
BOOK2 = "[Murderbot Diaries 2 - Murderbot Diaries 2] Artificial Condition{Martha Wells}.epub"
DUP = BOOK1[:-5] + ".mobi"  # same work, different file: the checker calls it a duplicate, not a target for deletion
OTHER = "Some Standalone Book.epub"
SERIES = "Murderbot Diaries"
H = {"authorization": f"Bearer {server_app.TOKEN}"}  # works even if another test module imported the agent first


class Req:
    """Just the two things these handlers read off a Request."""

    def __init__(self, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> None:
        self._body = body or {}
        self.headers = headers or {}

    async def json(self) -> dict[str, Any]:
        return self._body


@pytest.fixture(autouse=True)
def isolated_stores(monkeypatch: Any, tmp_path: Path) -> None:  # noqa: ANN401
    monkeypatch.setattr(book_meta, "_CACHE", None)
    monkeypatch.setattr(book_meta, "FILENAME", tmp_path / "book-meta.json")
    rl._STATE_CACHE.clear()
    monkeypatch.setattr(rl, "STATE_DIR", tmp_path / "books-state")
    monkeypatch.setattr(audio_match, "HINT_FILE", tmp_path / "audio-wanted.json")


@pytest.fixture
def books(monkeypatch: Any, tmp_path: Path) -> dict[str, Any]:  # noqa: ANN401
    """Four real files in a temp Books root; one has an audiobook beside it, one is a duplicate."""
    root = tmp_path / "Books"
    (root / "Downloaded" / "old").mkdir(parents=True)
    for rel in (f"Downloaded/{BOOK1}", f"Downloaded/{BOOK2}", f"Downloaded/old/{DUP}", OTHER):
        (root / rel).write_bytes(b"x" * 128)
    (root / "Downloaded" / BOOK1.replace(".epub", ".m4b")).write_bytes(b"a" * 4096)

    library = ml.Library({"books": [str(root)]})
    monkeypatch.setattr(rl, "library", library)
    rescans: list[tuple[str, bool]] = []

    async def fake_rescan(kind: str, wait: bool = True) -> None:
        rescans.append((kind, wait))

    monkeypatch.setattr(rl, "_rescan_after_change", fake_rescan)
    return {
        "root": root,
        "lib": library,
        "rescans": rescans,
        "ids": {
            "book1": ml.Library.make_id(root, f"Downloaded/{BOOK1}"),
            "book2": ml.Library.make_id(root, f"Downloaded/{BOOK2}"),
            "dup": ml.Library.make_id(root, f"Downloaded/old/{DUP}"),
            "other": ml.Library.make_id(root, OTHER),
        },
        "state": rl.STATE_DIR / "_owner" / "state.json",
    }


def put_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state))


def read_state(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text())


def check(body: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> Any:  # noqa: ANN401
    return asyncio.run(rl.books_series_check(Req(body, headers), body))


def apply(body: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> Any:  # noqa: ANN401
    return asyncio.run(rl.books_series_check_apply(Req(body, headers), body))


# --------------------------------------------------------------------------- check route

def test_check_returns_full_report_and_summary(books: dict[str, Any]) -> None:
    expected = book_series_check.collect(books["lib"], saved={})
    got = check({"dry": True, "refresh": False})
    assert set(got) == {"rows", "duplicates", "missing", "summary"}
    assert got == expected
    assert got["summary"]["total"] == 4 and got["summary"]["with_series"] == 3
    assert len(got["duplicates"]) == 1


def test_check_runs_collect_off_the_event_loop(monkeypatch: Any, books: dict[str, Any]) -> None:  # noqa: ANN401
    seen: list[str] = []

    def fake_collect(*, lib: Any, refresh: bool) -> dict[str, Any]:  # noqa: ANN401
        seen.append(threading.current_thread().name)
        assert lib is books["lib"] and refresh is True
        return {"rows": [], "duplicates": [], "missing": []}

    monkeypatch.setattr(rl.book_series_check, "collect", fake_collect)
    out = check({"dry": True, "refresh": True})
    assert seen and seen[0] != threading.current_thread().name
    assert out["summary"]["total"] == 0  # summary is always present, even for an empty report


def test_handlers_check_book_permissions_and_validate_bodies(monkeypatch: Any, books: dict[str, Any]) -> None:  # noqa: ANN401
    seen: list[str] = []

    def fake_check(request: Any, kind: str) -> None:  # noqa: ANN401
        seen.append(kind)

    monkeypatch.setattr(rl, "_check", fake_check)
    with pytest.raises(HTTPException) as bad:
        check({"oops": 1})
    assert bad.value.status_code == 400
    with pytest.raises(HTTPException) as bad:
        apply({"only_ids": "../etc/passwd"})
    assert bad.value.status_code == 400
    with pytest.raises(HTTPException) as bad:
        apply({"only_ids": "not-a-list"})
    assert bad.value.status_code == 400
    assert seen == ["books", "books", "books"]

    # A signed-in profile without the books switch cannot even read the report.
    monkeypatch.setattr(rl, "_check", lambda request, kind: (_ for _ in ()).throw(HTTPException(403)))
    with pytest.raises(HTTPException) as no_perm:
        check({}, {"x-profile-session": "account"})
    assert no_perm.value.status_code == 403


# --------------------------------------------------------------------------- apply safety

def test_apply_dry_previews_only_and_never_writes(books: dict[str, Any]) -> None:
    ids = books["ids"]
    put_state(books["state"], {"pos": {ids["book1"]: {"f": 0.25}}, "marks": {ids["book1"]: [1]},
                               "prefs": {"read": {}}})
    before_state = read_state(books["state"])
    jsonfile.save(audio_match.HINT_FILE, {ids["book1"]: {"book": ids["book1"], "title": "All Systems Red",
                                                        "at": time.time()}})
    before_hints = jsonfile.load(audio_match.HINT_FILE, {})

    out = apply({"dry": True, "only_ids": [ids["book1"], ids["other"]]})
    assert [r["id"] for r in out["rows"]] == [ids["book1"]]  # only series proposals, only asked ids
    assert out["rows"][0]["after"]["series"] == SERIES
    assert out["rows"][0]["after"]["folder"] == SERIES
    assert out["summary"]["applied"] == 0 and out["summary"]["previewed"] == 1 and out["dry"] is True
    assert len(out["duplicates"]) == 1  # listed, not acted on

    assert (books["root"] / "Downloaded" / BOOK1).is_file()
    assert (books["root"] / "Downloaded" / "old" / DUP).is_file()
    assert (books["root"] / OTHER).is_file()
    assert not (books["root"] / SERIES).exists()
    assert book_meta.all() == {}
    assert read_state(books["state"]) == before_state
    assert jsonfile.load(audio_match.HINT_FILE, {}) == before_hints
    assert books["rescans"] == []


def test_apply_sets_metadata_and_moves_only_proposed_series_rows(books: dict[str, Any]) -> None:
    ids = books["ids"]
    out = apply({})
    new_ids = {r["id"]: r.get("new_id", r["id"]) for r in out["rows"]}

    assert len(out["rows"]) == 3  # the two copies + book 2; the standalone is left alone
    assert out["summary"]["skipped_no_series"] == 1
    assert out["summary"]["applied"] == 3 and out["summary"]["failed"] == 0
    assert all(r["ok"] for r in out["rows"])
    assert new_ids[ids["book1"]] != ids["book1"]  # moving into the series folder changes the id

    for key in ("book1", "dup", "book2"):
        nid = new_ids[ids[key]]
        saved = book_meta.get(nid)
        assert saved["title"] in ("All Systems Red", "Artificial Condition")
        assert saved["author"] == "Martha Wells" and saved["series"] == SERIES
        assert saved["number"] in (1, 2)
        assert book_meta.get(ids[key])["series"] == ""  # nothing saved under the old path id

    moved = [p.name for p in (books["root"] / SERIES).iterdir()]
    assert len(moved) == 3 and BOOK1 in moved and BOOK2 in moved
    assert (books["root"] / "Downloaded" / "old" / DUP).exists() is False
    assert (books["root"] / OTHER).is_file()
    assert not (books["root"] / ".trash").exists()  # no book was deleted
    assert books["rescans"] == [("books", False)]  # one background invalidation for the batch


def test_apply_carries_reading_state_to_the_new_id(books: dict[str, Any]) -> None:
    ids = books["ids"]
    place = {"cfi": "epubcfi(/6/2)", "f": 0.42, "at": 1234}
    put_state(books["state"], {"pos": {ids["book1"]: place, "unrelated": {"f": 0.1}},
                               "marks": {ids["book1"]: [{"at": 9, "text": "note"}]},
                               "prefs": {"read": {ids["book1"]: True}}})

    out = apply({"only_ids": [ids["book1"]]})
    new_id = out["rows"][0]["new_id"]
    state = read_state(books["state"])
    assert state["pos"][new_id] == place and ids["book1"] not in state["pos"]
    assert state["marks"][new_id] == [{"at": 9, "text": "note"}] and ids["book1"] not in state["marks"]
    assert state["pos"]["unrelated"] == {"f": 0.1}  # other books untouched
    assert state["prefs"]["read"][ids["book1"]] is True  # only pos/marks are re-keyed


def test_apply_preserves_audio_hints(books: dict[str, Any], monkeypatch: Any) -> None:  # noqa: ANN401
    ids = books["ids"]
    jsonfile.save(audio_match.HINT_FILE, {ids["book1"]: {"book": ids["book1"],
                                                        "title": "All Systems Red audiobook", "at": time.time()}})
    real_remember = audio_match.remember
    calls: list[tuple[str, str]] = []

    def spy(book_id: str, title: str, now: float | None = None) -> None:
        calls.append((book_id, title))
        real_remember(book_id, title, now)

    monkeypatch.setattr(rl.audio_match, "remember", spy)
    out = apply({"only_ids": [ids["book1"], ids["book2"]]})
    new_id = out["rows"][0]["new_id"]
    assert calls == [(new_id, "All Systems Red")]  # book 2 has neither audio nor a hint
    hints = jsonfile.load(audio_match.HINT_FILE, {})
    assert new_id in hints and hints[new_id]["title"] == "All Systems Red"


def test_apply_lists_duplicates_but_removes_nothing(books: dict[str, Any]) -> None:
    ids = books["ids"]
    out = apply({})
    dup = out["duplicates"][0]
    assert set(dup["ids"]) == {ids["book1"], ids["dup"]}
    assert {r["id"] for r in dup["rows"]} == {ids["book1"], ids["dup"]}
    assert out["summary"]["duplicates"] == 1
    applied = {r["id"] for r in out["rows"]}
    assert set(dup["ids"]) <= applied  # both are normalized, neither is deleted
    assert (books["root"] / SERIES / BOOK1).is_file() and (books["root"] / SERIES / DUP).is_file()
    assert not (books["root"] / ".trash").exists()


def test_apply_reports_one_bad_row_without_stopping(books: dict[str, Any]) -> None:
    ids = books["ids"]
    books["lib"].scan("books", True)  # keep the row in the scan cache
    (books["root"] / "Downloaded" / BOOK2).unlink()  # ... but the file itself is gone
    out = apply({})
    by_id = {r["id"]: r for r in out["rows"]}
    assert by_id[ids["book2"]]["ok"] is False and "error" in by_id[ids["book2"]]
    assert by_id[ids["book1"]]["ok"] is True and by_id[ids["dup"]]["ok"] is True
    assert out["summary"]["failed"] == 1


# --------------------------------------------------------------------------- HTTP surface

def test_routes_register_and_require_auth(books: dict[str, Any]) -> None:
    for path in ("/v1/library/books/series-check", "/v1/library/books/series-check/apply"):
        assert client.post(path, json={}).status_code == 401
        r = client.post(path, headers=H, json={"dry": True})
        assert r.status_code == 200 and "summary" in r.json()
        assert client.post(path, headers={**H, "x-profile-session": "bad"}, json={}).status_code in (401, 403)
