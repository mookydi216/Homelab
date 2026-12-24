"""Sending through the server's USB radio (mesh_radio.py <-> mesh_serial_bridge.py's command port) and the
hub additions the watch's Mesh screens read (summary counts, own nodes, conversation titles, cross-receiver
dedupe). No radio needed: a fake interface stands in for meshtastic's SerialInterface."""

import contextlib
import tempfile
import threading
import time
from pathlib import Path

import cloud as cloud_mod
import mesh_hub as mh
import mesh_radio
import mesh_serial_bridge as bridge


@contextlib.contextmanager
def raises(exc):
    try:
        yield
    except exc:
        return
    raise AssertionError(f"{exc.__name__} not raised")


class FakeIface:
    def __init__(self) -> None:
        self.isConnected = threading.Event()
        self.isConnected.set()
        self.sent: list[tuple] = []

    def sendText(self, text, destinationId="^all", wantAck=False, channelIndex=0):  # noqa: N802,N803
        self.sent.append((text, destinationId, wantAck, channelIndex))

        class Pkt:
            id = 0x1234ABCD
        return Pkt()


def _state(iface=None):
    return {"gw": "!1a2b3c4d", "num": 0x1A2B3C4D, "name": "MeshINK", "iface": iface, "send_lock": threading.Lock()}


def test_conv_target_only_meshtastic_convs():
    assert mesh_radio.conv_target("m:ch:0") == ("^all", 0)
    assert mesh_radio.conv_target("m:ch:3") == ("^all", 3)
    assert mesh_radio.conv_target("m:dm:1244080580") == (1244080580, 0)
    for bad in ("p:all", "p:dm:7", "events", "m:ch:9", "m:dm:0", "m:dm:x", ""):
        assert mesh_radio.conv_target(bad) is None


def test_text_limit_is_200_utf8_bytes():
    assert mesh_radio.check_text("  ok ") == "ok"
    mesh_radio.check_text("a" * 200)
    with raises(ValueError):
        mesh_radio.check_text("a" * 201)
    with raises(ValueError):
        mesh_radio.check_text("👍" * 51)  # 204 bytes, only 51 characters
    with raises(ValueError):
        mesh_radio.check_text("   ")


def test_handle_command_dry_run_never_touches_the_radio():
    iface = FakeIface()
    code, out = bridge.handle_command(_state(iface), "POST", "/send", {"to": 7, "channel": 0, "text": "hi", "dry_run": True})
    assert code == 200 and out["dry_run"] is True and iface.sent == []


def test_handle_command_sends_dm_and_broadcast():
    iface = FakeIface()
    code, out = bridge.handle_command(_state(iface), "POST", "/send", {"to": 1244080580, "channel": 0, "text": "OK"})
    assert code == 200 and out["id"] == 0x1234ABCD
    code, _ = bridge.handle_command(_state(iface), "POST", "/send", {"to": "^all", "channel": 2, "text": "On my way"})
    assert code == 200
    assert iface.sent == [("OK", 1244080580, True, 0), ("On my way", "^all", True, 2)]


def test_handle_command_refuses_bad_input_and_a_missing_radio():
    iface = FakeIface()
    s = _state(iface)
    assert bridge.handle_command(s, "POST", "/send", {"to": 7, "text": "x" * 201})[0] == 400
    assert bridge.handle_command(s, "POST", "/send", {"to": "everyone", "text": "x"})[0] == 400
    assert bridge.handle_command(s, "POST", "/send", {"to": 7, "channel": 8, "text": "x"})[0] == 400
    assert bridge.handle_command(s, "GET", "/nope", {})[0] == 404
    assert iface.sent == []
    assert bridge.handle_command(_state(None), "POST", "/send", {"to": 7, "text": "x"})[0] == 503
    code, st = bridge.handle_command(_state(None), "GET", "/status", {})
    assert code == 200 and st["connected"] is False


