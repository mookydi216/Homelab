"""The AI page (owner, 2026-11-16): one place for everything the local AI does - on the gaming PC when it is on
(GPU), else this server - plus project summaries that the local AI writes and Claude checks when asked.

  GET  /v1/ai/overview                  gaming PC state, every AI feature (on / where / model), photo tags done,
                                        documents indexed, what is running now
  POST /v1/ai/start-all {wake?}         wake the PC, switch on photo tags + document summaries + ask-your-documents
                                        (where = auto: the PC first), use the PC for Immich faces/search, rebuild the
                                        documents index. Answers with what it did, step by step.
  GET  /v1/ai/projects                  project cards + job state + prompts
  POST /v1/ai/projects/run {names?, force?}     local AI writes/refreshes the cards (only changed projects unless force)
  POST /v1/ai/projects/{name}/review    Claude checks one card (the owner's Claude login on this server)
  POST /v1/ai/projects/settings {prompt?, review_prompt?, roots?}   "" = back to the default prompt
Manager devices only.
"""

from __future__ import annotations

import asyncio
import threading

import background
from typing import Any

from fastapi import Depends, HTTPException

import project_digest
from server_app import CONFIG_PATH, app, manager_auth
from smart import ai, compute

import compute as compute_mod
compute_mod.FEATURES.setdefault("projects", "Project summaries (the local AI writes a status card for each project)")
compute_mod.FEATURE_DEFAULTS.setdefault("projects", {"where": "auto", "model": "qwen3:14b"})

digests = project_digest.Digests(CONFIG_PATH.parent / "project-digest.json",
                                 lambda msgs, n: ai.chat("projects", msgs, n, wake=90))


def _gpc() -> Any:  # noqa: ANN401
    import routes_gamingpc
    return routes_gamingpc


def _photos() -> dict[str, Any]:
    try:
        import data_hub
        return data_hub.photos.stats()
    except Exception:  # noqa: BLE001
        return {}


def _docs() -> dict[str, Any]:
    try:
        import routes_ask
        return {**routes_ask.index.counts(), "state": routes_ask.index.state}
    except Exception:  # noqa: BLE001
        return {}


@app.get("/v1/ai/overview", dependencies=[Depends(manager_auth)])
async def ai_overview() -> Any:  # noqa: ANN401
    g = _gpc()
    try:
        pc = await asyncio.to_thread(g.pc.status)
    except Exception as e:  # noqa: BLE001
        pc = {"error": str(e)}
    nodes = compute.nodes()
    sts = await asyncio.gather(*[asyncio.to_thread(compute.status, k) for k in nodes])
    return {"pc": pc, "nodes": [{"id": k, "name": v.get("name", k), **s} for (k, v), s in zip(nodes.items(), sts)],
            "features": compute.features(), "labels": dict(compute_mod.FEATURES),
            "photos": await asyncio.to_thread(_photos), "docs": await asyncio.to_thread(_docs),
            "projects_job": dict(digests.job), "server_model": bool(ai.server_node())}


@app.post("/v1/ai/start-all", dependencies=[Depends(manager_auth)])
async def ai_start_all(body: dict[str, Any]) -> Any:  # noqa: ANN401
    steps: list[dict[str, Any]] = []

    def step(what: str, fn: Any) -> None:  # noqa: ANN401
        try:
            r = fn()
            steps.append({"what": what, "ok": True, "note": "" if r in (None, True) else str(r)[:200]})
        except Exception as e:  # noqa: BLE001
            steps.append({"what": what, "ok": False, "note": str(e)[:200]})

    g = _gpc()
    if body.get("wake", True):
        await asyncio.to_thread(step, "Wake the gaming PC", g.pc.wake)
    for f in ("tagging", "doc_summary", "docs_chat", "projects"):
        await asyncio.to_thread(step, f"Switch on: {compute_mod.FEATURES.get(f, f)}", lambda f=f: compute.set_feature(f, True, "auto") and None)
    await asyncio.to_thread(step, "Immich faces and smart search on the PC", lambda: g._immich_sync(True) and None)

    def reindex() -> str:
        import routes_ask
        if routes_ask.index.state.get("running"):
            return "already running"
        threading.Thread(target=routes_ask.reindex, daemon=True).start()
        return "started"
    await asyncio.to_thread(step, "Rebuild the documents index (Ask your documents)", reindex)
    await asyncio.to_thread(step, "Project summaries (only changed projects)", lambda: "started" if digests.start() else "already running")
    return {"steps": steps}


