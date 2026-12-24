"""Desktop 4-digit per-launch approval is retired.

A valid desktop manager request must succeed without any desk code. The gate still
authenticates via the desktop scoped key and normal manager auth; unauthenticated requests
are denied. Web sign-in approval remains unchanged (covered by test_webui_approval.py).
"""

import json

from fastapi import FastAPI, Request

import test_gate
from secure import DesktopApprovals, Gate

app = FastAPI()


@app.get("/v1/overview")
async def overview(request: Request) -> dict:
    return {"kind": request.headers.get("x-device-kind", ""), "did": request.headers.get("x-device-id", "")}


DESK_KEY = "desktop-key-0123456789abcdef"
pinged: list = []
desk = DesktopApprovals(on_pending=lambda: pinged.append(1))
test_gate.gate = Gate(app, test_gate.FULL, set(), lambda: "https://t.example", desktop=desk,
                      scopes={"desktop": (DESK_KEY, None)})
call, FULL = test_gate.call, test_gate.FULL
PC = {"d": "pc-1", "n": "DESK-PC", "k": "desktop"}


def test_desktop_manager_request_succeeds_without_desk_code():
    st, got = call(FULL, "GET", "/v1/overview", extra=PC)
    assert st == 200
    assert got["kind"] == "desktop"
    assert got["did"] == "pc-1"
    assert desk.pending_alerts() == []
    assert pinged == []


def test_desktop_unlock_endpoints_are_harmless_retired():
    st, ask = call(FULL, "POST", "/v1/desktop/unlock", extra=PC)
    assert st == 200
    assert ask.get("retired") is True
    assert "code" not in ask
    assert desk.pending_alerts() == []

    st, wait = call(FULL, "POST", "/v1/desktop/unlock/wait", extra=PC)
    assert st == 200
    assert wait.get("retired") is True
    assert wait.get("ds", "") == ""
    assert "code" not in wait


def test_unauthenticated_desktop_request_still_denied():
    # No valid key/token envelope at all: gate rejects at envelope/auth boundary.
    # Use a bogus key via test_gate.call - it should not return 200.
    st, _ = call("wrong-key-wrong-key-wrong-key!", "GET", "/v1/overview", extra=PC)
    assert st in (401, 403)


def test_legacy_desk_approval_resolution_is_harmless():
    # Old pending desk requests should not block; resolving unknown/legacy ids is harmless.
    assert desk.resolve("missing", True) is False
    assert desk.pending_alerts() == []
