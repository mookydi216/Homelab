"""Game mode (game_mode.py): heavy containers stop while a game runs on this PC, and start again afterwards.

  GET  /v1/gamemode                      {available, enabled, mode, paused, held, since, game, game_mb, last_game,
                                          last_seen, checked, error, known_games, stop, resume_after_min, events}
  POST /v1/gamemode {mode}               "auto" (default) | "on" (stop them now, keep them stopped) | "off" -> status
  POST /v1/gamemode/rescan               scan the game folders again now -> status

Settings live in config.toml [game_mode]: enabled, stop, processes, game_dirs, min_mb, poll_seconds,
confirm_polls, resume_after_min, rescan_hours, scan_depth (all optional; game_mode.py has the defaults).
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

from fastapi import Depends, HTTPException

import background
import game_mode
from server_app import CFG, CONFIG_PATH, app, manager_auth

gm = game_mode.GameMode(dict(CFG.get("game_mode") or {}),
                        CONFIG_PATH.parent / "game-mode.json", CONFIG_PATH.parent / "game-mode-index.json")


@app.get("/v1/gamemode", dependencies=[Depends(manager_auth)])
async def gamemode_status() -> Any:  # noqa: ANN401
    return gm.status()


@app.post("/v1/gamemode", dependencies=[Depends(manager_auth)])
async def gamemode_set(body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        await asyncio.to_thread(gm.set_mode, str(body.get("mode", "")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return gm.status()


@app.post("/v1/gamemode/rescan", dependencies=[Depends(manager_auth)])
async def gamemode_rescan() -> Any:  # noqa: ANN401
    await asyncio.to_thread(gm.refresh_index, True)
    return gm.status()


if os.environ.get("HOMELAB_FILES_INDEX", "1") != "0" and gm.enabled:  # (tests switch background work off)
    background.start(game_mode.loop, "game-mode", (gm,))  # review START-04: starts after the server listens
