"""Task 4 (2026-11-22): Popular now films (Radarr) and series (TMDb), cached, with a Get action.
Run with the agent's venv python: python test_popular.py"""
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


class FakeHttp:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def call(self, path, *a, **kw):
        self.calls += 1
        self.path = path
        return self.result


class FakeArr:
    def __init__(self, http):
        self.http = http
        self.added = []
        self.lookup_term = ""

    def add(self, key, q="", search=True, tags=None, high=False, quality=None):
        self.added.append(key)
        self.high = high
        self.quality = quality
        return {"added": True, "id": key, "high": high}

    def lookup(self, term):
        self.lookup_term = term
        return [{"title": "A show", "tvdbId": 75978}]


MOVIE = {"title": "Iron Man", "year": 2008, "tmdbId": 1726, "overview": "A film.", "genres": ["Action"],
         "remotePoster": "https://image.tmdb.org/t/p/original/p.jpg"}
movies = FakeArr(FakeHttp([MOVIE]))
tv = FakeArr(FakeHttp({}))
tmdb = FakeHttp({"results": [{"id": 1434, "name": "Family Guy", "first_air_date": "1999-01-31", "overview": "A show.",
                              "poster_path": "/p.jpg", "genre_ids": [16, 35]}]})
ra.client = lambda name: movies if name == "radarr" else tv
ra._tmdb = lambda: tmdb   # the owner's own [tmdb] token in real use
ra.POPULAR_CACHE.clear()

r = c.get("/v1/arr/popular?kind=movies", headers=H)
check(r.status_code == 200, "popular films route answers")
m = r.json()["items"][0]
check(m["key"] == 1726 and m["title"] == "Iron Man" and m["poster"].startswith("https://") and m["genres"] == ["Action"],
      "a Radarr hit is mapped to a poster and genres")
check("includePopular=true" in movies.http.path, "the real Radarr popular endpoint is used")

r = c.get("/v1/arr/popular?kind=tv", headers=H)
check(r.status_code == 200, "popular series route answers")
s = r.json()["items"][0]
check(s["key"] == 1434 and s["year"] == 1999 and s["genres"] == ["Animation", "Comedy"]
      and s["poster"].endswith("/w342/p.jpg"), "a TMDb hit is mapped to a poster, year and genres")

before = movies.http.calls, tv.http.calls, tmdb.calls
c.get("/v1/arr/popular?kind=movies", headers=H)
c.get("/v1/arr/popular?kind=tv", headers=H)
check((movies.http.calls, tv.http.calls, tmdb.calls) == before, "the list is cached for hours")

check(c.post("/v1/arr/popular-add", headers=H, json={"kind": "movies", "key": 1726}).status_code == 200
      and movies.added == [1726] and getattr(movies, "high", None) is False, "a film is added through Radarr, compact by default")
check(c.post("/v1/arr/popular-add", headers=H, json={"kind": "tv", "key": 1434}).status_code == 200
      and tv.lookup_term == "tmdb:1434" and tv.added == [75978] and getattr(tv, "high", None) is False,
      "a show is resolved through Sonarr, then added, compact by default")
check(c.post("/v1/arr/popular-add", headers=H, json={"kind": "movies", "key": 1726, "high": True}).status_code == 200
      and movies.high is True, "Higher quality reaches Radarr")
check(c.post("/v1/arr/popular-add", headers=H, json={"kind": "tv", "key": 1434, "high": True}).status_code == 200
      and tv.high is True, "Higher quality reaches Sonarr")
check(c.get("/v1/arr/popular?kind=books", headers=H).status_code == 400, "an unknown kind is refused")
print("popular tests passed")
