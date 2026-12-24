"""The phone's SSH relay (terminal.py), against a small local echo server standing in for sshd.

Run: python test_terminal.py
"""

from __future__ import annotations

import asyncio

import terminal
from terminal import Relay, TerminalError


async def _echo_server() -> tuple[asyncio.AbstractServer, int]:
    async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        w.write(b"SSH-2.0-test\r\n")
        while data := await r.read(1024):
            if data == b"bye":
                break
            w.write(data.upper())
            await w.drain()
        w.close()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


async def _relay_roundtrip() -> None:
    srv, port = await _echo_server()
    relay = Relay(port)
    sid = await relay.open()
    assert (await relay.recv(sid))["data"] == b"SSH-2.0-test\r\n"
    await relay.send(sid, b"hello")
    got = b""
    while len(got) < 5:
        got += (await relay.recv(sid, 2))["data"]
    assert got == b"HELLO"
    quiet = await relay.recv(sid, 0.2)            # nothing waiting: returns empty, not an error
    assert quiet == {"data": b"", "eof": False}
    await relay.send(sid, b"bye")                 # the server hangs up
    r = await relay.recv(sid, 2)
    assert r["eof"] and sid not in relay.items
    try:
        await relay.recv(sid)
        raise AssertionError("ended session still answered")
    except TerminalError:
        pass
    srv.close()


async def _limits() -> None:
    srv, port = await _echo_server()
    relay = Relay(port)
    sids = [await relay.open() for _ in range(terminal.MAX_SESSIONS)]
    try:
        await relay.open()
        raise AssertionError("opened more sessions than allowed")
    except TerminalError:
        pass
    relay.close(sids[0])
    await relay.open()                            # room again after closing one
    relay.close_all()
    assert not relay.items
    srv.close()
    try:
        await Relay(1).open()                     # nothing listening: a clear error
        raise AssertionError("connected to a closed port")
    except TerminalError as e:
        assert "SSH server" in str(e)


def test_relay_roundtrip() -> None:
    asyncio.run(_relay_roundtrip())


def test_limits_and_errors() -> None:
    asyncio.run(_limits())


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"  ok  {t.__name__}")
    print(f"\n{len(tests)}/{len(tests)} terminal tests passed")
