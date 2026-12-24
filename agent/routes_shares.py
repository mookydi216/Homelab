"""Share-link routes (F3): an account makes, lists and revokes links to its own files and folders;
a manager sees and revokes everyone's. The links themselves are served by shares.ShareServer."""

from __future__ import annotations

import asyncio
import os
import secrets
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import cloud as cloud_mod
import shares as shares_mod
from routes_cloud import _needs, profile_session
from server_app import app, auth, cloud, drop_owner, drops, manager_auth, profiles, security, share_links, share_url


def _with_url(s: dict[str, Any]) -> dict[str, Any]:
    return {**s, "url": share_url(s["token"])}


@app.post("/v1/cloud/share", dependencies=[Depends(auth)])
async def share_create(request: Request) -> Any:  # noqa: ANN401
    """{path, days, password?, max_downloads?, upload?} -> the new link."""
    name = profile_session(request); _needs(name, "cloud")
    b = await request.json()
    path = str(b.get("path", "")).strip("/")
    try:
        target = Path(cloud.abspath(name, path))
    except cloud_mod.CloudError as e:
        raise HTTPException(400, str(e)) from None
    if not target.exists():
        raise HTTPException(404, "no such file or folder")
    try:
        s = share_links.create(name, path, target.is_dir(), days=int(b.get("days", 7)),
                               password=str(b.get("password", "") or ""), max_downloads=int(b.get("max_downloads", 0) or 0),
                               upload=bool(b.get("upload", False)))
    except (shares_mod.ShareError, ValueError) as e:
        raise HTTPException(400, str(e)) from None
    security.log("share", f"{name} shared /{path} for {int(b.get('days', 7))} day(s)", request.headers.get("x-device-id", ""))
    out = _with_url(s)
    if not out["url"]:
        out["warning"] = "no tunnel or public_url yet - the link only works once the server is reachable from outside"
    return out


@app.post("/v1/cloud/receive", dependencies=[Depends(auth)])
async def receive_link_create(request: Request) -> Any:  # noqa: ANN401
    """{folder?, days (0 = never expires), password?, max_files?, max_mb?} -> a link other people use to SEND you
    files (R6). With no limits it is unlimited; with max_files and/or max_mb it is BLOCKED once it has taken that
    much, until a manager unlocks it. They see an upload box only. Every file is virus-scanned; simple types land in `folder` (default
    "Received"), anything else waits for a manager's Approve showing its name and type."""
    name = profile_session(request); _needs(name, "cloud"); _needs(name, "receive")
    b = await request.json()
    folder = str(b.get("folder", "") or "Received").strip("/")
    try:
        cloud.mkdir(name, folder)
        s = share_links.create(name, folder, True, days=int(b.get("days", 7)), password=str(b.get("password", "") or ""),
                               max_downloads=int(b.get("max_files", 0) or 0), kind="drop",
                               max_bytes=int(float(b.get("max_mb", 0) or 0) * 1024 * 1024),
                               sender_cap=(int(float(b.get("sender_mb", 1024) or 1024) * 1024 * 1024) if b.get("senders") else 0))
    except (shares_mod.ShareError, cloud_mod.CloudError, ValueError) as e:
        raise HTTPException(400, str(e)) from None
    security.log("share", f"{name} made a receive link into /{folder}", request.headers.get("x-device-id", ""))
    out = _with_url(s)
    if not out["url"]:
        out["warning"] = "no tunnel or public_url yet - the link only works once the server is reachable from outside"
    return out


@app.put("/v1/upload", dependencies=[Depends(auth)])
async def uploader_send(request: Request, name: str) -> Any:  # noqa: ANN401
    """An "Uploader" account (permission `upload`) sends the owner one file - the same scan, simple-type
    and approval rules as a receive link (R7). It lands in `Received from <account>` in the owner's cloud."""
    sender = profile_session(request); _needs(sender, "upload")
    owner = drop_owner()
    if not owner:
        raise HTTPException(409, "nobody is set up to receive files yet")
    fname = os.path.basename(name.replace("\\", "/")).strip()
    if not fname or fname.startswith(".") or fname.endswith(".part") or len(fname) > 160:
        raise HTTPException(400, "bad file name")
    data = await request.body()
    if not data or len(data) > shares_mod.DROP_MAX:
        raise HTTPException(413 if data else 400, "empty file" if not data else "file too big")
    # One room calculation for every upload path: the frozen-drive guard and the unlimited-quota cap live here.
    from server_app import _share_room  # local import: routes are loaded while server_app is still starting
    try:
        room = await asyncio.to_thread(_share_room, owner)
    except shares_mod.ShareError as e:
        raise HTTPException(409, str(e)) from None
    if len(data) > room:
        raise HTTPException(413, "the owner's cloud is full")
    tmp = drops.incoming_dir(owner) / (secrets.token_hex(8) + ".part")
    await asyncio.to_thread(tmp.write_bytes, data)
    res = await drops.receive(owner, "uploader:" + sender, "Received from " + sender, fname, tmp, "account " + sender)
    if res["state"] == "rejected":
        raise HTTPException(422, res["detail"])
    return {"state": res["state"], "detail": res.get("detail", "received")}


