"""Reminders API shared by the phone, watch and WebUI.

GET    /v1/reminders?include_done=&tag=    list (soonest first)
GET    /v1/reminders/due                   what is due right now
GET    /v1/reminders/summary               open / done / due counts
POST   /v1/reminders {text, due?, tags?}   create (due: 10m, 2h, 2026-11-21 09:30)
PUT    /v1/reminders/{id} {text?, due?, tags?}
POST   /v1/reminders/{id}/complete
POST   /v1/reminders/{id}/snooze?minutes=10
DELETE /v1/reminders/{id}
"""

from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException, Request

import reminders as reminders_mod
from server_app import app, auth
from server_config import CONFIG_PATH

reminders = reminders_mod.Reminders(CONFIG_PATH.parent / "reminders.json")


def _fail(fn, *a, **kw) -> Any:  # noqa: ANN401, ANN001
    try:
        return fn(*a, **kw)
    except reminders_mod.NotFound as e:
        raise HTTPException(404, str(e)) from None
    except reminders_mod.ReminderError as e:
        raise HTTPException(400, str(e)) from None


@app.get("/v1/reminders", dependencies=[Depends(auth)])
async def reminders_list(include_done: int = 0, tag: str = "", limit: int = 200) -> Any:  # noqa: ANN401
    return _fail(reminders.list, bool(include_done), tag, limit)


@app.get("/v1/reminders/due", dependencies=[Depends(auth)])
async def reminders_due() -> Any:  # noqa: ANN401
    return {"reminders": reminders.due()}


@app.get("/v1/reminders/summary", dependencies=[Depends(auth)])
async def reminders_summary() -> Any:  # noqa: ANN401
    return reminders.summary()


@app.get("/v1/reminders/upcoming", dependencies=[Depends(auth)])
async def reminders_upcoming(minutes: float = 60) -> Any:  # noqa: ANN401
    """What falls due in the next `minutes` (default 60) - for a watch glance or phone notification."""
    return {"reminders": reminders.upcoming(minutes)}


@app.get("/v1/reminders/next", dependencies=[Depends(auth)])
async def reminders_next() -> Any:  # noqa: ANN401
    """The next open reminder with a date (a 'next up' card), or null."""
    r = reminders.next()
    return {"reminder": {**r, "due_text": reminders_mod.due_text(r)} if r else None}


@app.get("/v1/reminders/search", dependencies=[Depends(auth)])
async def reminders_search(q: str = "", include_done: int = 0) -> Any:  # noqa: ANN401
    """Reminders whose text or tags hold every word of `q`."""
    rows = reminders.search(q, bool(include_done))
    return {"reminders": [{**r, "due_text": reminders_mod.due_text(r)} for r in rows]}


@app.get("/v1/reminders/export", dependencies=[Depends(auth)])
async def reminders_export() -> Any:  # noqa: ANN401
    """All reminders as JSON text, for a settings backup."""
    return {"data": reminders.export_text()}


@app.post("/v1/reminders/import", dependencies=[Depends(auth)])
async def reminders_import(request: Request) -> Any:  # noqa: ANN401
    """Restore reminders from a backup: {data: <json text>, replace?: bool}."""
    b = await request.json()
    if not isinstance(b, dict):
        raise HTTPException(400, "send a JSON object")
    return _fail(reminders.import_text, str(b.get("data", "")), bool(b.get("replace", False)))


@app.get("/v1/reminders/tags", dependencies=[Depends(auth)])
async def reminders_tags() -> Any:  # noqa: ANN401
    return {"tags": reminders.tags()}


@app.post("/v1/reminders/clear-done", dependencies=[Depends(auth)])
async def reminders_clear_done() -> Any:  # noqa: ANN401
    """Tidy up: remove finished reminders."""
    return reminders.clear_done()


@app.post("/v1/reminders", dependencies=[Depends(auth)])
async def reminders_add(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    if not isinstance(b, dict):
        raise HTTPException(400, "send a JSON object")
    return _fail(reminders.add, b.get("text", ""), b.get("due", ""), b.get("tags", ""))


@app.put("/v1/reminders/{rid}", dependencies=[Depends(auth)])
async def reminders_edit(rid: str, request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    if not isinstance(b, dict):
        raise HTTPException(400, "send a JSON object")
    return _fail(reminders.edit, rid, text=b.get("text"), due=b.get("due"), tags=b.get("tags"))


@app.post("/v1/reminders/{rid}/complete", dependencies=[Depends(auth)])
async def reminders_complete(rid: str) -> Any:  # noqa: ANN401
    return _fail(reminders.complete, rid)


@app.post("/v1/reminders/{rid}/snooze", dependencies=[Depends(auth)])
async def reminders_snooze(rid: str, minutes: float = 10) -> Any:  # noqa: ANN401
    return _fail(reminders.snooze, rid, minutes)


@app.delete("/v1/reminders/{rid}", dependencies=[Depends(auth)])
async def reminders_delete(rid: str) -> Any:  # noqa: ANN401
    return _fail(reminders.delete, rid)
