"""Asks for a one-time ticket for the LAN fast-sync socket (lansock.py). Over the normal encrypted API only."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException

from server_app import app, auth

LANSOCK: dict[str, Any] = {"sock": None}  # set by server_app's startup when [lansock] is enabled


@app.get("/v1/lansock", dependencies=[Depends(auth)])
async def lansock_ticket() -> Any:  # noqa: ANN401
    sock = LANSOCK["sock"]
    if sock is None:
        raise HTTPException(404, "LAN fast-sync is off on this server")
    try:
        return {"port": sock.port, "ticket": sock.tickets.issue(), "ttl": 60}
    except OverflowError as e:
        raise HTTPException(429, str(e)) from None
