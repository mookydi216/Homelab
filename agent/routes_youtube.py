"""YouTube video downloader API (owner request, 2026-11-09): send a link, the server downloads it in
the background and stores it in the movies library. Same device/account rule as the rest of the
library (`routes_library.py`'s `_check`, `stream` permission for movies) - downloading is really just
"add something to the movies library", so it needs the same access a stream already needs."""

from __future__ import annotations

import re
from typing import Any

from fastapi import Depends, HTTPException, Request

from routes_library import _check
from server_app import app, auth, security, yt_downloads

_URL = re.compile(r"^https?://")


def _device(request: Request) -> str:
    return request.headers.get("x-device-id", "")


@app.post("/v1/library/youtube", dependencies=[Depends(auth)])
async def youtube_start(request: Request) -> Any:  # noqa: ANN401
    _check(request, "youtube")
    body = await request.json()
    url = str(body.get("url", "")).strip()
    if not _URL.match(url):
        raise HTTPException(400, "not a URL")
    job_id = yt_downloads.start(url, _device(request))
    security.log("library", f"YouTube download started: {url}", _device(request))
    return {"job": job_id}


@app.get("/v1/library/youtube/{job_id}", dependencies=[Depends(auth)])
async def youtube_status(job_id: str, request: Request) -> Any:  # noqa: ANN401
    _check(request, "youtube")
    job = yt_downloads.status(job_id)
    if not job:
        raise HTTPException(404, "no such download")
    return job


@app.get("/v1/library/youtube", dependencies=[Depends(auth)])
async def youtube_recent(request: Request) -> Any:  # noqa: ANN401
    _check(request, "youtube")
    return {"jobs": yt_downloads.recent()}
