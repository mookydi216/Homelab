"""Phones as storage + the manga relay (owner request 2026-12-13); see phone_storage.py, manga.relay_done."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import Depends, HTTPException, Request

from server_app import app, manager_auth


@app.post("/v1/phone/inventory", dependencies=[Depends(manager_auth)])
async def phone_inventory(request: Request) -> Any:  # noqa: ANN401
    """{device, name, free, total, items: [{kind, id, title, series, size}]} - what this phone keeps."""
    import phone_storage
    b = await request.json()
    device = str(b.get("device") or "")
    if not device:
        raise HTTPException(400, "device: the phone's id")
    items = b.get("items") if isinstance(b.get("items"), list) else []
    out = await asyncio.to_thread(phone_storage.save, device, str(b.get("name") or "Phone"),
                                  int(b.get("free") or 0), int(b.get("total") or 0), items)
    # 2026-12-14: Sonarr stops wanting the episodes this phone already holds (series using the phone as storage).
    # Sonarr down (downloads held) is fine: the next report tries again.
    try:
        import anime_relay
        import routes_anime
        out["anime_held"] = await asyncio.wait_for(asyncio.to_thread(anime_relay.sync_phone, items, routes_anime._sonarr()), timeout=60)
    except Exception:  # noqa: BLE001
        pass
    return out


@app.get("/v1/phone/storage", dependencies=[Depends(manager_auth)])
async def phone_storage_list() -> Any:  # noqa: ANN401
    import phone_storage
    return {"devices": await asyncio.to_thread(phone_storage.all_devices)}


@app.get("/v1/phone/relay", dependencies=[Depends(manager_auth)])
async def phone_relay_get() -> Any:  # noqa: ANN401
    """{anime, manga}: "use the phone as storage" for every series of that kind (owner request 2026-12-13)."""
    import phone_storage
    return phone_storage.relay_settings()


@app.post("/v1/phone/relay", dependencies=[Depends(manager_auth)])
async def phone_relay_set(request: Request) -> Any:  # noqa: ANN401
    import phone_storage
    b = await request.json()
    return phone_storage.set_relay_settings(anime=b.get("anime"), manga=b.get("manga"))


@app.get("/v1/manga/relay", dependencies=[Depends(manager_auth)])
async def manga_relay_list() -> Any:  # noqa: ANN401
    import manga
    return {"series": await asyncio.to_thread(manga.relay_series)}


@app.post("/v1/manga/relay", dependencies=[Depends(manager_auth)])
async def manga_relay_set(request: Request) -> Any:  # noqa: ANN401
    """{mid, on}: new chapters of this followed series go to the phone, then leave the server."""
    import manga
    b = await request.json()
    try:
        return await asyncio.to_thread(manga.set_relay, str(b.get("mid") or ""), bool(b.get("on")))
    except manga.MangaError as e:
        raise HTTPException(409, str(e)) from None


@app.post("/v1/manga/relay/done", dependencies=[Depends(manager_auth)])
async def manga_relay_done(request: Request) -> Any:  # noqa: ANN401
    """{mid, iid, size}: the phone holds a complete copy; the server deletes its CBZ if every check passes."""
    import manga
    b = await request.json()
    try:
        return await asyncio.to_thread(manga.relay_done, str(b.get("mid") or ""), str(b.get("iid") or ""), int(b.get("size") or 0))
    except manga.MangaError as e:
        raise HTTPException(409, str(e)) from None
