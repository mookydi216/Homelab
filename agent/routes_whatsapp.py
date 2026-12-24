"""WhatsApp <-> assistant (whatsapp_bridge.py explains the rules). Config in config.toml:

    [whatsapp]
    enabled = true
    owner_numbers = ["351912345678"]          # only these are answered
    gateway_url = "http://127.0.0.1:3010"     # the WAHA container (tools/services/whatsapp)
    api_key = "..."                           # WAHA's WHATSAPP_API_KEY
    webhook_secret = "at least 16 random characters"

  GET  /v1/whatsapp/status                    manager: {enabled, configured, gateway: {state}, owners: n}
  POST /v1/whatsapp/send {text?, path?}       manager (phone/watch buttons, the assistant): message / file to the owner
  POST /v1/whatsapp/webhook/{secret}          WAHA -> here (secret in the path; non-owner chats are ignored silently)
  Only messages that start with "!" are read (2026-12-07); the rest of the chat is ignored.
  New alerts also come here when Manager > Alert rules > WhatsApp is on (send_alert, wired into alert_rules.Delivery).
"""

from __future__ import annotations

import asyncio
import re
import shutil
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import whatsapp_bridge as wb
from server_app import CFG, alert_delivery, app, manager_auth

_TASKS: set[asyncio.Task[Any]] = set()
_SEEN: dict[str, float] = {}


def _cfg() -> dict[str, Any]:
    c = CFG.get("whatsapp") or {}
    return c if isinstance(c, dict) else {}


def _gateway() -> wb.Gateway | None:
    c = _cfg()
    if not c.get("enabled") or not c.get("gateway_url"):
        return None
    return wb.Gateway(str(c["gateway_url"]), str(c.get("api_key") or ""), str(c.get("session") or "default"))


def _owner_chat() -> str:
    nums = [wb.digits(n) for n in (_cfg().get("owner_numbers") or []) if wb.digits(n)]
    return f"{nums[0]}@c.us" if nums else ""


def send_alert(text: str) -> None:
    """2026-12-07 (owner: "send alerts over WhatsApp too"): Manager > Alert rules > WhatsApp sends new alerts here,
    to the owner's own chat. Raises RuntimeError with a plain reason so the alert screen shows why it failed."""
    gw, chat = _gateway(), _owner_chat()
    if gw is None or not chat:
        raise RuntimeError("WhatsApp is not linked yet (Assistant > WhatsApp)")
    gw.send_text(chat, text)


alert_delivery.whatsapp_send = send_alert


@app.get("/v1/whatsapp/status", dependencies=[Depends(manager_auth)])
async def whatsapp_status() -> Any:  # noqa: ANN401
    c = _cfg()
    out: dict[str, Any] = {"enabled": bool(c.get("enabled")), "owners": len(c.get("owner_numbers") or []),
                           "numbers": [wb.digits(n) for n in (c.get("owner_numbers") or []) if wb.digits(n)],
                           "configured": bool(c.get("gateway_url") and c.get("webhook_secret") and c.get("owner_numbers"))}
    gw = _gateway()
    if gw:
        try:
            out["gateway"] = await asyncio.to_thread(gw.status)
        except RuntimeError as e:
            out["gateway"] = {"state": "unreachable", "error": str(e)[:150]}
    return out


def _save_owner(phone: str) -> None:
    """The number typed in the app becomes an owner number (the assistant answers only owner numbers)."""
    c = _cfg()
    nums = [wb.digits(n) for n in (c.get("owner_numbers") or []) if wb.digits(n)]
    if phone in nums:
        return
    nums = [phone] + nums
    from server_config import set_config_table_value
    set_config_table_value("whatsapp", "owner_numbers", nums)
    CFG.setdefault("whatsapp", {})["owner_numbers"] = nums