@app.get("/v1/ai/projects", dependencies=[Depends(manager_auth)])
async def ai_projects() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(digests.list)


@app.post("/v1/ai/projects/run", dependencies=[Depends(manager_auth)])
async def ai_projects_run(body: dict[str, Any]) -> Any:  # noqa: ANN401
    if not compute.feature("projects")["on"]:
        compute.set_feature("projects", True, None)
    names = [str(n) for n in body.get("names") or []] or None
    return {"started": digests.start(names, bool(body.get("force")))}


@app.post("/v1/ai/projects/settings", dependencies=[Depends(manager_auth)])
async def ai_projects_settings(body: dict[str, Any]) -> Any:  # noqa: ANN401
    return await asyncio.to_thread(digests.set_settings, body)


@app.post("/v1/ai/projects/{name}/review", dependencies=[Depends(manager_auth)])
async def ai_projects_review(name: str) -> Any:  # noqa: ANN401
    try:
        return {"started": digests.review(name)}
    except KeyError:
        raise HTTPException(404, "no such project") from None


# ---------------------------------------------------------------- night shift (owner pick 8, 2026-11-16)
# Between `start` and `end` (default 01:00-07:00) the server wakes the gaming PC when there is AI work waiting
# (untagged photos, changed projects, the documents index), lets it work on the GPU, and puts it back to sleep when
# the work is done or the window ends - but only if it was this that woke it, and only when nobody is using the PC.
import json as _json
import os as _os
import sys as _sys
import time as _time

import jsonfile as _jsonfile

NIGHT_FILE = CONFIG_PATH.parent / "ai-night.json"
_night_default = {"on": False, "start": 1, "end": 7, "woke_at": 0, "last": "", "log": []}
try:
    night: dict[str, Any] = {**_night_default, **_json.loads(NIGHT_FILE.read_text(encoding="utf-8"))}
except (OSError, ValueError):
    night = dict(_night_default)


def _night_save() -> None:
    _jsonfile.write(NIGHT_FILE, _json.dumps(night, indent=1), private=True)


def _night_note(text: str) -> None:
    night["last"] = text
    night["log"] = ([f"{_time.strftime('%d/%m %H:%M')} {text}"] + list(night.get("log") or []))[:30]
    _night_save()


def _in_window(h: int) -> bool:
    s, e = int(night["start"]) % 24, int(night["end"]) % 24
    return s <= h < e if s < e else (h >= s or h < e)


def night_backlog() -> list[str]:
    why = []
    ph = _photos()
    if compute.feature("tagging")["on"] and ph.get("photos", 0) - ph.get("tagged", 0) > 0:
        why.append(f"{ph['photos'] - ph['tagged']} photos to tag")
    if compute.feature("projects")["on"] and any(p.get("stale") or not p.get("summary") for p in digests.list()["projects"]):
        why.append("project cards to update")
    return why


def _night_tick() -> None:
    if not night.get("on"):
        return
    g = _gpc()
    now = _time.time()
    inside = _in_window(int(_time.strftime("%H")))
    online = bool(g.pc.live.get("online"))
    if inside:
        work = night_backlog()
        if work and not online and now - float(night.get("woke_at") or 0) > 3 * 3600:
            g.pc.wake()
            night["woke_at"] = now
            _night_note("woke the PC for: " + ", ".join(work))
            return
        if online and night.get("woke_at") and now - float(night["woke_at"]) < 12 * 3600:
            if compute.feature("projects")["on"] and any(p.get("stale") or not p.get("summary") for p in digests.list()["projects"]):
                digests.start()
            if not work and now - float(night["woke_at"]) > 1800 and not g.pc.activity():
                g.pc.sleep("night AI done")
                night["woke_at"] = 0
                _night_note("work done - PC back to sleep")
    elif night.get("woke_at") and online and not g.pc.activity():
        g.pc.sleep("night window over")
        night["woke_at"] = 0
        _night_note("night window over - PC back to sleep")


