"""PC game saves (pc_game_saves.py): the PC's Stardew Valley / Terraria / Hollow Knight ... saves kept on the Homelab.

  GET  /v1/pcsaves                       {games: [{id, name, on_pc, folder, files, updated, newer_elsewhere}]}
  POST /v1/pcsaves/scan                  back up now -> {sent: {game: files}, games: [...]}
  POST /v1/pcsaves/restore {game}        the owner's explicit "copy to PC": the Homelab's newest copy onto the PC
                                         (the PC's current files are archived first) -> {game, files, folder, undo}

Read-only on the PC unless restore is called. Runs a backup every 30 min in the background.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

from fastapi import Depends, HTTPException

import background
import jsonfile
import pc_game_saves
from server_app import CONFIG_PATH, app, manager_auth, retro_library

pcs = pc_game_saves.PcGameSaves(retro_library, CONFIG_PATH.parent / "pc-game-saves.json",
                                CONFIG_PATH.parent / "pc-save-archive",
                                device_id="pc-" + socket.gethostname().lower(), device_label=f"PC ({socket.gethostname()})",
                                manifest_cache=CONFIG_PATH.parent / "save-manifest-index.json")


# 2026-12-17 (owner: "make the saves section look way better"): each game gets its Steam header picture, looked up
# once by name through Steam's public store search (only the game's name leaves the server) and cached.
_ART_PATH = CONFIG_PATH.parent / "pcsaves-art.json"
_art_lock = threading.Lock()
_art_busy = False


def _art_map() -> dict[str, str]:
    return jsonfile.load(_ART_PATH, {})


def _fill_art(names: list[str]) -> None:
    global _art_busy
    try:
        art = _art_map()

        def norm(t: str) -> str:
            return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()
        for name in names[:40]:
            url = "https://store.steampowered.com/api/storesearch/?" + urllib.parse.urlencode({"term": name, "cc": "pt", "l": "english"})
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 HomelabGames", "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - fixed Steam store host
                    items = [i for i in (json.loads(r.read(2 << 20)).get("items") or []) if i.get("type") == "app"]
            except Exception:  # noqa: BLE001
                continue
            best = next((i for i in items if norm(i.get("name", "")) == norm(name)), items[0] if items else None)
            art[name] = (f"https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{int(best['id'])}/header.jpg"
                         if best else "")
            time.sleep(0.4)
        with _art_lock:
            jsonfile.save(_ART_PATH, {**_art_map(), **art})
    finally:
        _art_busy = False


def _with_art(games: list[dict[str, Any]]) -> dict[str, Any]:
    global _art_busy
    art = _art_map()
    missing = [g["name"] for g in games if g.get("name") and g["name"] not in art]
    if missing and not _art_busy:
        _art_busy = True
        threading.Thread(target=_fill_art, args=(missing,), daemon=True, name="pcsaves-art").start()
    for g in games:
        g["art"] = art.get(g.get("name") or "", "")
    return {"games": games, "last_scan": int(getattr(pcs, "last_scan", 0) or 0),
            "auto": sum(1 for g in games if g.get("auto")), "too_big": list(pcs.too_big.values())}


@app.get("/v1/pcsaves", dependencies=[Depends(manager_auth)])
async def pcsaves_status() -> Any:  # noqa: ANN401
    return _with_art(await asyncio.to_thread(pcs.status))


@app.post("/v1/pcsaves/scan", dependencies=[Depends(manager_auth)])
async def pcsaves_scan() -> Any:  # noqa: ANN401
    sent = await asyncio.to_thread(pcs.backup)
    return {"sent": sent, **_with_art(await asyncio.to_thread(pcs.status))}


@app.post("/v1/pcsaves/restore", dependencies=[Depends(manager_auth)])
async def pcsaves_restore(body: dict[str, Any]) -> Any:  # noqa: ANN401
    gid = str(body.get("game", ""))
    if gid not in pc_game_saves.GAMES and gid not in await asyncio.to_thread(pcs.found):
        raise HTTPException(400, "unknown game")
    try:
        return await asyncio.to_thread(pcs.restore_to_pc, gid)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from None


if os.environ.get("HOMELAB_FILES_INDEX", "1") != "0":
    background.start(pc_game_saves.loop, "pc-game-saves", (pcs,))
