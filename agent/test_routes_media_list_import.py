"""Route tests for the media-list import: manager-only, explicit profile-session rejection, plan/run/poll.
Helpers are monkeypatched, so no search, AI model or downloader is contacted.

Run: /home/user/.venvs/homelab-agent/bin/python -m pytest -q test_routes_media_list_import.py
"""

from __future__ import annotations

import os
import tempfile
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
    "HOMELAB_FILES_INDEX": "0",  # no background sorter / night shift during tests
}.items():
    os.environ[key] = str(value)

import media_list_import as mmi  # noqa: E402
import server_app as agent  # noqa: E402

agent.load_routes()
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(agent.app)
# Enrolling a manager makes manager_auth strict for every later request.
agent.security.enroll_device("boss", "Boss", "manager")
agent.security.enroll_device("sidekick", "Sidekick", "user")
H = {"authorization": "Bearer testtoken", "x-device-id": "boss", "x-device-kind": "phone"}


def test_plan_is_manager_only_and_returns_opaque_items(monkeypatch: Any) -> None:
    seen: list[tuple[Any, ...]] = []

    def fake_plan(text: str, prompt: str, engine: str) -> dict[str, Any]:
        seen.append((text, prompt, engine))
        return {"plan_id": "p1", "items": [{"ref": "opaque", "kind": "film", "title": "Dune", "year": 1984,
                                            "action": "add"}], "engine": "local", "needs_confirm": False}
    monkeypatch.setattr(mmi, "create_plan", fake_plan)
    r = c.post("/v1/media-import/plan", headers=H,
               json={"text": "Dune (1984)", "prompt": "keep originals", "engine": "local"})
    assert r.status_code == 200
    assert r.json()["plan_id"] == "p1" and r.json()["needs_confirm"] is False
    assert seen == [("Dune (1984)", "keep originals", "local")]


def test_profile_sessions_are_rejected_everywhere() -> None:
    profile = {**H, "x-profile-session": "an-account-session"}
    for method, path, body in (("post", "/v1/media-import/plan", {"text": "Dune"}),
                               ("post", "/v1/media-import/run", {"plan_id": "p1"}),
                               ("get", "/v1/media-import/job/j1", None),
                               ("get", "/v1/media-import/engines", None)):
        r = getattr(c, method)(path, headers=profile, **({"json": body} if body is not None else {}))
        assert r.status_code == 403, (path, r.status_code)
    assert c.get("/v1/media-import/engines", headers={**H, "x-profile-session": ""}).status_code == 403


def test_non_manager_and_missing_bearer_are_rejected() -> None:
    other = {"authorization": "Bearer testtoken", "x-device-id": "sidekick", "x-device-kind": "phone"}
    assert c.get("/v1/media-import/engines", headers=other).status_code == 403
    assert c.post("/v1/media-import/plan", headers=other, json={"text": "Dune"}).status_code == 403
    assert c.get("/v1/media-import/engines", headers={"x-device-id": "boss"}).status_code == 401


def test_run_and_poll_job(monkeypatch: Any) -> None:
    def fake_start(plan_id: str) -> str:
        if plan_id == "p1":
            return "j1"
        raise KeyError(plan_id)
    monkeypatch.setattr(mmi, "start_job", fake_start)
    status = {"id": "j1", "plan_id": "p1", "total": 1, "done": 1, "succeeded": 1, "failed": 0,
              "results": [{"ref": "opaque", "kind": "film", "title": "Dune", "action": "add", "ok": True,
                           "detail": "added"}], "running": False, "error": "", "engine": "local"}
    monkeypatch.setattr(mmi, "job_status", lambda jid: status if jid == "j1" else (_ for _ in ()).throw(KeyError()))
    r = c.post("/v1/media-import/run", headers=H, json={"plan_id": "p1"})
    assert r.status_code == 200 and r.json() == {"job": "j1"}
    r = c.get("/v1/media-import/job/j1", headers=H)
    assert r.status_code == 200 and r.json()["succeeded"] == 1 and r.json()["running"] is False
    assert c.post("/v1/media-import/run", headers=H, json={"plan_id": "missing"}).status_code == 404
    assert c.get("/v1/media-import/job/missing", headers=H).status_code == 404


def test_engines_and_bad_engine() -> None:
    assert c.get("/v1/media-import/engines", headers=H).json() == {"engines": ["local", "cloud", "auto"]}
    assert c.post("/v1/media-import/plan", headers=H, json={"text": "Dune", "engine": "magic"}).status_code == 400
