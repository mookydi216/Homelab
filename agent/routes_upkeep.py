"""Upkeep and loop-watch status (2026-12-09, Ideas VI 1/7/8/14/17).
  GET /v1/upkeep   {jobs: {forecast, caches, torrents, metadata}, running, loop: {passes, step, stuck_s, slow}}
"""
from __future__ import annotations

from typing import Any

from fastapi import Depends

import loop_watch
import upkeep
from server_app import app, manager_auth


@app.get("/v1/upkeep", dependencies=[Depends(manager_auth)])
async def upkeep_status() -> Any:  # noqa: ANN401
    return {**upkeep.status(), "loop": loop_watch.WATCH.status()}
