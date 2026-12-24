"""Subtitles for the library's films (subtitles.py), fetched in the background one film every few minutes. Manager devices only.

  GET  /v1/subtitles?missing=1        {enabled, running, films: [{id, title, has: [pt|en], missing: [...], got: [pt|pt-BR|en], last_try, error, running}]}
  POST /v1/subtitles/{id}/fetch       fetch for that film now (in the background) -> {started}
  GET  /v1/subtitles/settings         {enabled, opensubtitles: bool}
  POST /v1/subtitles/settings {enabled}
Films are the library's movie ids (GET /v1/library/movies).
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException

import background
import subtitles as subs
from server_app import CFG, CONFIG_PATH, app, library, manager_auth

_cfg = dict(CFG.get("subtitles") or {})


def _movies() -> list[Path]:
    out = []
    for it in library.scan("movies"):
        p = library.find("movies", it["id"])
        if p is not None:
            out.append(p)
    return out


fetcher = subs.Fetcher(CONFIG_PATH.parent / "subtitles.json", _movies,
                       {k: str(_cfg[k]) for k in ("opensubtitles_user", "opensubtitles_password") if _cfg.get(k)},
                       every=float(_cfg.get("every_minutes", 5)) * 60)
if "enabled" in _cfg and not _cfg["enabled"]:
    fetcher.data["enabled"] = False


def _loop() -> None:
    time.sleep(300)
    while True:
        try:
            fetcher.tick()
        except Exception as e:  # noqa: BLE001
            print(f"subtitles: {e}", file=sys.stderr)
        time.sleep(fetcher.every)


if os.environ.get("HOMELAB_FILES_INDEX", "1") != "0":  # (tests switch background work off)
    background.start(_loop, "subtitles")  # review START-04: starts after the server listens


@app.get("/v1/subtitles", dependencies=[Depends(manager_auth)])
async def subtitles_list(missing: int = 0) -> Any:  # noqa: ANN401
    def work() -> list[dict[str, Any]]:
        rows = []
        for it in library.scan("movies"):
            p = library.find("movies", it["id"])
            if p is None:
                continue
            st = fetcher.status(p)
            if missing and not st["missing"]:
                continue
            rows.append({"id": it["id"], "title": it["title"], **st})
        return rows
    return {"enabled": fetcher.enabled, "running": bool(fetcher.running), "films": await asyncio.to_thread(work)}


@app.post("/v1/subtitles/{iid}/fetch", dependencies=[Depends(manager_auth)])
async def subtitles_fetch(iid: str) -> Any:  # noqa: ANN401
    p = library.find("movies", iid)
    if p is None:
        raise HTTPException(404, "not in the movie library")
    if fetcher.running:
        raise HTTPException(409, "already fetching subtitles for another film")
    threading.Thread(target=fetcher.one, args=(p,), daemon=True).start()
    return {"started": True}


@app.get("/v1/subtitles/settings", dependencies=[Depends(manager_auth)])
async def subtitles_settings() -> Any:  # noqa: ANN401
    return {"enabled": fetcher.enabled, "opensubtitles": bool(fetcher.creds)}


@app.post("/v1/subtitles/settings", dependencies=[Depends(manager_auth)])
async def subtitles_settings_set(body: dict[str, Any]) -> Any:  # noqa: ANN401
    if "enabled" in body:
        fetcher.set_enabled(bool(body["enabled"]))
    return {"enabled": fetcher.enabled, "opensubtitles": bool(fetcher.creds)}
