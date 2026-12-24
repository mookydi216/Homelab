"""The status pill's contact check must be answered by the encrypted gate itself.

Run: /home/user/.venvs/homelab-agent/bin/python -m pytest -q test_contact_route.py
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from secure import Channel, Gate

TOKEN = "k" * 32


async def _ask(gate: Gate, token: str, path: str = "/v1/contact") -> tuple[int, dict[str, Any]]:
    channel = Channel(token)
    nonce, blob = channel.seal_request("GET", path)
    scope = {"type": "http", "path": "/x", "method": "POST",
             "headers": [(b"cf-connecting-ip", b"198.51.100.7")],
             "client": ("127.0.0.1", 1234), "server": ("127.0.0.1", 8791)}
    messages = [{"type": "http.request", "body": blob, "more_body": False}]

    async def receive() -> dict[str, Any]:
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    sent: list[dict[str, Any]] = []

    async def send(msg: dict[str, Any]) -> None:
        sent.append(msg)

    await gate(scope, receive, send)
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    try:
        status, _ctype, plain = channel.open_response(nonce, body)
        return status, json.loads(plain)
    except ValueError:
        # A rejected envelope is sent as plain JSON, not a sealed reply (the caller has no key).
        start = next(m for m in sent if m["type"] == "http.response.start")
        return start["status"], json.loads(body)


def test_contact_is_answered_before_the_app_runs() -> None:
    async def forbidden(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("contact must not queue behind the normal API")

    gate = Gate(forbidden, TOKEN, set(), lambda: "")

    async def scenario() -> tuple[int, dict[str, Any]]:
        return await _ask(gate, TOKEN)

    status, body = asyncio.run(scenario())
    assert status == 200
    assert body["ok"] is True and body["v"] == 1 and body["ts"] > 0


def test_contact_still_requires_a_known_key() -> None:
    async def forbidden(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a bad key must not reach the app")

    gate = Gate(forbidden, TOKEN, set(), lambda: "")
    status, body = asyncio.run(_ask(gate, "wrong-key"))
    assert status == 401
    assert "detail" in body


if __name__ == "__main__":
    test_contact_is_answered_before_the_app_runs()
    test_contact_still_requires_a_known_key()
    print("2/2 contact route tests passed")
