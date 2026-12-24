"""compute.py: the machine list, picking a node, waking, and talking to an OpenAI-compatible server (no real network)."""
import pytest

import compute as cm


def make(tmp_path):
    return cm.Compute(tmp_path / "c.json")


def test_save_validates_and_masks_key(tmp_path):
    c = make(tmp_path)
    n = c.save({"name": "Gaming PC", "url": "http://192.168.1.50:11434/", "api_key": "sek", "mac": "AA-BB-CC-DD-EE-FF"})
    assert n["id"] == "gaming-pc" and n["url"] == "http://192.168.1.50:11434" and n["mac"] == "aa:bb:cc:dd:ee:ff" and n["api_key"] == cm.MASK
    c.save({"name": "Gaming PC", "url": "http://192.168.1.50:11434", "api_key": cm.MASK})  # masked value keeps the stored key
    assert c.state["nodes"]["gaming-pc"]["api_key"] == "sek"
    for bad in ({"name": "", "url": "http://x"}, {"name": "a", "url": "ftp://x"}, {"name": "a", "url": "http://x", "mac": "nope"}):
        with pytest.raises(ValueError):
            c.save(bad)
    assert cm.Compute(tmp_path / "c.json").state["nodes"]["gaming-pc"]["name"] == "Gaming PC"  # persisted
    assert c.remove("gaming-pc") and not c.remove("gaming-pc")


def test_pick_skips_disabled_and_wakes(tmp_path, monkeypatch):
    c = make(tmp_path)
    c.save({"name": "big", "url": "http://10.0.0.2:1", "mac": "aa:bb:cc:dd:ee:ff"})
    c.save({"name": "off", "url": "http://10.0.0.3:1", "enabled": False})
    up = {"big": False}
    monkeypatch.setattr(c, "status", lambda k, timeout=3: {"up": up.get(k, False), "models": []})
    sent = []
    monkeypatch.setattr(cm, "send_magic", lambda mac, bc: sent.append(mac) or True)
    assert c.pick("heavy") is None and not sent  # no waiting asked: no wake
    ticks = []
    def nap(_):
        ticks.append(1)
        up["big"] = True
    assert c.pick("heavy", wait=30, sleep=nap) == "big" and sent == ["aa:bb:cc:dd:ee:ff"] and ticks
    c.set_auto_wake(False)
    up["big"] = False
    sent.clear()
    assert c.pick("heavy", wait=30, sleep=nap) is None and not sent  # auto-wake off


def test_chat_and_status_use_openai_paths(tmp_path, monkeypatch):
    c = make(tmp_path)
    c.save({"name": "big", "url": "http://10.0.0.2:1", "model": "qwen"})
    seen = []
    def fake(node, path, body=None, timeout=5):
        seen.append((path, body))
        return {"data": [{"id": "qwen"}]} if path == "/v1/models" else {"choices": [{"message": {"content": "hi"}}]}
    monkeypatch.setattr(c, "_req", fake)
    assert c.status("big")["models"] == ["qwen"]
    assert c.chat("big", [{"role": "user", "content": "yo"}]) == "hi"
    assert seen[1][1]["model"] == "qwen" and seen[1][1]["stream"] is False


def test_magic_packet_shape(monkeypatch):
    got = []
    class S:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def setsockopt(self, *a): pass
        def sendto(self, data, addr): got.append((data, addr))
    monkeypatch.setattr(cm.socket, "socket", lambda *a: S())
    assert cm.send_magic("aa:bb:cc:dd:ee:ff")
    data, addr = got[0]
    assert len(data) == 102 and data[:6] == b"\xff" * 6 and addr[1] == 9
