"""A shell process behind a long-poll API that survives dropped connections.

Cloudflare tunnels and reverse proxies cut idle or slow requests, so a browser terminal cannot hold one stream open.
Instead the browser asks "anything new?" in a loop (`recv`), each answer carrying a sequence number; the output stays
in the server's memory until the browser says it received it (`ack`). A lost response is therefore never lost output:
the browser asks again with the old `ack` and gets the same bytes. `send` carries a counter too, so a retried keystroke
batch is not typed twice.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import signal
import time
from typing import Any

MAX_UNACKED = 1 << 20
CHUNK = 64 << 10
IDLE = 15 * 60


class Shell:
    def __init__(self, argv: list[str], env: dict[str, str] | None = None) -> None:
        self.argv, self.env = argv, env
        self.proc: asyncio.subprocess.Process | None = None
        self.master: int | None = None
        self.out = bytearray()   # bytes from `base` (the first unacked byte) onward
        self.base = 0            # absolute offset of out[0]
        self.eof = False
        self.sent = 0            # input bytes accepted so far (for retried sends)
        self.used = time.monotonic()
        self.ready = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []   # the loop itself only keeps a weak reference
        self._typing = asyncio.Lock()

    async def start(self, rows: int = 24, cols: int = 80) -> None:
        if os.name == "posix":
            import fcntl
            import pty
            import struct
            import termios
            self.master, slave = pty.openpty()
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            self.proc = await asyncio.create_subprocess_exec(*self.argv, stdin=slave, stdout=slave, stderr=slave, env=self.env,
                                                             start_new_session=True)
            os.close(slave)
            loop = asyncio.get_running_loop()
            os.set_blocking(self.master, False)
            loop.add_reader(self.master, self._on_readable)
        else:  # no pty on Windows: plain pipes (no prompt or colours, but commands work)
            self.proc = await asyncio.create_subprocess_exec(*self.argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                             stderr=asyncio.subprocess.STDOUT, env=self.env)
            self._tasks.append(asyncio.create_task(self._pump()))
        self._tasks.append(asyncio.create_task(self._watch()))

    def _on_readable(self) -> None:
        try:
            data = os.read(self.master, CHUNK)  # type: ignore[arg-type]
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            self._finish()
            return
        self._keep(data)

    def _keep(self, data: bytes) -> None:
        self.out += data
        if len(self.out) > MAX_UNACKED:  # nobody is reading: drop the oldest instead of growing without limit
            cut = len(self.out) - MAX_UNACKED
            del self.out[:cut]
            self.base += cut
        self.ready.set()

    async def _pump(self) -> None:
        assert self.proc and self.proc.stdout
        while data := await self.proc.stdout.read(CHUNK):
            self._keep(data)
        self._finish()

    async def _watch(self) -> None:
        assert self.proc
        await self.proc.wait()
        await asyncio.sleep(0.2)
        self._finish()

    def _finish(self) -> None:
        if self.master is not None:
            try:
                asyncio.get_running_loop().remove_reader(self.master)
            except (ValueError, RuntimeError):
                pass
        self.eof = True
        self.ready.set()

    async def send(self, data: bytes, at: int | None = None) -> int:
        """Type `data`. `at` = how many bytes the caller thinks were already accepted; a retry of a batch the server got is ignored."""
        self.used = time.monotonic()
        async with self._typing:
            if at is not None and at < self.sent:
                data = data[self.sent - at:]
            if self.master is not None:
                await self._type(data)
            elif data:
                if self.proc and self.proc.stdin:
                    self.proc.stdin.write(data)
                    await self.proc.stdin.drain()
                self.sent += len(data)
            return self.sent

    async def _type(self, data: bytes) -> None:
        """A terminal takes about 4 KB at a time: a long paste goes in as the program reads it."""
        give_up = time.monotonic() + 10
        while data and self.master is not None and not self.eof and time.monotonic() < give_up:
            try:
                n = os.write(self.master, data)
            except BlockingIOError:
                await asyncio.sleep(0.01)
                continue
            data = data[n:]
            self.sent += n

    async def recv(self, ack: int = 0, wait: float = 20) -> dict[str, Any]:
        """Output after absolute offset `ack` (everything before is dropped from memory). Waits up to `wait` s for something."""
        self.used = time.monotonic()
        drop = max(0, min(ack - self.base, len(self.out)))
        if drop:
            del self.out[:drop]
            self.base += drop
        start = max(ack, self.base) - self.base
        if start >= len(self.out) and not self.eof:
            self.ready.clear()
            try:
                await asyncio.wait_for(self.ready.wait(), max(0.0, min(wait, 50)))
            except asyncio.TimeoutError:
                pass
        start = max(ack, self.base) - self.base      # `base` may have moved while waiting
        data = bytes(self.out[start:start + CHUNK])
        pos = max(ack, self.base) + len(data)
        return {"data": data, "next": pos, "eof": self.eof and pos >= self.base + len(self.out)}

    def resize(self, rows: int, cols: int) -> None:
        if self.master is not None and os.name == "posix":
            import fcntl
            import struct
            import termios
            fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", max(1, rows), max(1, cols), 0, 0))

    def close(self) -> None:
        self._finish()
        if self.proc and self.proc.returncode is None:
            try:
                if os.name == "posix":
                    os.killpg(self.proc.pid, signal.SIGKILL)
                else:
                    self.proc.kill()
            except (ProcessLookupError, PermissionError, OSError):
                pass
        if self.master is not None:
            try:
                os.close(self.master)
            except OSError:
                pass
            self.master = None


class ShellError(RuntimeError):
    pass


class Sessions:
    """A small registry of long-poll sessions (anything with `.used` and `.close()`): a cap on how many, idle ones closed.
    Shared by the browser shells below and the phone's SSH relay (terminal.Relay)."""

    def __init__(self, max_sessions: int, idle: float, error: type[Exception] = RuntimeError, gone: str = "that session has ended") -> None:
        self.max, self.idle, self.error, self.gone = max_sessions, idle, error, gone
        self.items: dict[str, Any] = {}

    def reap(self) -> None:
        now = time.monotonic()
        for sid in [k for k, s in self.items.items() if now - s.used > self.idle]:
            self.items.pop(sid).close()

    def room(self, full: str) -> None:
        """Before opening one more: drop idle ones, then refuse if still at the cap."""
        self.reap()
        if len(self.items) >= self.max:
            raise self.error(full)

    def add(self, item: Any, nbytes: int = 10) -> str:  # noqa: ANN401
        sid = secrets.token_hex(nbytes)
        self.items[sid] = item
        return sid

    def get(self, sid: str) -> Any:  # noqa: ANN401
        s = self.items.get(sid)
        if s is None:
            raise self.error(self.gone)
        s.used = time.monotonic()
        return s

    def close(self, sid: str) -> None:
        s = self.items.pop(sid, None)
        if s is not None:
            s.close()

    def close_all(self) -> None:
        for sid in list(self.items):
            self.close(sid)


class Shells(Sessions):
    def __init__(self, max_sessions: int = 4) -> None:
        super().__init__(max_sessions, IDLE, ShellError, "that shell has ended")

    async def open(self, argv: list[str], rows: int = 24, cols: int = 80) -> str:
        self.room(f"too many shells open (max {self.max})")
        sh = Shell(argv)
        await sh.start(rows, cols)
        return self.add(sh)
