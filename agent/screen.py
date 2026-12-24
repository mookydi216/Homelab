"""Screens in the browser (R9, R10, R17): the PC's own screen, a Linux test machine and a remote browser.

Each one is a VNC server that listens on this computer only. The browser shows it with noVNC (bundled), through
a WebSocket that this agent bridges to the local VNC port. The bridge is only reachable with a one-time ticket
that the signed-in web page asks for, so nothing is exposed to the network or the tunnel without signing in.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from typing import Any, Callable

TICKET_SECONDS = 60


class ScreenTickets:
    """Single-use secret for one WebSocket: ticket -> (host, port)."""

    def __init__(self, ttl: float = TICKET_SECONDS, clock: Callable[[], float] = time.time) -> None:
        self.ttl, self.clock = ttl, clock
        self._t: dict[str, tuple[float, str, int]] = {}

    def issue(self, host: str, port: int) -> str:
        now = self.clock()
        self._t = {k: v for k, v in self._t.items() if v[0] > now}
        token = secrets.token_urlsafe(24)
        self._t[token] = (now + self.ttl, host, port)
        return token

    def take(self, token: str) -> tuple[str, int] | None:
        item = self._t.pop(token, None)
        if item is None or item[0] <= self.clock():
            return None
        return item[1], item[2]


async def bridge(receive: Any, send: Any, host: str, port: int, subprotocol: str | None = None) -> None:  # noqa: ANN401
    """ASGI WebSocket <-> TCP connection to a local VNC server, until either side closes."""
    msg = await receive()
    if msg.get("type") != "websocket.connect":
        return
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 5)
    except (OSError, asyncio.TimeoutError):
        await send({"type": "websocket.close", "code": 1011})
        return
    # Only answer with a subprotocol the browser asked for: a browser drops the connection if the server names one it did not offer
    await send({"type": "websocket.accept", **({"subprotocol": subprotocol} if subprotocol else {})})

    counts = [0, 0]
    close = {"code": None}

    async def up() -> None:
        while True:
            m = await receive()
            if m["type"] == "websocket.disconnect":
                close["code"] = m.get("code")  # 1000 normal, 1001 page left/backgrounded, 1006 network gone, 1002/1003 protocol
                return
            data = m.get("bytes") or (m.get("text") or "").encode()
            if data:
                counts[0] += len(data)
                writer.write(data)
                await writer.drain()

    async def down() -> None:
        while True:
            data = await reader.read(65536)
            if not data:
                return
            counts[1] += len(data)
            await send({"type": "websocket.send", "bytes": data})

    tasks = [asyncio.create_task(up(), name="browser"), asyncio.create_task(down(), name="screen server")]
    started = time.time()
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        # one line in the agent log saying who hung up first: "Connection lost" in the viewer can then be explained
        who = next(iter(done)).get_name()
        exc = next(iter(done)).exception()
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] screen {host}:{port} closed by the {who} after {time.time() - started:.1f}s"
              f"{' (' + type(exc).__name__ + ': ' + str(exc)[:80] + ')' if exc else ''}; browser sent {counts[0]} bytes, screen sent {counts[1]}"
              f"{', close code ' + str(close['code']) if close['code'] is not None else ''}", flush=True)
    finally:
        for t in tasks:
            t.cancel()
        writer.close()
        try:
            await send({"type": "websocket.close", "code": 1000})
        except Exception:  # noqa: BLE001 - the browser already left
            pass


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    import socket

    try:
        with socket.create_connection((host, port), 0.4):
            return True
    except OSError:
        return False
