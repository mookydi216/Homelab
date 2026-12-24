"""LAN fast-sync: the same sealed envelopes as `POST /x`, over one long-lived TCP connection on the home Wi-Fi.

A phone that is on the same Wi-Fi as this PC skips the HTTP request line, the headers and a new connection for every
call. Nothing about the security changes: each frame is still opened by `Gate._envelope` with the device's own key,
so the socket adds no way in. The one-time ticket (asked for over the normal encrypted API) only keeps strangers on
the Wi-Fi from tying up connections.

Frames, both ways: 4-byte big-endian length + payload.
  client -> server: first frame = the ticket (ASCII); every later frame = one sealed request (exactly the `/x` body).
  server -> client: first frame = b"ok"; every later frame = 2-byte HTTP status + that call's `/x` answer body.
Off by default: `[lansock] enabled = true` (and `port`, default 8789) in config.toml.
"""

from __future__ import annotations

import asyncio
import secrets
import struct
import time
from typing import Any

from secure import MAX_BODY

TICKET_SECONDS = 60
HELLO_SECONDS = 5
IDLE_SECONDS = 300
MAX_CONNECTIONS = 16


class Tickets:
    """One-time tickets: spent on first use, gone after TICKET_SECONDS."""

    def __init__(self) -> None:
        self._t: dict[str, float] = {}

    def issue(self) -> str:
        now = time.time()
        for k in [k for k, exp in self._t.items() if exp < now]:
            del self._t[k]
        if len(self._t) >= 64:
            raise OverflowError("too many open tickets")
        t = secrets.token_urlsafe(16)
        self._t[t] = now + TICKET_SECONDS
        return t

    def take(self, ticket: str) -> bool:
        exp = self._t.pop(ticket, 0.0)
        return exp >= time.time()


async def _frame(reader: asyncio.StreamReader, timeout: float) -> bytes:
    (n,) = struct.unpack(">I", await asyncio.wait_for(reader.readexactly(4), timeout))
    if n > MAX_BODY + 4096:
        raise ValueError("frame too large")
    return await asyncio.wait_for(reader.readexactly(n), timeout)


def _pack(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


class LanSocket:
    def __init__(self, gate: Any, port: int = 8789, host: str = "0.0.0.0") -> None:  # noqa: S104 - LAN service, by design
        self.gate, self.port, self.host = gate, port, host
        self.tickets = Tickets()
        self._server: asyncio.AbstractServer | None = None
        self._open = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._client, self.host, self.port)

    def stop(self) -> None:
        if self._server is not None:
            self._server.close()

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername") or ("", 0)
        try:
            if self._open >= MAX_CONNECTIONS:
                return
            self._open += 1
            try:
                if not self.tickets.take((await _frame(reader, HELLO_SECONDS)).decode("ascii", "ignore")):
                    return
                writer.write(_pack(b"ok"))
                await writer.drain()
                while True:
                    blob = await _frame(reader, IDLE_SECONDS)
                    status, body = await self._dispatch(blob, peer)
                    writer.write(_pack(struct.pack(">H", status) + body))
                    await writer.drain()
            finally:
                self._open -= 1
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError, ValueError, UnicodeError):
            pass
        finally:
            writer.close()

    async def _dispatch(self, blob: bytes, peer: tuple[Any, ...]) -> tuple[int, bytes]:
        """Run one sealed request through the gate exactly as the HTTP endpoint would."""
        scope = {"type": "http", "method": "POST", "path": "/x", "headers": [], "client": (peer[0], peer[1]),
                 "server": (self.host, self.port), "scheme": "http"}
        sent = {"status": 500, "body": b""}
        given = False

        async def receive() -> dict[str, Any]:
            nonlocal given
            if given:
                await asyncio.Event().wait()  # a long-poll watching for a disconnect: this connection is the client
            given = True
            return {"type": "http.request", "body": blob, "more_body": False}

        async def send(msg: dict[str, Any]) -> None:
            if msg["type"] == "http.response.start":
                sent["status"] = msg["status"]
            else:
                sent["body"] += msg.get("body", b"")

        await self.gate._envelope(scope, receive, send)  # noqa: SLF001 - the one place envelopes are opened
        return sent["status"], sent["body"]
