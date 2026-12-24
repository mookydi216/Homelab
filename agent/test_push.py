"""The agent as its own UnifiedPush / ntfy server (F1). Run: python test_push.py
With the ntfy CLI on PATH (or NTFY=/path/to/ntfy) the stream is also checked against ntfy's own client."""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from push import Devices, PushServer, public_https
from secure import Gate

server = PushServer()
server.keepalive_s = 1
app = FastAPI()
gate = Gate(app, "push-test-token-0123456789", set(), lambda: "", push=server)

with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]
BASE = f"http://127.0.0.1:{PORT}/push"
uv = uvicorn.Server(uvicorn.Config(gate, host="127.0.0.1", port=PORT, log_level="warning"))
threading.Thread(target=uv.run, daemon=True).start()
for _ in range(100):
    try:
        urllib.request.urlopen(BASE + "/v1/health", timeout=1)
        break
    except OSError:
        time.sleep(0.05)


def get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_health_and_refusals() -> None:
    assert get(BASE + "/v1/health") == (200, '{"healthy": true}')
    req = urllib.request.Request(BASE + "/uptopic123", data=b"spam", method="POST")
    try:
        urllib.request.urlopen(req, timeout=5)
        raise AssertionError("publishing from outside must be refused")
    except urllib.error.HTTPError as e:
        assert e.code == 403
    assert get(BASE + "/bad%20topic%21/json")[0] == 404
    assert get(BASE + "/uptopic123/raw")[0] == 404


def test_stream_poll_and_since() -> None:
    lines: list[dict] = []

    def listen() -> None:
        with urllib.request.urlopen(BASE + "/upstream1/json", timeout=10) as r:
            for raw in r:
                lines.append(json.loads(raw))
                if lines[-1]["event"] == "message":
                    return

    t = threading.Thread(target=listen, daemon=True)
    t.start()
    for _ in range(100):
        if lines:
            break
        time.sleep(0.02)
    assert lines and lines[0]["event"] == "open" and lines[0]["topic"] == "upstream1"
    time.sleep(1.3)  # a keepalive in between
    server.publish("upstream1", '{"homelab": "sync"}')
    t.join(5)
    assert any(ln["event"] == "keepalive" for ln in lines), lines
    msg = lines[-1]
    assert msg["event"] == "message" and msg["message"] == '{"homelab": "sync"}' and msg["expires"] > time.time()
    # poll=1 gives what is cached and closes; since= skips what was already seen
    server.publish("upstream1", "second")
    status, body = get(BASE + "/upstream1/json?poll=1")
    got = [json.loads(x) for x in body.splitlines()]
    assert status == 200 and [m["message"] for m in got] == ['{"homelab": "sync"}', "second"]
    _, body = get(BASE + f"/upstream1/json?poll=1&since={got[0]['id']}")
    assert [json.loads(x)["message"] for x in body.splitlines()] == ["second"]


def test_the_real_ntfy_client_understands_us() -> None:
    ntfy = os.environ.get("NTFY") or shutil.which("ntfy")
    if not ntfy:
        print("      (ntfy CLI not found: skipped)")
        return
    with tempfile.TemporaryDirectory() as d:
        env = {**os.environ, "HOME": d}
        p = subprocess.Popen([ntfy, "subscribe", f"{BASE}/upntfycli"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env=env)
        try:
            time.sleep(1.5)
            server.publish("upntfycli", "hello from homelab")
            deadline = time.time() + 10
            out = ""
            while time.time() < deadline and "hello from homelab" not in out:
                line = p.stdout.readline()
                out += line
        finally:
            p.kill()
        assert "hello from homelab" in out, out + p.stderr.read()


def test_devices_register_own_and_refuse_private() -> None:
    with tempfile.TemporaryDirectory() as d:
        dev = Devices(Path(d) / "push.json", server)
        assert dev.register("phone-1", "https://blue-sky.trycloudflare.com/push/upAbC123?up=1", "Pixel") == "own"
        assert dev.register("phone-9", "http://192.168.1.5:8791/push/upHome9") == "own"  # the home address
        dev.unregister("phone-9")
        for bad in ("http://example.com/up", "https://127.0.0.1/up", "https://192.168.1.10/up", "ftp://x/y", "nonsense"):
            try:
                dev.register("phone-2", bad)
                raise AssertionError(bad)
            except ValueError:
                pass
        assert not public_https("https://localhost/x")
        server._cache.pop("upAbC123", None)
        assert dev.notify("alerts") == 1 and dev.notify("again") == 0  # one push per burst
        _, body = get(BASE + "/upAbC123/json?poll=1")
        assert json.loads(body.splitlines()[-1])["message"] == '{"homelab": "alerts"}', body
        again = Devices(Path(d) / "push.json", server)  # kept across restarts
        assert [e["id"] for e in again.list()] == ["phone-1"] and "endpoint" not in again.list()[0]
        assert again.unregister("phone-1") and not again.unregister("phone-1")


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"  ok  {t.__name__}")
    uv.should_exit = True
    print(f"\n{len(tests)}/{len(tests)} push tests passed")
