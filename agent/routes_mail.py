"""Email manager routes (mail_manager.py explains it). Managers only - it is the owner's own mail.

  GET    /v1/mail/accounts                      {accounts (passwords masked), presets: {id: {imap, smtp, help}}}
  POST   /v1/mail/accounts {address, password, provider?, imap?, smtp?, ...}   save + test the login
  DELETE /v1/mail/accounts/{aid}
  GET    /v1/mail/summary                       {accounts: [{id, address, unread}]} (cached 5 min per account)
  GET    /v1/mail/{aid}/folders
  GET    /v1/mail/{aid}/list?folder=INBOX&q=&limit=50&before=<uid>&only=unread
  GET    /v1/mail/{aid}/msg/{uid}?folder=INBOX  one message as text (+ attachment names), marked read
  POST   /v1/mail/{aid}/act {folder, uids: [...], action: read|unread|star|unstar|archive|delete|move:<folder>}
  GET    /v1/mail/{aid}/senders?folder=INBOX    who fills the folder (clean-up view)
  POST   /v1/mail/{aid}/unsubscribe {url?, mailto?, one_click?}
  POST   /v1/mail/{aid}/send {to, subject, text, cc?, in_reply_to?}
"""

from __future__ import annotations

import asyncio
import imaplib
from typing import Any

from fastapi import Depends, HTTPException, Request

import mail_manager as mb
from server_app import CONFIG_PATH, app, manager_auth, protect_secret, security

accounts = mb.Accounts(CONFIG_PATH.parent / "mail.json", protect_secret)


def _box(aid: str) -> mb.Mailbox:
    try:
        return mb.Mailbox(accounts.get(aid))
    except KeyError:
        raise HTTPException(404, "no such mail account") from None


async def _run(fn: Any, *a: Any) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(fn, *a)
    except ValueError as e:   # MailError, or an address / subject that cannot be sent
        raise HTTPException(400, str(e)) from None
    except (OSError, imaplib.IMAP4.error) as e:
        raise HTTPException(502, f"mail server: {str(e)[:160]}") from None


@app.get("/v1/mail/accounts", dependencies=[Depends(manager_auth)])
async def mail_accounts() -> Any:  # noqa: ANN401
    return {"accounts": accounts.public(),
            "presets": {k: {"imap": v["imap"], "smtp": v["smtp"], "help": v["help"]} for k, v in mb.PRESETS.items()}}


@app.post("/v1/mail/accounts", dependencies=[Depends(manager_auth)])
async def mail_account_save(body: dict[str, Any], request: Request) -> Any:  # noqa: ANN401
    before = {a["id"]: a for a in accounts.items}
    try:
        saved = accounts.save(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    try:
        unread = await _run(mb.Mailbox(accounts.get(saved["id"])).unread)
    except HTTPException:
        # a login that doesn't work is not kept; an account that was there before stays as it was
        if saved["id"] in before:
            accounts.put_back(before[saved["id"]])
        else:
            accounts.remove(saved["id"])
        raise
    security.log("mail", f"mail account added: {saved['address']}", request.headers.get("x-device-id", ""))
    return {"account": saved, "unread": unread}


@app.delete("/v1/mail/accounts/{aid}", dependencies=[Depends(manager_auth)])
async def mail_account_remove(aid: str) -> Any:  # noqa: ANN401
    return {"ok": accounts.remove(aid)}


@app.get("/v1/mail/summary", dependencies=[Depends(manager_auth)])
async def mail_summary() -> Any:  # noqa: ANN401
    rows = await asyncio.gather(*(asyncio.to_thread(mb.unread_cached, a) for a in accounts.items))
    return {"accounts": [{"id": a["id"], "address": a["address"], "unread": n} for a, n in zip(accounts.items, rows)]}


@app.get("/v1/mail/{aid}/folders", dependencies=[Depends(manager_auth)])
async def mail_folders(aid: str) -> Any:  # noqa: ANN401
    return {"folders": await _run(_box(aid).folders)}


@app.get("/v1/mail/{aid}/list", dependencies=[Depends(manager_auth)])
async def mail_list(aid: str, folder: str = "INBOX", q: str = "", limit: int = 50, before: int = 0, only: str = "") -> Any:  # noqa: ANN401
    return await _run(_box(aid).list, folder, q, limit, before, only)


@app.get("/v1/mail/{aid}/msg/{uid}", dependencies=[Depends(manager_auth)])
async def mail_read(aid: str, uid: int, folder: str = "INBOX") -> Any:  # noqa: ANN401
    out = await _run(_box(aid).read, folder, uid, True)
    mb._unread_cache.pop(aid, None)
    return out


@app.post("/v1/mail/{aid}/act", dependencies=[Depends(manager_auth)])
async def mail_act(aid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    uids = [int(u) for u in (body.get("uids") or [])][:2000]
    n = await _run(_box(aid).act, str(body.get("folder") or "INBOX"), uids, str(body.get("action") or ""))
    mb._unread_cache.pop(aid, None)
    return {"ok": True, "done": n}


@app.get("/v1/mail/{aid}/senders", dependencies=[Depends(manager_auth)])
async def mail_senders(aid: str, folder: str = "INBOX") -> Any:  # noqa: ANN401
    return {"senders": await _run(_box(aid).senders, folder)}


@app.post("/v1/mail/{aid}/unsubscribe", dependencies=[Depends(manager_auth)])
async def mail_unsubscribe(aid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        acct = accounts.get(aid)
    except KeyError:
        raise HTTPException(404, "no such mail account") from None
    info = {k: str(body.get(k) or "") for k in ("url", "mailto", "one_click") if body.get(k)}
    res = await _run(mb.unsubscribe, info, acct)
    return {"ok": True, "result": res}


@app.post("/v1/mail/{aid}/send", dependencies=[Depends(manager_auth)])
async def mail_send(aid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    to = str(body.get("to") or "").strip()
    if "@" not in to:
        raise HTTPException(400, "who is it to?")
    await _run(_box(aid).send, to, str(body.get("subject") or ""), str(body.get("text") or ""),
               str(body.get("in_reply_to") or ""), str(body.get("cc") or ""))
    return {"ok": True}
