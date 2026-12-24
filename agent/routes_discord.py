"""Discord <-> assistant, the two-way half of H14 (the outgoing webhook is `POST /v1/discord/send` in routes_whatsapp.py).

Config.toml (all three needed; nothing runs without them, and the bot token is never logged or returned):

    [discord]
    bot_token = "..."          # a bot you created in the Discord developer portal, invited to your private server
    channel_id = "123456789"   # the channel the bot reads and answers in
    owner_id = "987654321"     # YOUR Discord user id: only your messages are answered, everyone else is ignored silently

  GET /v1/discord/status      manager: {configured, running, last_error, answered}

The bot polls the channel over Discord's REST API every 15 s (no gateway, no extra library), answers with the same assistant as
WhatsApp/the phone (`ask_intent` then local chat), refuses to send secrets (same rules as WhatsApp), and remembers the last message id.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import urllib.request
from typing import Any

from fastapi import Depends
from starlette.requests import Request

import jsonfile
import whatsapp_bridge as wb
from server_app import CFG, CONFIG_PATH, app, manager_auth

API = "https://discord.com/api/v10"
STATE = CONFIG_PATH.parent / "discord-state.json"
_info: dict[str, Any] = {"running": False, "last_error": "", "answered": 0}


def _cfg() -> dict[str, str]:
    c = CFG.get("discord") or {}
    return {k: str(c.get(k) or "") for k in ("bot_token", "channel_id", "owner_id")} if isinstance(c, dict) else {}


def owner_messages(rows: list[dict[str, Any]], owner_id: str, after: int) -> list[dict[str, Any]]:
    """Messages newer than `after` written by the owner (not a bot), oldest first. Everyone else is ignored."""
    out = [r for r in rows if int(r.get("id") or 0) > after and str((r.get("author") or {}).get("id")) == owner_id
           and not (r.get("author") or {}).get("bot") and str(r.get("content") or "").strip()]
    return sorted(out, key=lambda r: int(r["id"]))


def _call(cfg: dict[str, str], path: str, body: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
    req = urllib.request.Request(API + path, data=None if body is None else json.dumps(body).encode(), method="POST" if body is not None else "GET",
                                 headers={"Authorization": "Bot " + cfg["bot_token"], "Content-Type": "application/json",
                                          "User-Agent": "DiscordBot (homelab, 1.0)"})
    with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - fixed https host
        return json.loads(r.read().decode() or "null")


async def _answer(text: str) -> str:
    kind, _ = wb.classify(text)
    if kind == "secret":
        return wb.REFUSAL.replace("WhatsApp", "Discord")
    import routes_assistant
    req = Request({"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b"", "client": ("127.0.0.1", 0)})
    req.state.homelab_local = True       # the owner's own channel: same rights as the WhatsApp chat
    out = await routes_assistant.ask_intent(req, text, True)
    if out is None:
        out = await routes_assistant.ask_chat(text)
    return str(out.get("reply") or "Done.")[:1900]


def _poll_once(cfg: dict[str, str]) -> int:
    st = jsonfile.load(STATE, {}) or {}
    after = int(st.get("after") or 0)
    rows = _call(cfg, f"/channels/{cfg['channel_id']}/messages?limit=20" + (f"&after={after}" if after else "")) or []
    if not after and rows:                      # first run: do not answer old history, just remember the newest id
        jsonfile.save(STATE, {"after": max(int(r["id"]) for r in rows)})
        return 0
    n = 0
    for m in owner_messages(rows, cfg["owner_id"], after):
        try:
            reply = asyncio.run(asyncio.wait_for(_answer(str(m["content"])[:1000]), timeout=120))   # own short-lived loop in this thread
        except Exception as e:  # noqa: BLE001 - one bad message must not stop the bot
            reply = "Sorry, that failed: " + str(e)[:100]
        st["after"] = int(m["id"])              # before sending: a reply Discord refuses must not run the same request every 15 s
        jsonfile.save(STATE, st)
        _call(cfg, f"/channels/{cfg['channel_id']}/messages", {"content": reply, "message_reference": {"message_id": m["id"]}})
        n += 1
    if rows and not n:
        st["after"] = max(int(st.get("after") or 0), max(int(r["id"]) for r in rows))
        jsonfile.save(STATE, st)
    return n


def _loop() -> None:
    time.sleep(60)
    while True:
        cfg = _cfg()
        if all(cfg.values()):
            _info["running"] = True
            try:
                _info["answered"] += _poll_once(cfg)
                _info["last_error"] = ""
            except Exception as e:  # noqa: BLE001
                _info["last_error"] = type(e).__name__ + ": " + str(e).replace(cfg["bot_token"], "***")[:80]
        else:
            _info["running"] = False
        time.sleep(15)


threading.Thread(target=_loop, name="discord-bot", daemon=True).start()   # idle until [discord] is complete in config.toml


@app.get("/v1/discord/status", dependencies=[Depends(manager_auth)])
async def discord_status() -> Any:  # noqa: ANN401
    c = _cfg()
    return {"configured": all(c.values()), **_info}
