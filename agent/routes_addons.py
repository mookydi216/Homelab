"""Add-ons (addons.py, docs/EXTRAS.md): install from the Extras store, read the code, switch the program on, remove.

  GET    /v1/addons                         {addons: [{id, name, author, version, about, sha, trusted, has_program, running,
                                                       screens, code: {run, files} | null}]}
  POST   /v1/addons/install {id} | {extra}  install one from the store catalog (by id) or a whole file (manager)
  POST   /v1/addons/{id}/trust {on}         after reading the code: run / stop its program (manager)
  DELETE /v1/addons/{id}                    stop and delete (manager)
  ANY    /v1/addon/{id}/{path}              forwarded to the add-on's own program on 127.0.0.1 (any paired device)
Add-on screens appear among the normal panels (ids "x-<addon>-<screen>") in their `place`.
"""

from __future__ import annotations

import asyncio
import atexit
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response

import addons as ad
import panels
from server_app import CFG, CONFIG_PATH, app, auth, manager_auth

ADDONS = ad.Addons(str((CFG.get("addons") or {}).get("dir") or (CONFIG_PATH.parent.parent / "addons")))
panels.EXTRA_SOURCES.append(ADDONS.panels)
atexit.register(ADDONS.stop_all)


@app.get("/v1/addons", dependencies=[Depends(auth)])
async def addons_list() -> Any:  # noqa: ANN401
    return {"addons": ADDONS.listing()}


@app.post("/v1/addons/install", dependencies=[Depends(manager_auth)])
async def addons_install(body: dict[str, Any]) -> Any:  # noqa: ANN401
    extra = body.get("extra")
    if extra is None:
        import routes_store
        extra = next((x for x in routes_store.catalog() if x.get("id") == body.get("id")), None)
        if extra is None:
            raise HTTPException(404, "no add-on with that id in the store")
        extra = {k: v for k, v in extra.items() if k not in ("source", "sha")}
    try:
        return await asyncio.to_thread(ADDONS.install, extra)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/v1/addons/{xid}/trust", dependencies=[Depends(manager_auth)])
async def addons_trust(xid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(ADDONS.set_trusted, xid, bool(body.get("on")))
    except KeyError as e:
        raise HTTPException(404, "not installed") from e
    except (ValueError, PermissionError) as e:
        raise HTTPException(400, str(e)) from e


@app.delete("/v1/addons/{xid}", dependencies=[Depends(manager_auth)])
async def addons_remove(xid: str) -> Any:  # noqa: ANN401
    return {"removed": await asyncio.to_thread(ADDONS.remove, xid)}


@app.api_route("/v1/addon/{xid}/{sub:path}", methods=["GET", "POST", "PUT", "DELETE"], dependencies=[Depends(auth)])
async def addon_forward(xid: str, sub: str, request: Request) -> Any:  # noqa: ANN401
    if xid not in ADDONS.state:
        raise HTTPException(404, "no such add-on")
    body = await request.body() if request.method != "GET" else None
    try:
        code, data, ctype = await asyncio.to_thread(ADDONS.forward, xid, request.method, sub, request.url.query, body)
    except PermissionError as e:
        raise HTTPException(403, str(e)) from e
    except (ValueError, OSError) as e:
        raise HTTPException(502, f"the add-on did not answer: {e}") from e
    return Response(data, status_code=code, media_type=ctype)
