"""Clipboard tunnel, voice memos and photo search."""

from __future__ import annotations

import asyncio
import time
import urllib.request
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request, Response

import data_hub as dh
import smart
from routes_cloud import _needs, media_library, profile_session
from routes_web_ui import notes_dir
from server_app import app, auth, manager_auth
from server_config import CONFIG_PATH


def _who(request: Request, perm: str) -> str:
    """The owner's devices share one board; an account has its own and needs the switch."""
    if request.headers.get("x-profile-session"):
        name = profile_session(request)
        _needs(name, perm)
        return name
    return dh.OWNER


# --------------------------------------------------------------------------- clipboard
@app.get("/v1/clip", dependencies=[Depends(auth)])
async def clip_list(request: Request) -> Any:  # noqa: ANN401
    return {"items": dh.clip.list(_who(request, "clipboard"))}


@app.post("/v1/clip", dependencies=[Depends(auth)])
async def clip_add(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    who = _who(request, "clipboard")
    try:
        return {"item": dh.clip.add(who, str(body.get("text", "")), str(body.get("from", "")), bool(body.get("pin")))}
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.post("/v1/clip/{iid}/pin", dependencies=[Depends(auth)])
async def clip_pin(request: Request, iid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    if not dh.clip.pin(_who(request, "clipboard"), iid, bool(body.get("on", True))):
        raise HTTPException(404, "gone")
    return {"ok": True}


def _clip_item(request: Request, iid: str) -> dict[str, Any]:
    for i in dh.clip.list(_who(request, "clipboard")):
        if i["id"] == iid:
            return i
    raise HTTPException(404, "that item is gone")


@app.post("/v1/clip/{iid}/whatsapp", dependencies=[Depends(manager_auth)])
async def clip_whatsapp(request: Request, iid: str) -> Any:  # noqa: ANN401
    """2026-12-07: send one clipboard item to the owner's own WhatsApp chat."""
    import routes_whatsapp
    item = _clip_item(request, iid)
    try:
        await asyncio.to_thread(routes_whatsapp.send_alert, item["x"])
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from None
    return {"ok": True, "message": "Sent to your WhatsApp."}


@app.delete("/v1/clip/{iid}", dependencies=[Depends(auth)])
async def clip_delete(request: Request, iid: str) -> Any:  # noqa: ANN401
    if not dh.clip.delete(_who(request, "clipboard"), iid):
        raise HTTPException(404, "gone")
    return {"ok": True}


@app.post("/v1/clip/clear", dependencies=[Depends(auth)])
async def clip_clear(request: Request) -> Any:  # noqa: ANN401
    dh.clip.clear(_who(request, "clipboard"))
    return {"ok": True}


@app.get("/v1/clip/search", dependencies=[Depends(auth)])
async def clip_search(request: Request, q: str = "") -> Any:  # noqa: ANN401
    """Clipboard items holding every word of `q` (each tagged with its kind / preview)."""
    who = _who(request, "clipboard")
    rows = dh.clip.search(who, q)
    import cliptext
    return {"items": [{**i, "view": cliptext.summary(i.get("x", ""))} for i in rows]}


@app.get("/v1/clip/stats", dependencies=[Depends(auth)])
async def clip_stats(request: Request) -> Any:  # noqa: ANN401
    """A small card: how many clipboard items are held / pinned, their size and the newest time."""
    return dh.clip.stats(_who(request, "clipboard"))


@app.get("/v1/clip/export", dependencies=[Depends(auth)])
async def clip_export(request: Request) -> Any:  # noqa: ANN401
    """Download the pinned clipboard items as a JSON backup."""
    from fastapi.responses import Response as _Response
    return _Response(dh.clip.export_text(_who(request, "clipboard")), media_type="application/json")


@app.post("/v1/clip/import", dependencies=[Depends(auth)])
async def clip_import(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Restore pinned clipboard items from a backup: {data: <json text>}."""
    try:
        return dh.clip.import_text(_who(request, "clipboard"), str(body.get("data", "")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


# --------------------------------------------------------------------------- voice memos
@app.post("/v1/memos", dependencies=[Depends(auth)])
async def memo_add(request: Request, source: str = "", secs: float = 0) -> Any:  # noqa: ANN401
    """The body is a WAV recording. It is transcribed (if speech to text is on) into a note in the caller's notes folder."""
    who = _who(request, "memos")
    wav = await request.body()
    try:
        m = await asyncio.to_thread(dh.memos.add, who, wav, source or request.headers.get("x-device-kind", ""), smart.transcribe, notes_dir(request), secs)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"memo": {k: v for k, v in m.items() if k != "who"}}


@app.get("/v1/memos", dependencies=[Depends(auth)])
async def memo_list(request: Request) -> Any:  # noqa: ANN401
    who = _who(request, "memos")
    return {"memos": [{k: v for k, v in m.items() if k != "who"} for m in dh.memos.list(who)][:100]}


@app.get("/v1/memos/summary", dependencies=[Depends(auth)])
async def memo_summary(request: Request, state: str = "") -> Any:  # noqa: ANN401
    """A memo status card (done / waiting / empty, speaking time) and optionally one state's memos."""
    who = _who(request, "memos")
    out = dh.memos.summary(who)
    if state:
        out["memos"] = [{k: v for k, v in m.items() if k != "who"} for m in dh.memos.by_state(state, who)]
    return out


@app.post("/v1/memos/{mid}/retry", dependencies=[Depends(auth)])
async def memo_retry(request: Request, mid: str) -> Any:  # noqa: ANN401
    who = _who(request, "memos")
    if not any(m["id"] == mid for m in dh.memos.list(who)):
        raise HTTPException(404, "no such memo")
    return {"memo": await asyncio.to_thread(dh.memos.retry, mid, smart.transcribe, notes_dir(request))}


@app.delete("/v1/memos/{mid}", dependencies=[Depends(auth)])
async def memo_delete(request: Request, mid: str) -> Any:  # noqa: ANN401
    who = _who(request, "memos")
    if not any(m["id"] == mid for m in dh.memos.list(who)) or not dh.memos.delete(mid):
        raise HTTPException(404, "no such memo")
    return {"ok": True}


# --------------------------------------------------------------------------- photos
def _owner(request: Request) -> str | None:
    """None = the owner's devices see every account's pictures."""
    if request.headers.get("x-profile-session"):
        name = profile_session(request)
        _needs(name, "photos")
        return name
    return None


def _date(s: str, end: bool = False) -> float | None:
    if not s:
        return None
    try:
        t = time.mktime(time.strptime(s[:10], "%Y-%m-%d"))
    except ValueError:
        raise HTTPException(400, "dates look like 2024-07-31") from None
    return t + 86400 if end else t


def _public(r: dict[str, Any]) -> dict[str, Any]:
    return {"id": r["id"], "name": Path(r["path"]).name, "taken": r["taken"], "lat": r["lat"], "lon": r["lon"], "tags": r["tags"], "owner": r["owner"]}


@app.get("/v1/photos/search", dependencies=[Depends(auth)])
async def photos_search(request: Request, q: str = "", start: str = "", end: str = "", box: str = "", near: str = "",
                        gps: int = 0, limit: int = 120, offset: int = 0) -> Any:  # noqa: ANN401
    """Pictures by date range (`start`/`end` as YYYY-MM-DD, end included), place (`box=lat1,lon1,lat2,lon2` or
    `near=lat,lon,km`) and keyword. `gps=1` = only those with a position."""
    owner = _owner(request)
    try:
        b = tuple(float(x) for x in box.split(",")) if box else None
        nr = tuple(float(x) for x in near.split(",")) if near else None
        if (b and len(b) != 4) or (nr and len(nr) != 3):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "box is lat1,lon1,lat2,lon2 and near is lat,lon,km") from None
    rows = await asyncio.to_thread(dh.photos.search, owner, _date(start), _date(end, True), q, b, nr, bool(gps), min(limit, 500), max(offset, 0))
    return {"photos": [_public(r) for r in rows], "stats": await asyncio.to_thread(dh.photos.stats, owner)}


@app.get("/v1/photos/timeline", dependencies=[Depends(auth)])
async def photos_timeline(request: Request) -> Any:  # noqa: ANN401
    """Pictures grouped by month for a timeline shelf, plus the most-used tags and recent picks."""
    owner = _owner(request)
    return await asyncio.to_thread(lambda: {"timeline": dh.photos.timeline(owner), "tags": dh.photos.top_tags(owner),
                                            "recent": [_public(r) for r in dh.photos.recent(owner)]})


@app.get("/v1/photos/map", dependencies=[Depends(auth)])
async def photos_map(request: Request, zoom: int = 5, box: str = "") -> Any:  # noqa: ANN401
    owner = _owner(request)
    try:
        b = tuple(float(x) for x in box.split(",")) if box else None
        if b and len(b) != 4:
            raise ValueError
    except ValueError:
        raise HTTPException(400, "box is lat1,lon1,lat2,lon2") from None
    return {"clusters": await asyncio.to_thread(dh.photos.clusters, owner, zoom, b)}


@app.get("/v1/photos/{pid}/thumb", dependencies=[Depends(auth)])
async def photos_thumb(request: Request, pid: str, size: int = 320) -> Any:  # noqa: ANN401
    p = dh.photos.get(pid, _owner(request))
    if p is None:
        raise HTTPException(404, "no such photo")
    try:
        data = await asyncio.to_thread(media_library.thumbnail, Path(p["path"]), size)  # cached on disk, max 1024 px
    except Exception:  # noqa: BLE001
        raise HTTPException(415, "cannot make a thumbnail of that picture") from None
    return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.post("/v1/photos/scan", dependencies=[Depends(auth)])
async def photos_scan(request: Request) -> Any:  # noqa: ANN401
    _owner(request)
    return await asyncio.to_thread(dh.photos.scan, dh.photo_roots(), 300)


# map tiles come through the server (the web page may only load things from itself), cached on disk
TILE_DIR = CONFIG_PATH.parent / "tiles"
_TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"


@app.get("/v1/photos/tile/{z}/{x}/{y}", dependencies=[Depends(auth)])
async def photos_tile(request: Request, z: int, x: int, y: int) -> Any:  # noqa: ANN401
    _owner(request)
    if not (0 <= z <= 18 and 0 <= x < 2 ** z and 0 <= y < 2 ** z):
        raise HTTPException(400, "bad tile")
    f = TILE_DIR / str(z) / str(x) / f"{y}.png"

    def get() -> bytes:
        if f.is_file() and time.time() - f.stat().st_mtime < 14 * 86400:
            return f.read_bytes()
        req = urllib.request.Request(_TILE_URL.format(z=z, x=x, y=y), headers={"User-Agent": "Homelab-self-hosted/1.0 (personal photo map)"})
        with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 - fixed host
            data = r.read(500_000)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        return data
    try:
        return Response(content=await asyncio.to_thread(get), media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})
    except OSError:
        if f.is_file():
            return Response(content=f.read_bytes(), media_type="image/png")
        raise HTTPException(502, "map tiles are not reachable") from None
