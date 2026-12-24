"""Task 7 server tests: playlist mutations, recommendations, recognition, import finishing.

Everything external is faked (Deezer, yt-dlp, songrec, ffmpeg, Jellyfin); no network and no live files.
Run with the agent's venv:
    ~/.venvs/homelab-agent/bin/python -m pytest -q -p no:cacheprovider test_spotify_playlist_recs.py
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

TMP = Path(tempfile.mkdtemp(prefix="homelab-music-test-"))
MUSIC = TMP / "music"
MUSIC.mkdir()
(TMP / "config.toml").write_text(f'name = "T"\ntoken = "testtoken"\n[library]\nmusic = ["{MUSIC}"]\n')
AUTH = {"authorization": "Bearer testtoken"}


@pytest.fixture(scope="module", autouse=True)
def setup() -> None:
    """Import the server lazily so other test modules that set HOMELAB_* first keep their config.

    Older standalone test scripts set those variables at module scope; importing server_app here at
    collection time would pin this file's config for the whole pytest process and break them.
    """
    global agent, client, jsonfile, mp, rl, rm, server_config, si, TestClient
    for key, value in {"HOMELAB_AGENT_CONFIG": "config.toml", "HOMELAB_ACCESS": "a.json",
                       "HOMELAB_SECURITY": "s.json", "HOMELAB_PROFILES": "p.json",
                       "HOMELAB_CLOUD": "cloud"}.items():
        os.environ[key] = str(TMP / value)
    import server_app as agent  # noqa: PLC0415
    agent.load_routes()
    import jsonfile  # noqa: PLC0415
    import music_playlists as mp  # noqa: PLC0415
    import routes_library as rl  # noqa: PLC0415
    import routes_music as rm  # noqa: PLC0415
    import server_config  # noqa: PLC0415
    import spotify_import as si  # noqa: PLC0415
    from fastapi.testclient import TestClient  # noqa: PLC0415
    client = TestClient(agent.app)
    rl.PLAYLISTS = TMP / "playlists.json"


@pytest.fixture(autouse=True)
def clean() -> None:
    rl.PLAYLISTS.write_text("{}")
    (TMP / "spotify-index.json").unlink(missing_ok=True)


def playlist(*ids: str) -> dict:
    return {"ids": list(ids), "at": 1000, "source": "spotify", "cover": "http://cover"}


# --------------------------------------------------------------------------- playlist mutations
def test_playlist_crud_routes() -> None:
    r = client.post("/v1/music/playlists", headers=AUTH, json={"name": "Road trip", "ids": ["a", "b", "c"]})
    assert r.status_code == 200 and r.json()["count"] == 3
    stored = json.loads(rl.PLAYLISTS.read_text())
    assert stored["Road trip"]["ids"] == ["a", "b", "c"]

    listed = client.get("/v1/music/playlists", headers=AUTH).json()["items"]
    assert listed == [{"name": "Road trip", "count": 3, "at": stored["Road trip"]["at"],
                       "cover": "", "source": ""}]
    # the same playlists.json is visible through the existing GET /v1/playlists routes
    assert client.get("/v1/playlists", headers=AUTH).json()["items"][0]["name"] == "Road trip"
    got = client.get("/v1/music/playlists/Road trip", headers=AUTH).json()
    assert got["ids"] == ["a", "b", "c"]

    r = client.post("/v1/music/playlists/Road trip/songs", headers=AUTH, json={"id": "d", "position": 1})
    assert r.status_code == 200 and r.json()["count"] == 4
    assert json.loads(rl.PLAYLISTS.read_text())["Road trip"]["ids"] == ["a", "d", "b", "c"]
    assert client.post("/v1/music/playlists/Road trip/songs", headers=AUTH, json={"id": "d"}).json()["added"] is False

    r = client.delete("/v1/music/playlists/Road trip/songs/b", headers=AUTH)
    assert r.status_code == 200 and r.json()["removed"] is True
    assert json.loads(rl.PLAYLISTS.read_text())["Road trip"]["ids"] == ["a", "d", "c"]

    r = client.post("/v1/music/playlists/Road trip/reorder", headers=AUTH, json={"ids": ["c", "a", "d"]})
    assert r.status_code == 200
    assert json.loads(rl.PLAYLISTS.read_text())["Road trip"]["ids"] == ["c", "a", "d"]
    assert client.post("/v1/music/playlists/Road trip/reorder", headers=AUTH,
                       json={"ids": ["c", "a"]}).status_code == 400  # cannot drop songs by reordering

    r = client.post("/v1/music/playlists/Road trip/rename", headers=AUTH, json={"name": "Weekend"})
    assert r.status_code == 200
    assert client.get("/v1/music/playlists/Road trip", headers=AUTH).status_code == 404
    assert client.get("/v1/music/playlists/Weekend", headers=AUTH).json()["ids"] == ["c", "a", "d"]
    client.post("/v1/music/playlists", headers=AUTH, json={"name": "Other"})
    assert client.post("/v1/music/playlists/Weekend/rename", headers=AUTH,
                       json={"name": "Other"}).status_code == 400  # no silent overwrite

    assert client.delete("/v1/music/playlists/Weekend", headers=AUTH).status_code == 200
    assert client.get("/v1/music/playlists/Weekend", headers=AUTH).status_code == 404
    assert client.delete("/v1/music/playlists/Weekend", headers=AUTH).status_code == 404
    assert client.post("/v1/music/playlists", headers=AUTH, json={"name": "bad/name"}).status_code == 400


def test_playlist_helpers_keep_metadata() -> None:
    data = {"@alice/": {"ids": ["x"], "cover": "http://c", "source": "spotify", "at": 5}}
    new, out = mp.playlist_add(data, "@alice/", "", "y", at=6)
    assert out["count"] == 2 and new["@alice/"]["cover"] == "http://c"
    assert data["@alice/"]["ids"] == ["x"]  # the caller's dict is never mutated
    new, _ = mp.playlist_reorder(new, "@alice/", "", ["y", "x"], at=7)
    assert new["@alice/"]["source"] == "spotify" and new["@alice/"]["ids"] == ["y", "x"]
    new, _ = mp.playlist_rename(new, "@alice/", "", "Dinner", at=8)
    assert "@alice/Dinner" in new and new["@alice/Dinner"]["cover"] == "http://c"
    new, _ = mp.playlist_remove(new, "@alice/", "Dinner", "y", at=9)
    assert new["@alice/Dinner"]["ids"] == ["x"]
    with pytest.raises(mp.PlaylistError):
        mp.playlist_create(data, "", "", ids=["x"] * 2001)


# --------------------------------------------------------------------------- recommendations
ROWS = [{"id": "i1", "title": "Song A", "folder": "Band One"},
        {"id": "i2", "title": "Song B", "folder": "Band Two"}]


def deezer(url: str) -> dict:
    """Fake public Deezer API: one seed artist and one related artist, with a few tracks each."""
    if "/search/artist?" in url:
        return {"data": [{"id": 11, "name": "Band One"}]}
    if "/artist/11/top" in url:
        return {"data": [
            {"id": 1, "title": "Song A", "artist": {"name": "Band One"}, "album": {"cover_medium": "a.jpg"}, "link": "u1"},
            {"id": 2, "title": "Fresh One", "artist": {"name": "Band One"}, "album": {"cover_medium": "b.jpg"}, "link": "u2"},
            {"id": 3, "title": "Fresh Two", "artist": {"name": "Band One"}, "album": {"cover_medium": "c.jpg"}, "link": "u3"},
        ]}
    if "/artist/11/related" in url:
        return {"data": [{"id": 12, "name": "Band Two"}]}
    if "/artist/12/top" in url:
        return {"data": [
            {"id": 4, "title": "Song B", "artist": {"name": "Band Two"}, "album": {}, "link": "u4"},
            {"id": 5, "title": "Fresh Three", "artist": {"name": "Band Two"}, "album": {}, "link": "u5"},
        ]}
    return {}


def fake_finder(track: dict) -> Path | None:
    """A fake spotify_import.Library.find: these two normalized titles are on disk."""
    return Path("/library/music") if si.norm(track["title"]) in {"song a", "song b"} else None


def test_recommend_filters_library_and_refreshes() -> None:
    row = playlist("i1")
    got = mp.recommend(row, scan=lambda: ROWS, fetch=deezer, finder=fake_finder, extract=lambda q: {})
    titles = [r["title"] for r in got["items"]]
    assert titles == ["Fresh One", "Fresh Two", "Fresh Three"]
    assert "Song A" not in titles and "Song B" not in titles  # in the library / in the playlist
    assert all(set(("title", "artist", "cover", "url", "id")) <= set(r) for r in got["items"])

    page2 = mp.recommend(row, offset=1, scan=lambda: ROWS, fetch=deezer, finder=fake_finder, extract=lambda q: {})
    assert [r["title"] for r in page2["items"]][0] == "Fresh Two"
    seeded = mp.recommend(row, seed="refresh-1", scan=lambda: ROWS, fetch=deezer, finder=fake_finder,
                          extract=lambda q: {})
    seeded_again = mp.recommend(row, seed="refresh-1", scan=lambda: ROWS, fetch=deezer, finder=fake_finder,
                                extract=lambda q: {})
    assert seeded == seeded_again
    assert any(mp.recommend(row, seed=s, scan=lambda: ROWS, fetch=deezer, finder=fake_finder,
                            extract=lambda q: {})["items"][0]["title"] != "Fresh One"
               for s in ("a", "b", "c", "d", "e"))


def test_recommend_falls_back_to_ytdlp_and_honours_finder() -> None:
    def radio(query: str) -> dict:
        return {"entries": [{"id": "z1", "title": "Fresh Radio", "channel": "Band One",
                             "thumbnails": [{"url": "http://thumb"}]},
                            {"id": "z2", "title": "Song A", "channel": "Band One"}]}

    got = mp.recommend(playlist("i1"), scan=lambda: ROWS, fetch=lambda url: {},
                       finder=fake_finder, extract=radio)
    assert [r["title"] for r in got["items"]] == ["Fresh Radio"]
    assert got["items"][0]["url"].endswith("z1")


def test_recommend_route(monkeypatch: pytest.MonkeyPatch) -> None:
    data = {"Road trip": playlist("i1")}
    monkeypatch.setattr(rl, "_playlists_load", lambda: data)
    seen: dict = {}

    def fake(row: dict, offset: int, seed: str, limit: int) -> dict:
        seen.update(offset=offset, seed=seed, limit=limit)
        return {"items": [{"title": "Fresh One", "artist": "Band One", "cover": "c", "url": "u", "id": "1"}]}

    monkeypatch.setattr(mp, "recommend", fake)
    r = client.get("/v1/music/playlists/Road trip/recommend?offset=3&seed=abc", headers=AUTH)
    assert r.status_code == 200 and r.json()["items"][0]["title"] == "Fresh One"
    assert seen == {"offset": 3, "seed": "abc", "limit": 10}
    assert client.get("/v1/music/playlists/Nope/recommend", headers=AUTH).status_code == 404


# --------------------------------------------------------------------------- recognition
def test_recognize_songrec_success_and_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    stdout = json.dumps({"track": {"title": "Song A", "artist": {"name": "Band One"},
                                   "album": {"name": "Album", "cover": "http://cover"}}})
    run = lambda *a, **kw: SimpleNamespace(stdout=stdout)
    got = mp.recognize(b"audio", which=lambda name: "/usr/bin/songrec" if name == "songrec" else None, runner=run)
    assert got == {"found": True, "title": "Song A", "artist": "Band One", "album": "Album",
                   "cover": "http://cover", "url": ""}

    none = mp.recognize(b"audio", which=lambda name: "/usr/bin/songrec" if name == "songrec" else None,
                        songrec=lambda exe, path, runner: "null")
    assert none["found"] is False and "closer to the speaker" in none["message"]
    with pytest.raises(mp.PlaylistError):
        mp.recognize(b"")
    with pytest.raises(mp.PlaylistError):
        mp.recognize(b"x" * (25 * 1024 * 1024))


def test_recognize_not_installed_and_configured_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(mp.RecognizerUnavailable) as err:
        mp.recognize(b"audio", which=lambda name: None)
    assert "songrec" in str(err.value)

    monkeypatch.setitem(server_config.CFG, "music", {"acoustid_key": "TOPSECRETKEY"})
    got = mp.recognize(b"audio", which=lambda name: "/usr/bin/fpcalc" if name == "fpcalc" else None,
                       acoustid=lambda path, key, runner, fetch: {
                           "title": "Fallback", "artist": "Band Two", "album": "", "cover": "", "url": ""})
    assert got["found"] is True and got["title"] == "Fallback"
    assert "TOPSECRETKEY" not in json.dumps(got)


def test_recognize_route(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mp, "recognize", lambda data, suffix=".m4a": {"found": True, "title": "Song A",
                                                                      "artist": "Band One", "album": "Album"})
    r = client.post("/v1/music/recognize", headers={**AUTH, "content-type": "audio/webm"}, content=b"audio")
    assert r.status_code == 200 and r.json()["found"] is True

    def missing(data: bytes, suffix: str = ".m4a") -> dict:
        raise mp.RecognizerUnavailable(mp.NOT_INSTALLED)

    monkeypatch.setattr(mp, "recognize", missing)
    r = client.post("/v1/music/recognize", headers=AUTH, content=b"audio")
    assert r.status_code == 503 and "songrec" in r.json()["detail"]


def test_one_tap_song_download_saves_tags_and_returns_new_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """Recommendations and recognition save a single named song, not a Spotify playlist link."""
    saved = MUSIC / "Band One" / "Fresh One.mp3"
    seen: dict = {}

    def download(track: dict, dest: Path, album: str) -> Path:
        seen.update(track=track, dest=dest, album=album)
        return saved

    monkeypatch.setattr(rm.library, "dirs", {"music": [MUSIC]}, raising=False)
    monkeypatch.setattr(si, "download", download)
    monkeypatch.setattr(rm.library, "scan", lambda kind, force=False: [
        {"id": "new-id", "name": saved.name, "folder": saved.parent.name}])
    monkeypatch.setattr(mp, "finish_import", lambda job=None, **kw: {"library": True, "jellyfin": False})

    r = client.post("/v1/music/song", headers=AUTH, json={"title": "Fresh One", "artist": "Band One",
                                                          "album": "Album", "cover": "http://cover", "ms": 200_000})
    assert r.status_code == 200 and r.json()["id"] == "new-id"
    assert seen["track"]["title"] == "Fresh One" and seen["track"]["artists"] == ["Band One"]
    assert seen["track"]["cover"] == "http://cover" and seen["album"] == "Album"
    assert seen["dest"] == MUSIC / "Band One"
    assert client.post("/v1/music/song", headers=AUTH, json={"title": "  "}).status_code == 400
    assert client.post("/v1/music/song", json={"title": "Fresh One"}).status_code == 401


# --------------------------------------------------------------------------- import finishing
def test_tag_file_writes_full_tags_without_deleting_the_song(monkeypatch: pytest.MonkeyPatch) -> None:
    song = MUSIC / "Band One" / "Song A.mp3"
    song.parent.mkdir(parents=True, exist_ok=True)
    song.write_bytes(b"ID3original")
    seen: dict = {}

    def fake_run(args: list[str], **kw: object) -> SimpleNamespace:
        seen["args"] = args
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(mp.subprocess, "run", fake_run)
    mp.tag_file(song, {"title": "Song A", "artists": ["Band One", "Guest"], "album_artist": "Band One",
                       "track_number": 2, "year": "2020"}, "Album", "http://cover")
    args = seen["args"]
    joined = " ".join(args)
    for tag in ("title=Song A", "artist=Band One, Guest", "album_artist=Band One", "album=Album",
                "track=2", "date=2020", "year=2020", "-map 0 -c copy"):
        assert tag in joined
    assert song.read_bytes() == b"ID3original"  # no tagged temp file was published, original stays


def test_finish_import_scans_library_and_jellyfin() -> None:
    calls: list[str] = []

    def jf() -> None:
        calls.append("jellyfin")
        raise RuntimeError("offline")  # must not fail an otherwise good import

    out = mp.finish_import({"id": "j"}, scan=lambda: calls.append("library"), jellyfin=jf)
    assert out == {"library": True, "jellyfin": False}
    assert calls == ["library", "jellyfin"]
    # the import engine is hooked without editing its file (3-at-a-time + resume stay intact)
    assert rm._HOOKS is True
    assert si.Importer._run.__name__ == "run_and_finish"
