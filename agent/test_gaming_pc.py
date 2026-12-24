"""Tests for gaming_pc.py (the Windows helper, Wake-on-LAN and the network are stood in for) - run: python test_gaming_pc.py"""
from __future__ import annotations

import tempfile
import urllib.error
from pathlib import Path

import compute as cm
import gaming_pc as gp


class Clock:
    def __init__(self) -> None:
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t


class FakePC:
    """The helper on the PC: answers /hello, /pair, /status, /sleep, /sunshine/start."""

    def __init__(self) -> None:
        self.on = True
        self.status = {"idle_s": 5000, "gpu": {"util": 2}, "games": [], "streaming": False, "services": {"ollama": True, "immich_ml": True}}
        self.calls: list = []
        self.code = "123456"
        self.sunshine = False

    def http(self, method, url, body=None, token="", timeout=4):
        path = url.split(":8795", 1)[1] if ":8795" in url else url
        self.calls.append((method, path, body, token))
        if not self.on:
            raise OSError("no route to host")
        if path == "/hello":
            return {"app": "homelab-pc-helper", "name": "GAMING_PC", "paired": False, "version": "1"}
        if path == "/pair":
            if body.get("code") != self.code:
                raise urllib.error.HTTPError(url, 403, "no", {}, None)
            return {"token": "t" * 40, "name": "GAMING_PC", "macs": [{"name": "Wi-Fi", "mac": "11-22-33-44-55-66", "wired": False},
                                                                     {"name": "Ethernet", "mac": "AA-BB-CC-DD-EE-FF", "wired": True}]}
        assert token == "t" * 40
        if path == "/status":
            return dict(self.status)
        if path == "/sleep":
            self.on = False
            return {"ok": True}
        if path == "/sunshine/start":
            self.sunshine = True
            return {"ok": True}
        raise AssertionError(path)

    def tcp(self, host, port):
        return self.on and (port != gp.SUNSHINE_PORT or self.sunshine) and port != gp.WHISPER_PORT


def _pc(fake: FakePC, clock: Clock | None = None, **kw):
    d = Path(tempfile.mkdtemp())
    woke = []

    def magic(mac, bc):
        woke.append(mac)
        fake.on = True
        return True
    p = gp.GamingPC(d / "pc.json", http=fake.http, tcp=fake.tcp, magic=magic, now=clock or Clock(), **kw)
    return p, woke, d


def test_find_and_pair_takes_the_wired_mac():
    f = FakePC()
    p, _, d = _pc(f)
    found = p.find(["192.168.1.152"])
    assert found[0]["host"] == "192.168.1.152" and found[0]["name"] == "GAMING_PC"
    try:
        p.pair("999999", "192.168.1.152")
        raise AssertionError("bad code accepted")
    except ValueError:
        pass
    called = []
    p.on_paired.append(lambda: called.append(1))
    st = p.pair("123-456", "192.168.1.152")
    assert st["paired"] and p.cfg["mac"] == "aa:bb:cc:dd:ee:ff" and called == [1] and "token" not in st
    assert gp.GamingPC(d / "pc.json").cfg["token"] == "t" * 40  # saved
    for bad in ({"host": "8.8.8.8"}, {"host": "pc"}, {"mac": "nope"}):
        try:
            p.settings(bad)
            raise AssertionError(bad)
        except ValueError:
            pass


def test_auto_sleep_after_idle_and_energy_estimate():
    f, clock = FakePC(), Clock()
    p, woke, _ = _pc(f, clock)
    p.pair("123456", "192.168.1.152")
    p.settings({"auto_sleep": True, "idle_minutes": 45, "idle_watts": 73, "sleep_watts": 3})
    f.status["idle_s"] = 60  # someone is at the keyboard
    assert p.tick() is None and "someone is using it" in p.status()["busy"]
    f.status["idle_s"] = 600  # 10 min without input: not yet
    assert p.tick() is None and p.status()["quiet_min"] == 10 and "sleeps at 45" in p.status()["line"]
    f.status["games"] = ["eldenring.exe"]
    clock.t += 3600
    assert p.tick() is None  # a game keeps it awake however long
    f.status["games"] = []
    f.status["gpu"] = {"util": 90}
    assert p.tick() is None
    f.status["gpu"] = {"util": 0}
    f.status["idle_s"] = 4000
    assert p.tick() == "slept" and not f.on and p.cfg["slept_auto"]
    assert p.tick() is None and p.status()["line"] == "Asleep or off"
    clock.t += 2 * 3600
    p.wake()
    assert woke == ["aa:bb:cc:dd:ee:ff"]
    f.status["idle_s"] = 30
    p.tick()
    assert abs(p.cfg["saved_kwh"] - 0.14) < 1e-6  # 2 h x 70 W
    clock.t += 20 * 3600
    p.sleep("auto")  # (the helper puts the PC to sleep)
    p.tick()
    clock.t += 30 * 3600  # off for a long time: counted as 8 h at most
    p.wake()
    p.poll()
    assert abs(p.cfg["saved_kwh"] - (0.14 + 0.56)) < 1e-6
    assert p.status()["energy"]["sleeps"] == 2


def test_switched_off_by_hand_is_not_counted_as_saved():
    f, clock = FakePC(), Clock()
    p, _, _ = _pc(f, clock)
    p.pair("123456", "192.168.1.152")
    p.settings({"idle_watts": 73, "sleep_watts": 3})
    p.sleep("auto")
    p.poll()
    clock.t += 2 * 3600
    f.on = True
    p.poll()
    assert abs(p.cfg["saved_kwh"] - 0.14) < 1e-6
    f.on = False  # shut down by its owner, on again the next day
    p.poll()
    clock.t += 24 * 3600
    f.on = True
    p.poll()
    assert abs(p.cfg["saved_kwh"] - 0.14) < 1e-6


