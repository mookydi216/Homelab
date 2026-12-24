"""Saved pages (see pages.py): the phone's share menu sends a link, the server keeps a copy, the app reads it later."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import Depends, HTTPException, Request, Response

import pages as pages_mod
from routes_cloud import _needs, profile_session
from server_app import CONFIG_PATH, app, auth, security

pages = pages_mod.PageStore(CONFIG_PATH.parent / "pages")
OWNER = "_owner"  # the paired device's own folder (no account signed in)


def _who(request: Request) -> str:
    """The owner's saved pages, or - signed in to an account with the `notes` switch - that account's own."""
    if not request.headers.get("x-profile-session"):
        return OWNER
    name = profile_session(request)
    _needs(name, "notes")
    return "acct-" + name


@app.post("/v1/pages", dependencies=[Depends(auth)])
async def page_save(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{url} -> the server downloads that web page and keeps a copy to read later."""
    who = _who(request)
    try:
        meta = await asyncio.to_thread(pages.save, who, str(body.get("url", "")))
    except pages_mod.PageError as e:
        raise HTTPException(400, str(e)) from None
    security.log("pages", f"saved {meta['url']}", request.headers.get("x-device-id", ""))
    return meta


@app.get("/v1/pages", dependencies=[Depends(auth)])
async def page_list(request: Request, q: str = "") -> Any:  # noqa: ANN401
    return {"pages": await asyncio.to_thread(pages.list, _who(request), q)}


@app.get("/v1/pages/{pid}", dependencies=[Depends(auth)])
async def page_get(request: Request, pid: str) -> Any:  # noqa: ANN401
    try:
        data = await asyncio.to_thread(pages.read, _who(request), pid)
    except (FileNotFoundError, pages_mod.PageError):
        raise HTTPException(404) from None
    return Response(data, media_type="text/html; charset=utf-8", headers={"x-content-type-options": "nosniff"})


@app.delete("/v1/pages/{pid}", dependencies=[Depends(auth)])
async def page_delete(request: Request, pid: str) -> Any:  # noqa: ANN401
    try:
        gone = await asyncio.to_thread(pages.delete, _who(request), pid)
    except pages_mod.PageError:
        raise HTTPException(404) from None
    if not gone:
        raise HTTPException(404)
    return {}
