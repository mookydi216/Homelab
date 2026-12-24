"""Shared Local AI conversations (the full app and the Local AI mini app see the same list).

GET    /v1/aichats?full=1       all conversations, newest first (full=1 includes messages)
GET    /v1/aichats/{cid}        one conversation
POST   /v1/aichats              save/upsert one conversation (last `at` wins)
DELETE /v1/aichats/{cid}        remove one conversation
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import Depends, HTTPException, Request

import aichats
from routes_cloud import _needs, profile_session
from routes_status import hub
from server_app import app, auth


def _scope(request: Request) -> str:
    if request.headers.get("x-profile-session"):
        who = profile_session(request)
        _needs(who, "ai_local")
        return who
    return "_owner"


@app.get("/v1/aichats", dependencies=[Depends(auth)])
async def aichat_list(request: Request, full: bool = False) -> Any:  # noqa: ANN401
    return {"items": await asyncio.to_thread(aichats.list_chats, _scope(request), full)}


@app.get("/v1/aichats/{cid}", dependencies=[Depends(auth)])
async def aichat_get(request: Request, cid: str) -> Any:  # noqa: ANN401
    c = await asyncio.to_thread(aichats.get_chat, _scope(request), cid)
    if c is None:
        raise HTTPException(404, "no such conversation")
    return c


@app.post("/v1/aichats", dependencies=[Depends(auth)])
async def aichat_save(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        saved = await asyncio.to_thread(aichats.save_chat, _scope(request), body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    await hub.bump(True)
    return {"ok": True, "item": saved}


@app.delete("/v1/aichats/{cid}", dependencies=[Depends(auth)])
async def aichat_delete(request: Request, cid: str) -> Any:  # noqa: ANN401
    await asyncio.to_thread(aichats.delete_chat, _scope(request), cid)
    await hub.bump(True)
    return {"ok": True}
