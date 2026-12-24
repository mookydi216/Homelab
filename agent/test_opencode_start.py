"""Owner 2026-11-28: one button makes the OpenCode server permanent and opens a session in it."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> TestClient:
    cfg = tmp_path / "config.toml"
    cfg.write_text('name = "T"\ntoken = "tok"\n', encoding="utf-8")
    monkeypatch.setenv("HOMELAB_AGENT_CONFIG", str(cfg))
    monkeypatch.setenv("HOMELAB_ACCESS", str(tmp_path / "a.json"))
    monkeypatch.setenv("HOMELAB_SECURITY", str(tmp_path / "s.json"))
    monkeypatch.setenv("HOMELAB_PROFILES", str(tmp_path / "p.json"))
    monkeypatch.setenv("HOMELAB_CLOUD", str(tmp_path / "cloud"))
    monkeypatch.setenv("HOMELAB_FILES_INDEX", "0")
    import server_app as agent
    agent.load_routes()
    import routes_opencode as ro
    monkeypatch.setattr(ro, "_refresh_auth", lambda: None)
    monkeypatch.setattr(ro, "OC_PASS", "pw")
    monkeypatch.setattr(ro, "OC_URL", "http://127.0.0.1:4096")
    return TestClient(agent.app)


HEADERS = {"authorization": "Bearer tok", "x-device-id": "phone-1"}


def _stub(monkeypatch: pytest.MonkeyPatch, calls: list[Any], *, rc: int = 0) -> None:
    import routes_opencode as ro

    monkeypatch.setattr(ro, "_user_systemctl", lambda *a: (
        calls.append(("systemctl",) + a) or subprocess.CompletedProcess(a, rc, "", "" if rc == 0 else "unit failed")))
    monkeypatch.setattr(ro, "_oc", lambda method, path, body=None, timeout=None: (
        calls.append((method, path)) or {"version": "test"}))
    monkeypatch.setattr(ro, "_create_session", lambda provider, model: (
        calls.append(("session", provider, model)) or "sid-123"))


def test_start_enables_the_fixed_unit_and_opens_a_session(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    _stub(monkeypatch, calls)
    r = client.post("/v1/opencode/start", headers=HEADERS, json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] and body["reachable"]
    assert body["unit"] == "opencode-4096.service" and body["host"] == "0.0.0.0"
    assert body["session"] == "sid-123"
    assert ("systemctl", "enable", "--now", "opencode-4096.service") in calls
    assert ("session", "", "") in calls


def test_profile_session_cannot_start_the_server(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    _stub(monkeypatch, calls)
    h = dict(HEADERS, **{"x-profile-session": "yes"})
    assert client.post("/v1/opencode/start", headers=h, json={}).status_code == 403
    assert calls == []


def test_missing_password_refuses_an_exposed_server(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import routes_opencode as ro
    calls: list[Any] = []
    _stub(monkeypatch, calls)
    monkeypatch.setattr(ro, "OC_PASS", "")
    r = client.post("/v1/opencode/start", headers=HEADERS, json={})
    assert r.status_code == 400 and "password" in r.json()["detail"]
    assert calls == []


def test_systemd_failure_is_reported_without_making_a_session(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    _stub(monkeypatch, calls, rc=1)
    r = client.post("/v1/opencode/start", headers=HEADERS, json={})
    assert r.status_code == 502 and "opencode-4096.service" in r.json()["detail"]
    assert not any(c[0] == "session" for c in calls)


def test_remote_bridge_is_never_started_locally(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    import routes_opencode as ro
    calls: list[Any] = []
    _stub(monkeypatch, calls)
    monkeypatch.setattr(ro, "OC_URL", "https://example.invalid:4096")
    r = client.post("/v1/opencode/start", headers=HEADERS, json={})
    assert r.status_code == 400 and "this machine" in r.json()["detail"]
    assert calls == []
