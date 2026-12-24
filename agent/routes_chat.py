"""Claude chat for accounts and the owner (R8): see chat_claude.py. The web UI and the phone app both use these."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException, Request

import chat_claude
from host_monitor import CLAUDE_CWD
from routes_cloud import profile_session
from server_app import app, auth, manager_auth, profiles
from server_config import CONFIG_PATH

hub = chat_claude.ChatHub(CONFIG_PATH.parent / "chat-work")


def _chat(request: Request) -> chat_claude.Chat:
    """The caller's conversation at the level their switches give: the owner's device gets full Claude."""
    if request.headers.get("x-profile-session"):
        who = profile_session(request)
        level = "full" if profiles.has_perm(who, "ai_full") else "basic" if profiles.has_perm(who, "ai") else ""
    else:
        who, level = "_owner", "full"
    if not level:
        raise HTTPException(403, "this profile lacks the 'ai' permission")
    return hub.get(who, level, CLAUDE_CWD)


@app.get("/v1/chat", dependencies=[Depends(auth)])
async def chat_view(request: Request, after: int = -1) -> Any:  # noqa: ANN401
    return _chat(request).view(after)


@app.post("/v1/chat", dependencies=[Depends(auth)])
async def chat_ask(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    text = str(body.get("x", "")).strip()
    if not text:
        raise HTTPException(400, "type a message")
    try:
        await _chat(request).ask(text[:8000], bool(body.get("new")))
    except ImportError:
        raise HTTPException(503, "Claude isn't set up on this server") from None
    return {}


@app.post("/v1/chat/perm", dependencies=[Depends(auth)])
async def chat_perm(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Answer a tool request of your own chat - the owner only; an account's tools wait for a manager."""
    if request.headers.get("x-profile-session"):
        raise HTTPException(403, "a manager has to approve this")
    if not _chat(request).answer(body):
        raise HTTPException(409, "nothing pending")
    return {}


@app.post("/v1/chat/stop", dependencies=[Depends(auth)])
async def chat_stop(request: Request) -> Any:  # noqa: ANN401
    await _chat(request).stop()
    return {}


@app.get("/v1/manager/chat", dependencies=[Depends(manager_auth)])
async def chat_waiting() -> Any:  # noqa: ANN401
    return {"waiting": hub.waiting()}


@app.post("/v1/manager/chat/perm", dependencies=[Depends(manager_auth)])
async def chat_manager_perm(body: dict[str, Any]) -> Any:  # noqa: ANN401
    chat = hub.chats.get(str(body.get("who", "")))
    if chat is None or not chat.answer(body):
        raise HTTPException(409, "nothing pending")
    return {}
