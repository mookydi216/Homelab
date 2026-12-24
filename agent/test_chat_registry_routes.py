"""Item #8 server routes: registry search, Docker pulls, attachment downloads and inline agent files.

Everything below uses fake HTTP/CLI calls: no public registry, no Docker daemon and no live model is touched.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

_TMP = tempfile.mkdtemp(prefix="homelab-chat-registry-")
(_TMP_ := Path(_TMP))
(_TMP_ / "config.toml").write_text('name = "T"\ntoken = "tok"\n')
for _name, _body in (("a.json", "{}"), ("s.json", "{}"), ("p.json", "{}")):
    (_TMP_ / _name).write_text(_body)
(_TMP_ / "cloud").mkdir(exist_ok=True)
os.environ["HOMELAB_AGENT_CONFIG"] = str(_TMP_ / "config.toml")
os.environ["HOMELAB_ACCESS"] = str(_TMP_ / "a.json")
os.environ["HOMELAB_SECURITY"] = str(_TMP_ / "s.json")
os.environ["HOMELAB_PROFILES"] = str(_TMP_ / "p.json")
os.environ["HOMELAB_CLOUD"] = str(_TMP_ / "cloud")
os.environ["HOMELAB_FILES_INDEX"] = "0"
atexit.register(shutil.rmtree, _TMP, True)

import job_journal  # noqa: E402

job_journal.PATH = Path(_TMP) / "chat-jobs.json"  # restored persistence must stay inside this test's temp dir

import localai  # noqa: E402
import routes_home  # noqa: E402
import routes_opencode as ro  # noqa: E402
import routes_programs  # noqa: E402
import server_app as agent  # noqa: E402

agent.load_routes()


def _headers(device: str = "phone-registry") -> dict[str, str]:
    return {"authorization": "Bearer tok", "x-device-id": device}


def _reply(data: Any) -> Any:  # noqa: ANN401
    class Reply:
        def __init__(self) -> None:
            self.raw = json.dumps(data).encode("utf-8")

        def read(self, _n: int = -1) -> bytes:
            return self.raw

        def __enter__(self) -> "Reply":
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

    return Reply()


def test_registry_routes_are_registered_and_authenticated() -> None:
    paths = {(route.path, method) for route in agent.app.routes for method in getattr(route, "methods", ())}
    assert ("/v1/ai/models/search", "GET") in paths
    assert ("/v1/docker-images/search", "GET") in paths
    assert ("/v1/docker-images/pull", "POST") in paths
    assert ("/v1/docker-images/pull/{jid}", "GET") in paths
    assert ("/v1/ai/chat/attachment/{aid}/download", "GET") in paths
    assert callable(ro.resume_jobs)  # live cli.py reattaches OpenCode pollers after an agent restart

    c = TestClient(agent.app)
    assert c.get("/v1/ai/models/search?q=llama").status_code == 401
    assert c.get("/v1/docker-images/search?q=alpine").status_code == 401
    assert c.post("/v1/docker-images/pull", json={"image": "alpine"}).status_code == 401
    # Model registry management is owner-only: a profile session may chat, not search/pull registries.
    assert c.get("/v1/ai/models/search?q=llama",
                 headers={**_headers(), "x-profile-session": "profile-token"}).status_code == 403
    assert c.get("/v1/ai/chat/attachment/deadbeefdeadbeefdeadbeef/download").status_code == 401


def test_model_search_maps_public_rows_and_falls_back(monkeypatch: Any) -> None:  # noqa: ANN401
    seen: list[tuple[str, float | None]] = []

    import registry

    def page(url: str, timeout: float | None = None) -> str:
        seen.append((url, timeout))
        return "<html>"

    rows = [{"name": "llama3.2", "description": "Meta Llama 3.2", "pulls": "88.7M", "updated": "2y"},
            {"name": "qwen2.5", "description": "Qwen 2.5", "pulls": 1234, "updated": "1y"}]
    monkeypatch.setattr(registry, "_get", page)
    monkeypatch.setattr(registry, "parse_ollama", lambda _: rows)
    r = TestClient(agent.app).get("/v1/ai/models/search?q=llama%203", headers=_headers())
    assert r.status_code == 200, r.text
    assert r.json() == {"items": [{**rows[0]}, {**rows[1], "pulls": "1234"}]}
    assert seen and "q=llama+3" in seen[0][0] and seen[0][1] and seen[0][1] <= 6

    def offline(req: Any, timeout: float | None = None) -> Any:  # noqa: ANN401, ARG001
        raise OSError("offline")

    monkeypatch.setattr(registry, "_get", offline)
    r = TestClient(agent.app).get("/v1/ai/models/search?q=llama", headers=_headers())
    assert r.status_code == 200 and r.json()["error"]
    assert any(row["name"] == "llama3.2" for row in r.json()["items"])
    assert all(set(row) == {"name", "description", "pulls", "updated"} for row in r.json()["items"])


def test_docker_search_maps_hub_rows_and_fails_friendly(monkeypatch: Any) -> None:  # noqa: ANN401
    seen: list[str] = []

    def fake_urlopen(req: Any, timeout: float | None = None) -> Any:  # noqa: ANN401
        seen.append(req.full_url)
        assert timeout is not None and timeout <= 6
        return _reply({"results": [
            {"repo_name": "library/alpine", "short_description": "A small Linux", "pull_count": 987654,
             "last_updated": "2026-01-02T00:00:00Z"},
            {"repo_name": "python", "description": "Python image", "pulls": "1.2M"},
            {"repo_name": "", "short_description": "ignored"},
        ]})

    monkeypatch.setattr(routes_programs.urllib.request, "urlopen", fake_urlopen)
    r = TestClient(agent.app).get("/v1/docker-images/search?q=alpine", headers=_headers())
    assert r.status_code == 200, r.text
    assert r.json() == {"items": [
        {"name": "library/alpine", "description": "A small Linux", "pulls": "987654",
         "updated": "2026-01-02T00:00:00Z"},
        {"name": "python", "description": "Python image", "pulls": "1.2M", "updated": ""},
    ]}
    assert seen and "query=alpine" in seen[0] and "page_size=20" in seen[0]

    def offline(req: Any, timeout: float | None = None) -> Any:  # noqa: ANN401, ARG001
        raise OSError("offline")

    monkeypatch.setattr(routes_programs.urllib.request, "urlopen", offline)
    r = TestClient(agent.app).get("/v1/docker-images/search?q=alpine", headers=_headers())
    assert r.status_code == 200 and r.json()["items"] == [] and r.json()["error"]


def test_docker_pull_starts_a_fake_cli_job_and_polls(monkeypatch: Any) -> None:  # noqa: ANN401
    calls: list[list[str]] = []

    class Proc:
        stdout = ["Using default tag: latest\n", "Status: Downloaded newer image for alpine:latest\n"]

        def wait(self, timeout: float | None = None) -> int:  # noqa: ARG002
            return 0

        def terminate(self) -> None:
            pass

    def fake_popen(args: list[str], **kwargs: Any) -> Proc:  # noqa: ANN401
        calls.append(args)
        assert kwargs["stderr"] == subprocess_STDOUT and kwargs["text"] is True
        return Proc()

    subprocess_STDOUT = routes_programs.subprocess.STDOUT
    monkeypatch.setattr(routes_programs.subprocess, "Popen", fake_popen)
    c = TestClient(agent.app)
    r = c.post("/v1/docker-images/pull", json={"image": "alpine:3.20"}, headers=_headers())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["job"] and body["status"] == "starting" and body["image"] == "alpine:3.20"
    assert body["where"] == "docker"
    jid = body["job"]
    try:
        view = None
        for _ in range(100):
            poll = c.get(f"/v1/docker-images/pull/{jid}", headers=_headers())
            assert poll.status_code == 200, poll.text
            view = poll.json()
            if view["done"]:
                break
            time.sleep(0.01)
        assert calls == [["docker", "pull", "alpine:3.20"]]
        assert view and view["status"] == "success" and view["done"] is True
        assert view["model"] == "alpine:3.20" and view["where"] == "docker" and view["progress"] == 100
    finally:
        with localai._stream_lock:
            localai._stream_jobs.pop(jid, None)
    assert c.post("/v1/docker-images/pull", json={"image": "../evil"}, headers=_headers()).status_code == 400
    assert c.post("/v1/docker-images/pull", json={"image": "alpine; rm -rf /"}, headers=_headers()).status_code == 400


def test_attachment_download_chunks_ranges_and_device_scope(monkeypatch: Any, tmp_path: Path) -> None:  # noqa: ANN401
    monkeypatch.setattr(routes_home.chat_attachments, "BASE", tmp_path / "attachments")
    payload = bytes(range(256)) * 10
    aid = routes_home.chat_attachments.start("phone-registry", "chart.png", len(payload), "image/png")["aid"]
    routes_home.chat_attachments.chunk("phone-registry", aid, 0, payload, len(payload), True,
                                       hashlib.sha256(payload).hexdigest())
    c = TestClient(agent.app)
    url = f"/v1/ai/chat/attachment/{aid}/download"

    r = c.get(url, headers=_headers(), params={"offset": 0, "length": 1000})
    assert r.status_code == 200 and r.content == payload[:1000]
    assert r.headers["x-file-size"] == str(len(payload)) and r.headers["accept-ranges"] == "bytes"

    r = c.get(url, headers=_headers(), params={"offset": 2500, "length": 99_999_999})
    assert r.status_code == 200 and r.content == payload[2500:] and len(r.content) <= 4 * 1024 * 1024

    r = c.get(url, headers={**_headers(), "Range": "bytes=10-19"})
    assert r.status_code == 206 and r.content == payload[10:20]
    assert r.headers["content-range"] == "bytes 10-19/2560"

    assert c.get(url, headers=_headers("other-phone"), params={"offset": 0, "length": 10}).status_code == 404


def test_session_activity_passes_files_into_cloud_chat_and_stream_poll(monkeypatch: Any) -> None:  # noqa: ANN401
    data = {"messages": [{"type": "assistant", "id": "m1", "time": {"created": 1},
                          "content": [
                              {"type": "text", "text": "Here is the chart."},
                              {"type": "image", "id": "p2", "name": "chart.png", "mime": "image/png",
                               "data": "AAAABbbb"},
                              {"type": "file", "id": "p3", "name": "report.pdf", "mime": "application/pdf",
                               "aid": "abc123"},
                              {"type": "attachment", "id": "p4", "title": "notes", "path": "/v1/files/read?x=1"},
                          ], "finish": "stop"}]}
    act = ro.session_activity(data)
    assert act["text"] == "Here is the chart."
    assert [row["kind"] for row in act["activity"]] == []
    assert act["images"] == [{"name": "chart.png", "size": 0, "mime": "image/png", "data": "AAAABbbb"}]
    assert act["files"] == [{"name": "report.pdf", "size": 0, "mime": "application/pdf", "aid": "abc123"}]
    assert act["attachments"] == [{"name": "notes", "size": 0, "mime": "", "path": "/v1/files/read?x=1"}]

    monkeypatch.setattr(ro, "_resolve_model", lambda model: ("opencode", "test-model"))
    monkeypatch.setattr(ro, "_create_and_prompt", lambda *a: "ses_test")
    monkeypatch.setattr(ro, "_approve_permissions", lambda sid: 0)
    monkeypatch.setattr(ro, "_follow_subagents", lambda steps, state: False)
    monkeypatch.setattr(ro, "_extract_error", lambda data: "")
    monkeypatch.setattr(ro, "_oc", lambda method, path, body=None, timeout=None: data)
    r = ro.cloud_chat([{"role": "user", "content": "hello"}], "opencode/test-model", live_events=False)
    assert r["text"] == "Here is the chart." and r["images"] == act["images"]
    assert r["files"] == act["files"] and r["attachments"] == act["attachments"]

    jid = "test-poll-files"
    job = {"id": jid, "kind": "chat", "text": "done", "reasoning": "", "done": True, "error": "",
           "model": "test-model", "where": "OpenCode cloud (free)", "tokens": 0, "steps": [], "activity": [],
           "images": act["images"], "files": act["files"], "attachments": act["attachments"],
           "started": time.time() - 1, "finished": time.time()}
    with localai._stream_lock:
        localai._stream_jobs[jid] = job
    try:
        poll = TestClient(agent.app).get(f"/v1/ai/chat/stream/{jid}", headers=_headers())
        assert poll.status_code == 200, poll.text
        assert poll.json()["images"] == act["images"]
        assert poll.json()["files"] == act["files"]
        assert poll.json()["attachments"] == act["attachments"]
    finally:
        with localai._stream_lock:
            localai._stream_jobs.pop(jid, None)
