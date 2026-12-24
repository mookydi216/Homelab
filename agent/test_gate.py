"""Gate tests: the restricted (Watch Finder) key can reach ONLY the locator endpoints, and every
sealed request is reported to the `on_seen` hook. Needs fastapi + cryptography (the agent venv)."""

import asyncio
import json

from fastapi import FastAPI

from secure import Channel, Gate

FULL, FINDER = "full-token-0123456789abcdef", "finder-token-0123456789abcdef"

app = FastAPI()


@app.get("/v1/locator")
async def loc() -> dict:
    return {"watch": {"lat": 1}}


@app.post("/v1/locator/settings")
async def loc_settings() -> dict:
    return {"ok": True}


@app.get("/v1/overview")
async def overview() -> dict:
    return {"secret": "stats"}


@app.post("/v1/sync/chunk")
async def chunk() -> dict:
    return {"done": True}


@app.get("/v1/big")
async def big() -> dict:
    return {"x": "a" * (5 * 1024 * 1024)}


@app.delete("/v1/locator/{did}")
async def loc_delete(did: str) -> dict:
    return {"ok": True}


@app.post("/v1/retro/roms/upload")
async def retro_upload() -> dict:
    return {"have": 1}


@app.get("/v1/retro/roms/download")
async def retro_download() -> dict:
    return {"rom": "bytes"}


@app.get("/v1/retro/saves/get")
async def retro_save_get() -> dict:
    return {"save": "bytes"}


seen: list = []
gate = Gate(app, FULL, set(), lambda: "https://t.example", limited_token=FINDER,
            limited_paths=(("GET", "/v1/locator"), ("POST", "/v1/locator/settings")),
            on_seen=lambda did, **kw: seen.append((did, kw)))


def call(token: str, method: str, path: str, cf: bool = False, extra: dict | None = None) -> tuple[int, dict]:
    ch = Channel(token)
    nonce, blob = ch.seal_request(method, path, b"{}" if method != "GET" else b"")
    if extra:  # re-seal with extra header fields (device id / name / kind)
        import os
        import time
        from secure import VERSION
        header = {"m": method, "p": path, "t": int(time.time() * 1000), **extra}
        data = json.dumps(header).encode() + b"\n" + (b"{}" if method != "GET" else b"")
        nonce = os.urandom(12)
        blob = bytes([VERSION]) + nonce + ch.aead.encrypt(nonce, b"\x00" + data, b"req")
    out: dict = {}
    headers = [(b"cf-ray", b"x")] if cf else []

    async def receive():
        return {"type": "http.request", "body": blob, "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]
        elif msg["type"] == "http.response.body":
            out["body"] = out.get("body", b"") + msg.get("body", b"")

    scope = {"type": "http", "method": "POST", "path": "/x", "headers": headers, "query_string": b"",
             "client": ("10.0.0.5", 1234), "server": ("127.0.0.1", 8791)}
    asyncio.run(gate(scope, receive, send))
    if out["status"] != 200:
        return out["status"], json.loads(out["body"])
    status, _, body = ch.open_response(nonce, out["body"])
    return status, json.loads(body)


def test_full_key_reaches_everything():
    assert call(FULL, "GET", "/v1/overview") == (200, {"secret": "stats"})
    assert call(FULL, "GET", "/v1/locator")[0] == 200


def test_finder_key_only_reaches_locator():
    assert call(FINDER, "GET", "/v1/locator") == (200, {"watch": {"lat": 1}})
    assert call(FINDER, "POST", "/v1/locator/settings")[0] == 200
    assert call(FINDER, "GET", "/v1/overview")[0] == 403
    assert call(FINDER, "DELETE", "/v1/locator/abc")[0] == 403        # not on the list
    assert call(FINDER, "GET", "/v1/locatorx")[0] == 403              # prefix trick
    assert call(FINDER, "POST", "/v1/locator")[0] == 403              # wrong method
    assert call(FINDER, "GET", "/v1/manager/state")[0] == 403
    assert call(FINDER, "GET", "/v1/tunnel")[0] == 200                # needs the new address


def test_unknown_key_rejected():
    assert call("some-other-token-xxxxxxxxxxxx", "GET", "/v1/locator")[0] == 401


def test_seen_hook():
    seen.clear()
    call(FINDER, "GET", "/v1/locator", cf=True, extra={"d": "fid", "n": "Pixel"})
    call(FULL, "GET", "/v1/overview", extra={"d": "pid", "n": "Phone", "k": "phone"})
    assert seen[0] == ("fid", {"ip": "10.0.0.5", "via": "tunnel", "name": "Pixel", "kind": "finder"})
    assert seen[1] == ("pid", {"ip": "10.0.0.5", "via": "wifi", "name": "Phone", "kind": "phone"})


def test_pair_scope():
    # the pairing reply is sealed with the words' key; here just check which token goes in it
    captured = {}
    gate.pairing.answer = lambda proof, secret: captured.update(secret() if callable(secret) else secret) or b"x" * 40
    for scope_, want in (("locator", FINDER), (None, FULL)):
        body = json.dumps({"proof": "p", **({"scope": scope_} if scope_ else {})}).encode()

        async def receive(body=body):
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(msg):
            pass

        asyncio.run(gate({"type": "http", "method": "POST", "path": "/lan/pair", "headers": [],
                          "client": ("10.0.0.5", 1), "server": ("127.0.0.1", 8791)}, receive, send))
        assert captured["token"] == want and captured["fp"] == gate.channel.fingerprint


def plain(method: str, path: str, client: str = "127.0.0.1", cf: bool = False) -> int:
    """A request that is NOT inside the encrypted envelope."""
    out: dict = {}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]

    scope = {"type": "http", "method": method, "path": path, "query_string": b"",
             "headers": [(b"cf-ray", b"x")] if cf else [],
             "client": (client, 1), "server": ("127.0.0.1", 8791)}
    asyncio.run(gate(scope, receive, send))
    return out["status"]


