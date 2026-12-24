"""Desktop-app gate: the old 4-digit per-launch approval is retired. Desktop requests are
authenticated by the desktop scoped key and normal manager auth; desk: alerts/codes are not emitted.
Needs fastapi + cryptography (the agent venv)."""

import json

from fastapi import FastAPI, Request

import test_gate
from secure import DesktopApprovals, Gate

app = FastAPI()


@app.get("/v1/overview")
async def overview(request: Request) -> dict:
    return {"kind": request.headers.get("x-device-kind", ""), "did": request.headers.get("x-device-id", "")}


@app.get("/v1/pen/overview")
async def pen_overview(request: Request) -> dict:
    return {"kind": request.headers.get("x-device-kind", "")}


DESK_KEY, PEN_KEY = "desktop-key-0123456789abcdef", "pen-key-0123456789abcdefghij"
pinged: list = []
desk = DesktopApprovals(on_pending=lambda: pinged.append(1))
test_gate.gate = Gate(app, test_gate.FULL, set(), lambda: "https://t.example", desktop=desk,
                      scopes={"desktop": (DESK_KEY, None), "pen": (PEN_KEY, (("GET", "/v1/pen"),))})
call, FULL = test_gate.call, test_gate.FULL
PC = {"d": "pc-1", "n": "DESK-PC", "k": "desktop"}


def test_phone_and_watch_unaffected_and_kind_forwarded():
    assert call(FULL, "GET", "/v1/overview", extra={"d": "p1", "k": "phone"}) == (200, {"kind": "phone", "did": "p1"})
    assert call(FULL, "GET", "/v1/overview", extra={"d": "w1", "k": "watch"})[1]["kind"] == "watch"


def test_desktop_no_longer_needs_per_launch_approval():
    # Retired: a valid desktop manager request succeeds without desk code/approval.
    assert call(FULL, "GET", "/v1/overview", extra=PC) == (200, {"kind": "desktop", "did": "pc-1"})
    st, ask = call(FULL, "POST", "/v1/desktop/unlock", extra=PC)
    assert st == 200 and ask.get("retired") is True and "code" not in ask
    assert desk.pending_alerts() == []
    st, got = call(FULL, "POST", "/v1/desktop/unlock/wait", extra=PC)
    assert st == 200 and got.get("retired") is True and got.get("ds", "") == ""


def test_legacy_desk_resolution_is_harmless():
    assert desk.resolve("missing", True) is False
    assert desk.pending_alerts() == []


def test_desktop_key_identifies_as_desktop_without_lock():
    # Desktop scoped key is still recognized as desktop kind, but no desktop-locked gate.
    st, j = call(DESK_KEY, "GET", "/v1/overview", extra={"d": "x", "k": "phone"})
    assert st == 200 and j == {"kind": "desktop", "did": "x"}
    st, ask = call(DESK_KEY, "POST", "/v1/desktop/unlock", extra={"d": "x", "k": "phone"})
    assert st == 200 and ask.get("retired") is True and "code" not in ask
    desk._pending.clear()


def test_pen_key_reaches_only_pen_paths_and_is_a_pen():
    assert call(PEN_KEY, "GET", "/v1/overview", extra={"d": "p", "k": "phone"})[0] == 403
    assert call(PEN_KEY, "GET", "/v1/pen/overview", extra={"k": "phone"}) == (200, {"kind": "pen"})
    assert call(PEN_KEY, "GET", "/v1/tunnel")[0] == 200


def test_pairing_hands_out_the_scoped_key():
    captured = {}
    test_gate.gate.pairing.answer = lambda proof, secret: captured.update(secret() if callable(secret) else secret) or b"x" * 40
    import asyncio
    for want, tok in (("desktop", DESK_KEY), ("pen", PEN_KEY), ("", FULL)):
        body = json.dumps({"proof": "p", "scope": want}).encode()

        async def receive(body=body):
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(msg):
            pass

        asyncio.run(test_gate.gate({"type": "http", "method": "POST", "path": "/lan/pair", "headers": [],
                                    "client": ("10.0.0.5", 1), "server": ("127.0.0.1", 8791)}, receive, send))
        assert captured["token"] == tok and captured["scope"] == (want or "full")


def _wait(rid: str, extra: dict) -> tuple[int, dict]:
    import asyncio
    import os
    import time
    from secure import VERSION, Channel
    ch = Channel(FULL)
    header = {"m": "POST", "p": "/v1/desktop/unlock/wait", "t": int(time.time() * 1000), **extra}
    data = json.dumps(header).encode() + b"\n" + json.dumps({"rid": rid}).encode()
    nonce = os.urandom(12)
    blob = bytes([VERSION]) + nonce + ch.aead.encrypt(nonce, b"\x00" + data, b"req")
    out: dict = {}

    async def receive():
        return {"type": "http.request", "body": blob, "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]
        else:
            out["body"] = out.get("body", b"") + msg.get("body", b"")

    asyncio.run(test_gate.gate({"type": "http", "method": "POST", "path": "/x", "headers": [], "query_string": b"",
                                "client": ("10.0.0.5", 1), "server": ("127.0.0.1", 8791)}, receive, send))
    status, _, body = ch.open_response(nonce, out["body"])
    return status, json.loads(body)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} desktop-gate tests passed")
