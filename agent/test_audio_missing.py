"""Tests for the bounded bulk-audiobook plan/confirm/job flow.

Run: /home/user/.venvs/homelab-agent/bin/python -m pytest -q test_audio_missing.py
No search or downloader is contacted: the helpers are monkeypatched.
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

ROW = {"id": "book1", "name": "Project Hail Mary -- Andy Weir -- 2021.mobi",
       "title": "Project Hail Mary -- Andy Weir -- 2021", "ext": "mobi", "size": 900000}


class FakeLib:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def scan(self, kind: str) -> list[dict[str, Any]]:
        assert kind == "books"
        return self.rows

    def find(self, kind: str, iid: str) -> None:
        return None

    def audio_for(self, path: Any) -> None:  # noqa: ANN401
        return None


def fake_search(q: str) -> dict[str, Any]:
    return {"token": "server-token", "items": [
        {"n": 0, "title": f"{q} (Unabridged Audiobook)", "size": 123456789, "seeders": 9,
         "indexer": "Example", "source": "prowlarr", "link": "http://secret.invalid/t"}]}


@pytest.fixture(autouse=True)
def clean_state(monkeypatch: Any) -> None:  # noqa: ANN401
    am.reset()
    monkeypatch.setattr(am, "LEDGER", TMP / "ledger.json")
    (TMP / "ledger.json").unlink(missing_ok=True)
    monkeypatch.setattr(am, "disk_ok", lambda *a: True)
    monkeypatch.setattr(am, "_audio_present", lambda bid: False)
    monkeypatch.setattr(am, "_library", lambda: FakeLib([]))


def test_missing_works_dedupes_and_skips_books_with_audio(monkeypatch: Any) -> None:  # noqa: ANN401
    rows = [dict(ROW), dict(ROW, id="book2"), dict(ROW, id="book3", audio_size=100,
                                                   title="Different Book -- Someone -- 2020")]
    monkeypatch.setattr(am, "_library", lambda: FakeLib(rows))
    works, total = am.missing_works(saved={})
    assert total == 3 and len(works) == 1 and works[0]["book_id"] == "book1"


def test_plan_preview_has_no_links_or_tokens(monkeypatch: Any) -> None:  # noqa: ANN401
    monkeypatch.setattr(am, "_library", lambda: FakeLib([dict(ROW)]))
    monkeypatch.setattr(am, "_search", fake_search)
    plan = am.make_plan(limit=2, saved={})
    assert plan["needs_confirm"] is True and plan["summary"]["planned"] == 1
    assert plan["items"][0]["book_id"] == "book1"
    dumped = repr(plan)
    assert "server-token" not in dumped and "secret.invalid" not in dumped and "link" not in dumped


def test_job_requires_one_use_confirm_and_replay_is_blocked(monkeypatch: Any) -> None:  # noqa: ANN401
    monkeypatch.setattr(am, "_library", lambda: FakeLib([dict(ROW)]))
    monkeypatch.setattr(am, "_search", fake_search)
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(am, "_grab", lambda item: seen.append(item))
    plan = am.make_plan(limit=1, saved={})
    pid, token = plan["plan_id"], plan["confirm_token"]
    with pytest.raises(KeyError):
        am.start_job(pid, "wrong")
    jid = am.start_job(pid, token)
    with pytest.raises(KeyError):
        am.start_job(pid, token)          # replay: confirm token consumed
    for _ in range(100):
        if not am.job_status(jid)["running"]:
            break
        time.sleep(0.02)
    status = am.job_status(jid)
    assert status["succeeded"] == 1 and status["done"] == 1 and status["running"] is False
    assert len(seen) == 1 and seen[0]["book_id"] == "book1" and seen[0]["query"] == "Project Hail Mary -- Andy Weir -- 2021"
    assert "token" not in repr(status) and "secret.invalid" not in repr(status)


def test_ledger_dedupes_a_second_plan(monkeypatch: Any) -> None:  # noqa: ANN401
    monkeypatch.setattr(am, "_library", lambda: FakeLib([dict(ROW)]))
    monkeypatch.setattr(am, "_search", fake_search)
    first = am.make_plan(limit=1, saved={})
    assert first["summary"]["planned"] == 1
    second = am.make_plan(limit=1, saved={})
    assert second["summary"]["planned"] == 0 and second["summary"]["skipped"] == 1


def test_disk_guard_blocks_plan(monkeypatch: Any) -> None:  # noqa: ANN401
    monkeypatch.setattr(am, "_library", lambda: FakeLib([dict(ROW)]))
    monkeypatch.setattr(am, "disk_ok", lambda *a: False)
    with pytest.raises(am.NoDiskSpace):
        am.make_plan(limit=1, saved={})


def test_plan_limit_cap() -> None:
    with pytest.raises(ValueError):
        am.make_plan(limit=am.MAX_PLAN + 1)


# --------------------------------------------------------------------------- HTTP surface

def test_routes_are_manager_only_and_reject_profile_sessions(monkeypatch: Any) -> None:  # noqa: ANN401
    monkeypatch.setattr(am, "make_plan", lambda *a, **k: {"plan_id": "p", "items": []})
    monkeypatch.setattr(am, "start_job", lambda *a: "j")
    monkeypatch.setattr(am, "job_status", lambda j: {"id": j})
    profile = {**H, "x-profile-session": "account"}
    for method, path, body in (("post", "/v1/library/books/audio-missing/plan", {"limit": 2}),
                               ("post", "/v1/library/books/audio-missing/run", {"plan_id": "p"}),
                               ("get", "/v1/library/books/audio-missing/job/j", None)):
        assert getattr(c, method)(path, headers=profile, **({"json": body} if body else {})).status_code == 403
    other = {"authorization": "Bearer testtoken", "x-device-id": "sidekick", "x-device-kind": "phone"}
    assert c.post("/v1/library/books/audio-missing/plan", headers=other, json={}).status_code == 403
    assert c.post("/v1/library/books/audio-missing/plan", headers={"x-device-id": "boss"}).status_code == 401


def test_routes_reject_extra_fields_and_map_errors(monkeypatch: Any) -> None:  # noqa: ANN401
    monkeypatch.setattr(am, "make_plan", lambda *a, **k: {"plan_id": "p", "items": []})
    monkeypatch.setattr(am, "start_job", lambda *a: "j")
    monkeypatch.setattr(am, "job_status", lambda j: {"id": j})
    bad = {"link": "http://x", "url": "http://x", "path": "/etc/passwd", "q": "x", "items": []}
    for key in bad:
        assert c.post("/v1/library/books/audio-missing/plan", headers=H,
                      json={key: bad[key]}).status_code == 400
        assert c.post("/v1/library/books/audio-missing/run", headers=H,
                      json={"plan_id": "p", "confirm_token": "t", key: bad[key]}).status_code == 400
    monkeypatch.setattr(am, "make_plan", lambda *a, **k: (_ for _ in ()).throw(am.NoDiskSpace("full")))
    assert c.post("/v1/library/books/audio-missing/plan", headers=H, json={}).status_code == 507
    monkeypatch.setattr(am, "job_status", lambda j: (_ for _ in ()).throw(KeyError()))
    assert c.get("/v1/library/books/audio-missing/job/nope", headers=H).status_code == 404