@app.get("/v1/cloud/receive/waiting", dependencies=[Depends(auth)])
async def receive_waiting(request: Request) -> Any:  # noqa: ANN401
    """Files sent to this account that wait for a manager's OK (name, type, size)."""
    name = profile_session(request); _needs(name, "cloud")
    return {"waiting": [{k: d[k] for k in ("name", "label", "size", "ip", "scanned", "created")} for d in drops.pending(name)]}


@app.get("/v1/cloud/receive/summary", dependencies=[Depends(auth)])
async def receive_summary(request: Request) -> Any:  # noqa: ANN401
    """A status card: waiting files, total size, unscanned count, owners and oldest age."""
    name = profile_session(request); _needs(name, "cloud")
    return drops.summary(name)


@app.get("/v1/cloud/receive/ordered", dependencies=[Depends(auth)])
async def receive_ordered(request: Request, newest: int = 0) -> Any:  # noqa: ANN401
    """Pending files in a stable order (oldest first by default - those expire soonest)."""
    name = profile_session(request); _needs(name, "cloud")
    return {"waiting": [{**d, "age": drops.human_age(d.get("created", 0))} for d in drops.sorted(name, bool(newest))]}


@app.get("/v1/cloud/receive/by-type", dependencies=[Depends(auth)])
async def receive_by_type(request: Request) -> Any:  # noqa: ANN401
    """Pending files grouped by what they are, with counts and sizes."""
    name = profile_session(request); _needs(name, "cloud")
    return {"types": drops.by_type(name)}


@app.get("/v1/cloud/receive/needs-attention", dependencies=[Depends(auth)])
async def receive_needs_attention(request: Request) -> Any:  # noqa: ANN401
    """Waiting files a manager should look at first: those that were not virus-scanned."""
    name = profile_session(request); _needs(name, "cloud")
    return {"waiting": [drops.describe(d) for d in drops.needs_attention(name)]}


def _own_drop(request: Request, token: str) -> str:
    name = profile_session(request); _needs(name, "cloud")
    link = share_links.get(token)
    if not link or link.get("kind") != "drop" or link["owner"] != name:
        raise HTTPException(404, "no such link")
    return name


@app.get("/v1/cloud/receive/{token}/senders", dependencies=[Depends(auth)])
async def receive_senders(request: Request, token: str) -> Any:  # noqa: ANN401
    """Who has sent through a sender-mode receive link (each browser is remembered by a cookie): how much, and the latest files."""
    _own_drop(request, token)
    return {"senders": share_links.senders(token), "cap": (share_links.get(token) or {}).get("sender_cap", 0)}


@app.post("/v1/cloud/receive/{token}/senders/{sid}", dependencies=[Depends(auth)])
async def receive_sender_set(request: Request, token: str, sid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{blocked: bool} stops or lets a sender carry on; {remove: true} forgets them (they get a new identity next visit)."""
    _own_drop(request, token)
    ok = share_links.sender_remove(token, sid) if body.get("remove") else share_links.sender_block(token, sid, bool(body.get("blocked", True)))
    if not ok:
        raise HTTPException(404, "no such sender")
    return {"ok": True}


@app.get("/v1/cloud/shares", dependencies=[Depends(auth)])
async def share_list(request: Request) -> Any:  # noqa: ANN401
    name = profile_session(request); _needs(name, "cloud")
    return {"shares": [_with_url(s) for s in share_links.list(name)]}


@app.delete("/v1/cloud/shares/{token}", dependencies=[Depends(auth)])
async def share_revoke(request: Request, token: str) -> Any:  # noqa: ANN401
    name = profile_session(request); _needs(name, "cloud")
    if not share_links.revoke(token, owner=name):
        raise HTTPException(404, "no such link")
    return {"ok": True}


@app.get("/v1/manager/shares", dependencies=[Depends(manager_auth)])
async def share_list_all() -> Any:  # noqa: ANN401
    return {"shares": [_with_url(s) for s in share_links.list()]}


@app.post("/v1/manager/shares/{token}/unlock", dependencies=[Depends(manager_auth)])
async def share_unlock(request: Request, token: str) -> Any:  # noqa: ANN401
    """A manager lets a blocked receive link carry on (its file and size counters start again from zero)."""
    if not share_links.unlock(token):
        raise HTTPException(404, "no such link")
    security.log("share", "a manager unlocked a receive link", request.headers.get("x-device-id", ""))
    return {"ok": True}


@app.delete("/v1/manager/shares/{token}", dependencies=[Depends(manager_auth)])
async def share_revoke_any(request: Request, token: str) -> Any:  # noqa: ANN401
    if not share_links.revoke(token):
        raise HTTPException(404, "no such link")
    security.log("share", "a manager removed a share link", request.headers.get("x-device-id", ""))
    return {"ok": True}
