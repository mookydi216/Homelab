"""TV / HDMI page API tests: sources, device pick, play on TV/console, remote control, off.
Run: python test_tv.py
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="homelab-tv-"))
(TMP / "config.toml").write_text(
    'name = "T"\ntoken = "tok"\n[tv]\nenabled = true\nconsole_connection = "bluetooth"\n'
    '[gaming_pc]\nhost = "192.168.1.159"\n'
)
os.environ.update(HOMELAB_AGENT_CONFIG=str(TMP / "config.toml"), HOMELAB_ACCESS=str(TMP / "a.json"),
                  HOMELAB_SECURITY=str(TMP / "s.json"), HOMELAB_PROFILES=str(TMP / "p.json"),
                  HOMELAB_CLOUD=str(TMP / "cloud"), HOMELAB_FILES_INDEX="0")

import server_app as agent  # noqa: E402

agent.load_routes()
import routes_tv as r  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(agent.app)
H = {"authorization": "Bearer tok"}


class FakeJF:
    calls: list[tuple] = []

    def devices(self):
        return [{"id": "tv1", "name": "Living room TV", "client": "Jellyfin Media Player", "kind": "tv", "playing": "", "paused": False},
                {"id": "con1", "name": "Xbox", "client": "Xbox", "kind": "console", "playing": "", "paused": False}]

    def item(self, iid):
        return {"name": "A Film"}

    def play_on(self, *a):
        self.calls.append(("play", a))

    def command(self, *a, **k):
        self.calls.append(("cmd", a, k))

    def set_volume(self, *a):
        self.calls.append(("vol", a))


FAKE = FakeJF()
r.integrations.get = lambda kind: {"url": "http://jellyfin.test", "api_key": "k"} if kind == "jellyfin" else None
r.routes_jellyfin.client = lambda: FAKE


async def fake_status(fresh=0):
    return {"paired": True, "online": True, "name": "GAMEBROTHER"}


async def fake_play():
    return {"play": {"step": "waking"}}


async def fake_bump(*a, **k):
    return None


async def fake_sunshine(*a, **k):
    return None


r.routes_gamingpc.gamingpc_status = fake_status
r.routes_gamingpc.gamingpc_play = fake_play
r.routes_status.hub.bump = fake_bump
r.sunshine.control = fake_sunshine
r.screen_mod.port_open = lambda port: True
r.screen_tickets.issue = lambda host, port: "test-ticket"

# No real CEC adapter / displays in the test run: fake the physical link too.
LINK = {"output": "hdmi1",
        "ports": [{"id": "hdmi1", "label": "HDMI 1", "kind": "hdmi", "cec": True, "selected": True, "connected": True},
                  {"id": "dp1", "label": "DisplayPort 1", "kind": "displayport", "cec": False, "selected": False, "connected": False}],
        "detected": {"backend": "xrandr", "displays": [{"name": "HDMI-1", "mode": "3840x2160"}], "count": 1},
        "cec": {"enabled": True, "client": True, "adapters": []}, "ddc": False,
        "hint": "HDMI carries CEC; DisplayPort does not."}
r.tv_link.link_state = lambda: LINK
r.tv_link.detect = lambda: LINK["detected"]
def fake_select(out, *, cec=None):
    pid = r.tv_link.normalize(out)   # real validation, no real CEC hardware
    return {"output": pid, "port": {"id": pid, "label": pid.upper(), "kind": "hdmi", "cec": True},
            "actions": [], "hints": []}


r.tv_link.select = fake_select
def fake_cec(cmd, text=""):
    key = str(cmd or "").strip().lower()
    if key not in r.tv_link.CEC_CMDS and key != "osd":
        raise r.tv_link.TvLinkError("unknown CEC command")
    raw = "osd " + str(text or "Homelab")[:60] if key == "osd" else r.tv_link.CEC_CMDS[key]
    return {"ok": True, "command": raw, "detail": "ok", "hint": ""}


r.tv_link.cec_command = fake_cec

# Devices picked once, like the owner does in the page; tests below are order-independent.
c.post("/v1/tv/settings", headers=H, json={"tv_device": "tv1", "console_device": "con1", "console_connection": "bluetooth"})


def test_link_and_cec():
    st = c.get("/v1/tv", headers=H).json()
    assert st["link"]["output"] == "hdmi1" and {p["id"] for p in st["link"]["ports"]} == {"hdmi1", "dp1"}
    link = c.get("/v1/tv/link", headers=H).json()
    assert link["cec"]["client"] and link["detected"]["count"] == 1
    assert c.post("/v1/tv/link/scan", headers=H).json()["detected"]["count"] == 1
    out = c.post("/v1/tv/link/select", headers=H, json={"output": "dp1"}).json()
    assert out["output"] == "dp1" and c.get("/v1/tv/settings", headers=H).json()["output"] == "dp1"
    assert c.post("/v1/tv/link/select", headers=H, json={"output": "vga1"}).status_code == 400
    assert c.post("/v1/tv/cec", headers=H, json={"command": "active_source"}).json()["command"] == "as"
    assert c.post("/v1/tv/cec", headers=H, json={"command": "bogus"}).status_code == 400
    assert c.post("/v1/tv/settings", headers=H, json={"output": "hdmi1", "cec_enabled": True}).status_code == 200


def test_state_and_devices():
    st = c.get("/v1/tv", headers=H).json()
    assert st["jellyfin"] and len(st["devices"]) == 2
    assert set(st["sources"]) == {"game", "desktop", "movie", "music"}
    assert st["sources"]["desktop"]["ready"] and st["sources"]["game"]["ready"]
    got = c.get("/v1/tv/devices", headers=H).json()["devices"]
    assert [d["kind"] for d in got] == ["tv", "console"]
    assert c.get("/v1/tv").status_code == 401


def test_settings_and_show_movie():
    out = c.post("/v1/tv/settings", headers=H, json={"tv_device": "tv1", "console_device": "con1",
                                                     "console_connection": "cable"}).json()
    assert out["tv_device"] == "tv1" and out["console_connection"] == "cable"
    assert c.post("/v1/tv/settings", headers=H, json={"console_connection": "wifi"}).status_code == 400
    out = c.post("/v1/tv/show", headers=H, json={"source": "movie", "item": "film-1", "start_s": 12}).json()
    assert out["showing"]["source"] == "movie" and out["showing"]["device_name"] == "Living room TV"
    assert out["showing"]["title"] == "A Film"
    assert ("play", ("tv1", "film-1", 12)) in FAKE.calls
    # remember the last thing on screen for the phone's status card
    assert c.get("/v1/tv", headers=H).json()["showing"]["item"] == "film-1"


def test_console_music_and_control():
    resp = c.post("/v1/tv/show", headers=H, json={"source": "music", "item": "song-1"})
    out = resp.json()
    assert "showing" in out, (resp.status_code, out)
    assert out["showing"]["device_name"] == "Xbox"   # the saved console device, not the TV
    FAKE.calls.clear()
    assert c.post("/v1/tv/control", headers=H, json={"command": "Pause"}).status_code == 200
    assert c.post("/v1/tv/control", headers=H, json={"command": "resume"}).json()["ok"]
    assert c.post("/v1/tv/control", headers=H, json={"command": "volume", "value": 40}).status_code == 200
    cmds = [x[1][1] for x in FAKE.calls if x[0] == "cmd"]
    assert cmds == ["Pause", "Unpause"], cmds
    assert any(x[0] == "vol" and x[1][1] == 40 for x in FAKE.calls)
    assert c.post("/v1/tv/off", headers=H).json()["showing"] == {}
    assert c.get("/v1/tv", headers=H).json()["showing"] == {}


def test_game_desktop_and_bad_input():
    out = c.post("/v1/tv/show", headers=H, json={"source": "game"}).json()
    assert out["launch"]["app"] == "moonlight" and out["launch"]["host"] == "192.168.1.159"
    out = c.post("/v1/tv/show", headers=H, json={"source": "desktop"}).json()
    assert out["launch"]["ticket"] == "test-ticket" and out["showing"]["source"] == "desktop"
    assert c.post("/v1/tv/show", headers=H, json={"source": "nope"}).status_code == 400
    assert c.post("/v1/tv/show", headers=H, json={"source": "movie"}).status_code == 400
    assert c.post("/v1/tv/control", headers=H, json={"command": "Pause"}).status_code == 400  # no Jellyfin device


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} TV tests passed")
