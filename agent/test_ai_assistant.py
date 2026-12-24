import json

import pytest

import assistant as asm
import compute as cm
import home as hm
import localai as la
import stt


class FakeMqtt:
    connected = True

    def __init__(self):
        self.sent = []
        self.values = {}

    def publish(self, topic, payload="", retain=False):
        self.sent.append((topic, payload))

    def get(self, f):
        import mqtt_client as mq
        return {t: v for t, v in self.values.items() if mq.topic_match(f, t)}


def setup(tmp_path):
    m = FakeMqtt()
    h = hm.Home(tmp_path / "h.json", lambda: m)
    h.save_device({"name": "Desk lamp", "type": "tasmota", "room": "Office", "config": {"topic": "desk"}})
    h.save_device({"name": "Ceiling", "type": "tasmota", "room": "Office", "config": {"topic": "ceil"}})
    h.save_device({"name": "Sofa", "type": "tasmota", "room": "Living room", "config": {"topic": "sofa"}})
    h.save_scene("Movie", [{"dev": "sofa", "on": True, "bri": 20}, {"dev": "ceiling", "on": False}])
    c = cm.Compute(tmp_path / "c.json")
    return h, m, c


def test_rules_control_lights(tmp_path):
    h, m, c = setup(tmp_path)
    a = asm.Assistant(h, None)
    r = a.ask("Turn on the desk lamp")
    assert r["by"] == "rules" and ("cmnd/desk/POWER", "ON") in m.sent
    m.sent.clear()
    a.ask("turn off the office lights")
    assert {t for t, _ in m.sent} == {"cmnd/desk/POWER", "cmnd/ceil/POWER"}
    m.sent.clear()
    a.ask("set the sofa to 30 percent")
    assert ("cmnd/sofa/Dimmer", "30") in m.sent
    m.sent.clear()
    a.ask("make the living room lights red")
    assert ("cmnd/sofa/Color", "#ff0000") in m.sent
    m.sent.clear()
    r = a.ask("everything off")
    assert len(m.sent) == 3 and r["actions"][0]["on"] is False


def test_scene_state_time(tmp_path):
    h, m, c = setup(tmp_path)
    a = asm.Assistant(h, None, now=lambda: 1_700_000_000)
    assert a.ask("activate the movie scene")["actions"] == [{"scene": "Movie"}]
    assert ("cmnd/sofa/Dimmer", "20") in m.sent and ("cmnd/ceil/POWER", "OFF") in m.sent
    m.values["stat/desk/POWER"] = "ON"
    assert a.ask("is the desk lamp on?")["reply"] == "Yes."
    assert "It is" in a.ask("what time is it")["reply"]
    assert a.ask("tell me a joke")["reply"].startswith("I only understand")


def test_features_are_off_by_default_and_llm_routing(tmp_path, monkeypatch):
    h, m, c = setup(tmp_path)
    ai = la.LocalAI(c, {"url": "http://127.0.0.1:11434", "model": "qwen"})
    a = asm.Assistant(h, ai)
    assert "Turn on the AI" in a.ask("why is the sky blue")["reply"]  # feature off: no model call at all
    c.set_feature("assistant", on=True, where="server")
    calls = []

    def fake(node, path, body=None, timeout=5):
        calls.append((node["url"], body["model"]))
        return {"choices": [{"message": {"content": " Because of Rayleigh scattering. "}}]}
    monkeypatch.setattr(c, "_req", fake)
    r = a.ask("why is the sky blue")
    assert r["reply"] == "Because of Rayleigh scattering." and r["by"] == "this server" and calls == [("http://127.0.0.1:11434", "qwen")]
    # auto: the PC first, then the server
    c.save({"name": "pc", "url": "http://10.0.0.2:11434", "model": "qwen3-27b"})
    c.set_feature("assistant", where="auto")
    monkeypatch.setattr(c, "status", lambda k, timeout=3: {"up": True, "models": []})
    assert a.ask("why is the sky blue")["by"] == "pc" and calls[-1] == ("http://10.0.0.2:11434", "qwen3-27b")
    monkeypatch.setattr(c, "status", lambda k, timeout=3: {"up": False, "models": []})
    assert a.ask("why is the sky blue")["by"] == "this server"


def test_unavailable_when_nothing_reachable(tmp_path):
    h, m, c = setup(tmp_path)
    c.set_feature("ai_chat", on=True)
    ai = la.LocalAI(c, {})
    with pytest.raises(la.Unavailable):
        ai.chat("ai_chat", [{"role": "user", "content": "hi"}])
    with pytest.raises(la.Disabled):
        ai.chat("tagging", [])
    r = asm.Assistant(h, ai).ask("what is 2+2")
    assert "Turn on" in r["reply"] or "not reachable" in r["reply"] or "only understand" in r["reply"]


def test_stt_command_fallback_and_multipart(tmp_path):
    h, m, c = setup(tmp_path)
    ai = la.LocalAI(c, {})
    with pytest.raises(la.Disabled):
        stt.transcribe(ai, b"x" * 2000, {})
    c.set_feature("stt", on=True)
    with pytest.raises(la.Unavailable):
        stt.transcribe(ai, b"x" * 2000, {})
    out = stt.transcribe(ai, b"x" * 2000, {"command": "python3 -c \"print('hello   world')\" {wav}"})
    assert out == {"text": "hello world", "where": "this server"}
    body, ctype = stt.multipart({"model": "m"}, "file", "a.wav", b"DATA")
    assert b'name="model"' in body and b"DATA" in body and ctype.startswith("multipart/form-data; boundary=")
