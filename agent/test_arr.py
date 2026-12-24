"""The *arr client (arr.py) against a fake API.

Run: python test_arr.py   (or pytest)
"""

from __future__ import annotations

import arr


class FakeHttp:
    def __init__(self, routes: dict) -> None:
        self.routes, self.calls = routes, []

    def call(self, path, body=None, method=None):
        self.calls.append((method or ("POST" if body is not None else "GET"), path, body))
        key = path.split("?")[0]
        v = self.routes.get((method or ("POST" if body is not None else "GET"), key), self.routes.get(key))
        return v(body) if callable(v) else v


MOVIE = {"title": "Night of the Living Dead", "year": 1968, "tmdbId": 10331, "images": [{"coverType": "poster", "remoteUrl": "http://img/p.jpg"}]}


def radarr(extra: dict | None = None) -> tuple[arr.Arr, FakeHttp]:
    routes = {
        "/system/status": {"version": "6.0"},
        "/health": [{"type": "warning", "message": "No indexers"}],
        "/queue/status": {"totalCount": 1, "errors": False},
        "/rootfolder": [{"path": "/movies", "freeSpace": 10}],
        "/qualityprofile": [{"id": 1, "name": "Any"}, {"id": 4, "name": "HD-1080p"}, {"id": 5, "name": "Ultra-HD"}],
        "/tag": [{"id": 2, "label": "homelab-hq"}],
        "/movie/lookup": [MOVIE],
        ("POST", "/movie"): lambda b: {**b, "id": 7, "added": "2026-11-13"},
        "/queue": {"records": [{"id": 3, "title": "Night.1968.1080p", "size": 1000, "sizeleft": 250, "status": "downloading",
                                "movie": {"title": "Night of the Living Dead"}, "statusMessages": [{"messages": ["slow"]}]}]},
        ("GET", "/movie"): [{"id": 1, "title": "A", "added": "2026-01-01", "hasFile": True}, {"id": 2, "title": "B", "added": "2026-05-01"}],
        "/command": {"id": 99},
        **(extra or {}),
    }
    h = FakeHttp(routes)
    return arr.Arr("radarr", "http://x", "k", http=h), h


def test_status_and_queue() -> None:
    a, _ = radarr()
    s = a.status()
    assert s["ok"] and s["version"] == "6.0" and s["queue"] == 1 and s["issues"][0]["message"] == "No indexers"
    q = a.queue()[0]
    assert q["title"] == "Night of the Living Dead" and q["progress"] == 75.0 and q["messages"] == ["slow"]


def test_recent_newest_first() -> None:
    a, _ = radarr()
    r = a.recent(5)
    assert [i["title"] for i in r] == ["B", "A"] and r[1]["has_file"] and r[0]["in_library"]


def test_film_defaults_to_4k_compact_and_compact_picks_1080p() -> None:
    a, h = radarr()
    r = a.add(term="night of the living dead")
    assert r["added"] and r["item"]["id"] == 7 and r["item"]["poster"] == "http://img/p.jpg"
    assert r["quality"] == "uhd" and r["high"] is False
    body = next(b for m, p, b in h.calls if m == "POST" and p == "/movie")
    assert body["qualityProfileId"] == 5 and body["rootFolderPath"] == "/movies" and body["addOptions"] == {"searchForMovie": True}
    a, h = radarr()
    r = a.add(term="night of the living dead", quality="compact")
    body = next(b for m, p, b in h.calls if m == "POST" and p == "/movie")
    assert r["quality"] == "compact" and body["qualityProfileId"] == 4


def test_resolve_quality_defaults_and_legacy_high() -> None:
    import arr
    assert arr.resolve_quality("sonarr") == "compact" and arr.resolve_quality("radarr") == "uhd"
    assert arr.resolve_quality("sonarr", "", True) == "original"
    assert arr.resolve_quality("sonarr", "UHD") == "uhd" and arr.resolve_quality("radarr", "bogus") == "uhd"


def test_high_quality_uses_ultra_profile_tag_and_marker(tmp_path) -> None:
    folder = tmp_path / "Night of the Living Dead"
    a, h = radarr({("POST", "/movie"): lambda b: {**b, "id": 7, "path": str(folder)}})
    r = a.add(term="night of the living dead", high=True)
    assert r["high"] is True
    body = next(b for m, p, b in h.calls if m == "POST" and p == "/movie")
    assert body["qualityProfileId"] == 5 and 2 in body["tags"]
    assert (folder / ".homelab-hq").is_file()


def test_marker_lands_in_this_servers_folder(tmp_path) -> None:
    """Radarr answers with its container's path ("/movies/..."), which does not exist on the server."""
    old = arr.HOST_ROOTS
    arr.HOST_ROOTS = {"/movies/": f"{tmp_path}/"}
    try:
        a, _ = radarr({("POST", "/movie"): lambda b: {**b, "id": 7, "path": "/movies/Night (1968)"}})
        a.add(term="night of the living dead", high=True)
    finally:
        arr.HOST_ROOTS = old
    assert (tmp_path / "Night (1968)" / ".homelab-hq").is_file()


def test_specials_are_a_season() -> None:
    assert arr._season_no({"seasonNumber": 0}) == 0 and arr._season_no({}) == -1


def test_add_existing_is_a_noop_and_lookup_by_id() -> None:
    a, h = radarr({"/movie/lookup": [{**MOVIE, "id": 5}]})
    r = a.add(10331)
    assert r["already"] and not r["added"]
    assert any("tmdb%3A10331" in p for _, p, _ in h.calls)
    assert not any(m == "POST" and p == "/movie" for m, p, _ in h.calls)


def test_bad_input() -> None:
    a, _ = radarr({"/movie/lookup": []})
    for fn in (lambda: a.lookup("  "), lambda: a.add(term="zzz")):
        try:
            fn()
        except ValueError:
            continue
        raise AssertionError("expected ValueError")
    try:
        arr.Arr("readarr", "http://x", "k")
    except ValueError:
        pass
    else:
        raise AssertionError("unknown app accepted")


def test_prowlarr_status() -> None:
    h = FakeHttp({"/system/status": {"version": "2"}, "/health": [], "/indexer": [{"enable": True}, {"enable": False}],
                  "/applications": [{"name": "Radarr"}]})
    s = arr.Arr("prowlarr", "http://x", "k", http=h).status()
    assert s["indexers"] == 2 and s["indexers_enabled"] == 1 and s["apps"] == ["Radarr"]


if __name__ == "__main__":
    fns = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} arr tests passed")