@app.post("/v1/whatsapp/pair", dependencies=[Depends(manager_auth)])
async def whatsapp_pair(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """2026-12-06: link WhatsApp from the app. {phone?} (default: the first owner number) -> {code}; {qr: true} -> PNG."""
    gw = _gateway()
    if gw is None:
        raise HTTPException(409, "WhatsApp is not set up on the server ([whatsapp] in config.toml)")
    try:
        if body.get("restart"):
            await asyncio.to_thread(gw.restart)
            await asyncio.sleep(8)
        await asyncio.to_thread(gw.ensure_started)
        st = await asyncio.to_thread(gw.status)
        if st.get("state") == "WORKING":
            return {"linked": True, "me": st.get("me", "")}
        if body.get("qr"):
            import base64
            png = await asyncio.to_thread(gw.qr_png)
            return {"qr": base64.b64encode(png).decode(), "state": st.get("state")}
        phone = wb.digits(str(body.get("phone") or "")) or next((wb.digits(n) for n in (_cfg().get("owner_numbers") or []) if wb.digits(n)), "")
        if not phone or len(phone) < 8:
            raise HTTPException(400, "type the WhatsApp number to link, with the country code (e.g. 351...)")
        _save_owner(phone)
        return {"code": await asyncio.to_thread(gw.pair_code, phone), "state": st.get("state")}
    except RuntimeError as e:
        raise HTTPException(502, str(e)) from None


@app.post("/v1/whatsapp/send", dependencies=[Depends(manager_auth)])
async def whatsapp_send(body: dict[str, Any]) -> Any:  # noqa: ANN401
    gw, chat = _gateway(), _owner_chat()
    if not gw or not chat:
        raise HTTPException(409, "WhatsApp is not set up (config [whatsapp])")
    text, path = str((body or {}).get("text") or "").strip(), str((body or {}).get("path") or "").strip()
    if not text and not path:
        raise HTTPException(400, "send {text} and/or {path}")
    try:
        if path:
            p = Path(path).expanduser()
            if not p.is_absolute() or not p.is_file():
                raise ValueError("give the full path of an existing file")
            import ai_outbox
            if not ai_outbox._allowed(p):  # the same folders the AI may hand out
                raise ValueError("only files under the home folder or /fast can be sent")
            await asyncio.to_thread(gw.send_file, chat, p.resolve(), text)
        else:
            await asyncio.to_thread(gw.send_text, chat, text)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except RuntimeError as e:
        raise HTTPException(502, str(e)) from None
    return {"ok": True}


@app.post("/v1/whatsapp/webhook/{secret}")
async def whatsapp_webhook(secret: str, request: Request) -> Any:  # noqa: ANN401
    c = _cfg()
    if not c.get("enabled") or not wb.secret_ok(secret, str(c.get("webhook_secret") or "")):
        raise HTTPException(404)
    try:
        msg = wb.parse_webhook(await request.json())
    except ValueError:
        return {"ok": True}
    if not msg or not wb.is_owner(msg["chat"], list(c.get("owner_numbers") or [])):
        return {"ok": True}          # not the owner: no answer at all
    now = time.time()
    for k in [k for k, t in _SEEN.items() if now - t > 600]:
        _SEEN.pop(k, None)
    if msg["id"] and msg["id"] in _SEEN:
        return {"ok": True}          # WAHA fires both message and message.any for the same message
    _SEEN[msg["id"] or str(now)] = now
    request.state.homelab_local = True   # the owner's own chat: same rights as the phone's manager session
    t = asyncio.create_task(_handle(request, msg))
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)
    return {"ok": True}


def _is_question(text: str) -> bool:
    t = text.strip().lower()
    return t.endswith("?") or bool(re.match(r"^(what|how|why|when|where|who|which|can|could|should|is|are|do|does|did|will|would|"
                                            r"tell me|show me|give me|find|search|play|pick|turn|switch|start|stop|o que|como|quando|onde|qual)\b", t))


async def _reply(gw: wb.Gateway, chat: str, text: str) -> None:
    try:
        await asyncio.to_thread(gw.send_text, chat, text)
    except RuntimeError:
        pass


def _share_link(src: Path) -> str:
    """Copy the file into the owner's cloud (folder WhatsApp) and give an expiring, download-capped link."""
    from server_app import cloud, drop_owner, share_links, share_url
    owner = drop_owner()
    if not owner:
        raise ValueError("no cloud account to share from yet")
    if src.stat().st_size > 2 * 2**30:
        raise ValueError("that file is over 2 GB")
    cloud.mkdir(owner, "WhatsApp")
    st, n = src.stat(), 1
    while True:       # another file of the same name may be there already: that one must not go out instead
        rel = f"WhatsApp/{src.name}" if n == 1 else f"WhatsApp/{src.stem} ({n}){src.suffix}"
        dest = Path(cloud.abspath(owner, rel))
        if not dest.exists():
            shutil.copy2(src, dest)
            break
        old = dest.stat()
        if (old.st_size, int(old.st_mtime)) == (st.st_size, int(st.st_mtime)):
            break
        n += 1
    s = share_links.create(owner, rel, False, days=3, max_downloads=5)
    url = share_url(s["token"])
    if not url:
        raise ValueError("the server has no public address yet (tunnel is down)")
    return url


