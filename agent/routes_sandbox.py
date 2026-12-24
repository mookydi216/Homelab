"""Throw-away Linux containers with a terminal in the browser (and on a manager phone).

Accounts need the `sandbox` switch and see only their own containers; a manager phone sees all. The terminal is a
long-poll (seqshell): `recv` carries an `ack` offset and `send` an `at` counter, so a response or request lost in
the tunnel is simply repeated - no output is lost and no keystroke is typed twice.
"""

from __future__ import annotations

import base64
from typing import Any

from fastapi import Depends, HTTPException, Request

import sandbox as sandbox_mod
from routes_cloud import _needs, profile_session
from server_app import app, auth, security
from server_config import CFG

sandboxes = sandbox_mod.Sandboxes(dict(CFG.get("sandbox") or {}))
_cleaned = {"done": False}


def _who(request: Request) -> str | None:
    """The account that owns the containers this caller sees; None = a manager phone or the PC password (sees all)."""
    if request.headers.get("x-profile-session"):
        name = profile_session(request)
        _needs(name, "sandbox")
        return name
    did, kind = request.headers.get("x-device-id", ""), request.headers.get("x-device-kind", "")
    if kind == "web" or (kind in ("phone", "watch") and (not security.devices() or security.is_manager(did))):
        return None  # "web" without an account session = the PC password itself (set by the web UI, not the browser)
    raise HTTPException(403, "sandboxes need the 'sandbox' switch or a manager phone")


def _err(e: Exception) -> HTTPException:
    if isinstance(e, KeyError):
        return HTTPException(404, "that sandbox or terminal has ended")
    return HTTPException(400, str(e))


@app.get("/v1/sandbox", dependencies=[Depends(auth)])
async def sandbox_list(request: Request) -> Any:  # noqa: ANN401
    who = _who(request)
    if not _cleaned["done"]:  # once after a restart: containers left by the previous run
        _cleaned["done"] = True
        await sandboxes.cleanup_orphans()
    return {**sandboxes.status(), "sandboxes": sandboxes.list(who)}


@app.post("/v1/sandbox", dependencies=[Depends(auth)])
async def sandbox_create(request: Request) -> Any:  # noqa: ANN401
    """{image, minutes, network}"""
    who = _who(request)
    b = await request.json()
    try:
        c = await sandboxes.create(who or "manager", str(b.get("image", "")), int(b.get("minutes", 20)), bool(b.get("network", False)))
    except (sandbox_mod.SandboxError, ValueError) as e:
        raise _err(e) from None
    security.log("sandbox", f"{who or 'a manager'} opened a sandbox ({c['image']})", request.headers.get("x-device-id", ""))
    return c


@app.delete("/v1/sandbox/{cid}", dependencies=[Depends(auth)])
async def sandbox_delete(request: Request, cid: str) -> Any:  # noqa: ANN401
    try:
        await sandboxes.destroy(cid, _who(request))
    except (KeyError, sandbox_mod.SandboxError) as e:
        raise _err(e) from None
    return {"ok": True}


@app.post("/v1/sandbox/{cid}/run", dependencies=[Depends(auth)])
async def sandbox_run(request: Request, cid: str) -> Any:  # noqa: ANN401
    """{cmd, timeout}: one command, its output (for the phone, which has no full terminal here)."""
    b = await request.json()
    try:
        return await sandboxes.run_once(cid, _who(request), str(b.get("cmd", "")), int(b.get("timeout", 30)))
    except (KeyError, sandbox_mod.SandboxError, ValueError) as e:
        raise _err(e) from None


@app.post("/v1/sandbox/{cid}/shell", dependencies=[Depends(auth)])
async def sandbox_shell(request: Request, cid: str) -> Any:  # noqa: ANN401
    """{rows, cols} -> {sid}: a terminal inside the container."""
    b = await request.json()
    try:
        return {"sid": await sandboxes.shell(cid, _who(request), int(b.get("rows", 24)), int(b.get("cols", 80)))}
    except (KeyError, sandbox_mod.SandboxError, RuntimeError, ValueError) as e:
        raise _err(e) from None


def _shell(request: Request, sid: str):  # noqa: ANN202
    try:
        return sandboxes.own_shell(sid, _who(request))
    except (KeyError, RuntimeError) as e:
        raise _err(KeyError(sid)) from e


@app.post("/v1/sandbox/shell/{sid}/send", dependencies=[Depends(auth)])
async def sandbox_send(request: Request, sid: str) -> Any:  # noqa: ANN401
    """{d: base64 keystrokes, at: bytes the browser already had accepted} -> {at}"""
    sh = _shell(request, sid)
    b = await request.json()
    try:
        data = base64.b64decode(str(b.get("d", "")))
    except ValueError:
        raise HTTPException(400, "bad data") from None
    at = b.get("at")
    return {"at": await sh.send(data[:65536], int(at) if at is not None else None)}


@app.get("/v1/sandbox/shell/{sid}/recv", dependencies=[Depends(auth)])
async def sandbox_recv(request: Request, sid: str, ack: int = 0, wait: float = 20) -> Any:  # noqa: ANN401
    """Output after byte `ack` (waits up to `wait` s). Repeat with the same ack after a lost answer."""
    r = await _shell(request, sid).recv(max(0, ack), min(max(wait, 0), 25))
    return {"d": base64.b64encode(r["data"]).decode(), "next": r["next"], "eof": r["eof"]}


@app.post("/v1/sandbox/shell/{sid}/resize", dependencies=[Depends(auth)])
async def sandbox_resize(request: Request, sid: str) -> Any:  # noqa: ANN401
    b = await request.json()
    _shell(request, sid).resize(int(b.get("rows", 24)), int(b.get("cols", 80)))
    return {"ok": True}


@app.delete("/v1/sandbox/shell/{sid}", dependencies=[Depends(auth)])
async def sandbox_shell_close(request: Request, sid: str) -> Any:  # noqa: ANN401
    _shell(request, sid)
    sandboxes.shells.close(sid)
    sandboxes.shell_owner.pop(sid, None)
    return {"ok": True}
