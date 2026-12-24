"""The T-Dongle USB key (2026-11-22): set-up route against a fake dongle, then a real sealed request through the
gate (/x) with the key the dongle was given - exactly what the dongle firmware sends (z:0, no compression).

Run with the agent's venv python: python test_dongle_usbkey.py
Pytest runs the same script in a subprocess so the temporary agent config cannot leak into other tests.
"""
from __future__ import annotations

import subprocess
import sys


def test_dongle_usbkey_script() -> None:
    """TEST-01: keep the standalone script, but make pytest collection side-effect free."""
    subprocess.run([sys.executable, __file__], check=True, timeout=120)


def main() -> None:
    import json
    import os
    import tempfile
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from pathlib import Path

    TMP = Path(tempfile.mkdtemp())
    (TMP / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\nweb_password = "test-web-pass-1"\n')
    os.environ["HOMELAB_AGENT_CONFIG"] = str(TMP / "config.toml")
    os.environ["HOMELAB_ACCESS"] = str(TMP / "access.json")
    os.environ["HOMELAB_SECURITY"] = str(TMP / "security.json")
    os.environ["HOMELAB_PROFILES"] = str(TMP / "profiles.json")
    os.environ["HOMELAB_CLOUD"] = str(TMP / "cloud")

    import server_app as agent  # noqa: PLC0415
    agent.load_routes()
    import routes_dongle as rd  # noqa: PLC0415
    from fastapi.testclient import TestClient  # noqa: PLC0415
    from secure import Channel  # noqa: PLC0415

    c = TestClient(agent.app)
    g = TestClient(agent.secure_app)
    H = {"authorization": "Bearer testtoken"}
    DONGLE = {"product": "homelab-dongle", "fw": "1.2.0", "away": False}
    GOT: dict[str, object] = {"puts": []}

    class Fake(BaseHTTPRequestHandler):
        def log_message(self, *a):  # noqa: ANN002
            pass

        def _ok(self, body: dict) -> None:
            b = json.dumps(body).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

        def do_GET(self) -> None:  # noqa: N802
            self._ok(DONGLE)

        def do_POST(self) -> None:  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path.startswith("/api/usbkey"):
                GOT["usbkey"] = json.loads(body)
            elif self.path.startswith("/api/put"):
                GOT["puts"].append(self.path)
            self._ok({"ok": True})

    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    rd._state.clear(); rd._state["ip"] = f"127.0.0.1:{srv.server_port}"
    rd.STATE = TMP / "dongle.json"; rd.KEY = TMP / "dongle-key.txt"

    def check(cond: bool, msg: str) -> None:
        if not cond:
            raise SystemExit(f"FAIL: {msg}")
        print(f"  ok  {msg}")

    check(c.post("/v1/dongle/usbkey", headers=H, json={"pin": "12"}).status_code == 400, "refuses a short PIN")
    DONGLE["fw"] = "1.1.0"
    check(c.post("/v1/dongle/usbkey", headers=H, json={"pin": "4821"}).status_code == 409, "asks for firmware 1.2.0 first")
    DONGLE["fw"] = "1.2.0"; DONGLE["away"] = True
    check(c.post("/v1/dongle/usbkey", headers=H, json={"pin": "4821"}).status_code == 409, "no key while the dongle is away")
    DONGLE["away"] = False
    r = c.post("/v1/dongle/usbkey", headers=H, json={"pin": "4821"})
    check(r.status_code == 200, "sets up the USB key")
    tok = GOT["usbkey"]["token"]
    check(GOT["usbkey"]["pin"] == "4821" and len(tok) > 30, "the dongle got a device key and the PIN")
    check(rd.USBKEY_DEVICE in agent.device_keys.state and agent.device_keys.state[rd.USBKEY_DEVICE]["kind"] == "phone", "the server knows the key as a device")
    puts = GOT["puts"]
    check(any(p.endswith("/www/app/app.html") for p in puts) and any("/www/app/lib/" in p for p in puts), "the web app and its libraries were copied")
    check(not any("key.html" in p for p in puts), "the key page itself is not copied")

    # what the firmware sends: 0x00 | {"m","p","t","z":0} \n body, sealed with the device key
    ch = Channel(tok)
    nonce = os.urandom(12)
    plain = b"\x00" + json.dumps({"m": "GET", "p": "/v1/dongle/usbkey/caps", "t": int(time.time() * 1000), "z": 0}).encode() + b"\n"
    blob = bytes([1]) + nonce + ch.aead.encrypt(nonce, plain, b"req")
    resp = g.post("/x", content=blob, headers={"content-type": "application/octet-stream"})
    check(resp.status_code == 200, "the gate accepts the dongle's sealed request")
    s, ct, body = ch.open_response(nonce, resp.content)
    raw = ch.aead.decrypt(resp.content[1:13], resp.content[13:], b"resp" + nonce)
    check(raw[0] == 0, "the answer is not compressed (the dongle can't inflate)")
    check(s == 200 and json.loads(body)["name"] == "TestServer", "caps come back through the USB key path")

    r = c.post("/v1/dongle/usbkey/remove", headers=H)
    check(r.status_code == 200 and rd.USBKEY_DEVICE not in agent.device_keys.state, "switching off forgets the key")
    check(GOT["usbkey"] == {"token": ""}, "and tells the dongle to erase it")
    nonce = os.urandom(12)
    blob = bytes([1]) + nonce + ch.aead.encrypt(nonce, plain, b"req")
    check(g.post("/x", content=blob).status_code == 401, "a removed key is refused")

    # the start page and its worker
    gs = TestClient(agent.secure_app, base_url="https://testserver")
    k = gs.get("/ui/key")
    check(k.status_code == 200 and b"Homelab USB key" in k.content and b"nonce=" in k.content, "/ui/key serves the start page with its script nonce")
    sw = gs.get("/ui/key/sw.js")
    check(sw.status_code == 200 and sw.headers.get("service-worker-allowed") == "/ui/", "the worker may control /ui/")
    print("dongle usb key tests passed")


if __name__ == "__main__":
    main()
