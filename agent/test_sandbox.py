import asyncio
import os
import shutil
import sys

import pytest

import sandbox as sb
import seqshell as ss

posix_only = pytest.mark.skipif(os.name != "posix" or not shutil.which("sh"), reason="needs a POSIX shell")


def test_run_args_are_locked_down():
    a = sb.run_args("n", "alpine:3.20", 600, False, sb.LIMITS)
    j = " ".join(a)
    assert "--cap-drop ALL" in j and "--network none" in j and "--read-only" in j and "no-new-privileges" in j
    assert "--memory 256m" in j and "--pids-limit 128" in j and a[-3:] == ["sh", "-c", "sleep 600"] and "--user 1000:1000" in j
    assert "--network none" not in " ".join(sb.run_args("n", "alpine:3.20", 60, True, sb.LIMITS))


def test_create_rules(monkeypatch):
    calls = []

    async def fake(*args, timeout=60):
        calls.append(args)
        return 0, "abc\n"
    monkeypatch.setattr(sb, "_docker", fake)
    s = sb.Sandboxes({"max": 3})

    async def go():
        with pytest.raises(sb.SandboxError):
            await s.create("anna", "evil/image")
        with pytest.raises(sb.SandboxError):
            await s.create("anna", "alpine:3.20", network=True)  # not allowed unless the owner switched it on
        c = await s.create("anna", "alpine:3.20", minutes=999)
        assert s.items[c["id"]]["expires"] - s.items[c["id"]]["created"] <= 60 * 60 + 1  # capped by max_minutes
        await s.create("anna", "alpine:3.20")
        with pytest.raises(sb.SandboxError):
            await s.create("anna", "alpine:3.20")  # two per person
        with pytest.raises(KeyError):
            s.owned(c["id"], "bob")
        r = await s.run_once(c["id"], "anna", "echo hi")
        assert calls[-1][0] == "exec" and r["code"] == 0
        await s.destroy(c["id"], "anna")
        assert [x["id"] for x in s.list("anna")] != [c["id"]]
    asyncio.run(go())


@posix_only
def test_seqshell_survives_lost_responses():
    async def go():
        sh = ss.Shell(["sh"])
        await sh.start()
        await sh.send(b"echo first\n")
        got = b""
        nxt = 0
        for _ in range(20):
            r = await sh.recv(nxt, 0.3)
            got += r["data"]
            nxt = r["next"]
            if b"first" in got:
                break
        assert b"first" in got
        await sh.send(b"echo second\n")
        r1 = await sh.recv(nxt, 2)           # this response is "lost" ...
        r2 = await sh.recv(nxt, 2)           # ... the browser asks again with the same ack
        assert r1["data"] == r2["data"] and b"second" in r1["data"]
        # retried input is not typed twice
        at = sh.sent
        await sh.send(b"echo third\n", at)
        await sh.send(b"echo third\n", at)   # same batch again (response was lost)
        out = b""
        n = r1["next"]
        for _ in range(20):
            r = await sh.recv(n, 0.3)
            out += r["data"]
            n = r["next"]
            if out.count(b"third") >= 2:
                break
        await asyncio.sleep(0.3)
        r = await sh.recv(n, 0.3)
        out += r["data"]
        assert out.count(b"third") == 2  # the typed line is echoed once and printed once, not four times
        await sh.send(b"exit\n")
        for _ in range(20):
            r = await sh.recv(n, 0.3)
            n = r["next"]
            if r["eof"]:
                break
        assert r["eof"]
        sh.close()
    asyncio.run(go())


@posix_only
def test_seqshell_long_paste_and_flood():
    async def go():
        sh = ss.Shell(["sh", "-c", "stty raw -echo; echo go; head -c 60000 | wc -c; yes | head -c 5000000; sleep 5"])
        await sh.start()
        while b"go" not in sh.out:
            await asyncio.sleep(0.02)
        assert await sh.send(b"x" * 60000) == 60000      # more than a terminal takes at once
        for _ in range(100):
            if sh.base > 0 and sh.base + len(sh.out) > 5000000:
                break
            await asyncio.sleep(0.05)
        assert sh.base > 0 and len(sh.out) <= ss.MAX_UNACKED      # nobody reads: memory stays bounded
        r = await sh.recv(0, 0.1)
        assert r["data"] and r["next"] == sh.base + len(r["data"])
        sh.close()
    asyncio.run(go())


