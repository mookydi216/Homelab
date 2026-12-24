"""Spotify playlist import: link parsing, skip-what-you-have, journal/restart recovery, bounded downloads.

No network: Spotify pages and downloads are faked. Run with the agent's venv python:
    python test_spotify_import.py
The same file is pytest-compatible:
    pytest test_spotify_import.py
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
MUSIC = TMP / "music"; MUSIC.mkdir()
(TMP / "config.toml").write_text(f'name = "T"\ntoken = "testtoken"\n[library]\nmusic = ["{MUSIC}"]\n')
for k, v in {"HOMELAB_AGENT_CONFIG": "config.toml", "HOMELAB_ACCESS": "a.json", "HOMELAB_SECURITY": "s.json",
             "HOMELAB_PROFILES": "p.json", "HOMELAB_CLOUD": "cloud"}.items():
    os.environ[k] = str(TMP / v)

import server_app as agent  # noqa: E402
agent.load_routes()
import routes_library as rl  # noqa: E402
import routes_spotify as rs  # noqa: E402
import spotify_import as si  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(agent.app)
H = {"authorization": "Bearer testtoken"}
rl.PLAYLISTS = TMP / "playlists.json"
BASE_IMPORTER = rs.importer
BASE_TIMEOUT = si.DOWNLOAD_TIMEOUT
BASE_BOUNDED = si._bounded
BASE_URL = "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"
TRACKS = [
    {"uri": "spotify:track:1", "title": "Song A", "subtitle": "Band One", "duration": 200000},
    {"uri": "spotify:track:2", "title": "Song B (feat. Guest)", "subtitle": "Band Two, Guest", "duration": 180000},
    {"uri": "spotify:track:3", "title": "Broken", "subtitle": "Band Three", "duration": 1000},
]
calls: list[str] = []


def embed(name: str = "Road trip", tracks: list[dict] | None = None) -> str:
    ent = {"name": name, "coverArt": {"sources": [{"url": "x"}]}, "trackList": tracks if tracks is not None else TRACKS}
    data = {"props": {"pageProps": {"state": {"data": {"entity": ent}}}}}
    return '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(data) + "</script>"


def fake_download(t, dest, album, ytdl=None):
    calls.append(t["title"])
    if t["title"] == "Broken":
        raise RuntimeError("no matching song found")
    dest.mkdir(parents=True, exist_ok=True)
    f = dest / f"{si.safe_name(t['title'])}.mp3"
    f.write_bytes(b"ID3")
    return f


def reset() -> None:
    """Fresh library, playlist store, fakes and importer state for each test (pytest order-independent)."""
    calls.clear()
    rl.PLAYLISTS.write_text("{}")
    for f in MUSIC.rglob("*.mp3"):
        f.unlink()
    (MUSIC / "Band One").mkdir(exist_ok=True)
    (MUSIC / "Band One" / "Song A.mp3").write_bytes(b"ID3")   # already have it
    (TMP / "spotify-index.json").unlink(missing_ok=True)
    si._get = lambda url: embed()
    si.download = fake_download
    si.DOWNLOAD_TIMEOUT = BASE_TIMEOUT
    si._bounded = BASE_BOUNDED
    rs.importer = BASE_IMPORTER
    BASE_IMPORTER.jobs.clear()
    BASE_IMPORTER.journal.clear()
    BASE_IMPORTER._write_journal({})
    rs.SESSIONS.unlink(missing_ok=True)


def new_job(jid: str) -> dict:
    return {"id": jid, "name": "Road trip", "cover": "x", "total": 3, "done": 0, "new": 0, "had": 0,
            "failed": [], "state": "running", "current": "", "msg": "", "started": int(time.time())}


def wait(job_id: str) -> dict:
    for _ in range(50):
        j = c.get(f"/v1/music/spotify/{job_id}", headers=H).json()
        if j["state"] != "running":
            return j
        time.sleep(0.1)
    raise AssertionError("import did not finish")


def check(cond: bool, msg: str) -> None:
    assert cond, "FAIL: " + msg
    print(f"  ok  {msg}")


def test_basic_import() -> None:
    reset()
    check(c.post("/v1/music/spotify", headers=H, json={"url": "nope"}).status_code == 400,
          "a non-Spotify link is refused")
    r = c.post("/v1/music/spotify", headers=H, json={"url": BASE_URL})
    check(r.status_code == 200 and r.json()["total"] == 3, "the import starts with all 3 songs")
    j = wait(r.json()["id"])
    check(j["state"] == "done" and j["had"] == 1 and j["new"] == 1 and len(j["failed"]) == 1,
          "1 skipped (already there), 1 downloaded, 1 failed - and it carried on")
    # songs download in parallel (2026-11-29), so only the set matters
    check(sorted(calls) == sorted(["Song B (feat. Guest)", "Broken"]), "the song you had was never downloaded")
    pl = json.loads(rl.PLAYLISTS.read_text())
    check(list(pl) == ["Road trip"] and len(pl["Road trip"]["ids"]) == 2, "the playlist was saved with the 2 songs")
    calls.clear()
    r = c.post("/v1/music/spotify", headers=H, json={"url": BASE_URL})
    j = wait(r.json()["id"])
    check(calls == ["Broken"] and j["had"] == 2, "importing again downloads nothing it already has")


def test_journal_recovery_returns_interrupted_not_404() -> None:
    reset()
    path = TMP / "jobs-recovery.json"
    path.write_text(json.dumps({"oldjob01": new_job("oldjob01")}))   # the state a crashed agent left behind
    imp = si.Importer(lambda: MUSIC, TMP / "idx-recovery.json", rs._save_playlist, jobs_path=path)
    rs.importer = imp
    check(imp.known("oldjob01")["state"] == "interrupted", "loading the journal marks an old running job interrupted")
    r = c.get("/v1/music/spotify/oldjob01", headers=H)
    check(r.status_code == 200, "a known interrupted job is returned, not 404")
    check(r.json()["state"] == "interrupted" and "restart" in r.json().get("msg", "").lower(),
          "the phone gets a clear 'agent restarted, start it again' message")
    check(c.get("/v1/music/spotify/never-existed", headers=H).status_code == 404,
          "a truly unknown job id is still 404")


def test_partial_playlist_survives_a_crash() -> None:
    reset()
    path = TMP / "jobs-crash.json"
    path.unlink(missing_ok=True)
    imp = si.Importer(lambda: MUSIC, TMP / "idx-crash.json", rs._save_playlist, jobs_path=path)
    job = new_job("crash00001")
    imp.jobs[job["id"]] = job
    imp._persist(job)

    def crashing_download(t, dest, album, ytdl=None):
        calls.append(t["title"])
        if t["title"] == "Song B (feat. Guest)":
            raise KeyboardInterrupt("agent crashed")   # a hard crash, not a normal song failure
        dest.mkdir(parents=True, exist_ok=True)
        f = dest / f"{si.safe_name(t['title'])}.mp3"
        f.write_bytes(b"ID3")
        return f

    si.download = crashing_download
    si._bounded = lambda call, timeout, what: call()   # let the simulated process death escape
    try:
        died = False
        try:
            imp._run(job, si.read_playlist(BASE_URL), MUSIC, "")
        except KeyboardInterrupt:
            died = True
        check(died, "the crash interrupted the import")
        saved = json.loads(rl.PLAYLISTS.read_text())
        check(len(saved["Road trip"]["ids"]) >= 1,   # parallel songs: the ones that finished before the crash
              "the playlist saved after the first good song survived the crash")
        check(imp.known(job["id"])["state"] == "running", "the journal still says running until a restart")
        restarted = si.Importer(lambda: MUSIC, TMP / "idx-crash.json", rs._save_playlist, jobs_path=path)
        rs.importer = restarted
        r = c.get(f"/v1/music/spotify/{job['id']}", headers=H)
        check(r.status_code == 200 and r.json()["state"] == "interrupted",
              "after the restart the phone sees 'interrupted', not an endless 404")
        check(len(json.loads(rl.PLAYLISTS.read_text())["Road trip"]["ids"]) >= 1,
              "the partial playlist is still usable after recovery")
    finally:
        rs.importer = BASE_IMPORTER


def test_sanitized_playlist_name() -> None:
    reset()
    si._get = lambda url: embed(name="🚗 Road/Trip: Vol. 1?!")
    r = c.post("/v1/music/spotify", headers=H, json={"url": BASE_URL})
    j = wait(r.json()["id"])
    name = j["name"]
    check(bool(re.fullmatch(rl._PLAYLIST_NAME.pattern, name)), f"the job name '{name}' fits the playlist rule")
    pl = json.loads(rl.PLAYLISTS.read_text())
    check(list(pl) == [name] and pl[name]["source"] == "spotify" and pl[name]["at"] > 0,
          "the saved playlist uses the safe name and keeps source:spotify and at")


def test_timed_out_download_does_not_block_the_rest() -> None:
    reset()
    path = TMP / "jobs-timeout.json"
    path.unlink(missing_ok=True)
    imp = si.Importer(lambda: MUSIC, TMP / "idx-timeout.json", rs._save_playlist, jobs_path=path)
    job = new_job("timeout0001")
    imp.jobs[job["id"]] = job
    imp._persist(job)
    pl = {"name": "Timeouts", "cover": "", "tracks": [
        {"uri": "spotify:track:slow", "title": "Slow", "artists": ["Band"], "ms": 1000},
        {"uri": "spotify:track:fast", "title": "Fast", "artists": ["Band"], "ms": 1000},
    ]}

    def slow_download(t, dest, album, ytdl=None):
        calls.append(t["title"])
        if t["title"] == "Slow":
            time.sleep(1.0)   # stands in for an extract_info call that never returns
        dest.mkdir(parents=True, exist_ok=True)
        f = dest / f"{si.safe_name(t['title'])}.mp3"
        f.write_bytes(b"ID3")
        return f

    si.download = slow_download
    si.DOWNLOAD_TIMEOUT = 0.15
    start = time.monotonic()
    try:
        imp._run(job, pl, MUSIC, "")
    finally:
        si.DOWNLOAD_TIMEOUT = BASE_TIMEOUT
    elapsed = time.monotonic() - start
    check(elapsed < 0.8, "a hung download does not hold up the rest of the playlist")
    check(job["state"] == "done" and job["new"] == 1 and len(job["failed"]) == 1,
          "the slow song is marked failed and the good one is imported")
    check("timed out" in job["failed"][0]["why"], "the failure says the download timed out")
    check(sorted(calls) == ["Fast", "Slow"], "the next song was attempted after the timeout")
    check(len(json.loads(rl.PLAYLISTS.read_text())["Timeouts"]["ids"]) == 1,
          "the playlist contains the song that worked")


def test_an_import_that_cannot_start_does_not_block_the_next() -> None:
    reset()
    path = TMP / "jobs-broken.json"
    path.unlink(missing_ok=True)
    imp = si.Importer(lambda: MUSIC, TMP / "idx-broken.json", rs._save_playlist, jobs_path=path)
    job = new_job("broken00001")
    imp.jobs[job["id"]] = job
    old = si.Library
    si.Library = lambda root, index: (_ for _ in ()).throw(OSError("the music disk is away"))
    try:
        imp._run(job, {"name": "X", "cover": "", "tracks": []}, MUSIC, "")
    finally:
        si.Library = old
    check(job["state"] == "error" and "disk" in job["error"], "the job ends with its reason instead of running forever")


def test_music_session_round_trip() -> None:
    reset()
    check(c.get("/v1/music/session", headers=H).json() == {}, "no session yet is an empty answer, not an error")
    body = {"ids": ["a", "b"], "current_id": "b", "pos_ms": 12_345, "shuffle": True, "updated_at": 1}
    r = c.post("/v1/music/session", headers=H, json=body)
    check(r.status_code == 200, "the additive music session save works")
    got = c.get("/v1/music/session", headers=H).json()
    check(got["ids"] == ["a", "b"] and got["current_id"] == "b" and got["pos_ms"] == 12_345 and got["shuffle"],
          "the queue, song, place and shuffle come back from the server")
    check(got["updated_at"] > body["updated_at"], "the server stamps its own time so an old device cannot rewind it")


if __name__ == "__main__":
    for test in (test_basic_import, test_journal_recovery_returns_interrupted_not_404,
                 test_partial_playlist_survives_a_crash, test_sanitized_playlist_name,
                 test_timed_out_download_does_not_block_the_rest,
                 test_an_import_that_cannot_start_does_not_block_the_next, test_music_session_round_trip):
        print(test.__name__)
        test()
    print("spotify import tests passed")


def test_interrupted_import_restarts_by_itself() -> None:
    path = TMP / "jobs-resume.json"
    path.write_text(json.dumps({"old1": {"id": "old1", "state": "running", "started": 5, "link": BASE_URL,
                                         "prefix": "", "failed": []}}))
    started = []
    old_delay, old_start = si.RESUME_AFTER_S, si.Importer.start
    si.RESUME_AFTER_S = 0.01
    si.Importer.start = lambda self, link, prefix: started.append(link) or {"id": "new1"}
    try:
        imp = si.Importer(lambda: MUSIC, TMP / "idx-resume.json", rs._save_playlist, jobs_path=path)
        for _ in range(50):
            if started:
                break
            time.sleep(0.05)
        check(started == [BASE_URL], "an import cut by a restart starts again by itself")
        time.sleep(0.1)
        check(imp.known("old1").get("resumed_as") == "new1", "the old row points to the new import")
    finally:
        si.RESUME_AFTER_S, si.Importer.start = old_delay, old_start
