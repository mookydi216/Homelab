"""SSH from the phone app, at home AND away: a byte relay from the encrypted channel to this PC's own
SSH server (127.0.0.1:22).

The phone runs a real SSH client (its own key, which the manager adds like any other SSH key). Its SSH
bytes travel inside the agent's end-to-end encrypted requests — so it works through the tunnel without
ever opening port 22 to the internet — and this module only pipes them to the local sshd. It never
connects anywhere else, and SSH itself still checks the key and the account on the PC.

A retro handheld can be the far end too: it is never connected TO, it asks here whether a phone wants it (`Consoles`)
and then carries the same SSH bytes from its side (`_Line`).

Plain asyncio, no FastAPI, so it is unit-tested on its own (test_terminal.py).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from seqshell import Sessions

MAX_SESSIONS = 4
IDLE_SECONDS = 600          # a session nobody reads from or writes to for 10 min is closed
MAX_BUFFER = 1 << 20        # stop reading from sshd while 1 MB waits for the phone
MAX_CHUNK = 256 << 10       # at most this much per reply


class TerminalError(Exception):
    pass


class _Session:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader, self.writer = reader, writer
        self.buf = bytearray()
        self.eof = False
        self.ready = asyncio.Event()      # data (or EOF) waiting for the phone
        self.room = asyncio.Event()       # the buffer has space again
        self.room.set()
        self.used = time.monotonic()
        self.pump = asyncio.create_task(self._pump())

    async def _pump(self) -> None:
        try:
            while True:
                await self.room.wait()
                data = await self.reader.read(64 << 10)
                if not data:
                    break
                self.buf += data
                if len(self.buf) >= MAX_BUFFER:
                    self.room.clear()
                self.ready.set()
        except (ConnectionError, OSError):
            pass
        finally:
            self.eof = True
            self.ready.set()

    def close(self) -> None:
        self.pump.cancel()
        self.eof = True
        self.ready.set()
        try:
            self.writer.close()
        except Exception:  # noqa: BLE001 - already gone
            pass


class _Line:
    """A session whose far end is a handheld that called in: what the console sends goes into `buf` for the phone, what
    the phone types waits in `keys` for the console. Both of the console's directions count bytes, so a request that is
    repeated after a lost answer neither loses nor doubles anything (one wrong byte would end the SSH connection)."""

    def __init__(self, device: str) -> None:
        self.device = device
        self.buf, self.keys = bytearray(), bytearray()
        self.got = 0                      # bytes taken from the console so far
        self.base = 0                     # offset of keys[0]
        self.eof = False
        self.ready, self.room, self.typed = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self.room.set()
        self.used = time.monotonic()
        self.writer = self                # Relay.send() writes to it like to a socket

    def write(self, data: bytes) -> None:
        self.keys += data
        self.typed.set()

    async def drain(self) -> None:
        if len(self.keys) > MAX_BUFFER:
            raise TerminalError("the console has stopped answering")

    async def from_console(self, at: int, data: bytes, eof: bool) -> int:
        try:
            await asyncio.wait_for(self.room.wait(), 20)
        except asyncio.TimeoutError:
            return self.got               # the phone is slow: the console sends it again
        if at > self.got:
            raise TerminalError("part of the output is missing")
        self.buf += data[self.got - at:]
        self.got = max(self.got, at + len(data))
        if len(self.buf) >= MAX_BUFFER:
            self.room.clear()
        self.eof = self.eof or eof
        self.ready.set()
        return self.got

    async def to_console(self, ack: int, wait: float) -> dict[str, Any]:
        drop = max(0, min(ack - self.base, len(self.keys)))
        del self.keys[:drop]
        self.base += drop
        if not self.keys and not self.eof:
            self.typed.clear()
            try:
                await asyncio.wait_for(self.typed.wait(), max(0.0, min(wait, 50)))
            except asyncio.TimeoutError:
                pass
        return {"data": bytes(self.keys[:MAX_CHUNK]), "at": self.base, "eof": self.eof}

    def close(self) -> None:
        self.eof = True
        for e in (self.ready, self.room, self.typed):
            e.set()


class Consoles:
    """Handhelds that wait for a phone. Each one keeps a request open here while its "Control from the phone" is on."""

    HERE = 75                             # a console asks again at least every 50 s

    def __init__(self) -> None:
        self.seen: dict[str, tuple[float, str]] = {}      # device -> (last asked, its user name)
        self.calls: dict[str, list[dict[str, Any]]] = {}
        self.wake: dict[str, asyncio.Event] = {}

    def user(self, device: str) -> str:
        """The user name to sign in with, or "" when that console is not waiting."""
        at, user = self.seen.get(device, (0.0, ""))
        return user if time.monotonic() - at < self.HERE else ""

    async def wait(self, device: str, user: str, wait: float) -> list[dict[str, Any]]:
        self.seen[device] = (time.monotonic(), user)
        ring = self.wake.setdefault(device, asyncio.Event())
        if not self.calls.get(device):
            ring.clear()
            try:
                await asyncio.wait_for(ring.wait(), max(0.0, min(wait, 50)))
            except asyncio.TimeoutError:
                pass
        self.seen[device] = (time.monotonic(), user)
        return self.calls.pop(device, [])

    def off(self, device: str) -> None:
        self.seen.pop(device, None)
        self.calls.pop(device, None)

    def ring(self, device: str, call: dict[str, Any]) -> None:
        self.calls.setdefault(device, []).append(call)
        self.wake.setdefault(device, asyncio.Event()).set()


class Relay(Sessions):
    def __init__(self, port: int = 22, host: str = "127.0.0.1") -> None:
        super().__init__(MAX_SESSIONS, IDLE_SECONDS, TerminalError, "that terminal session has ended")
        self.host, self.port = host, port

    async def open(self) -> str:
        self.room(f"too many terminal sessions open (max {MAX_SESSIONS})")
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), 5)
        except (OSError, asyncio.TimeoutError):
            raise TerminalError(f"the SSH server on this PC isn't answering on port {self.port} — "
                                "turn it on in Manager → SSH keys") from None
        return self.add(_Session(reader, writer), 12)

    def open_line(self, device: str) -> str:
        """A session to a handheld instead of this PC. The console picks it up by its id."""
        self.room(f"too many terminal sessions open (max {MAX_SESSIONS})")
        return self.add(_Line(device), 12)

    def line(self, sid: str, device: str) -> _Line:
        """The console's side of a session; only the console it was opened for gets it."""
        s = self.items.get(sid)
        if not isinstance(s, _Line) or s.device != device:
            raise TerminalError(self.gone)
        if time.monotonic() - s.used > IDLE_SECONDS:      # the phone went away without a word
            self.close(sid)
            raise TerminalError(self.gone)
        return s

    async def send(self, sid: str, data: bytes) -> None:
        s = self.get(sid)
        if s.eof and not s.buf:
            raise TerminalError("the SSH connection has closed")
        s.writer.write(data)
        await s.writer.drain()

    async def recv(self, sid: str, wait: float = 20) -> dict[str, Any]:
        """Whatever sshd sent since the last call; waits up to `wait` seconds for something."""
        s = self.get(sid)
        if not s.buf and not s.eof:
            s.ready.clear()
            try:
                await asyncio.wait_for(s.ready.wait(), max(0.0, min(wait, 55)))
            except asyncio.TimeoutError:
                pass
        data = bytes(s.buf[:MAX_CHUNK])
        del s.buf[:len(data)]
        if len(s.buf) < MAX_BUFFER:
            s.room.set()
        s.used = time.monotonic()
        done = s.eof and not s.buf
        if done:
            self.close(sid)
        return {"data": data, "eof": done}