def test_no_sleep_while_the_server_uses_it_or_rule_off():
    f, clock = FakePC(), Clock()
    busy = {"on": True}
    p, _, _ = _pc(f, clock, busy=lambda: busy["on"])
    p.pair("123456", "192.168.1.152")
    p.settings({"auto_sleep": True})
    f.status["idle_s"] = 99999
    assert p.tick() is None and "job from the server" in p.status()["busy"]
    busy["on"] = False
    p.mark_used()
    clock.t += 300
    assert p.tick() is None  # used 5 min ago
    clock.t += 3600
    p.settings({"auto_sleep": False})
    assert p.tick() is None and f.on  # rule off: never sleeps it
    p.settings({"auto_sleep": True})
    assert p.tick() == "slept"


def test_play_flow_wakes_and_starts_sunshine():
    f, clock = FakePC(), Clock()
    p, woke, _ = _pc(f, clock)
    p.pair("123456", "192.168.1.152")
    f.on = False
    r = p.play_flow(sleep=lambda s: None)
    assert r["step"] == "ready" and woke and f.sunshine
    f.on, f.sunshine = False, False
    p.magic = lambda mac, bc: True  # the PC never comes up

    def tick(s):
        clock.t += s
    assert p.play_flow(wait=30, sleep=tick)["step"] == "failed"


def test_unpaired_and_no_mac():
    p, _, _ = _pc(FakePC())
    assert "Not set up" in p.status()["line"]
    try:
        p.wake()
        raise AssertionError
    except ValueError:
        pass
    p.settings({"host": "192.168.1.152"})
    try:
        p.sleep()
        raise AssertionError
    except PermissionError:
        pass
    assert p.tick() is None and "not paired" in p.status()["line"]


def test_capabilities_use_the_attached_pc_not_the_server():
    """The AI runs on the PC's GPU when the helper answers; a server-only guess is never called 'gaming-pc'."""
    f = FakePC()
    p, _, _ = _pc(f)
    local = p.capabilities()
    assert local["source"] == "server" and local["is_heavy"] in (True, False)
    remote = p.capabilities({"gpu": {"name": "RTX 4090", "util": 3}, "services": {"ollama": True}})
    assert remote["source"] == "gaming-pc" and remote["gpu"] == "RTX 4090" and remote["is_heavy"] is True
    cpu_only = p.capabilities({"gpu": None, "services": {"whisper": True}})
    assert cpu_only["is_heavy"] is True   # a PC running whisper can still take AI work
    assert p.capabilities({"gpu": None, "services": {}})["is_heavy"] is False
    p.pair("123456", "192.168.1.152")
    p.tick()
    st = p.status()
    assert st["capabilities"]["source"] == "gaming-pc" and st["active_compute"] == "gaming-pc"
    p.settings({"route_ai": False})
    assert p.status()["active_compute"] == "local-server"   # the owner turned offload off


def test_sync_compute_and_feature_routing():
    f = FakePC()
    p, _, d = _pc(f)
    p.pair("123456", "192.168.1.152")
    c = cm.Compute(d / "compute.json")
    c.set_feature("tagging", on=True, where="server", model="moondream")
    c.set_feature("ai_chat", on=False, where="server")
    n = gp.sync_compute(p, c)
    assert n["id"] == "gaming-pc" and n["url"] == "http://192.168.1.152:11434" and n["mac"] == "aa:bb:cc:dd:ee:ff" and n["wake"] is False
    assert c.feature("tagging")["where"] == "auto" and c.feature("tagging")["model"] == "moondream"
    assert c.feature("ai_chat")["where"] == "server"  # off features are left alone
    c.state["nodes"]["gaming-pc"]["enabled"] = False
    gp.sync_compute(p, c)
    assert c.state["nodes"]["gaming-pc"]["enabled"] is False  # the owner's switch is kept


def test_immich_ml_list():
    pc = "http://192.168.1.152:3003"
    assert gp.immich_ml_urls([gp.LOCAL_ML], pc, True) == [pc, gp.LOCAL_ML]
    assert gp.immich_ml_urls([pc, gp.LOCAL_ML], pc, True) == [pc, gp.LOCAL_ML]
    assert gp.immich_ml_urls([gp.LOCAL_ML, pc], pc, False) == [gp.LOCAL_ML]
    assert gp.immich_ml_urls([], pc, False) == [gp.LOCAL_ML]

    class H:
        def __init__(self):
            self.cfg = {"machineLearning": {"enabled": True, "urls": [gp.LOCAL_ML], "clip": {"x": 1}}, "ffmpeg": {"crf": 23}}
            self.put = None

        def call(self, path, body=None, method=None):
            if method == "PUT":
                self.put = body
                return body
            return self.cfg
    h = H()
    r = gp.set_immich_ml(h, pc, True, dry_run=True)
    assert r["changed"] and h.put is None
    r = gp.set_immich_ml(h, pc, True)
    assert h.put["machineLearning"]["urls"] == [pc, gp.LOCAL_ML] and h.put["ffmpeg"] == {"crf": 23} and h.put["machineLearning"]["clip"] == {"x": 1}
    h.put = None
    assert not gp.set_immich_ml(h, pc, True)["changed"] and h.put is None


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
    print(f"ok - {len(fns)} tests")
