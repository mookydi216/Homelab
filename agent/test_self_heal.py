"""Scoped recovery tests: one broken feature is reset without restarting the agent.

Run: /home/user/.venvs/homelab-agent/bin/python -m pytest -q test_self_heal.py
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

import self_heal  # noqa: E402
import server_app as agent  # noqa: E402

agent.load_routes()
from fastapi.testclient import TestClient  # noqa: E402

import manga  # noqa: E402
import routes_downloads  # noqa: E402
import routes_library  # noqa: E402

c = TestClient(agent.app)
agent.security.enroll_device("boss", "Boss", "manager")
agent.security.enroll_device("side", "Side", "user")
H = {"authorization": "Bearer testtoken", "x-device-id": "boss", "x-device-kind": "phone"}
U = {"authorization": "Bearer testtoken", "x-device-id": "side", "x-device-kind": "phone"}


def test_recovery_is_manager_only_and_domains_are_explicit() -> None:
    assert c.post("/v1/self-heal/books", headers=U).status_code == 403
    r = c.get("/v1/self-heal", headers=H)
    assert r.status_code == 200
    assert set(r.json()["domains"]) == set(self_heal.DOMAINS)
    assert c.post("/v1/self-heal/nope", headers=H).status_code == 404


def test_books_reset_clears_books_state_only() -> None:
    agent.library._cache["books"] = (0.0, [{"id": "old"}])
    agent.library._cache["movies"] = (0.0, [{"id": "film"}])
    agent.library._audio_idx["old"] = (0.0, {})
    routes_library._AUDIO_BOOK["aid"] = "bid"

    r = c.post("/v1/self-heal/books", headers=H)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["domain"] == "books"
    assert "library.cache.books" in body["cleared"]
    assert "books" not in agent.library._cache
    assert agent.library._cache["movies"][1][0]["id"] == "film"
    assert agent.library._audio_idx == {}
    assert routes_library._AUDIO_BOOK == {}


def test_manga_reset_keeps_follows_and_running_jobs() -> None:
    manga._st["marker"] = "keep"
    manga._FEED_CACHE[("a", "b", 0, 0)] = (0.0, [{"id": "old"}])
    manga._CHECK_JOBS["done"] = {"running": False}
    manga._CHECK_JOBS["live"] = {"running": True}
    manga._CHECK_SCOPE["scope"] = "done"

    r = c.post("/v1/self-heal/manga", headers=H)
    assert r.status_code == 200
    assert "manga._FEED_CACHE" in r.json()["cleared"]
    assert manga._st.get("marker") == "keep"
    assert manga._FEED_CACHE == {}
    assert "done" not in manga._CHECK_JOBS
    assert "live" in manga._CHECK_JOBS


def test_downloads_reset_reloads_the_sorter_state() -> None:
    s = routes_downloads.sorter
    state_path = Path(s.path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text('{"enabled": false, "items": {"abc": {"state": "sorted"}}}')
    s.data = {"enabled": True, "items": {}}

    r = c.post("/v1/self-heal/downloads", headers=H)
    assert r.status_code == 200
    assert s.data["enabled"] is False
    assert s.data["items"]["abc"]["state"] == "sorted"


def test_handler_failure_is_contained(monkeypatch: Any) -> None:
    def boom() -> dict[str, Any]:
        raise RuntimeError("broken cache")

    monkeypatch.setitem(self_heal._HANDLERS, "cloud", boom)
    result = self_heal.reset("cloud")
    assert result["ok"] is False
    assert "broken cache" in result["error"]
    assert c.get("/v1/health", headers=H).status_code == 200


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn(None)
    print(f"{len(fns)}/{len(fns)} self-heal tests passed")
