"""Movie / series episode progress API (2026-11-20).

GET    /v1/media/progress          the account's stored places, a continue-watching list and counts
GET    /v1/media/progress/{key}    one place: {pos_s, dur_s, pct, at, event, finished}
POST   /v1/media/progress          one report {key, pos_s, dur_s, event, at} or a batch {items: [...]}
DELETE /v1/media/progress/{key}    forget one place

Keys are made by media_progress.movie_key() / episode_key(). Reports are accepted from every device of the
account; an older `at` never replaces a newer place. Storage is one small JSON file per account next to books-state.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import jsonfile
import media_progress
from routes_cloud import profile_session
from server_app import app, auth
from server_config import CONFIG_PATH

STATE_DIR = CONFIG_PATH.parent / "media-progress"
_lock = threading.Lock()


def _file(request: Request) -> Path:
    who = profile_session(request) if request.headers.get("x-profile-session") else "_owner"
    return STATE_DIR / media_progress.account_name(who) / "state.json"


def _read(f: Path) -> dict[str, Any]:
    state = jsonfile.load(f, {})
    return state if isinstance(state, dict) else {}


def _write(f: Path, state: dict[str, Any]) -> None:
    data = json.dumps(state, separators=(",", ":"))
    if len(data) > media_progress.STATE_MAX:
        raise HTTPException(413, "too much playback data")
    jsonfile.write(f, data, private=False)


@app.get("/v1/media/progress", dependencies=[Depends(auth)])
async def progress_get(request: Request) -> Any:  # noqa: ANN401
    """Everything a device needs to resume: the raw places, a continue-watching list and counts."""
    state = _read(_file(request))
    return {"progress": state.get("progress") or {}, "resume": media_progress.resume(state),
            "summary": media_progress.summary(state)}


@app.get("/v1/media/progress/{key}", dependencies=[Depends(auth)])
async def progress_one(request: Request, key: str) -> Any:  # noqa: ANN401
    entry = (_read(_file(request)).get("progress") or {}).get(key)
    return entry if isinstance(entry, dict) else {}


@app.post("/v1/media/progress", dependencies=[Depends(auth)])
async def progress_save(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Save one place or a batch. The server resolves movie/episode keys and rejects bad rows."""
    if not isinstance(body, dict):
        raise HTTPException(400, "send a JSON object")
    rows = body.get("items")
    if rows is None:
        rows = [body]
    if not isinstance(rows, list) or len(rows) > 500:
        raise HTTPException(400, "send one place or up to 500 places")
    clean: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            raise HTTPException(400, "bad place")
        key, kind = str(row.get("key") or ""), str(row.get("kind") or "")
        if not key:
            if kind == "episode":
                key = media_progress.episode_key(row.get("series", ""), row.get("season", 0), row.get("episode", 0))
            elif row.get("id"):
                key = media_progress.movie_key(str(row["id"]))
            else:
                raise HTTPException(400, "a place needs a key or an id")
        if len(key) > 260 or not re.fullmatch(r"[A-Za-z0-9:_.\-]+", key):
            raise HTTPException(400, "bad progress key")
        clean.append({**row, "key": key})
    f = _file(request)

    def work() -> dict[str, Any]:
        with _lock:
            state = _read(f)
            got = media_progress.apply_many(state, clean)
            _write(f, state)
        return {"ok": True, **got, "resume": media_progress.resume(state)}
    return await asyncio.to_thread(work)          # a player reports every few seconds and the save waits for the disk


@app.delete("/v1/media/progress/{key}", dependencies=[Depends(auth)])
async def progress_delete(request: Request, key: str) -> Any:  # noqa: ANN401
    f = _file(request)

    def work() -> None:
        with _lock:
            state = _read(f)
            if (state.get("progress") or {}).pop(key, None) is not None:
                _write(f, state)
    await asyncio.to_thread(work)
    return {"ok": True}


@app.get("/v1/media/resume", dependencies=[Depends(auth)])
async def progress_resume(request: Request, limit: int = 20) -> Any:  # noqa: ANN401
    """Just the continue-watching list, for a home card or a watch glance."""
    state = _read(_file(request))
    return {"items": media_progress.resume(state, limit), "summary": media_progress.summary(state)}
