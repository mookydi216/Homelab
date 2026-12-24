import json

import pytest

import home as hm


class FakeMqtt:
    connected = True

    def __init__(self):
        self.sent, self.values = [], {}

    def publish(self, topic, payload="", retain=False):
        self.sent.append((topic, payload, retain))

    def get(self, filt):
        import mqtt_client as mq
        return {t: v for t, v in self.values.items() if mq.topic_match(filt, t)}


def make(tmp_path):
    m, calls = FakeMqtt(), []

    def http(method, url, body=None, headers=None):
        calls.append((method, url, body))
        if url.endswith("/json/state") and method == "GET":
            return {"on": True, "bri": 128, "seg": [{"col": [[255, 0, 0]]}]}
        return {}
    h = hm.Home(tmp_path / "h.json", lambda: m, http)
    h.save_device({"name": "Desk lamp", "type": "tasmota", "room": "Office", "config": {"topic": "desk"}})
    h.save_device({"name": "Ceiling", "type": "zigbee2mqtt", "room": "Office", "config": {"name": "office_ceiling"}})
    h.save_device({"name": "Strip", "type": "wled", "room": "Living room", "config": {"url": "http://wled.lan"}})
    return h, m, calls


def test_validation(tmp_path):
    h, *_ = make(tmp_path)
    for bad in ({"name": "", "type": "wled"}, {"name": "x", "type": "nope"}, {"name": "x", "type": "hue", "config": {"url": "u"}}):
        with pytest.raises(ValueError):
            h.save_device(bad)


def test_tasmota_and_z2m_commands(tmp_path):
    h, m, _ = make(tmp_path)
    h.set("desk-lamp", bri=40, color="warm")
    assert m.sent == [("cmnd/desk/Dimmer", "40", False), ("cmnd/desk/Color", "#ffb060", False), ("cmnd/desk/POWER", "ON", False)]
    m.sent.clear()
    h.set("ceiling", on=True, bri=50, color="#00ff00")
    t, p, _ = m.sent[0]
    assert t == "zigbee2mqtt/office_ceiling/set" and json.loads(p) == {"state": "ON", "brightness": 127, "color": {"hex": "#00ff00"}}
    m.sent.clear()
    h.set("ceiling", bri=0)
    assert json.loads(m.sent[0][1]) == {"state": "OFF"}
    with pytest.raises(ValueError):
        h.set("ceiling", color="banana")


def test_wled_http_and_state(tmp_path):
    h, m, calls = make(tmp_path)
    h.set("strip", on=True, bri=100, color="#ff0000")
    assert calls[-1] == ("POST", "http://wled.lan/json/state", {"on": True, "bri": 255, "seg": [{"col": [[255, 0, 0]]}]})
    assert h.device_state("strip") == {"on": True, "bri": 50, "color": "#ff0000"}
    m.values["stat/desk/POWER"] = "ON"
    m.values["zigbee2mqtt/office_ceiling"] = json.dumps({"state": "OFF", "brightness": 254})
    assert h.device_state("desk-lamp")["on"] is True and h.device_state("ceiling") == {"on": False, "bri": 100, "color": None}
    assert "stat/desk/#" in h.subscriptions() and "zigbee2mqtt/office_ceiling" in h.subscriptions()


