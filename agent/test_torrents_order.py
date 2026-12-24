"""Owner 2026-11-26: Downloads pages must show active torrents first.

Run: /home/user/.venvs/homelab-agent/bin/python -m pytest -q test_torrents_order.py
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
    "HOMELAB_FILES_INDEX": "0",
}.items():
    os.environ[key] = str(value)

import server_app as agent  # noqa: E402

agent.load_routes()
from fastapi.testclient import TestClient  # noqa: E402

import routes_torrents  # noqa: E402

agent.security.enroll_device("boss", "Boss", "manager")
H = {"authorization": "Bearer testtoken", "x-device-id": "boss", "x-device-kind": "phone"}
c = TestClient(agent.app)

ROWS = [
    {"name": "seeded", "done": True, "progress": 1, "state": "uploading", "dlspeed": 0},
    {"name": "paused", "progress": 0.4, "state": "pausedDL", "dlspeed": 0},
    {"name": "down", "progress": 0.2, "state": "downloading", "dlspeed": 1024},
    {"name": "queued", "progress": 0, "state": "queuedDL", "dlspeed": 0},
    {"name": "done", "progress": 1, "state": "completed", "dlspeed": 0},
]


class FakeQbit:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def overview(self) -> dict[str, Any]:
        self.calls.append(("overview",))
        return {"count": len(ROWS), "downloading": 2, "seeding": 1, "torrents": list(ROWS)}

    def torrents(self, filter: str, category: str | None) -> list[dict[str, Any]]:
        self.calls.append(("torrents", (filter, category)))
        return [r for r in ROWS if r["name"] != "done"]


def test_overview_puts_active_downloads_first_without_touching_counts(monkeypatch: Any) -> None:
    q = FakeQbit()
    monkeypatch.setattr(routes_torrents, "client", lambda: q)
    r = c.get("/v1/torrents", headers=H)
    assert r.status_code == 200
    body = r.json()
    assert [t["name"] for t in body["torrents"]] == ["down", "paused", "queued", "seeded", "done"]
    assert body["count"] == 5 and body["downloading"] == 2 and body["seeding"] == 1
    assert q.calls == [("overview",)]


def test_filter_and_category_are_still_forwarded(monkeypatch: Any) -> None:
    q = FakeQbit()
    monkeypatch.setattr(routes_torrents, "client", lambda: q)
    r = c.get("/v1/torrents?filter=downloading&category=movies", headers=H)
    assert r.status_code == 200
    assert q.calls == [("torrents", ("downloading", "movies"))]
    assert [t["name"] for t in r.json()["torrents"]] == ["down", "paused", "queued", "seeded"]


def test_marked_torrents_go_to_the_qbittorrent_that_has_them(monkeypatch: Any) -> None:
    class Box:
        def __init__(self, has: list[str]) -> None:
            self.has, self.did = has, []

        def json(self, path: str) -> Any:
            return [{"hash": h} for h in self.has if h in path]

        def version(self) -> str:
            return "v5"

        def pause(self, h: str) -> None:
            self.did.append(("pause", h))

        def delete(self, h: str, files: bool) -> None:
            self.did.append(("delete", h, files))

    a, b = "a" * 40, "b" * 40
    vpn, direct = Box([a]), Box([b])
    monkeypatch.setattr(routes_torrents, "client", lambda: vpn)
    monkeypatch.setattr(routes_torrents, "direct_client", lambda: direct)
    assert c.post(f"/v1/torrents/{a}|{b}/delete", json={"files": True}, headers=H).status_code == 200
    assert vpn.did == [("delete", a, True)] and direct.did == [("delete", b, True)]
    c.post("/v1/torrents/all/pause", headers=H)
    c.delete("/v1/torrents/all", headers=H)
    assert vpn.did[1:] == [("pause", "all"), ("delete", "all", False)] and direct.did[1:] == [("pause", "all")]
    assert c.post(f"/v1/torrents/{a}/explode", headers=H).status_code == 404
