"""The list of server-driven screens (see panels.py) and one screen's layout."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException, Request

import panels

from routes_cloud import profile_session
from server_app import app, auth, profiles, security


def _caller(request: Request) -> tuple[bool, set[str] | None]:
    """(is a manager, the account's switches or None for an owner device)."""
    if request.headers.get("x-profile-session"):
        return False, set(profiles.perms(profile_session(request)))
    did, kind = request.headers.get("x-device-id", ""), request.headers.get("x-device-kind", "")
    manager = kind in ("phone", "watch") and (not security.devices() or security.is_manager(did))
    return manager, None


@app.get("/v1/panels", dependencies=[Depends(auth)])
async def panels_list(request: Request) -> Any:  # noqa: ANN401
    return {"panels": panels.listing(*_caller(request))}


@app.get("/v1/panel/{pid}", dependencies=[Depends(auth)])
async def panel_get(request: Request, pid: str) -> Any:  # noqa: ANN401
    if pid.startswith("prog-"):   # custom programs (programs.py) draw through the same panel screen
        import programs
        if not _caller(request)[0] or pid[5:] not in programs.BY_ID:
            raise HTTPException(404, "no such screen")
        return programs.panel(pid[5:])
    p = panels.get(pid, *_caller(request))
    if p is None:
        raise HTTPException(404, "no such screen")
    return p
