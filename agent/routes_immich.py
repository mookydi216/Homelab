"""Immich people from the phone: who Immich found in the photos, name them, merge duplicates. Manager devices only.

  GET  /v1/immich/status                              {ok, version, people?, hidden?, photos?, videos?, usage?}
  GET  /v1/immich/people?page=&size=&hidden=0|1&counts=1|0&name=
                                                      {people: [{id, name, hidden, favorite, birth_date, thumb, faces}], total, hidden, more}
  GET  /v1/immich/people/{id}/thumb                   image (the face)
  PUT  /v1/immich/people/{id} {name?, hidden?}        {id, name} / {id, hidden}
  POST /v1/immich/people/{id}/name {name}             the same as PUT, for screens that can only POST
  POST /v1/immich/people/rename {id, name}            the same, for a server-driven form
  GET  /v1/immich/people/{id}/assets?size=&cursor=    {assets: [{id, type, name, taken, thumb}], total, next}
  GET  /v1/immich/assets/{id}/thumb?size=thumbnail|preview    image
  POST /v1/immich/people/{id}/hide | unhide          {id, hidden}
  POST /v1/immich/people/merge {into, ids: [...]}   (or {into, id})     {into, merged: [...], failed: [{id, error}]}
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import Depends, HTTPException
from fastapi.responses import Response

import immich as im_mod
from integrations import short_error
from server_app import app, manager_auth
from smart import integrations

_cache: dict[str, Any] = {"sig": "", "obj": None}


def client() -> im_mod.Immich:
    c = integrations.get("immich")
    if not c:
        raise HTTPException(409, "Immich is not connected yet (Server > Integrations)")
    sig = repr(sorted(c.items()))
    if _cache["sig"] != sig:  # keeps the face-count cache between calls
        _cache.update(sig=sig, obj=im_mod.Immich(c["url"], c.get("api_key", "")))
    return _cache["obj"]


async def _call(fn: Any, *a: Any, **kw: Any) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "Immich: " + short_error(e)) from None


def _image(r: tuple[bytes, str]) -> Response:
    return Response(r[0], media_type=r[1] if r[1].startswith("image/") else "image/jpeg", headers={"cache-control": "private, max-age=3600"})


@app.get("/v1/immich/status", dependencies=[Depends(manager_auth)])
async def immich_status() -> Any:  # noqa: ANN401
    return await _call(client().status)


@app.get("/v1/immich/people", dependencies=[Depends(manager_auth)])
async def immich_people(page: int = 1, size: int = 100, hidden: int = 0, counts: int = 1, name: str = "") -> Any:  # noqa: ANN401
    return await _call(client().people, page, size, bool(hidden), bool(counts), name)


@app.get("/v1/immich/people/{pid}/thumb", dependencies=[Depends(manager_auth)])
async def immich_person_thumb(pid: str) -> Any:  # noqa: ANN401
    return _image(await _call(client().thumb, pid))


@app.put("/v1/immich/people/{pid}", dependencies=[Depends(manager_auth)])
async def immich_person_update(pid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    if "hidden" in body and "name" not in body:
        return await _call(client().set_hidden, pid, bool(body["hidden"]))
    return await _call(client().rename, pid, str(body.get("name", "")))


@app.post("/v1/immich/people/{pid}/name", dependencies=[Depends(manager_auth)])
async def immich_person_name(pid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    return await _call(client().rename, pid, str(body.get("name", "")))


@app.post("/v1/immich/people/{pid}/{verb}", dependencies=[Depends(manager_auth)])
async def immich_person_hide(pid: str, verb: str) -> Any:  # noqa: ANN401
    if verb not in ("hide", "unhide"):
        raise HTTPException(404, "hide or unhide")
    return await _call(client().set_hidden, pid, verb == "hide")


@app.post("/v1/immich/people/rename", dependencies=[Depends(manager_auth)])
async def immich_person_rename(body: dict[str, Any]) -> Any:  # noqa: ANN401
    return await _call(client().rename, str(body.get("id", "")).strip(), str(body.get("name", "")))


@app.get("/v1/immich/people/{pid}/assets", dependencies=[Depends(manager_auth)])
async def immich_person_assets(pid: str, size: int = 60, cursor: str = "") -> Any:  # noqa: ANN401
    return await _call(client().assets, pid, size, cursor)


@app.get("/v1/immich/assets/{aid}/thumb", dependencies=[Depends(manager_auth)])
async def immich_asset_thumb(aid: str, size: str = "thumbnail") -> Any:  # noqa: ANN401
    return _image(await _call(client().asset_thumb, aid, size))


@app.post("/v1/immich/people/merge", dependencies=[Depends(manager_auth)])
async def immich_merge(body: dict[str, Any]) -> Any:  # noqa: ANN401
    ids = body.get("ids") or ([body["id"]] if body.get("id") else [])
    if not isinstance(ids, list):
        raise HTTPException(400, "ids must be a list")
    return await _call(client().merge, str(body.get("into", "")), [str(i) for i in ids])
