"""Thin manager-only API for the automatic media-list import (see media_list_import.py).

  POST /v1/media-import/plan  {text, prompt?, engine?}  -> {plan_id, items, engine, needs_confirm: false}
  POST /v1/media-import/run   {plan_id}                 -> {job}
  GET  /v1/media-import/job/{jid}                       -> {total, done, succeeded, failed, results, running, error}
  GET  /v1/media-import/engines                         -> {engines: [local, cloud, auto]}

The profile-session check is explicit even though manager_auth is strict: a cloud account must never be
able to spend the manager's integrations through this endpoint.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import Depends, HTTPException, Request

import media_list_import as media_import
from server_app import app, manager_auth


def import_auth(request: Request) -> str:
    """Manager devices only, never a profile session (which is a weaker, per-account identity)."""
    if "x-profile-session" in request.headers:
        raise HTTPException(403, "media import is for manager devices only")
    return manager_auth(request)


AUTH = [Depends(import_auth)]
_PLAN_CACHE: dict[str, tuple[float, Any]] = {}
_PLAN_INFLIGHT: dict[str, asyncio.Future] = {}


@app.post("/v1/media-import/plan", dependencies=AUTH)
async def media_import_plan(body: dict[str, Any]) -> Any:  # noqa: ANN401
    body = body if isinstance(body, dict) else {}
    args = (str(body.get("text") or ""), str(body.get("prompt") or ""), str(body.get("engine") or "auto"))
    # Review MI-02: the same list sent again (a phone retry after its 120 s timeout) joins the running plan or
    # gets the finished one for 10 minutes, instead of repeating every lookup and model call.
    import hashlib
    key = hashlib.sha256("\x00".join(args).encode()).hexdigest()
    now = time.time()
    for k in [k for k, (t, _) in _PLAN_CACHE.items() if now - t > 600]:
        _PLAN_CACHE.pop(k, None)
    if key in _PLAN_CACHE:
        return _PLAN_CACHE[key][1]
    fut = _PLAN_INFLIGHT.get(key)
    if fut is None:
        fut = asyncio.ensure_future(asyncio.to_thread(media_import.create_plan, *args))
        _PLAN_INFLIGHT[key] = fut
        def done(f: asyncio.Future, k: str = key) -> None:
            _PLAN_INFLIGHT.pop(k, None)
            if not f.cancelled() and f.exception() is None:
                _PLAN_CACHE[k] = (time.time(), f.result())   # a retry after a 504 gets the finished plan
        fut.add_done_callback(done)
    try:
        out = await asyncio.wait_for(asyncio.shield(fut), timeout=110)
        _PLAN_CACHE[key] = (time.time(), out)
        return out
    except TimeoutError:
        raise HTTPException(504, "still matching the list - send it again in a minute to get the plan") from None
    except ValueError as e:
        raise HTTPException(400, str(e)[:160]) from None
    except Exception as e:  # noqa: BLE001 - never leak integration details from a search helper
        raise HTTPException(503, "media import could not make a plan") from None


@app.post("/v1/media-import/run", dependencies=AUTH)
async def media_import_run(body: dict[str, Any]) -> Any:  # noqa: ANN401
    plan_id = str((body if isinstance(body, dict) else {}).get("plan_id") or "")
    try:
        return {"job": await asyncio.to_thread(media_import.start_job, plan_id)}
    except KeyError:
        raise HTTPException(404, "no such media import plan") from None


@app.get("/v1/media-import/job/{jid}", dependencies=AUTH)
async def media_import_job(jid: str) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(media_import.job_status, jid)
    except KeyError:
        raise HTTPException(404, "no such media import job") from None


@app.get("/v1/media-import/engines", dependencies=AUTH)
async def media_import_engines() -> Any:  # noqa: ANN401
    return {"engines": list(media_import.ENGINES)}
