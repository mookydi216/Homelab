"""Task 5 (2026-11-22): search hits carry posters/genres/seasons, and the details route fills in episodes.
Run with the agent's venv python: python test_media_details.py"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
(TMP / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n')
os.environ["HOMELAB_AGENT_CONFIG"] = str(TMP / "config.toml")
os.environ["HOMELAB_ACCESS"] = str(TMP / "access.json")
os.environ["HOMELAB_SECURITY"] = str(TMP / "security.json")
os.environ["HOMELAB_PROFILES"] = str(TMP / "profiles.json")
os.environ["HOMELAB_CLOUD"] = str(TMP / "cloud")

import arr  # noqa: E402
import server_app as agent  # noqa: E402
agent.load_routes()
import routes_arr as ra  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(agent.app)
H = {"authorization": "Bearer testtoken"}


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemExit(f"FAIL: {msg}")
    print(f"  ok  {msg}")


row = arr.slim({"id": 7, "tvdbId": 75978, "title": "A show", "year": 2017, "overview": "Story.",
                "images": [{"coverType": "poster", "remoteUrl": "http://img/p.jpg"}], "genres": ["Drama", "War"],
                "seasons": [{"seasonNumber": 1, "monitored": True}],
                "episodes": [{"seasonNumber": 1, "episodeNumber": 2, "title": "Part Two", "hasFile": True}]}, "tvdbId")
check(row["poster"].endswith("p.jpg") and row["genres"] == ["Drama", "War"], "a search hit keeps its poster and genres")
check(row["seasons"][0]["season_number"] == 1 and row["episodes"][0]["title"] == "Part Two",
      "a search hit keeps Sonarr's seasons and episodes")


class FakeHttp:
    def __init__(self, lookup, episodes=None):
        self.lookup, self.episodes, self.paths = lookup, episodes or [], []

    def call(self, path, *a, **kw):
        self.paths.append(path)
        if "/lookup?" in path:
            return self.lookup
        if path.startswith("/episode?"):
            return self.episodes
        return []


class FakeArr:
    def __init__(self, http, local=()):
        self.http, self.local = http, list(local)

    def all(self):
        return self.local


RADARR_HIT = {"tmdbId": 1726, "title": "Iron Man", "year": 2008, "overview": "A film.", "genres": ["Action"],
              "images": [{"coverType": "poster", "remoteUrl": "https://img/p.jpg"}]}
SONARR_HIT = {"tvdbId": 75978, "title": "Saga of Tanya the Evil", "year": 2017, "overview": "A show.",
              "genres": ["Animation", "War"], "seasons": [{"seasonNumber": 1, "monitored": True}]}
radarr = FakeArr(FakeHttp([RADARR_HIT]))
sonarr = FakeArr(FakeHttp([SONARR_HIT], episodes=[
    {"seasonNumber": 1, "episodeNumber": 1, "title": "Prologue", "airDate": "2017-01-10", "hasFile": True}]),
    local=[{"id": 9, "tvdbId": 75978, "title": "Saga of Tanya the Evil"}])
ra.client = lambda name: radarr if name == "radarr" else sonarr

r = c.get("/v1/arr/details?app=radarr&q=Iron%20Man", headers=H)
check(r.status_code == 200, "film details route answers")
m = r.json()
check(m["key"] == 1726 and m["title"] == "Iron Man" and m["genres"] == ["Action"] and m["poster"].endswith("p.jpg"),
      "film details have a poster, year and genres")
c.get("/v1/arr/details?app=radarr&key=1726", headers=H)
check("term=tmdb%3A1726" in radarr.http.paths[-1], "a numeric key is looked up by TMDb id")

r = c.get("/v1/arr/details?app=sonarr&key=75978", headers=H)
check(r.status_code == 200, "series details route answers")
s = r.json()
check(s["seasons"][0]["season_number"] == 1 and len(s["episodes"]) == 1,
      "series details have seasons and the saved episodes")
check(s["episodes"][0]["title"] == "Prologue" and s["in_library"], "the local series supplies its episode list")
check(c.get("/v1/arr/details?app=lidarr&q=x", headers=H).status_code == 400, "an unknown app is refused")
print("media details tests passed")
