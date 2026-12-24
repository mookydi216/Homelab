"""Home Assistant module (F5) against a small stand-in for Home Assistant's REST API.
Run: python test_homeassistant.py"""
from __future__ import annotations

import http.server
import json
import threading

import homeassistant as ha

TOKEN = "ha-long-lived-token"


class FakeHA:
    """GET /api/states and POST /api/services/<domain>/<service>, with the bearer token checked."""

    def __init__(self) -> None:
        self.entities = {
            "light.kitchen": {"state": "off", "attributes": {"friendly_name": "Kitchen light"}},
            "switch.heater": {"state": "on", "attributes": {"friendly_name": "Heater"}},
            "sensor.outside": {"state": "12.5", "attributes": {"friendly_name": "Outside", "unit_of_measurement": "°C"}},
            "scene.movie": {"state": "scening", "attributes": {"friendly_name": "Movie night"}},
            "cover.garage": {"state": "closed", "attributes": {"friendly_name": "Garage door"}},
            "automation.secret": {"state": "on", "attributes": {}},
        }
        self.calls: list[tuple[str, str, str]] = []
        self.bodies: list[dict] = []
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):  # noqa: ANN002
                pass

            def _ok(self) -> bool:
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    self.send_response(401); self.end_headers()
                    return False
                return True

            def _json(self, obj) -> None:  # noqa: ANN001
                body = json.dumps(obj).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                if self._ok() and self.path == "/api/states":
                    self._json([{"entity_id": k, **v} for k, v in fake.entities.items()])
                elif self.path.startswith("/api/states/") and self.path[12:] in fake.entities:
                    self._json({"entity_id": self.path[12:], **fake.entities[self.path[12:]]})

            def do_POST(self) -> None:  # noqa: N802
                if not self._ok():
                    return
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                domain, service = self.path.split("/")[-2:]
                eid = body["entity_id"]
                fake.calls.append((domain, service, eid))
                fake.bodies.append(body)
                e = fake.entities[eid]
                if service == "toggle":
                    e["state"] = "off" if e["state"] == "on" else "on"
                elif service in ("turn_on", "open_cover"):
                    e["state"] = "open" if domain == "cover" else "on"
                elif service in ("turn_off", "close_cover"):
                    e["state"] = "closed" if domain == "cover" else "off"
                self._json([])

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self) -> None:
        self.server.shutdown()


def test_pick_tile_and_act() -> None:
    fake = FakeHA()
    try:
        cfg = {"url": fake.url, "token": TOKEN, "entities": ["sensor.outside", "light.kitchen", "scene.movie",
                                                              "cover.garage", "light.gone"]}
        everything = ha.pickable(ha.states(cfg))
        ids = [e["id"] for e in everything]
        assert "automation.secret" not in ids and ids[0].startswith("cover.") and "sensor.outside" in ids, ids
        tile = ha.tile_entities(cfg, ha.states(cfg))
        assert [e["id"] for e in tile] == cfg["entities"]  # the chosen order
        assert tile[0] == {"id": "sensor.outside", "name": "Outside", "state": "12.5", "unit": "°C", "can": ""}
        assert tile[1]["can"] == "toggle" and tile[2]["can"] == "run" and tile[4]["state"] == "unavailable"
        after = ha.act(cfg, "light.kitchen", "toggle")
        assert fake.calls[-1] == ("light", "toggle", "light.kitchen") and after[1]["state"] == "on"
        ha.act(cfg, "scene.movie", "run")
        assert fake.calls[-1] == ("scene", "turn_on", "scene.movie")
        ha.act(cfg, "cover.garage", "toggle")  # closed -> open
        assert fake.calls[-1] == ("cover", "open_cover", "cover.garage")
        for entity, op, status in (("switch.heater", "toggle", 404),   # not on the tile
                                   ("automation.secret", "toggle", 404),
                                   ("sensor.outside", "toggle", 400),  # a sensor can't be switched
                                   ("scene.movie", "off", 400)):
            try:
                ha.act(cfg, entity, op)
                raise AssertionError(entity)
            except ha.HAError as e:
                assert e.status == status, (entity, e.status)
        try:
            ha.states({**cfg, "token": "wrong"})
            raise AssertionError("bad token")
        except ha.HAError as e:
            assert "token" in str(e)
    finally:
        fake.close()
    for bad in ({"url": "", "token": TOKEN}, {"url": "ftp://x", "token": TOKEN}, {"url": "http://127.0.0.1:9", "token": ""}):
        try:
            ha.states(bad)
            raise AssertionError(bad)
        except ha.HAError as e:
            assert e.status == 400
    try:
        ha.states({"url": "http://127.0.0.1:9", "token": "t"})  # nothing listens there
        raise AssertionError("down")
    except ha.HAError as e:
        assert e.status == 504


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(tests)}/{len(tests)} Home Assistant tests passed")
