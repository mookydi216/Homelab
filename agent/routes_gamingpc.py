"""The gaming PC (gaming_pc.py) and AI subtitles made on its GPU (autosubs.py). Manager devices only.

  GET  /v1/gamingpc                      status: {online, line, paired, host, mac, auto_sleep, idle_minutes, helper, busy,
                                         quiet_min, energy: {kwh, eur, since, sleeps}, services, play, events}
  POST /v1/gamingpc/settings             {host, mac, name, auto_sleep, idle_minutes, idle_watts, sleep_watts, price_kwh,
                                         immich_ml, route_ai} -> status
  POST /v1/gamingpc/find                 helpers answering on the LAN -> {found: [{host, name, paired, version}]}
  POST /v1/gamingpc/pair {code, host?}   pair with the helper (6-digit code from the installer) -> status
  POST /v1/gamingpc/unpair
  POST /v1/gamingpc/wake | /sleep | /sunshine
  POST /v1/gamingpc/play                 wake -> Sunshine -> ready, in the background; watch `play` in the status
  POST /v1/gamingpc/immich-ml {on, dry_run}   PC first in Immich's machine-learning URL list (or out of it)

  GET  /v1/autosubs                      {enabled, wake_pc, cpu_fallback, running, pc_on, queue, recent}
  POST /v1/autosubs/settings             {enabled, wake_pc, cpu_fallback, whisper_model, translate_model}
  POST /v1/autosubs/{id}/make            queue one film (movie id from /v1/library/movies) first -> {position}
  DELETE /v1/autosubs/{id}               take it off the queue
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

import autosubs as autosubs_mod
import background
import gaming_pc as gp
from integrations import Http, short_error
from server_app import CFG, CONFIG_PATH, app, library, manager_auth
from smart import compute, integrations

_PC_CFG = dict(CFG.get("gaming_pc") or {})
_AS_CFG = dict(CFG.get("autosubs") or {})


def _movies() -> list[Path]:
    out = []
    for it in library.scan("movies"):
        p = library.find("movies", it["id"])
        if p is not None:
            out.append(p)
    return out


def _fetcher() -> Any:  # noqa: ANN401
    try:
        import routes_subtitles
        return routes_subtitles.fetcher
    except Exception:  # noqa: BLE001
        return None


def _jellyfin_refresh() -> None:
    c = integrations.get("jellyfin")
    if c:
        import jellyfin as jf_mod
        jf_mod.Jellyfin(c["url"], c.get("api_key", "")).scan()


pc = gp.GamingPC(CONFIG_PATH.parent / "gaming-pc.json", busy=lambda: autosubs.running is not None)
if not pc.cfg.get("host") and _PC_CFG.get("host"):  # config.toml [gaming_pc] host/mac pre-fill a new install
    pc.cfg["host"] = str(_PC_CFG["host"])
    pc.cfg["mac"] = str(_PC_CFG.get("mac", "")).lower()
autosubs = autosubs_mod.AutoSubs(CONFIG_PATH.parent / "autosubs.json", _movies, pc, _AS_CFG, _fetcher(), _jellyfin_refresh)


def _immich_http() -> Http | None:
    c = integrations.get("immich")
    return Http(c["url"].rstrip("/") + "/api", {"x-api-key": c.get("api_key", "")}, timeout=15) if c else None


def _immich_sync(on: bool | None = None, dry_run: bool = False) -> dict[str, Any]:
    h = _immich_http()
    if h is None:
        raise LookupError("Immich is not connected (Server > Integrations)")
    if not pc.cfg.get("host"):
        raise LookupError("the PC's address is not known yet")
    want = bool(pc.cfg.get("immich_ml", True)) if on is None else on
    return gp.set_immich_ml(h, f"http://{pc.cfg['host']}:{gp.IMMICH_ML_PORT}", want, dry_run)


def _after_pair() -> None:
    gp.sync_compute(pc, compute)


pc.on_paired.append(_after_pair)


def _loop() -> None:
    time.sleep(30)
    n = 0
    while True:
        try:
            pc.tick()
            st = pc.live.get("helper") or {}
            if pc.cfg.get("token") and n % 30 == 0:  # every ~30 min: keep the AI node and Immich's list right
                gp.sync_compute(pc, compute)
                if pc.cfg.get("immich_ml", True) and (st.get("services") or {}).get("immich_ml"):
                    _immich_sync(True)
            n += 1
        except Exception as e:  # noqa: BLE001
            print(f"gaming pc: {e}", file=sys.stderr)
        time.sleep(60)


def _subs_loop() -> None:
    time.sleep(240)
    while True:
        try:
            autosubs.tick()
        except Exception as e:  # noqa: BLE001
            print(f"autosubs: {e}", file=sys.stderr)
        time.sleep(120)


if os.environ.get("HOMELAB_FILES_INDEX", "1") != "0":  # (tests switch background work off)
    background.start(_loop, "gaming-pc")  # review START-04: starts after the server listens
    background.start(_subs_loop, "autosubs")  # review START-04: starts after the server listens


async def _run(fn: Any, *a: Any) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(fn, *a)
    except PermissionError as e:
        raise HTTPException(409, str(e)) from None
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "the PC: " + short_error(e)) from None


@app.get("/v1/gamingpc", dependencies=[Depends(manager_auth)])
async def gamingpc_status(fresh: int = 0) -> Any:  # noqa: ANN401
    if fresh or time.time() - (pc.live.get("checked") or 0) > 20:
        await asyncio.to_thread(pc.poll)
    return await asyncio.to_thread(pc.status)  # may ask nvidia-smi the first time


@app.post("/v1/gamingpc/settings", dependencies=[Depends(manager_auth)])
async def gamingpc_settings(body: dict[str, Any]) -> Any:  # noqa: ANN401
    await _run(pc.settings, body)
    if pc.cfg.get("token") and {"host", "name", "mac", "route_ai"} & set(body):
        await _run(gp.sync_compute, pc, compute)
    return pc.status()


@app.post("/v1/gamingpc/find", dependencies=[Depends(manager_auth)])
async def gamingpc_find() -> Any:  # noqa: ANN401
    found = await _run(pc.find)
    return {"found": [{k: f.get(k) for k in ("host", "name", "paired", "version")} for f in found]}


@app.post("/v1/gamingpc/pair", dependencies=[Depends(manager_auth)])
async def gamingpc_pair(body: dict[str, Any]) -> Any:  # noqa: ANN401
    await _run(pc.pair, str(body.get("code", "")), str(body.get("host", "")))
    await asyncio.to_thread(pc.poll)
    return pc.status()


@app.post("/v1/gamingpc/unpair", dependencies=[Depends(manager_auth)])
async def gamingpc_unpair() -> Any:  # noqa: ANN401
    pc.unpair()
    return pc.status()


@app.post("/v1/gamingpc/wake", dependencies=[Depends(manager_auth)])
async def gamingpc_wake() -> Any:  # noqa: ANN401
    if not await _run(pc.wake):
        raise HTTPException(502, "the wake-up packet could not be sent")
    return {"sent": True}


@app.post("/v1/gamingpc/sleep", dependencies=[Depends(manager_auth)])
async def gamingpc_sleep() -> Any:  # noqa: ANN401
    if autosubs.running is not None:
        raise HTTPException(409, "the PC is making subtitles for " + str(autosubs.running.get("title")) + "; try again later")
    await _run(pc.sleep, "asked")
    return {"ok": True}


@app.post("/v1/gamingpc/sunshine", dependencies=[Depends(manager_auth)])
async def gamingpc_sunshine() -> Any:  # noqa: ANN401
    return await _run(pc.start_sunshine)


@app.post("/v1/gamingpc/play", dependencies=[Depends(manager_auth)])
async def gamingpc_play() -> Any:  # noqa: ANN401
    if pc.play.get("step") in ("waking", "starting") and time.time() - pc.play.get("t", 0) < 180:
        return {"play": pc.play}
    if not pc.cfg.get("host"):
        raise HTTPException(409, "set up the PC first (installer on the PC, then Pair)")
    pc.play = {"step": "waking", "msg": "Starting…", "t": int(time.time())}
    threading.Thread(target=pc.play_flow, daemon=True).start()
    return {"play": pc.play}


@app.post("/v1/gamingpc/immich-ml", dependencies=[Depends(manager_auth)])
async def gamingpc_immich(body: dict[str, Any]) -> Any:  # noqa: ANN401
    on = bool(body.get("on", True))
    if not body.get("dry_run"):
        pc.settings({"immich_ml": on})
    return await _run(_immich_sync, on, bool(body.get("dry_run")))


# ---- AI subtitles

def _film(iid: str) -> Path:
    p = library.find("movies", iid)
    if p is None:
        raise HTTPException(404, "not in the movie library")
    return p


@app.get("/v1/autosubs", dependencies=[Depends(manager_auth)])
async def autosubs_status() -> Any:  # noqa: ANN401
    def work() -> dict[str, Any]:
        ids = {}
        for it in library.scan("movies"):
            p = library.find("movies", it["id"])
            if p is not None:
                ids[str(p)] = (it["id"], it["title"])
        st = autosubs.status()
        for row in st["queue"] + st["recent"]:
            row["id"], row["title"] = ids.get(row["film"], ("", row["title"]))
            row.pop("film", None)
        if st["running"]:
            st["running"] = {**st["running"], "id": ids.get(st["running"]["film"], ("",))[0]}
            st["running"].pop("film", None)
        return st
    return await asyncio.to_thread(work)


@app.post("/v1/autosubs/settings", dependencies=[Depends(manager_auth)])
async def autosubs_settings(body: dict[str, Any]) -> Any:  # noqa: ANN401
    return autosubs.settings(body)


@app.post("/v1/autosubs/{iid}/make", dependencies=[Depends(manager_auth)])
async def autosubs_make(iid: str) -> Any:  # noqa: ANN401
    p = await asyncio.to_thread(_film, iid)
    pos = autosubs.add(p)
    if autosubs.running is None:
        threading.Thread(target=autosubs.tick, daemon=True).start()
    return {"position": pos, "pc_on": bool(pc.live.get("online"))}


@app.delete("/v1/autosubs/{iid}", dependencies=[Depends(manager_auth)])
async def autosubs_drop(iid: str) -> Any:  # noqa: ANN401
    return {"removed": autosubs.drop(await asyncio.to_thread(_film, iid))}
