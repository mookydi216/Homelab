"""anime_relay: the server deletes its copy only when every safety check passes (2026-12-13)."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
tmp = Path(tempfile.mkdtemp())
os.environ["HOME"] = str(tmp)
os.environ["HOMELAB_ANIME_RELAY"] = str(tmp / "relay.json")
os.environ["HOMELAB_PHONE_RELAY"] = str(tmp / "phone-relay.json")
import anime_relay  # noqa: E402

ep = tmp / "TV" / "Wistoria" / "Season 1" / "Wistoria - S01E02.mkv"
ep.parent.mkdir(parents=True)
ep.write_bytes(b"x" * 1234)
series = [{"id": 7, "title": "Wistoria", "path": "/tv/Wistoria", "tags": [3]}, {"id": 8, "title": "Other", "path": "/tv/Other", "tags": []}]


class FakeHttp:
    def __init__(self):
        self.calls = []

    def call(self, path, body=None, method=None, headers=None):
        self.calls.append((method or "GET", path, body))
        if path == "/series":
            return series
        if path == "/tag":
            return [{"id": 3, "label": "anime"}]
        if path.startswith("/episodefile?"):
            return [{"id": 55, "path": "/tv/Wistoria/Season 1/Wistoria - S01E02.mkv"}]
        if path.startswith("/episode?"):
            return [{"id": 901, "episodeFileId": 55}, {"id": 902, "episodeFileId": 0}]
        return None


class FakeSonarr:
    def __init__(self):
        self.http = FakeHttp()


def refused(fn):
    try:
        fn()
    except anime_relay.RelayRefused as e:
        return str(e)
    raise AssertionError("expected a refusal")


def test_paths():
    assert anime_relay.host_path("/media/tv/Wistoria/Season 1/Wistoria - S01E02.mkv") == ep
    assert anime_relay.host_path("/media/movies/X.mkv") is None
    assert anime_relay.sonarr_path(ep) == "/tv/Wistoria/Season 1/Wistoria - S01E02.mkv"


def test_checks():
    assert "relay is off" in refused(lambda: anime_relay.check(ep, 1234, series, set()))
    assert "not complete" in refused(lambda: anime_relay.check(ep, 1000, series, {7}))
    assert "not in the anime" in refused(lambda: anime_relay.check(None, 1234, series, {7}))
    assert "no longer has" in refused(lambda: anime_relay.check(tmp / "TV" / "missing.mkv", 1234, series, {7}))
    outside = tmp / "Movies" / "a.mkv"
    outside.parent.mkdir(exist_ok=True)
    outside.write_bytes(b"x" * 5)
    assert "outside Sonarr" in refused(lambda: anime_relay.check(outside, 5, series, {7}))
    assert anime_relay.check(ep, 1234, series, {7}) == (7, "/tv/Wistoria/Season 1/Wistoria - S01E02.mkv")


def test_done_unmonitors_then_deletes():
    s = FakeSonarr()
    assert "relay is off" in refused(lambda: anime_relay.done("/media/tv/Wistoria/Season 1/Wistoria - S01E02.mkv", 1234, s))
    assert not any(m == "DELETE" for m, _, _ in s.http.calls)
    anime_relay.set_series(7, True, "Wistoria")
    out = anime_relay.done("/media/tv/Wistoria/Season 1/Wistoria - S01E02.mkv", 1234, s, title="Wistoria · 2")
    assert out == {"ok": True, "freed": 1234, "series": 7}
    writes = [(m, p, b) for m, p, b in s.http.calls if m in ("PUT", "DELETE")]
    assert writes == [("PUT", "/episode/monitor", {"episodeIds": [901], "monitored": False}), ("DELETE", "/episodefile/55", None)]
    assert anime_relay.load()["log"][0]["file"].endswith("S01E02.mkv")


def test_all_anime_switch():
    import phone_storage
    anime_relay.set_series(7, False)
    s = FakeSonarr()
    assert "relay is off" in refused(lambda: anime_relay.done("/media/tv/Wistoria/Season 1/Wistoria - S01E02.mkv", 1234, s))
    phone_storage.set_relay_settings(anime=True)
    assert anime_relay.done("/media/tv/Wistoria/Season 1/Wistoria - S01E02.mkv", 1234, FakeSonarr())["ok"]   # tagged anime
    other = tmp / "TV" / "Other" / "Other - S01E01.mkv"
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_bytes(b"z" * 10)
    assert "relay is off" in refused(lambda: anime_relay.done("/media/tv/Other/Other - S01E01.mkv", 10, FakeSonarr()))   # not anime


if __name__ == "__main__":
    test_paths()
    test_checks()
    test_done_unmonitors_then_deletes()
    test_all_anime_switch()
    print("test_anime_relay: 4 passed")


def test_phone_held_episodes_are_unmonitored_only_when_the_server_lacks_them():
    import anime_relay
    held = anime_relay.parse_held([
        {"kind": "jf", "title": "Frieren: Beyond Journey's End · S02E01 · Shall We Go, Then?"},
        {"kind": "jf", "title": "Frieren: Beyond Journey's End · S02E02 · The Hero of the South"},
        {"kind": "manga", "title": "Ch 1"}, {"kind": "jf", "title": "Lanterns · Pilot"}])
    assert held == {("frieren beyond journey s end", 2, 1), ("frieren beyond journey s end", 2, 2)}
    series = {"title": "Frieren: Beyond Journey's End", "alternateTitles": [{"title": "Sousou no Frieren"}]}
    eps = [{"id": 1, "seasonNumber": 2, "episodeNumber": 1, "monitored": True, "hasFile": False},
           {"id": 2, "seasonNumber": 2, "episodeNumber": 2, "monitored": True, "hasFile": True},   # server still has it
           {"id": 3, "seasonNumber": 2, "episodeNumber": 3, "monitored": True, "hasFile": False}]  # not on the phone: still wanted
    assert anime_relay.to_unmonitor(held, series, eps) == [1]
