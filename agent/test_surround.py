"""Surround API tests: room/speakers/objects, phone-mic calibration, DSP plan, multi-device playback.
Run: python test_surround.py
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="homelab-surround-"))
(TMP / "config.toml").write_text('name = "S"\ntoken = "tok"\n[surround]\nlayout = "stereo"\nvolume = 70\n')
os.environ.update(HOMELAB_AGENT_CONFIG=str(TMP / "config.toml"), HOMELAB_ACCESS=str(TMP / "a.json"),
                  HOMELAB_SECURITY=str(TMP / "s.json"), HOMELAB_PROFILES=str(TMP / "p.json"),
                  HOMELAB_CLOUD=str(TMP / "cloud"), HOMELAB_FILES_INDEX="0")

import server_app as agent  # noqa: E402

agent.load_routes()
import routes_surround as r  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(agent.app)
H = {"authorization": "Bearer tok"}


class FakeJF:
    played: list[tuple] = []
    commands: list[tuple] = []

    def devices(self):
        return [{"id": "gh1", "name": "Living Room Google Home", "client": "Chromecast", "kind": "tv"},
                {"id": "bt1", "name": "Kitchen Bluetooth Speaker", "client": "Jellyfin for Android", "kind": "other"}]

    def play_on(self, session, item, start_s=0):
        self.played.append((session, item, start_s))

    def command(self, session, cmd, arguments=None):
        self.commands.append((session, cmd))

    def set_volume(self, session, level):
        self.commands.append((session, f"vol:{level}"))


fake = FakeJF()
r.routes_jellyfin.client = lambda: fake
r.integrations.get = lambda kind: object() if kind == "jellyfin" else None
r.link.capabilities = lambda: {"ffmpeg": True, "audio_outputs": {"backend": "test", "count": 2, "names": []},
                               "hint": "ok"}


# devices on this test are a Google Home and a Bluetooth speaker -> two different audio kinds
def test_state_and_devices():
    st = c.get("/v1/surround", headers=H).json()
    assert st["layout"] in st["layouts"] and isinstance(st["volume"], (int, float))
    assert st["jellyfin"] is True and len(st["devices"]) == 2
    assert {d["audio_kind"] for d in st["devices"]} == {"google_home", "speaker"}
    assert len(st["metrics"]) >= 1 and st["plan"]["channels"] == len(st["metrics"])


def test_layout_speaker_room_object():
    out = c.post("/v1/surround/layout", headers=H, json={"layout": "5.1"}).json()
    assert len(out["speakers"]) == 6 and out["plan"]["channels"] == 6
    out = c.post("/v1/surround/speaker", headers=H,
                 json={"id": "l", "position": [-3, -2, 1.2], "label": "Front left"}).json()
    assert any(s["id"] == "l" and s["label"] == "Front left" for s in out["speakers"])
    out = c.post("/v1/surround/room", headers=H,
                 json={"width": 6, "depth": 5, "listener": [0, 0.5, 1.2]}).json()
    assert out["room"]["width"] == 6 and out["room"]["listener"][1] == 0.5
    out = c.post("/v1/surround/object", headers=H,
                 json={"position": [-1, -1, 1.2], "size": [2, 0.1, 2], "absorption": 6, "label": "Curtain"}).json()
    assert len(out["objects"]) == 1 and out["objects"][0]["absorption"] == 6
    out = c.post("/v1/surround/object", headers=H, json={"id": out["objects"][0]["id"], "action": "remove"}).json()
    assert out["objects"] == []
    out = c.post("/v1/surround/speaker", headers=H, json={"id": "l", "action": "remove"}).json()
    assert not any(s["id"] == "l" for s in out["speakers"])


def test_calibrate_and_clear():
    out = c.post("/v1/surround/calibrate", headers=H, json={"measurements": [
        {"speaker": "r", "arrival_ms": 5.83, "level_db": -2}]}).json()
    assert out["ok"] and out["count"] == 1
    st = c.get("/v1/surround", headers=H).json()
    assert st["calibrated"] is True and len(st["measurements"]) == 1
    out = c.post("/v1/surround/calibrate/clear", headers=H).json()
    assert out["measurements"] == [] if "measurements" in out else True
    assert c.get("/v1/surround/settings", headers=H).json()["calibrated"] is False


def test_multi_device_play_and_control():
    fake.played.clear()
    out = c.post("/v1/surround/play", headers=H, json={"item": "song1", "title": "Test Song"}).json()
    assert len(fake.played) == 2 and {p[0] for p in fake.played} == {"gh1", "bt1"}   # both at once
    assert out["showing"]["title"] == "Test Song"
    fake.commands.clear()
    c.post("/v1/surround/control", headers=H, json={"command": "pause"})
    assert {x[1] for x in fake.commands} == {"Pause"}
    fake.commands.clear()
    c.post("/v1/surround/control", headers=H, json={"command": "volume", "value": 55})
    assert {x[1] for x in fake.commands} == {"vol:55"}
    c.post("/v1/surround/off", headers=H)
    assert c.get("/v1/surround", headers=H).json()["now_playing"] == {}


def test_volume_zero_one_dead_device_and_height_speaker():
    fake.commands.clear()
    assert c.post("/v1/surround/control", headers=H, json={"command": "volume", "value": 0}).status_code == 200
    assert sorted(fake.commands) == [("bt1", "vol:0"), ("gh1", "vol:0")]

    def dead(session, cmd, arguments=None):
        if session == "gh1":
            raise OSError("gone")
        FakeJF.commands.append((session, cmd))
    fake.command = dead
    fake.commands.clear()
    try:
        got = c.post("/v1/surround/control", headers=H, json={"command": "stop"}).json()["results"]
    finally:
        del fake.command
    assert fake.commands == [("bt1", "Stop")] and [g["ok"] for g in got] == [False, True]
    sp = c.post("/v1/surround/speaker", headers=H, json={"role": "Lh", "position": [1, 1, 2]}).json()["speakers"]
    assert any(x["role"] == "Lh" and x["label"] == "Front left height" for x in sp)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
    print(f"\n{len(fns)}/{len(fns)} surround route tests passed")
