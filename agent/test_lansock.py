"""LAN fast-sync socket: a ticket opens it once, then sealed requests get sealed answers.
Run: python -m pytest test_lansock.py"""
from __future__ import annotations

import asyncio
import struct

from fastapi import FastAPI, Request

import lansock
from secure import Channel, Gate

TOKEN = "k" * 32


def _gate() -> Gate:
    api = FastAPI()

    @api.get("/v1/ping")
    async def ping() -> dict:
        return {"pong": True}

    @api.post("/v1/echo")
    async def echo(request: Request) -> dict:
        return {"got": (await request.body()).decode()}

    return Gate(api, TOKEN, set(), lambda: "")


async def _send(w: asyncio.StreamWriter, data: bytes) -> None:
    w.write(struct.pack(">I", len(data)) + data)
    await w.drain()


async def _recv(r: asyncio.StreamReader) -> bytes:
    (n,) = struct.unpack(">I", await r.readexactly(4))
    return await r.readexactly(n)


async def _run() -> None:
    sock = lansock.LanSocket(_gate(), 0, "127.0.0.1")
    await sock.start()
    port = sock._server.sockets[0].getsockname()[1]  # noqa: SLF001
    client = Channel(TOKEN)

    async def call(r, w, method, path, body=b""):
        nonce, blob = client.seal_request(method, path, body)
        await _send(w, blob)
        frame = await _recv(r)
        status = struct.unpack(">H", frame[:2])[0]
        return status, (client.open_response(nonce, frame[2:]) if status == 200 else frame[2:])

    # a ticket works once; a second connection with the same one is dropped
    t = sock.tickets.issue()
    r, w = await asyncio.open_connection("127.0.0.1", port)
    await _send(w, t.encode())
    assert await _recv(r) == b"ok"
    st, (code, _, body) = await call(r, w, "GET", "/v1/ping")
    assert st == 200 and code == 200 and b"pong" in body
    st, (code, _, body) = await call(r, w, "POST", "/v1/echo", b"hello")  # a second call on the same connection
    assert code == 200 and b"hello" in body
    r2, w2 = await asyncio.open_connection("127.0.0.1", port)
    await _send(w2, t.encode())
    assert await r2.read() == b""  # closed without an answer
    # a wrong ticket and a request sealed with a wrong key get nothing useful
    r3, w3 = await asyncio.open_connection("127.0.0.1", port)
    await _send(w3, b"nope")
    assert await r3.read() == b""
    r4, w4 = await asyncio.open_connection("127.0.0.1", port)
    await _send(w4, sock.tickets.issue().encode())
    await _recv(r4)
    _, blob = Channel("x" * 32).seal_request("GET", "/v1/ping")
    await _send(w4, blob)
    assert struct.unpack(">H", (await _recv(r4))[:2])[0] == 401
    for w_ in (w, w2, w3, w4):
        w_.close()
    sock.stop()


def test_lansock() -> None:
    asyncio.run(_run())


def test_ticket_expiry() -> None:
    tk = lansock.Tickets()
    t = tk.issue()
    assert tk.take(t) and not tk.take(t) and not tk.take("nope")
    t = tk.issue()
    tk._t[t] = 0  # noqa: SLF001
    assert not tk.take(t)