def _night_loop() -> None:
    _time.sleep(120)
    while True:
        try:
            _night_tick()
        except Exception as e:  # noqa: BLE001
            print(f"ai night: {e}", file=_sys.stderr)
        _time.sleep(300)


if _os.environ.get("HOMELAB_FILES_INDEX", "1") != "0":
    background.start(_night_loop, "ai-night")  # review START-04: starts after the server listens


@app.get("/v1/ai/night", dependencies=[Depends(manager_auth)])
async def ai_night_get() -> Any:  # noqa: ANN401
    return {**night, "backlog": await asyncio.to_thread(night_backlog)}


@app.post("/v1/ai/night", dependencies=[Depends(manager_auth)])
async def ai_night_set(body: dict[str, Any]) -> Any:  # noqa: ANN401
    if "on" in body:
        night["on"] = bool(body["on"])
    for k in ("start", "end"):
        if k in body:
            night[k] = max(0, min(23, int(body[k])))
    _night_save()
    return await ai_night_get()


# ---------------------------------------------------------------- AI workshop (owner, 2026-11-17)
# The local AI keeps improving a COPY of the project by itself until told to stop. See ai_workshop.py.
import ai_workshop

compute_mod.FEATURES.setdefault("workshop", "AI workshop (keeps improving a copy of the project by itself)")
compute_mod.FEATURE_DEFAULTS.setdefault("workshop", {"where": "pc", "model": "qwen2.5-coder:14b"})
if not compute.feature("workshop")["on"] and "workshop" not in (compute.state.get("features") or {}):
    compute.set_feature("workshop", True, "pc", "qwen2.5-coder:14b")
workshop = ai_workshop.Workshop(CONFIG_PATH.parent / "ai-workshop.json",
                                lambda msgs, n, model="": ai.chat("workshop", msgs, n, wake=180, model=model))


@app.get("/v1/workshop", dependencies=[Depends(manager_auth)])
async def workshop_status() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(workshop.status)


@app.post("/v1/workshop/start", dependencies=[Depends(manager_auth)])
async def workshop_start() -> Any:  # noqa: ANN401
    return {"started": workshop.start()}


@app.post("/v1/workshop/stop", dependencies=[Depends(manager_auth)])
async def workshop_stop() -> Any:  # noqa: ANN401
    workshop.stop()
    return {"ok": True}


@app.post("/v1/workshop/chat", dependencies=[Depends(manager_auth)])
async def workshop_chat(body: dict[str, Any]) -> Any:  # noqa: ANN401
    text = str(body.get("text", "")).strip()[:2000]
    if not text:
        raise HTTPException(400, "write something")
    return {"reply": await asyncio.to_thread(workshop.talk, text)}


@app.post("/v1/workshop/settings", dependencies=[Depends(manager_auth)])
async def workshop_settings(body: dict[str, Any]) -> Any:  # noqa: ANN401
    if "pause" in body:
        workshop.state["pause"] = max(5, min(3600, int(body["pause"])))
    if "model" in body:
        compute.set_feature("workshop", None, None, str(body["model"])[:80])
    workshop._save()
    return await asyncio.to_thread(workshop.status)


@app.get("/v1/workshop/commit/{commit}", dependencies=[Depends(manager_auth)])
async def workshop_commit(commit: str) -> Any:  # noqa: ANN401
    try:
        return {"diff": await asyncio.to_thread(workshop.diff, commit)}
    except ValueError:
        raise HTTPException(400, "bad commit") from None