def test_command_port_round_trip_needs_the_token(tmp_path):
    token_path = tmp_path / "mesh-radio-token.txt"
    token = bridge.load_token(token_path)
    assert bridge.load_token(token_path) == token and (token_path.stat().st_mode & 0o777) == 0o600
    iface = FakeIface()
    srv = bridge.serve_commands(_state(iface), token, port=0)
    try:
        port = srv.server_address[1]
        radio = mesh_radio.MeshRadio(token_path, port)
        st = radio.status()
        assert st["connected"] is True and st["id"] == "!1a2b3c4d"
        out = radio.send("m:dm:1244080580", "Call me")
        assert out["ok"] and out["id"] == 0x1234ABCD and iface.sent[-1][:2] == ("Call me", 1244080580)
        assert radio.send("m:ch:0", "dry", dry_run=True)["dry_run"] is True and len(iface.sent) == 1
        with raises(ValueError):
            radio.send("p:all", "personal mesh goes through the phone")
        wrong = tmp_path / "wrong.txt"
        wrong.write_text("x" * 40)
        bad = mesh_radio.MeshRadio(wrong, port).status()
        assert bad["connected"] is False and "bad token" in bad["error"]
    finally:
        srv.shutdown()


def test_status_when_the_bridge_is_not_running(tmp_path):
    (tmp_path / "t.txt").write_text("x" * 40)
    st = mesh_radio.MeshRadio(tmp_path / "t.txt", 1, timeout=0.5).status()
    assert st["connected"] is False and st["error"]


# ---------------------------------------------------------------- hub additions for the watch

def _hub(tmp_path):
    return mh.MeshHub(tmp_path / "mesh.db", cloud_mod.CloudStore(str(tmp_path / "cloud")), lambda: "owner")


def test_same_packet_from_two_receivers_is_one_message(tmp_path):
    hub = _hub(tmp_path)
    now = int(time.time() * 1000)
    hub.add_messages("mqtt:!1a2b3c4d", [{"c": "m:ch:0", "f": 5, "p": "99", "ts": now, "t": "hello"}])
    hub.add_messages("watch1", [{"c": "m:ch:0", "f": 5, "p": "99", "ts": now + 4000, "t": "hello", "n": 6.5}])
    assert len(hub.messages("m:ch:0")) == 1
    hub.add_messages("watch1", [{"c": "m:ch:0", "f": 5, "p": "0", "ts": now + 5000, "t": "no packet id"}])
    assert len(hub.messages("m:ch:0")) == 2  # p=0 (card events, personal mesh) keeps the old rule


def test_conv_titles_and_snr_is_not_a_title(tmp_path):
    hub = _hub(tmp_path)
    hub.upsert_nodes("x", [{"k": "m:5", "l": "Tiago-8", "s": "Tiag"}])
    hub.add_messages("p", [{"c": "m:dm:5", "f": 5, "p": "1", "ts": 1, "t": "hi", "n": 6.75}])
    hub.add_messages("p", [{"c": "m:ch:0", "f": 5, "p": "2", "ts": 2, "t": "all"}])
    titles = {c["conv"]: c for c in hub.convs()}
    assert titles["m:dm:5"]["title"] == "Tiago-8"
    assert titles["m:ch:0"]["title"] == "Primary channel" and titles["m:ch:0"]["last_text"] == "all"


def test_summary_counts_recent_nodes_and_finds_own_nodes(tmp_path):
    hub = _hub(tmp_path)
    now_ms = int(time.time() * 1000)
    hub.upsert_nodes("x", [
        {"k": "m:1", "l": "Recent", "lh": now_ms - 600_000},
        {"k": "m:2", "l": "Old", "lh": now_ms - 3 * 3600_000},
        {"k": "m:3", "l": "MyCard", "hw": "TRACKER_T1000_E", "me": True, "lh": 0},
        {"k": "m:4", "l": "Configured", "lh": 0},
    ])
    hub.add_positions("x", [{"src": "m:3", "t": now_ms, "lat": 38.7, "lon": -9.1}])
    hub.add_messages("p", [{"c": "events", "f": 3, "p": 0, "ts": now_ms - 5, "t": "Daily summary"}])
    hub.add_messages("p", [{"c": "m:ch:0", "f": 1, "p": "7", "ts": now_ms, "t": "latest"}])
    s = hub.summary(["m:4"])
    assert s["node_count"] == 4 and s["heard_2h"] == 1
    assert s["last_message"]["t"] == "latest" and s["last_message"]["from"] == "Recent"
    assert s["events"][0]["t"] == "Daily summary"
    mine = {n["k"]: n for n in s["mine"]}
    assert set(mine) == {"m:3", "m:4"} and mine["m:3"]["la"] == 38.7


if __name__ == "__main__":
    import inspect
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            if "tmp_path" in inspect.signature(fn).parameters:
                with tempfile.TemporaryDirectory() as d:
                    fn(Path(d))
            else:
                fn()
    print("mesh radio + hub-for-watch tests passed")
