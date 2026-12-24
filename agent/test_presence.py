"""Tests for Home & away (presence.py, routes_presence.py) - run: python test_presence.py"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
(TMP / "config.toml").write_text('name = "T"\ntoken = "tok"\n')
os.environ.update(HOMELAB_AGENT_CONFIG=str(TMP / "config.toml"), HOMELAB_ACCESS=str(TMP / "a.json"), HOMELAB_SECURITY=str(TMP / "s.json"),
                  HOMELAB_PROFILES=str(TMP / "p.json"), HOMELAB_CLOUD=str(TMP / "cloud"), HOMELAB_FILES_INDEX="0")

import presence as pm  # noqa: E402

HOME = (38.7223, -9.1393)  # Lisbon
FAR = (38.7400, -9.1393)   # ~2 km north
EDGE = (38.72375, -9.1393)  # ~160 m: inside the hysteresis band of a 150 m radius


def fresh() -> pm.Presence:
    p = pm.Presence(Path(tempfile.mkdtemp()) / "presence.json")
    p.set_home(*HOME, now=0)
    return p


def at(lat_lon, acc=30.0):
    return {"lat": lat_lon[0], "lon": lat_lon[1], "acc": acc}


def test_votes():
    p = fresh()
    assert p.home["radius_m"] == 150
    assert p.vote(at(HOME))[0] == "home"
    assert p.vote(at(FAR))[0] == "away"
    assert p.vote(at(EDGE))[0] is None                       # hysteresis band
    assert p.vote(at(FAR, acc=5000))[0] is None               # too rough
    assert p.vote({"lan": True})[0] == "home"
    p.set_home(add_ssid='"HomeNet"')
    assert p.home["ssids"] == ["HomeNet"]
    assert p.vote({**at(FAR), "ssid": '"HomeNet"'})[0] == "home"
    assert p.vote({})[0] is None


def test_two_readings_and_first_state_runs_no_rules():
    p = fresh()
    r = p.report("ph", at(HOME), "Pixel", now=1000)
    assert r["state"] == "unknown" and r["recheck_s"] == pm.RECHECK_S and r["event"] == ""
    r = p.report("ph", at(HOME), now=1005)                    # too soon after the first: still one reading
    assert r["state"] == "unknown"
    r = p.report("ph", at(HOME), now=1040)
    assert r["state"] == "home" and r["event"] == "learned" and r["recheck_s"] == 0


def test_leave_and_arrive_debounced_without_flapping():
    p = fresh()
    p.report("ph", at(HOME), now=0)
    p.report("ph", at(HOME), now=60)
    r = p.report("ph", at(FAR), now=1000)
    assert r["state"] == "home" and r["recheck_s"] > 0         # one away reading is not enough
    r = p.report("ph", at(HOME), now=1060)                     # back: the pending change is dropped
    r = p.report("ph", at(FAR), now=1120)
    assert r["state"] == "home"
    r = p.report("ph", at(FAR), now=1200)
    assert r["state"] == "away" and r["event"] == "leave" and r["device_event"] == "away"
    # straight back: two home readings, but not before DWELL_S has passed
    p.report("ph", at(HOME), now=1230)
    r = p.report("ph", at(HOME), now=1260)
    assert r["state"] == "away" and r["recheck_s"] > 0
    r = p.report("ph", {"lan": True}, now=1200 + pm.DWELL_S + 1)
    assert r["state"] == "home" and r["event"] == "arrive" and r["device_event"] == "home"
    # edge readings never change anything
    for t in range(0, 600, 60):
        assert p.report("ph", at(EDGE), now=2000 + t)["state"] == "home"
    kinds = [h["kind"] for h in p.view(now=3000)["history"]]
    assert kinds[:3] == ["arrive", "leave", "learned"]


def test_two_phones_any_home_is_home():
    p = fresh()
    for t in (0, 60):
        p.report("a", at(HOME), now=t)
        p.report("b", at(HOME), now=t)
    for t in (500, 560):
        r = p.report("a", at(FAR), now=t)
    assert r["state"] == "home"                                 # b is still home
    for t in (600, 660):
        r = p.report("b", at(FAR), now=t)
    assert r["event"] == "leave"


def test_rules_edit_and_persist():
    p = fresh()
    rules = {r["id"]: r for r in p.rules()}
    assert rules["arrive_lights"]["after_sunset"] and not rules["leave_arm"]["on"]
    p.update_rule("arrive_lights", {"entities": ["light.hall", "switch.nope"], "after_sunset": False})
    p.update_rule("leave_arm", {"on": True})
    q = pm.Presence(p.path)
    assert q.rule("arrive_lights")["entities"] == ["light.hall"] and q.rule("arrive_lights")["after_sunset"] is False
    assert q.rule("leave_arm")["on"] and q.home["lat"] == HOME[0]


def test_sun():
    import datetime as dt
    noon = dt.datetime(2026, 6, 21, 12, 30, tzinfo=dt.timezone.utc).timestamp()
    midnight = dt.datetime(2026, 6, 21, 0, 0, tzinfo=dt.timezone.utc).timestamp()
    assert not pm.is_dark(*HOME, noon) and pm.is_dark(*HOME, midnight)
    assert 70 < pm.sun_elevation(*HOME, noon) < 76   # Lisbon summer solstice: ~74.7°


# --------------------------------------------------------------------------- the routes, with fake HA / Ring

import server_app as agent  # noqa: E402

agent.load_routes()
import homeassistant as ha  # noqa: E402
import routes_presence as rp  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from smart import integrations  # noqa: E402

CALLS: list = []
STATES = [{"entity_id": "light.a", "state": "off", "attributes": {}}, {"entity_id": "light.b", "state": "off", "attributes": {}},
          {"entity_id": "sun.sun", "state": "below_horizon", "attributes": {}}]


def fake(base, token, path, body=None, timeout=8):
    CALLS.append((path, body))
    if path == "/api/states":
        return STATES
    if path.startswith("/api/states/"):
        return next(s for s in STATES if s["entity_id"] == path.rsplit("/", 1)[1])
    return []


class FakeCams:
    settings = {"motion_alerts": True}

    def update_settings(self, new):
        self.settings.update(new)
        return self.settings

    def recent(self, n=50, dev=""):
        return []


ha._request = fake
cams = FakeCams()
rp._ring = lambda: cams
c = TestClient(agent.app)
H = {"authorization": "Bearer tok", "x-device-id": "phone1", "x-device-kind": "phone"}


def test_routes_and_rules():
    rp.presence = pm.Presence(TMP / "presence-routes.json")
    integrations.save("hass", {"url": "http://127.0.0.1:8123", "token": "t"})
    r = c.post("/v1/presence/home", headers=H, json={"lat": HOME[0], "lon": HOME[1], "radius_m": 10})
    assert r.status_code == 200 and r.json()["radius_m"] == pm.MIN_RADIUS_M
    assert c.post("/v1/presence/home", headers=H, json={"lat": "x"}).status_code == 400
    v = c.get("/v1/presence", headers=H).json()
    assert v["state"] == "unknown" and v["hass"] and v["ring"] and len(v["rules"]) == len(pm.DEFAULT_RULES)
    assert c.post("/v1/presence/rules/nope", headers=H, json={"on": False}).status_code == 404
    rp.presence.update_rule("arrive_full_speed", {"on": False})
    out = rp.run_rules("arrive")
    by = {x["id"]: x for x in out}
    assert by["arrive_lights"]["ok"] and ("/api/services/light/turn_on", {"entity_id": ["light.a", "light.b"]}) in CALLS
    assert cams.settings["motion_alerts"] is False and "arrive_full_speed" not in by
    STATES[2]["state"] = "above_horizon"
    assert {x["id"]: x for x in rp.run_rules("arrive")}["arrive_lights"]["ok"] is None   # daylight: skipped
    rp.presence.update_rule("leave_arm", {"on": True})
    out = {x["id"]: x for x in rp.run_rules("leave")}
    assert out["leave_lights"]["ok"] and cams.settings["motion_alerts"] is True and rp.presence.armed["on"]
    assert out["leave_gaming_sleep"]["ok"] is None or out["leave_gaming_sleep"]["ok"] is True
    rp.run_rules("arrive")
    assert not rp.presence.armed["on"]                         # arriving disarms
    # a report from the phone over "the tunnel" (TestClient isn't on the LAN)
    r = c.post("/v1/presence/report", headers=H, json={"lat": HOME[0], "lon": HOME[1], "acc": 20}).json()
    assert r["device_state"] == "unknown" and r["recheck_s"] > 0 and r["sync_now"] is False
    hist = c.get("/v1/presence", headers=H).json()["history"]
    assert any(h["kind"] == "rule" and "Lights on" in h["text"] for h in hist)


if __name__ == "__main__":
    fns = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} home & away tests passed")