def test_wifi_bulbs_show_their_state_and_one_dead_bulb_does_not_stop_the_room(tmp_path, monkeypatch):
    h, _, _ = make(tmp_path)
    h.save_device({"name": "Bulb", "type": "wiz", "room": "Hall", "config": {"ip": "10.0.0.1"}})
    h.save_device({"name": "Dead", "type": "wiz", "room": "Hall", "config": {"ip": "10.0.0.2"}})
    h.save_device({"name": "Late", "type": "wiz", "room": "Hall", "config": {"ip": "10.0.0.3"}})
    asked = []

    def wiz(ip, msg, timeout=2.0):
        asked.append((ip, msg["method"]))
        if ip == "10.0.0.2":
            raise OSError("no answer")
        return {"result": {"state": True, "dimming": 40}}
    monkeypatch.setattr(hm, "wiz_call", wiz)
    st = {d["id"]: d["state"] for d in h.list()["devices"]}
    assert st["bulb"] == {"on": True, "bri": 40, "color": None} and st["dead"]["on"] is None
    h.list()
    assert asked.count(("10.0.0.2", "getPilot")) == 1
    h.capture_scene("now")
    assert {i["dev"] for i in h.state["scenes"]["now"]["items"]} >= {"bulb", "late"}
    assert h.set_room("Hall", on=False) == 2 and ("10.0.0.3", "setPilot") in asked
    with pytest.raises(OSError):
        h.set("dead", on=True)


def test_rooms_scenes(tmp_path):
    h, m, calls = make(tmp_path)
    assert h.set_room("Office", on=False) == 2 and len(m.sent) == 2
    h.save_scene("Movie", [{"dev": "strip", "on": True, "bri": 10, "color": "#0000ff"}, {"dev": "desk-lamp", "on": False}, {"dev": "ghost", "on": True}])
    m.sent.clear()
    assert h.apply_scene("Movie") == 2
    assert ("cmnd/desk/POWER", "OFF", False) in m.sent and calls[-1][2]["bri"] == 26
    h.remove_device("strip")
    assert [i["dev"] for i in h.state["scenes"]["Movie"]["items"]] == ["desk-lamp"]
    assert h.list()["rooms"] == ["Office"]


def test_resolve_phrases(tmp_path):
    h, *_ = make(tmp_path)
    assert h.resolve("the desk lamp") == ("device", ["desk-lamp"])
    kind, ids = h.resolve("the office lights")
    assert kind == "room" and sorted(ids) == ["ceiling", "desk-lamp"]
    assert h.resolve("living room")[1] == ["strip"]
    assert h.resolve("the moon")[0] == ""


def test_home_assistant_lights_use_the_module(tmp_path):
    """An "ha" light names a Home Assistant module; its address and token come from there, not from the light."""
    from test_homeassistant import TOKEN, FakeHA
    fake = FakeHA()
    try:
        fake.entities["light.kitchen"]["attributes"].update(brightness=128, rgb_color=[255, 0, 0])
        mods = {"home": {"url": fake.url, "token": TOKEN}}
        h = hm.Home(tmp_path / "h.json", lambda: None, lambda *a, **k: {}, ha_module=mods.get)
        with pytest.raises(ValueError):  # the old form (own url + token) is not accepted any more
            h.save_device({"name": "K", "type": "ha", "config": {"url": fake.url, "token": TOKEN, "entity": "light.kitchen"}})
        h.save_device({"name": "Kitchen", "type": "ha", "room": "Kitchen", "config": {"module": "home", "entity": "light.kitchen"}})
        h.save_device({"name": "Heater", "type": "ha", "config": {"module": "home", "entity": "switch.heater"}})
        assert "token" not in json.dumps(h.public()) and TOKEN not in (tmp_path / "h.json").read_text()
        st = h.device_state("kitchen")
        assert st == {"on": False, "bri": 50, "color": "#ff0000"}
        h.set("kitchen", on=True, bri=40, color="#00ff00")
        assert fake.calls[-1] == ("light", "turn_on", "light.kitchen")
        assert fake.bodies[-1] == {"entity_id": "light.kitchen", "brightness_pct": 40, "rgb_color": [0, 255, 0]}
        h.set("heater", on=True, bri=40)  # a switch takes no brightness
        assert fake.calls[-1] == ("switch", "turn_on", "switch.heater") and fake.bodies[-1] == {"entity_id": "switch.heater"}
        mods.clear()  # the module was removed: the light says so instead of failing silently
        with pytest.raises(ValueError, match="gone"):
            h.set("kitchen", on=False)
    finally:
        fake.close()
