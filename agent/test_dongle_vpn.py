"""Dongle tunnel routes (2026-11-22) against a fake dongle (firmware 1.1.0 API) on localhost.
Run with the agent's venv python: python test_dongle_vpn.py"""
from __future__ import annotations

import base64
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
(TMP / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n')
os.environ["HOMELAB_AGENT_CONFIG"] = str(TMP / "config.toml")
os.environ["HOMELAB_ACCESS"] = str(TMP / "access.json")
os.environ["HOMELAB_SECURITY"] = str(TMP / "security.json")
os.environ["HOMELAB_PROFILES"] = str(TMP / "profiles.json")
os.environ["HOMELAB_CLOUD"] = str(TMP / "cloud")

import server_app as agent  # noqa: E402
agent.load_routes()
import routes_dongle as rd  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(agent.app)
H = {"authorization": "Bearer testtoken"}
DONGLE = {"product": "homelab-dongle", "fw": "1.1.0", "away": False, "wg_on": False, "wg_up": False, "net": "Home",
          "nets": ["", "", ""], "wg_host": ""}
GOT: list[dict] = []


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):  # noqa: ANN002
        pass

    def _ok(self, body: dict) -> None:
        b = json.dumps(body).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self) -> None:  # noqa: N802
        self._ok(DONGLE)

    def do_POST(self) -> None:  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        assert self.headers.get("X-Dongle-Token"), "dongle key missing"
        GOT.append(body)
        if "wg_on" in body: DONGLE["wg_on"] = bool(body["wg_on"])
        if "wg_host" in body: DONGLE["wg_host"] = body["wg_host"]
        for i in range(3):
            if f"ns{i}" in body: DONGLE["nets"][i] = body[f"ns{i}"]
        self._ok({"ok": True})


srv = HTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()
rd._state.clear(); rd._state["ip"] = f"127.0.0.1:{srv.server_port}"
rd.STATE = TMP / "dongle.json"; rd.KEY = TMP / "dongle-key.txt"
rd.SERVER_PUB = TMP / "dongle-wg-server.pub"; rd.PEER_PUB = TMP / "dongle-wg-peer.pub"
rd._public_ip = lambda: "203.0.113.7"


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemExit(f"FAIL: {msg}")
    print(f"  ok  {msg}")


v = c.get("/v1/dongle/vpn", headers=H).json()
check(v["server_ready"] is False and "setup.sh" in v["line"], "says the server setup script has to run first")
check(c.post("/v1/dongle/vpn", headers=H, json={"on": True}).status_code == 409, "refuses before the server is set up")

rd.SERVER_PUB.write_text(base64.b64encode(b"S" * 32).decode() + "\n")
rd._server_ready = lambda: True
r = c.post("/v1/dongle/vpn", headers=H, json={"on": True})
check(r.status_code == 200, "turns the tunnel on")
sent = GOT[-1]
check(sent["wg_on"] == 1 and sent["wg_host"] == "203.0.113.7" and sent["wg_port"] == 51820, "sends on, home address, port")
check(len(base64.b64decode(sent["wg_key"])) == 32 and sent["wg_peer"].startswith("U1NT"), "sends the dongle a private key and the server's public key")
pub = rd.PEER_PUB.read_text().strip()
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives import serialization as ser  # noqa: E402
derived = X25519PrivateKey.from_private_bytes(base64.b64decode(sent["wg_key"])).public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)
check(base64.b64decode(pub) == derived, "the peer file holds the matching public key")
check(sent["wg_key"] not in json.dumps(rd._state) and sent["wg_key"] not in rd.PEER_PUB.read_text(), "the private key is not kept on the server")

GOT.clear()
c.post("/v1/dongle/vpn", headers=H, json={"on": True})
check("wg_key" not in GOT[-1], "a second 'on' does not make a new key")
DONGLE["away"] = True
check(c.post("/v1/dongle/vpn", headers=H, json={"on": True, "new_key": True}).status_code == 409, "no new key while the dongle is away")
DONGLE["away"] = False
check(c.post("/v1/dongle/vpn", headers=H, json={"host": "bad host;rm"}).status_code == 400, "rejects a bad home address")
c.post("/v1/dongle/vpn", headers=H, json={"on": True, "host": "home.example.com"})
check(GOT[-1]["wg_host"] == "home.example.com", "a home name you set is used")

r = c.post("/v1/dongle/networks", headers=H, json={"ssid": "Hotel", "pass": "secret123"})
check(r.status_code == 200 and GOT[-1] == {"ns0": "Hotel", "np0": "secret123"}, "adds an away network in the first slot")
c.post("/v1/dongle/networks", headers=H, json={"ssid": "Phone", "pass": "x"})
check(GOT[-1].get("ns1") == "Phone", "second network in slot 1")
check(c.post("/v1/dongle/networks", headers=H, json={"ssid": 'a"b'}).status_code == 400, "refuses quotes")
c.post("/v1/dongle/networks/0/remove", headers=H)
check(GOT[-1] == {"ns0": "", "np0": ""}, "removes a network")
v = c.get("/v1/dongle/vpn", headers=H).json()
check([n["ssid"] for n in v["networks"]] == ["Phone"], "lists the away networks")
DONGLE["fw"] = "1.0.0"
check(c.post("/v1/dongle/networks", headers=H, json={"ssid": "X"}).status_code == 409, "older firmware: asks for an update first")
print("dongle vpn tests passed")