def test_pairing_words_never_in_the_clear():
    # N5: the manager route is only reachable inside the envelope from outside this PC
    assert plain("POST", "/v1/manager/pairing/words", client="10.0.0.5") == 403   # Wi-Fi, plain HTTP
    assert plain("POST", "/v1/manager/pairing/words", cf=True) == 403             # through the tunnel
    # /local/pairing is for this PC only: never from the Wi-Fi, never through the tunnel
    assert plain("POST", "/local/pairing", client="10.0.0.5") == 403
    assert plain("POST", "/local/pairing", cf=True) == 403
    assert plain("POST", "/local/pairing") == 200 and gate.pairing.active
    gate.pairing.words = None


def test_heavy_routes_refused_through_the_tunnel_only():
    st, out = call(FULL, "POST", "/v1/sync/chunk", cf=True)
    assert st == 403 and out["detail"].startswith("heavy-over-tunnel")
    assert call(FULL, "POST", "/v1/sync/chunk", cf=False) == (200, {"done": True})  # home Wi-Fi / Tailscale
    st, out = call(FULL, "GET", "/v1/big", cf=True)  # the safety net: any answer over 4 MB
    assert st == 413 and out["detail"].startswith("heavy-over-tunnel")
    assert call(FULL, "GET", "/v1/big", cf=False)[0] == 200
    assert call(FULL, "GET", "/v1/overview", cf=True) == (200, {"secret": "stats"})


def test_rom_transfers_never_over_the_tunnel_but_saves_still_do():
    # T1000E-style retro ROM rule: upload/download are hard-refused through the tunnel (not just the
    # configurable tunnel_allow categories), regardless of what the request even asks for.
    st, out = call(FULL, "POST", "/v1/retro/roms/upload", cf=True)
    assert st == 403 and out["detail"].startswith("roms-lan-only")
    st, out = call(FULL, "GET", "/v1/retro/roms/download", cf=True)
    assert st == 403 and out["detail"].startswith("roms-lan-only")
    # not refused at home (Wi-Fi/Tailscale: no cf-ray header)
    assert call(FULL, "POST", "/v1/retro/roms/upload", cf=False) == (200, {"have": 1})
    assert call(FULL, "GET", "/v1/retro/roms/download", cf=False) == (200, {"rom": "bytes"})
    # saves are a different, much smaller payload and must keep working through the tunnel
    assert call(FULL, "GET", "/v1/retro/saves/get", cf=True) == (200, {"save": "bytes"})


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} gate tests passed")


def test_encoded_slashes_cannot_dodge_the_tunnel_rules():
    # review A1 (2026-11-24): the checks see the decoded path, exactly what the app routes on
    for p in ("/v1%2Fretro%2Froms%2Fdownload", "/v1/retro%2Froms/download"):
        st, _ = call(FULL, "GET", p, cf=True)
        assert st == 403
    st, _ = call(FULL, "POST", "/v1%2Fsync%2Fchunk", cf=True)
    assert st == 403
    assert call(FULL, "GET", "/v1/retro%2Froms/download", cf=False) == (200, {"rom": "bytes"})   # home: still fine
