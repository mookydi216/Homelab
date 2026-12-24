"""The in-app Higher quality switch reaches every add path (temp config, fake *arr clients)."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
(TMP / "config.toml").write_text('name = "T"\ntoken = "tok"\n')
os.environ.update(HOMELAB_AGENT_CONFIG=str(TMP / "config.toml"), HOMELAB_ACCESS=str(TMP / "a.json"),
                  HOMELAB_SECURITY=str(TMP / "s.json"), HOMELAB_PROFILES=str(TMP / "p.json"),
                  HOMELAB_CLOUD=str(TMP / "cloud"))

import arr as arr_client  # noqa: E402
import server_app as agent  # noqa: E402

agent.load_routes()
import routes_anime  # noqa: E402
import routes_arr  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(agent.app)
H = {"authorization": "Bearer tok"}


class FakeHttp:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def call(self, path, body=None, method=None):
        self.calls.append((method or "GET", path, body))
        if path == "/tag":
            return [{"id": 1, "label": "anime"}, {"id": 2, "label": "homelab-hq"}]
        if path.startswith("/series/"):
            return body if method == "PUT" else {"id": 42, "path": str(TMP / "A show"), "tags": []}
        return {}


class FakeArr:
    app = "sonarr"

    def __init__(self) -> None:
        self.http = FakeHttp()
        self.add_calls: list[dict] = []
        self.season_calls: list[dict] = []

    def add(self, ident=None, term="", search=True, tags=None, high=False, quality="", dub=False):
        self.add_calls.append({"id": ident, "term": term, "search": search,
                               "tags": list(tags or []), "high": bool(high)})
        return {"added": True, "already": False, "high": bool(high),
                "item": {"id": 42, "title": "A show", "path": str(TMP / "A show"), "tags": []}}

    def get_season(self, ident=None, term="", season=1, tags=None, high=False, quality="", dub=False):
        self.season_calls.append({"id": ident, "season": season,
                                  "tags": list(tags or []), "high": bool(high)})
        return {"added": True, "season": season, "high": bool(high),
                "item": {"id": 42, "title": "A show", "path": str(TMP / "A show"), "tags": []}}

    def all(self):
        return [{"id": 42, "title": "A show", "tvdbId": 123}]

    # the real helper is used by the anime route after tagging
    _mark_high = arr_client.Arr._mark_high


arr = FakeArr()
routes_arr.client = lambda name: arr          # type: ignore[assignment]
routes_anime._sonarr = lambda: arr            # type: ignore[assignment]


def test_arr_add_high_reaches_sonarr():
    arr.add_calls.clear()
    r = c.post("/v1/arr/sonarr/add", headers=H, json={"id": 123, "high": True})
    assert r.status_code == 200 and r.json()["high"] is True
    assert arr.add_calls == [{"id": 123, "term": "", "search": True,
                              "tags": [], "high": True}]


def test_arr_season_high_reaches_sonarr():
    arr.season_calls.clear()
    r = c.post("/v1/arr/season", headers=H, json={"tvdb": 123, "season": 2, "high": True})
    assert r.status_code == 200 and r.json()["high"] is True
    assert arr.season_calls == [{"id": 123, "season": 2, "tags": [], "high": True}]


def test_anime_watch_high_keeps_anime_tag_and_adds_hq_tag():
    arr.add_calls.clear()
    r = c.post("/v1/anime/watch", headers=H, json={"id": 123, "high": True})
    assert r.status_code == 200 and r.json()["high"] is True
    assert arr.add_calls[0]["tags"] == ["anime", "homelab-hq"]
    assert arr.add_calls[0]["high"] is True
    assert (TMP / "A show" / ".homelab-hq").is_file(), r.json()
