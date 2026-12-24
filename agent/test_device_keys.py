"""Per-device phone/watch keys: pairing hands a device its own key, the key fixes who is talking
(device id + kind can't be faked), a device can upgrade from the shared token once, a revoked key
stops at once, and with enforcement on the shared token no longer works over the network.
Needs fastapi + cryptography (the agent venv)."""

import base64
import hashlib
import hmac
import json
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI, Request

import test_gate
from secure import DeviceKeys, Gate

FULL = "full-token-0123456789abcdef"
app = FastAPI()


@app.get("/v1/whoami")
async def whoami(request: Request) -> dict:
    return {"did": request.headers.get("x-device-id", ""), "kind": request.headers.get("x-device-kind", "")}


ENFORCE = {"on": False}
keys = DeviceKeys(Path(tempfile.mkdtemp()) / "device-keys.json")
gate = Gate(app, FULL, set(), lambda: "https://t.example", device_keys=keys,
            require_device_keys=lambda: ENFORCE["on"])
test_gate.gate = gate          # reuse test_gate.call() against this gate
call = test_gate.call
PHONE = {"d": "phone-1", "n": "Phone", "k": "phone"}


def asgi(path: str, body: dict) -> tuple[int, dict]:
    import asyncio
    out: dict = {}
    raw = json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]
        elif msg["type"] == "http.response.body":
            out["body"] = out.get("body", b"") + msg.get("body", b"")

    scope = {"type": "http", "method": "POST", "path": path, "headers": [], "query_string": b"",
             "client": ("192.168.1.20", 1234), "server": ("127.0.0.1", 8791)}
    asyncio.run(gate(scope, receive, send))
    return out["status"], json.loads(out["body"])


def pair(device: dict | None) -> dict:
    words = gate.pairing.new()
    key = hashlib.pbkdf2_hmac("sha256", "-".join(words.split()).encode(), gate.pairing.salt, 200_000, 32)
    proof = hmac.new(key, b"pair-request", hashlib.sha256).hexdigest()
    st, out = asgi("/lan/pair", {"proof": proof, **({"device": device} if device else {})})
    assert st == 200, out
    box = base64.b64decode(out["box"])
    return json.loads(AESGCM(key).decrypt(box[:12], box[12:], b"pair"))


def test_pairing_hands_a_device_key():
    sec = pair({"d": "watch-1", "n": "My watch", "k": "watch"})
    assert sec["scope"] == "device" and sec["token"] != FULL
    assert sec["fp"] == gate.channel.fingerprint            # still recognises the PC on Wi-Fi
    # the key fixes identity: claiming to be another device / kind is ignored
    assert call(sec["token"], "GET", "/v1/whoami", extra={"d": "phone-9", "k": "desktop"}) == \
        (200, {"did": "watch-1", "kind": "watch"})


def test_old_client_without_device_info_gets_shared_token():
    assert pair(None)["token"] == FULL


def test_wrong_words_mint_nothing():
    gate.pairing.new()
    before = len(keys.list())
    assert asgi("/lan/pair", {"proof": "00" * 32, "device": PHONE})[0] == 403
    assert len(keys.list()) == before


def test_upgrade_then_shared_token_cannot_speak_for_that_device():
    st, got = call(FULL, "POST", "/v1/device/key", extra=PHONE)
    assert st == 200 and got["fp"] == gate.channel.fingerprint
    # until the new key is used, the shared token still works (an upgrade lost in transit can't lock out)
    assert call(FULL, "GET", "/v1/whoami", extra=PHONE)[0] == 200
    assert call(got["token"], "GET", "/v1/whoami", extra=PHONE) == (200, {"did": "phone-1", "kind": "phone"})
    assert call(FULL, "GET", "/v1/whoami", extra=PHONE)[0] == 401    # now refused for phone-1
    assert call(FULL, "GET", "/v1/whoami", extra={"d": "other", "k": "phone"})[0] == 200
    assert call(FULL, "POST", "/v1/device/key", extra={"d": "pc", "k": "desktop"})[0] == 400


def test_revoke_cuts_off_at_once():
    tok = keys.mint("watch-2", "watch", "W2")
    assert call(tok, "GET", "/v1/whoami")[0] == 200
    assert keys.revoke("watch-2")
    assert call(tok, "GET", "/v1/whoami")[0] == 401


def test_enforce_refuses_shared_token_over_network():
    tok = keys.mint("phone-2", "phone", "P2")
    ENFORCE["on"] = True
    try:
        assert call(FULL, "GET", "/v1/whoami", extra={"d": "new", "k": "phone"})[0] == 401
        assert call(FULL, "POST", "/v1/device/key", extra={"d": "new", "k": "phone"})[0] == 401
        assert call(FULL, "GET", "/v1/tunnel")[0] == 200            # still finds the new address
        assert call(tok, "GET", "/v1/whoami")[0] == 200            # own key works
    finally:
        ENFORCE["on"] = False


def test_keys_survive_restart():
    tok = keys.mint("watch-3", "watch")
    again = DeviceKeys(keys.path)
    assert any(k["id"] == "watch-3" for k in again.list())
    assert "key" not in again.list()[0]                           # listing never shows key material
    assert again.state["watch-3"]["key"] == tok


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
    print(f"{len(tests)}/{len(tests)} device-key tests passed")
