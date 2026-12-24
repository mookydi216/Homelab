"""Log keeper routes (log_keeper.py explains the rules).

  GET  /v1/logs/settings              {compact_after_days, keep_forever}
  POST /v1/logs/settings {…}          change the age before old logs are compacted (30..3650 days) / never compact
  POST /v1/logs/run                   move old SSD logs to ~/homelab-logs now, compact the ones older than the setting
A daily pass runs by itself (first one 15 minutes after start).
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException

import jsonfile
import log_keeper as lk
from server_app import CONFIG_PATH, app, manager_auth

SETTINGS = CONFIG_PATH.parent / "log-settings.json"
SRC = Path("/fast")
DEST = Path.home() / "homelab-logs"
_last: dict[str, Any] = {"t": 0, "moved": 0, "bundles": 0, "error": ""}


def _run() -> dict[str, Any]:
    try:
        r = lk.run(SRC, DEST, lk.load_settings(SETTINGS))
        _last.update(t=int(time.time()), moved=r["moved"], bundles=len(r["bundles"]), error="")
    except Exception as e:  # noqa: BLE001
        _last.update(t=int(time.time()), error=str(e)[:200])
    return dict(_last)


def _daily() -> None:
    time.sleep(900)
    while True:
        _run()
        time.sleep(86400)


threading.Thread(target=_daily, name="log-keeper", daemon=True).start()


@app.get("/v1/logs/settings", dependencies=[Depends(manager_auth)])
async def logs_settings() -> Any:  # noqa: ANN401
    return {**lk.load_settings(SETTINGS), "last": dict(_last), "folder": str(DEST)}


@app.post("/v1/logs/settings", dependencies=[Depends(manager_auth)])
async def logs_settings_set(body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        cur = lk.load_settings(SETTINGS)
        new = lk.clean_settings({**cur, **(body or {})})
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from None
    jsonfile.save(SETTINGS, new)
    return new


@app.post("/v1/logs/run", dependencies=[Depends(manager_auth)])
async def logs_run() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(_run)
