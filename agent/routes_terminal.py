"""The phone's SSH terminal: a byte relay from the encrypted channel to this PC's own sshd.
"""

from __future__ import annotations

import base64
import re
from typing import Any

from fastapi import Depends, HTTPException, Request

import terminal as terminal_mod

from server_config import CFG
from server_app import app, auth, device_keys, manager_auth, security


# --------------------------------------------------------------------------- SSH terminal in the phone app
# The phone's SSH client talks to this PC's sshd through the encrypted channel (see terminal.py), so it
# works away from home too. Manager devices only; SSH still checks the phone's key and the account.


term_relay = terminal_mod.Relay(int(CFG.get("ssh_port", 22)))


def _term(e: Exception) -> HTTPException:
    return HTTPException(409, str(e))


@app.post("/v1/terminal/open", dependencies=[Depends(manager_auth)])
async def terminal_open(request: Request) -> Any:  # noqa: ANN401
    try:
        sid = await term_relay.open()
    except terminal_mod.TerminalError as e:
        raise _term(e) from None
    security.log("terminal", "SSH terminal opened from the app", request.headers.get("x-device-id", ""))
    return {"sid": sid}


@app.post("/v1/terminal/{sid}/send", dependencies=[Depends(manager_auth)])
async def terminal_send(sid: str, request: Request) -> Any:  # noqa: ANN401
    try:
        await term_relay.send(sid, base64.b64decode(str((await request.json()).get("d", ""))))
    except terminal_mod.TerminalError as e:
        raise _term(e) from None
    except (OSError, ValueError):
        raise HTTPException(409, "the SSH connection has closed") from None
    return {"ok": True}


@app.get("/v1/terminal/{sid}/recv", dependencies=[Depends(manager_auth)])
async def terminal_recv(sid: str, wait: float = 20) -> Any:  # noqa: ANN401
    try:
        r = await term_relay.recv(sid, wait)
    except terminal_mod.TerminalError as e:
        raise _term(e) from None
    return {"d": base64.b64encode(r["data"]).decode(), "eof": r["eof"]}


@app.delete("/v1/terminal/{sid}", dependencies=[Depends(manager_auth)])
async def terminal_close(sid: str) -> Any:  # noqa: ANN401
    term_relay.close(sid)
    return {"ok": True}


# --------------------------------------------------------------------------- the same terminal, to a retro handheld
# The console calls in (retro-sync-client.py, "Control from the phone") and runs its own sshd for each session, so this
# works through the tunnel and nothing listens on the console's network. The phone uses the four routes above.


consoles = terminal_mod.Consoles()
PUBKEY = re.compile(r"(ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) [A-Za-z0-9+/=]{40,1500}")


@app.post("/v1/retro/shell/open", dependencies=[Depends(manager_auth)])
async def console_open(request: Request) -> Any:  # noqa: ANN401
    """{device, key}: ring that console. `key` = the phone's public SSH key, the only one that session accepts."""
    b = await request.json()
    device, key = str(b.get("device") or ""), str(b.get("key") or "").strip()
    if not PUBKEY.fullmatch(key):
        raise HTTPException(400, "that is not an SSH key")
    user = consoles.user(device)
    if not user:
        raise HTTPException(409, "the console is not waiting for you. Is it on, with Wi-Fi, and is Control from the phone "
                                 "switched on in Homelab Retro > Device?")
    try:
        sid = term_relay.open_line(device)
    except terminal_mod.TerminalError as e:
        raise _term(e) from None
    consoles.ring(device, {"sid": sid, "key": key})
    name = next((str(k.get("name") or "") for k in device_keys.list() if k.get("id") == device), "")
    security.log("terminal", f"SSH terminal opened to {name or 'a handheld'}", request.headers.get("x-device-id", ""))
    return {"sid": sid, "user": user}


def _console(request: Request) -> str:
    """The calling handheld. Its id comes from the key its request was sealed with, not from the request."""
    device = request.headers.get("x-device-id", "")
    if not any(k.get("id") == device and k.get("kind") == "retro" for k in device_keys.list()):
        raise HTTPException(403, "only for handhelds")
    return device


def _line(sid: str, request: Request) -> Any:  # noqa: ANN401
    try:
        return term_relay.line(sid, _console(request))
    except terminal_mod.TerminalError as e:
        raise HTTPException(410, str(e)) from None


@app.get("/v1/retro/shell/wait", dependencies=[Depends(auth)])
async def console_wait(request: Request, user: str = "", wait: float = 45) -> Any:  # noqa: ANN401
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user):
        raise HTTPException(400, "bad user name")
    return {"calls": await consoles.wait(_console(request), user, wait)}


@app.post("/v1/retro/shell/off", dependencies=[Depends(auth)])
async def console_off(request: Request) -> Any:  # noqa: ANN401
    consoles.off(_console(request))
    return {"ok": True}


@app.post("/v1/retro/shell/{sid}/send", dependencies=[Depends(auth)])
async def console_send(sid: str, request: Request) -> Any:  # noqa: ANN401
    """{at, d, eof}: output from byte `at` on. Answers how much has arrived in all."""
    line, b = _line(sid, request), await request.json()
    try:
        return {"got": await line.from_console(int(b.get("at") or 0), base64.b64decode(str(b.get("d") or "")), bool(b.get("eof")))}
    except terminal_mod.TerminalError as e:
        raise _term(e) from None
    except (TypeError, ValueError):
        raise HTTPException(400, "bad data") from None


@app.get("/v1/retro/shell/{sid}/recv", dependencies=[Depends(auth)])
async def console_recv(sid: str, request: Request, ack: int = 0, wait: float = 45) -> Any:  # noqa: ANN401
    r = await _line(sid, request).to_console(ack, wait)
    return {"d": base64.b64encode(r["data"]).decode(), "at": r["at"], "eof": r["eof"]}