async def _find_file(request: Request, what: str) -> tuple[Path | None, list[dict[str, Any]]]:
    import concierge
    import routes_find
    out = await routes_find.fetch_text(request, what, False)
    choices = out.get("choices") or []
    best = concierge.winner(choices)
    return (Path(best["path"]) if best else None), choices


async def _handle(request: Request, msg: dict[str, Any]) -> None:
    gw = _gateway()
    if gw is None:
        return
    chat, text = msg["chat"], msg["text"]
    # 2026-12-07 (owner: "make the messages need to start with ! for the assistant to see them"): everything else in the
    # chat is left alone (the owner's own notes to self); "!" is removed before the message is read.
    if not text.lstrip().startswith("!"):
        return
    text = text.lstrip()[1:].strip()
    if not text:
        return
    kind, arg = wb.classify(text)
    try:
        try:                                   # H5: a message that names a test or deadline goes on the calendar
            import routes_life
            await asyncio.to_thread(routes_life.scan_dates_in, text, "whatsapp")
        except Exception:  # noqa: BLE001
            pass
        if kind == "secret":
            await _reply(gw, chat, wb.REFUSAL)
            return
        if kind == "trip":
            import routes_assistant
            await asyncio.to_thread(routes_assistant.db.add_event, "trip_pack", "", "whatsapp", "whatsapp", {})
            await _reply(gw, chat, "Okay - your phone will fill its trip reading next time it is on Wi-Fi "
                                   "(open Assistant > Trip reading > Pack now to do it right away).")
            return
        if kind == "link":
            path, choices = await _find_file(request, arg)
            if path is None:
                names = ", ".join(str(c.get("title")) for c in choices[:3])
                await _reply(gw, chat, f"I found a few ({names}) - be more specific." if names else f"I couldn't find '{arg}'.")
                return
            url = await asyncio.to_thread(_share_link, path)
            await _reply(gw, chat, f"{path.name}\n{url}\n(expires in 3 days, 5 downloads)")
            return
        import assistant_ask as aa
        import routes_assistant
        ik, iarg = aa.intent(text)
        if ik == "fetch":
            path, choices = await _find_file(request, iarg)
            if path is None:
                names = ", ".join(str(c.get("title")) for c in choices[:3])
                await _reply(gw, chat, f"I found a few: {names}. Say which one." if names else f"I couldn't find anything for '{iarg}'.")
                return
            try:
                await asyncio.to_thread(gw.send_file, chat, path, path.name)
            except ValueError as e:
                await _reply(gw, chat, str(e))
            return
        # 2026-12-07 (owner: "let me send links, notes, ideas... and the assistant sorts and stores them"): something
        # that is not a question or a command (a link, "idea: ...", "todo: ...", a diary line, a note) is filed.
        if ik == "chat" and not _is_question(text):
            import routes_capture
            row = await asyncio.to_thread(routes_capture.file_one, text, "whatsapp")
            await _reply(gw, chat, f"Saved to {row['label']}" + (f" ({row['detail']})" if row.get("detail") else "") + ".")
            return
        out = await routes_assistant.ask_intent(request, text, True)
        if out is None:
            out = await routes_assistant.ask_chat(text)
        await _reply(gw, chat, str(out.get("reply") or "Done."))
    except Exception as e:  # noqa: BLE001 - one bad message must never take the webhook down
        await _reply(gw, chat, f"Sorry, that failed: {str(e)[:120]}")


# ---------------------------------------------------------------- Discord (H14, outgoing half)
@app.post("/v1/discord/send", dependencies=[Depends(manager_auth)])
async def discord_send(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Post a message to the owner's Discord channel through a channel webhook (config [discord] webhook_url).
    The two-way chat (the bot answering questions) is routes_discord.py."""
    import json
    import urllib.request
    url = str((CFG.get("discord") or {}).get("webhook_url") or "")
    text = str((body or {}).get("text") or "").strip()[:1800]
    if not url.startswith("https://discord.com/api/webhooks/"):
        raise HTTPException(409, "Discord is not set up: add [discord] webhook_url = \"https://discord.com/api/webhooks/...\" to config.toml")
    if not text:
        raise HTTPException(400, "send {text}")

    def work() -> int:
        req = urllib.request.Request(url, data=json.dumps({"content": text, "allowed_mentions": {"parse": []}}).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": "homelab"}, method="POST")
        with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - checked to be a Discord webhook above
            return int(r.status)
    try:
        return {"ok": await asyncio.to_thread(work) in (200, 204)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Discord did not accept it: {str(e)[:100]}") from None
