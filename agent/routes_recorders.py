"""audioDB recorders (2026-12-21): recorder links, the recorder card, the Today page, recorder clips -> memos with
summaries. Logic in recorders.py.

  POST   /v1/recorders {name}       manager: a new recorder link -> {id, link} (the link is shown this once)
  GET    /v1/recorders              the recorder cards: name, last status (battery, position, neighbours, ...)
  DELETE /v1/recorders/{rid}        the link stops working
  GET    /r/{token}/today           text/plain, for the recorder's Today page
  POST   /r/{token}/status          JSON from the recorder's phone app
  POST   /r/{token}/clip?secs=      a WAV: a voice memo of the link's owner, then a summary (AI feature memo_summary)
"""
from __future__ import annotations

import asyncio
import datetime as dt
import threading
from typing import Any

from fastapi import Depends, HTTPException, Request, Response

import calendar_store
import data_hub as dh
import recorders as rec
import security
import smart
from routes_cloud import profile_session
from server_app import CFG, CONFIG_PATH, app, manager_auth, public_handlers, tunnel

store = rec.Recorders(CONFIG_PATH.parent / "recorders.json")

import panels  # noqa: E402

PANEL = {"id": "recorders", "title": "Recorders", "sub": "audioDB: battery, where, who is around", "mgr": True, "place": "server", "blocks": [
    {"t": "list", "src": "/v1/recorders", "path": "recorders", "title": "{name}", "sub": "{line}", "empty": "No recorder yet. Make a link below.",
     "row_actions": [panels._a("Stop this link", "/v1/recorders/{id}", method="DELETE", confirm="Stop {name}'s link? It stops syncing until it gets a new one.")]},
    {"t": "form", "title": "A new recorder", "fields": [{"k": "name", "label": "Its name, like Pocket recorder"}], "submit": panels._a("Make its link", "/v1/recorders")},
    {"t": "text", "text": "The recorder's phone app uses the link to send the recorder's state here, fetch the day's agenda and weather for "
                          "its screen, and send recordings: they become voice memos (search them under Notes), with a summary and action "
                          "points when the AI feature 'Recording summaries' is on."}]}
panels.EXTRA_SOURCES.append(lambda: [PANEL])


def _link(token: str) -> str:
    base = next((b for b in (str(CFG.get("public_url", "") or ""), tunnel.url) if b.startswith("http")), "")
    return f"{base.rstrip('/')}/r/{token}" if base else ""


def _rec(token: str) -> dict[str, Any]:
    r = store.by_token(token)
    if r is None:
        raise HTTPException(404, "this recorder link does not exist (any more)")
    return r


@app.post("/v1/recorders", dependencies=[Depends(manager_auth)])
async def recorder_new(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    who = profile_session(request)
    rid, token = store.create(str(b.get("name") or "Recorder"), who)
    security.log("share", f"{who} made a recorder link ({store.items[rid]['name']})", request.headers.get("x-device-id", ""))
    out = {"id": rid, "link": _link(token), "token": token}
    if not out["link"]:
        out["warning"] = "no tunnel or public_url yet - the link only works on the home network until then"
    out["message"] = (f"Recorder link (shown only now): {out['link'] or '/r/' + token}  -  paste it into the recorder app, "
                      "Settings > Homelab > Recorder link.")
    return out


@app.get("/v1/recorders", dependencies=[Depends(manager_auth)])
async def recorder_list() -> Any:  # noqa: ANN401
    return {"recorders": store.view()}


@app.delete("/v1/recorders/{rid}", dependencies=[Depends(manager_auth)])
async def recorder_drop(rid: str) -> Any:  # noqa: ANN401
    if not store.remove(rid):
        raise HTTPException(404, "no such recorder")
    return {"ok": True}


@app.get("/r/{token}/today")
async def recorder_today(token: str) -> Response:
    _rec(token)
    import routes_briefing as rb
    day = dt.date.today()
    events = await asyncio.to_thread(calendar_store.between, day, day)
    w = None
    place = rb.brief.place(rb._phone_fix)
    if place:
        try:
            w = await asyncio.to_thread(rb.br.weather, place[0], place[1], rb.brief.s.get("tz") or "Europe/Lisbon")
        except Exception:  # noqa: BLE001 - the weather is optional
            w = None
    return Response(rec.today_text(events, w, day.isoformat()), media_type="text/plain; charset=ascii")


@app.post("/r/{token}/status")
async def recorder_status(token: str, request: Request) -> Any:  # noqa: ANN401
    r = _rec(token)
    try:
        b = await request.json()
    except ValueError:
        raise HTTPException(400, "send JSON") from None
    return {"ok": True, "status": store.set_status(r["id"], b if isinstance(b, dict) else {})}


@app.post("/r/{token}/clip")
async def recorder_clip(token: str, request: Request, secs: float = 0) -> Any:  # noqa: ANN401
    r = _rec(token)
    wav = await request.body()
    from routes_web_ui import notes_dir_for_name
    notes = notes_dir_for_name(r["who"])
    try:
        m = await asyncio.to_thread(dh.memos.add, r["who"], wav, f"recorder {r['name']}"[:30], smart.transcribe, notes, secs)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    # the summary can take a minute on the big PC: after the answer
    threading.Thread(target=dh.memos.summarize, args=(m["id"], lambda msgs: smart.ai.chat("memo_summary", msgs, 400, wake=60), notes),
                     daemon=True, name="memo-summary").start()
    return {"memo": m["id"], "state": m["state"]}


class RecorderGate:
    """Lets /r/<token>/{today,status,clip} through the gate from outside (like share links): only those three routes,
    only with a token the store knows; everything else under /r/ is 404 here and never reaches the API."""
    ROUTES = {("GET", "today"), ("POST", "status"), ("POST", "clip")}

    def claims(self, path: str) -> bool:
        return path.startswith("/r/")

    async def handle(self, scope: dict[str, Any], receive: Any, send: Any) -> None:  # noqa: ANN401
        parts = scope["path"].split("/")
        ok = len(parts) == 4 and (scope["method"], parts[3]) in self.ROUTES and store.by_token(parts[2]) is not None
        if not ok:
            body = b'{"detail":"not found"}'
            await send({"type": "http.response.start", "status": 404, "headers": [(b"content-type", b"application/json"),
                                                                              (b"content-length", str(len(body)).encode())]})
            return await send({"type": "http.response.body", "body": body})
        return await app(scope, receive, send)


public_handlers.append(RecorderGate())