@posix_only
def test_shells_limit():
    async def go():
        s = ss.Shells(max_sessions=1)
        sid = await s.open(["sh"])
        with pytest.raises(RuntimeError):
            await s.open(["sh"])
        s.close(sid)
        with pytest.raises(ss.ShellError):
            s.get(sid)
    asyncio.run(go())


@posix_only
def test_routes_owner_isolation_and_terminal(monkeypatch):
    """The browser terminal: only the owner reaches a container and its shell; output survives a repeated recv."""
    import base64

    from fastapi import HTTPException

    import server_app
    server_app.load_routes()
    import routes_sandbox as rs

    async def fake(*args, timeout=60):
        return 0, "ok\n"
    monkeypatch.setattr(sb, "_docker", fake)
    s = sb.Sandboxes({"max": 4})
    monkeypatch.setattr(rs, "sandboxes", s)
    monkeypatch.setattr(rs, "profile_session", lambda r: r.headers["x-profile-session"])
    monkeypatch.setattr(rs, "_needs", lambda n, p: None if n in ("anna", "bob") else (_ for _ in ()).throw(HTTPException(403, "no")))
    monkeypatch.setattr(sb.shutil, "which", lambda n: "/bin/sh" if n == "docker" else shutil.which(n))

    async def sh_instead(argv, rows=24, cols=80):  # "docker exec -it ..." -> a plain local shell
        return await ss.Shells.open(s.shells, ["sh"], rows, cols)
    monkeypatch.setattr(s.shells, "open", sh_instead)

    class Req:
        def __init__(self, who, body=None):
            self.headers = {"x-profile-session": who} if who else {"x-device-kind": "phone", "x-device-id": "other"}
            self._b = body or {}

        async def json(self):
            return self._b

    async def go():
        c = await rs.sandbox_create(Req("anna", {"image": "alpine:3.20", "minutes": 5}))
        with pytest.raises(HTTPException):
            await rs.sandbox_create(Req("eve", {"image": "alpine:3.20"}))         # no 'sandbox' switch
        monkeypatch.setattr(rs.security, "devices", lambda: [{"id": "mgr"}])
        monkeypatch.setattr(rs.security, "is_manager", lambda d: d == "mgr")
        with pytest.raises(HTTPException):
            await rs.sandbox_list(Req(None))                                        # a phone that is not a manager
        assert [x["id"] for x in (await rs.sandbox_list(Req("bob")))["sandboxes"]] == []
        sid = (await rs.sandbox_shell(Req("anna", {"rows": 30, "cols": 100}), c["id"]))["sid"]
        with pytest.raises(HTTPException) as e:
            await rs.sandbox_recv(Req("bob"), sid, 0, 0)                            # bob can't read anna's terminal
        assert e.value.status_code == 404
        at = (await rs.sandbox_send(Req("anna", {"d": base64.b64encode(b"echo hel''lo\n").decode(), "at": 0}), sid))["at"]
        assert (await rs.sandbox_send(Req("anna", {"d": base64.b64encode(b"echo hel''lo\n").decode(), "at": 0}), sid))["at"] == at  # a retry is not typed twice
        out, ack = b"", 0
        for _ in range(30):
            r = await rs.sandbox_recv(Req("anna"), sid, ack, 0.3)
            out += base64.b64decode(r["d"])
            if out.count(b"hello") >= 1:
                break
            ack = r["next"]
        assert out.count(b"hello") == 1
        again = await rs.sandbox_recv(Req("anna"), sid, 0, 0)  # a lost answer: asking again from 0 gives the same bytes
        assert b"hello" in base64.b64decode(again["d"])
        await rs.sandbox_delete(Req("anna"), c["id"])                               # deleting the box ends its shells
        with pytest.raises(HTTPException):
            await rs.sandbox_recv(Req("anna"), sid, 0, 0)
    asyncio.run(go())
