"""Tests for the Home Assistant bridge (routes_hass.py) with a fake REST API - run: python test_hass.py"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
(TMP / "config.toml").write_text('name = "T"\ntoken = "tok"\n')
os.environ.update(HOMELAB_AGENT_CONFIG=str(TMP / "config.toml"), HOMELAB_ACCESS=str(TMP / "a.json"), HOMELAB_SECURITY=str(TMP / "s.json"),
                  HOMELAB_PROFILES=str(TMP / "p.json"), HOMELAB_CLOUD=str(TMP / "cloud"), HOMELAB_FILES_INDEX="0")

import homeassistant as ha  # noqa: E402
import server_app as agent  # noqa: E402

agent.load_routes()
import routes_hass  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from smart import integrations  # noqa: E402

STATES = [{"entity_id": "light.kitchen", "state": "on", "attributes": {"friendly_name": "Kitchen", "brightness": 128, "rgb_color": [255, 0, 0]}},
          {"entity_id": "switch.fan", "state": "off", "attributes": {"friendly_name": "Fan"}},
          {"entity_id": "scene.movie", "state": "scening", "attributes": {"friendly_name": "Movie night"}},
          {"entity_id": "sensor.temp", "state": "21.5", "attributes": {"friendly_name": "Temperature", "unit_of_measurement": "°C"}},
          {"entity_id": "automation.x", "state": "on", "attributes": {}}]
CALLS: list = []


def fake(base, token, path, body=None, timeout=8):
    CALLS.append((path, body))
    if path == "/api/states":
        return STATES
    if path.startswith("/api/states/"):
        return next(s for s in STATES if s["entity_id"] == path.rsplit("/", 1)[1])
    return []


ha._request = fake
c = TestClient(agent.app)
H = {"authorization": "Bearer tok"}


def test_not_configured_keeps_old_behaviour():
    integrations.remove("hass")
    assert c.get("/v1/home/entities", headers=H).json() == {"configured": False, "entities": []}
    home = c.get("/v1/home", headers=H).json()
    assert "ha_scenes" not in home
    assert c.post("/v1/home/call", headers=H, json={"domain": "light", "service": "turn_on", "entity_id": "light.kitchen"}).status_code == 409


def test_entities_and_calls():
    integrations.save("hass", {"url": "http://127.0.0.1:8123", "token": "t"})
    e = c.get("/v1/home/entities", headers=H).json()["entities"]
    k = next(x for x in e if x["id"] == "light.kitchen")
    assert k["on"] and k["brightness_pct"] == 50 and k["color"] == "#ff0000" and k["can"] == "toggle" and "automation.x" not in [x["id"] for x in e]
    home = c.get("/v1/home", headers=H).json()
    assert {"id": "scene.movie", "name": "Movie night"} in home["ha_scenes"] and any(d["id"] == "ha:light.kitchen" for d in home["devices"])
    r = c.post("/v1/home/call", headers=H, json={"domain": "light", "service": "turn_on", "entity_id": "light.kitchen", "data": {"brightness_pct": 30}})
    assert r.json()["ok"] and ("/api/services/light/turn_on", {"brightness_pct": 30, "entity_id": "light.kitchen"}) in CALLS
    c.post("/v1/home/ha/scene.movie/run", headers=H)
    assert CALLS[-2][0] == "/api/services/scene/turn_on"
    c.post("/v1/home/ha:switch.fan/set", headers=H, json={"on": True})
    assert ("/api/services/switch/turn_on", {"entity_id": "switch.fan"}) in CALLS
    c.post("/v1/home/ha:light.kitchen/set", headers=H, json={"bri": 70})
    assert ("/api/services/light/turn_on", {"brightness_pct": 70, "entity_id": "light.kitchen"}) in CALLS
    assert c.post("/v1/home/call", headers=H, json={"domain": "../x", "service": "y"}).status_code == 400
    assert c.post("/v1/home/ha/automation.x/on", headers=H).status_code == 400


def test_manager_only_domains():
    agent.security.enroll_device("mgr", "Phone")
    other = {**H, "x-device-id": "someone", "x-device-kind": "phone"}
    assert c.post("/v1/home/call", headers=other, json={"domain": "homeassistant", "service": "restart"}).status_code == 403
    assert c.post("/v1/home/call", headers=other, json={"domain": "light", "service": "turn_off", "entity_id": "light.kitchen"}).status_code == 200
    assert c.post("/v1/home/call", headers={**H, "x-device-id": "mgr", "x-device-kind": "phone"},
                  json={"domain": "homeassistant", "service": "update_entity", "entity_id": "sensor.temp"}).status_code == 200


if __name__ == "__main__":
    fns = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} Home Assistant tests passed")
