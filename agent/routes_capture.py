"""Send-anything inbox (capture.py explains where things go). Managers only (it is the owner's own notes and lists).

  POST /v1/capture {text, from?}   -> {where, label, detail}   one thing: a link, a note, an idea, a to-do, a diary line
  POST /v1/capture {items: [...]}  -> {results: [...]}         a bunch at once (each item is a text)
  GET  /v1/capture                 -> {items: [...]}           the last 100 things filed and where they went
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import Depends, HTTPException

import capture as cap
import jsonfile
from server_app import CONFIG_PATH, app, manager_auth

LOG = CONFIG_PATH.parent / "capture-log.json"
LABEL = {"youtube": "YouTube › Watch later", "page": "Saved pages", "todo": "Reminders", "idea": "Ideas",
         "diary": "Notes › Diary", "note": "Notes › Inbox", "note!": "Notes › Inbox"}


def _append_note(nid: str, title: str, line: str) -> None:
    """Add a dated line to one of the owner's notes (made on first use)."""
    from routes_web_ui import NOTES_DIR, note_join, note_path, note_split
    p = note_path(nid, NOTES_DIR)
    meta, text = (note_split(p.read_text(encoding="utf-8")) if p.exists() else ({}, f"# {title}\n"))
    stamp = time.strftime("%d %b %H:%M")
    jsonfile.write_bytes(p, note_join(meta, text.rstrip("\n") + f"\n- {stamp} · {line}\n").encode())


def _ai_sort(text: str) -> str:
    try:
        from smart import assistant
        r = assistant.svc.llm([{"role": "user", "content": cap.AI_PROMPT + text[:1500]}])
        return cap.ai_word((r or {}).get("text", ""))
    except Exception:  # noqa: BLE001 - the local AI may be off: keep it as a note
        return "note"


def file_one(text: str, source: str = "app") -> dict[str, Any]:
    text = str(text or "").strip()[:4000]
    if not text:
        raise ValueError("nothing to keep")
    where, clean = cap.classify(text)
    if where == "note":
        where = _ai_sort(text)
    detail = ""
    if where == "youtube":
        _append_note("watch-later", "Watch later", clean)
        try:
            from server_app import yt_downloads
            yt_downloads.start(clean, source)
            detail = "downloading to YouTube"
        except Exception as e:  # noqa: BLE001 - downloads on hold / no yt-dlp: the note keeps it
            detail = f"kept in Watch later ({str(e)[:60]})"
    elif where == "page":
        try:
            from routes_pages import OWNER, pages
            meta = pages.save(OWNER, clean)
            detail = meta.get("title") or clean
        except Exception:  # noqa: BLE001 - offline / on hold: keep the link to save later
            _append_note("links", "Links to read", text)
            where, detail = "note!", "kept in Links to read (the page is fetched when the server is online)"
    elif where == "todo":
        from routes_reminders import reminders
        reminders.add(clean, "", "inbox")
    elif where == "idea":
        import life_extras  # noqa: F401
        import routes_life
        routes_life._add(routes_life.IDEAS, {**routes_life.life.idea_tag(clean), "id": routes_life._new_id(), "ts": int(time.time())})
    elif where == "diary":
        day = time.strftime("%Y-%m-%d")
        _append_note(f"diary-{day}", f"Diary {day}", clean)
    else:
        _append_note("inbox", "Inbox", clean)
    try:
        import routes_life
        routes_life.scan_dates_in(text, source)
    except Exception:  # noqa: BLE001
        pass
    row = {"ts": int(time.time()), "text": text[:300], "where": where, "label": LABEL.get(where, where), "detail": detail, "from": source}
    jsonfile.save(LOG, (jsonfile.load(LOG, []) + [row])[-100:], indent=None)
    return row


@app.post("/v1/capture", dependencies=[Depends(manager_auth)])
async def capture_add(body: dict[str, Any]) -> Any:  # noqa: ANN401
    source = str(body.get("from") or "app")[:20]
    items = body.get("items")
    try:
        if isinstance(items, list):
            parts = [str(x) for x in items if str(x).strip()][:50]
        else:
            raw = str(body.get("text") or "")
            # several links pasted at once = several things
            links = cap.URL.findall(raw)
            parts = links if len(links) > 1 and len(cap.URL.sub("", raw).strip()) < 20 else [raw]
        results = [await asyncio.to_thread(file_one, t, source) for t in parts]
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    from routes_status import hub
    await hub.bump(True)
    return results[0] if len(results) == 1 and not isinstance(items, list) else {"results": results}


@app.get("/v1/capture", dependencies=[Depends(manager_auth)])
async def capture_log() -> Any:  # noqa: ANN401
    return {"items": jsonfile.load(LOG, [])[::-1]}
