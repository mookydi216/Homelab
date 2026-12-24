"""Anomaly radar (M2 #11), skill library (#20) and typing trainer (I2). Logic is in anomaly_radar.py, skills.py, typing_trainer.py.

  GET  /v1/assistant/anomalies        what is unusual right now compared with this machine's last 2 weeks
  GET  /v1/skills   POST /v1/skills {name, steps[], note?}   POST /v1/skills/{name}/run   DELETE /v1/skills/{name}
                                      named automations made only of the safe queue tasks (assistant_routines.QUEUE_SAFE)
  GET  /v1/trainer/next               a 4-line exercise from the owner's own code/notes     POST /v1/trainer/score {expected, typed, seconds}
A sampler stores one reading every 10 minutes (14 days kept); an unusual reading becomes the alert `anomaly:<metric>:<day>`.
"""

from __future__ import annotations

import asyncio
import copy
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException

import anomaly_radar
import drives
import assistant_routines as ar
import jsonfile
import skills
import typing_trainer
from server_app import ALERT_SOURCES, CONFIG_PATH, app, manager_auth

SAMPLES = CONFIG_PATH.parent / "anomaly-samples.json"
SKILLS = CONFIG_PATH.parent / "skills.json"
SCORES = CONFIG_PATH.parent / "trainer-scores.json"
KEEP = 2016                      # 14 days of 10-minute samples
_lock = threading.Lock()
_current: list[dict[str, Any]] = []


def _history() -> list[dict[str, float]]:
    h = jsonfile.load(SAMPLES, []) or []
    return h if isinstance(h, list) else []


def _mine(hist: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Only this computer's readings: the file came along when the server moved to another one."""
    pc = drives.machine()
    return [h for h in hist if h.get("pc") == pc]


def _sampler() -> None:
    global _current
    time.sleep(120)
    while True:
        try:
            now = anomaly_radar.sample()
            with _lock:
                hist = _history()
                _current = anomaly_radar.detect(_mine(hist), now)     # before this reading joins the history
                hist.append({**now, "t": int(time.time()), "pc": drives.machine()})
                jsonfile.save(SAMPLES, hist[-KEEP:], indent=None)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(600)


def _alerts() -> list[dict[str, str]]:
    day = time.strftime("%Y-%m-%d")
    return [{"id": f"anomaly:{a['metric']}:{day}", "x": "Unusual: " + a["text"]} for a in list(_current)]


if _alerts not in ALERT_SOURCES:
    ALERT_SOURCES.append(_alerts)
threading.Thread(target=_sampler, name="anomaly-radar", daemon=True).start()


@app.get("/v1/assistant/anomalies", dependencies=[Depends(manager_auth)])
async def anomalies() -> Any:  # noqa: ANN401
    return {"items": list(_current), "samples": len(await asyncio.to_thread(_history))}


# ---------------------------------------------------------------- skills
def _skills() -> list[dict[str, Any]]:
    s = jsonfile.load(SKILLS, []) or []
    return s if isinstance(s, list) else []


@app.get("/v1/skills", dependencies=[Depends(manager_auth)])
async def skills_list() -> Any:  # noqa: ANN401
    return {"items": _skills(), "allowed": list(ar.QUEUE_SAFE)}


@app.post("/v1/skills", dependencies=[Depends(manager_auth)])
async def skills_save(body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        sk = skills.validate(body or {}, ar.QUEUE_SAFE)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    with _lock:
        jsonfile.save(SKILLS, [s for s in _skills() if s["name"] != sk["name"]] + [sk])
    return sk


@app.post("/v1/skills/{name}/run", dependencies=[Depends(manager_auth)])
async def skills_run(name: str) -> Any:  # noqa: ANN401
    import routes_assistant_more as more
    sk = next((s for s in _skills() if s["name"] == name.lower()), None)
    if sk is None:
        raise HTTPException(404, "no such skill")
    return {"name": sk["name"], "results": await asyncio.to_thread(skills.run, sk, more._queue_run)}


@app.delete("/v1/skills/{name}", dependencies=[Depends(manager_auth)])
async def skills_delete(name: str) -> Any:  # noqa: ANN401
    with _lock:
        jsonfile.save(SKILLS, [s for s in _skills() if s["name"] != name.lower()])
    return {"ok": True}


# ---------------------------------------------------------------- typing trainer
def _files() -> list[Path]:
    import server_app
    code = Path.home() / "projects/kicad-projects/Homelab-github/agent"
    notes = Path(server_app.NOTES_DIR)
    return [p for p in [*code.glob("*.py"), *notes.rglob("*.md")] if p.is_file() and "test_" not in p.name][:400]


@app.get("/v1/trainer/next", dependencies=[Depends(manager_auth)])
async def trainer_next() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(lambda: typing_trainer.pick(_files(), int(time.time() // 60)))


@app.post("/v1/trainer/score", dependencies=[Depends(manager_auth)])
async def trainer_score(body: dict[str, Any]) -> Any:  # noqa: ANN401
    r = typing_trainer.score(str(body.get("expected") or ""), str(body.get("typed") or ""), float(body.get("seconds") or 1))
    with _lock:
        rows = jsonfile.load(SCORES, []) or []
        rows.append({**r, "t": int(time.time())})
        jsonfile.save(SCORES, rows[-200:])
    best = max((x["wpm"] for x in rows if x.get("accuracy", 0) >= 90), default=0)
    return {**r, "best_wpm": best, "tries": len(rows)}


# ---------------------------------------------------------------- code companion, safe part (M2 #8): nightly tests, report only
CODECHECK = CONFIG_PATH.parent / "code-check.json"
_cc_running = threading.Event()


def _code_check() -> dict[str, Any]:
    """Run the agent's tests (each file alone, nice 19, sandboxed config) and compare with the baseline. Never edits code."""
    import code_check
    if _cc_running.is_set():
        return {"running": True}
    _cc_running.set()
    try:
        folder = Path.home() / "projects/kicad-projects/Homelab-github/agent"
        py = str(Path.home() / ".venvs/homelab-agent/bin/python")
        run = code_check.run_all(folder, py)
        st = jsonfile.load(CODECHECK, {}) or {}
        base = st.get("baseline") or run["results"]
        new_fail = code_check.compare(base, run["results"])
        jsonfile.save(CODECHECK, {"baseline": base, "last": run, "new_failures": new_fail})
        return {"files": len(run["results"]), "new_failures": new_fail, "secs": run["secs"]}
    finally:
        _cc_running.clear()


def _code_alerts() -> list[dict[str, str]]:
    nf = (jsonfile.load(CODECHECK, {}) or {}).get("new_failures") or []
    return [{"id": "codecheck:" + ",".join(nf)[:60], "x": "Tests that passed before now fail: " + ", ".join(nf[:6]) + ". Nothing was changed - please review.",
             "actions": [{"label": "Test again", "method": "POST", "path": "/v1/code-check/run", "body": {}}]}] if nf else []


if _code_alerts not in ALERT_SOURCES:
    ALERT_SOURCES.append(_code_alerts)


def _code_nightly() -> None:
    time.sleep(1800)
    while True:
        try:
            import assistant_presence
            if time.localtime().tm_hour == 3 and not assistant_presence.heavy_wait():
                _code_check()
                time.sleep(3600)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(900)


threading.Thread(target=_code_nightly, name="code-check", daemon=True).start()


@app.get("/v1/code-check", dependencies=[Depends(manager_auth)])
async def code_check_state() -> Any:  # noqa: ANN401
    st = jsonfile.load(CODECHECK, {}) or {}
    return {"running": _cc_running.is_set(), "new_failures": st.get("new_failures", []), "last": (st.get("last") or {}).get("t", 0),
            "files": len((st.get("last") or {}).get("results", {})), "failing": sum(v == "fail" for v in (st.get("last") or {}).get("results", {}).values())}


@app.post("/v1/code-check/run", dependencies=[Depends(manager_auth)])
async def code_check_run() -> Any:  # noqa: ANN401
    threading.Thread(target=_code_check, name="code-check-now", daemon=True).start()
    return {"started": True}


# ---------------------------------------------------------------- one voice (M2 #10): the assistant speaks through the local Piper
@app.post("/v1/voice/say", dependencies=[Depends(manager_auth)])
async def voice_say(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{text, voice?} -> audio/wav in the same Piper voice everywhere (default pt_PT-tugão-medium). Local only: nothing leaves the server."""
    from fastapi import Response

    import wyoming_tts
    text = str((body or {}).get("text") or "").strip()
    if not text:
        raise HTTPException(400, "send {text}")
    try:
        wav = await asyncio.to_thread(wyoming_tts.synthesize, text, "127.0.0.1", 10200, str((body or {}).get("voice") or wyoming_tts.DEFAULT_VOICE))
    except (OSError, RuntimeError, ValueError) as e:
        raise HTTPException(502, f"Piper did not answer: {str(e)[:80]}") from None
    return Response(wav, media_type="audio/wav")


# ---------------------------------------------------------------- research notes (M2 #7)
@app.post("/v1/research", dependencies=[Depends(manager_auth)])
async def research_topic(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{topic} -> a note under Notes/Research/ (Wikipedia summary, related terms, source link). Only the topic words leave the server."""
    import research_notes
    import server_app
    topic = str((body or {}).get("topic") or "").strip()
    try:
        info = await asyncio.to_thread(research_notes.lookup, topic)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except OSError as e:
        raise HTTPException(502, f"Wikipedia did not answer: {str(e)[:60]}") from None
    folder = Path(server_app.NOTES_DIR) / "Research"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / research_notes.file_name(info["title"])
    path.write_text(research_notes.markdown(topic, info, time.strftime("%Y-%m-%d")), encoding="utf-8")
    return {"title": info["title"], "note": str(path.relative_to(server_app.NOTES_DIR)), "summary": info["summary"][:300]}


# ---------------------------------------------------------------- hardware advisor (round 4 #15)
def _advice() -> list[dict[str, str]]:
    import hardware_advisor
    return hardware_advisor.advise(_mine(_history()), hardware_advisor.usb_slow_disks(), hardware_advisor.io_pressure())


@app.get("/v1/assistant/hardware-advice", dependencies=[Depends(manager_auth)])
async def hardware_advice() -> Any:  # noqa: ANN401
    """The upgrades that would help this machine, from its own last-2-weeks numbers and the disk link speed. Advice only."""
    return {"items": await asyncio.to_thread(_advice), "samples": len(await asyncio.to_thread(_history))}


_tip: tuple[float, list[dict[str, str]]] = (0.0, [])


def _advice_alerts() -> list[dict[str, str]]:
    """Once a week-day id so it can be swiped away: the single best suggestion."""
    global _tip
    try:
        if time.monotonic() - _tip[0] > 600 or not _tip[0]:     # alerts are asked for all the time; the samples change every 10 minutes
            _tip = (time.monotonic(), _advice()[:1])
        top = _tip[1]
        return [{"id": "hwadvice:" + top[0]["part"][:30] + ":" + time.strftime("%G-W%V"), "x": f"Hardware tip: {top[0]['part']} - {top[0]['gain']}. {top[0]['why']}"}] if top else []
    except Exception:  # noqa: BLE001
        return []


if _advice_alerts not in ALERT_SOURCES:
    ALERT_SOURCES.append(_advice_alerts)


# ---------------------------------------------------------------- audit view (round 4 #19), shelves (#11), intent memory (#2)
@app.get("/v1/assistant/audit", dependencies=[Depends(manager_auth)])
async def assistant_audit(days: float = 14, only: str = "") -> Any:  # noqa: ANN401
    """Every decision the assistant took on its own, newest first, with the reason and whether it was undone: the 'ethics & safety log'.
    only=undone | failed | blocked narrows it; deletes, moves, messages and anything that failed are marked high-trust."""
    import assistant_actions as acts
    import routes_assistant

    def work() -> list[dict[str, Any]]:
        rows = routes_assistant.db.actions(time.time() - max(1, min(days, 90)) * 86400, 1000)
        out = []
        for r in rows:
            a = acts.CATALOG.get(r["action"])
            text = a.describe(r["args"]) if a else r["action"]
            high = any(w in (r["action"] + text).lower() for w in ("delete", "remove", "move", "send", "free", "clean", "purge", "unmonitor")) or not r["ok"]
            out.append({"id": r["id"], "at": int(r["ts"]), "text": text, "area": r["area"], "why": r["why"], "ok": bool(r["ok"]), "undone": bool(r["undone"]),
                        "high_trust": high, "confidence": r["confidence"]})
        if only == "undone":
            out = [o for o in out if o["undone"]]
        elif only == "failed":
            out = [o for o in out if not o["ok"]]
        elif only == "blocked":
            out = [o for o in out if o["high_trust"]]
        return out[:300]
    return {"items": await asyncio.to_thread(work)}


@app.get("/v1/assistant/shelves", dependencies=[Depends(manager_auth)])
async def assistant_shelves_route() -> Any:  # noqa: ANN401
    """Themed shelves built from the Jellyfin library and what was watched (short films, comfort, series to finish). Read-only."""
    import assistant_shelves
    import routes_jellyfin

    def work() -> list[dict[str, Any]]:
        c = routes_jellyfin.client()
        uid = c._user_id()
        f = "Genres,CommunityRating,RunTimeTicks,UserData,ProductionYear"
        mv = c.http.call(f"/Items?userId={uid}&includeItemTypes=Movie&recursive=true&limit=400&fields={f}").get("Items", [])
        sr = c.http.call(f"/Items?userId={uid}&includeItemTypes=Series&recursive=true&limit=300&fields={f}").get("Items", [])
        return assistant_shelves.shelves(mv, sr)
    try:
        return {"shelves": await asyncio.to_thread(work)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Jellyfin did not answer: {str(e)[:80]}") from None


INTENTS = CONFIG_PATH.parent / "intents.json"


def remember_intent(what: str) -> bool:
    """Store one intention (True when new). Used by the intents route and by the ask entry (routes_home) when a sentence carries one."""
    what = what.strip()[:80]
    if len(what) < 3:
        return False
    with _lock:
        rows = jsonfile.load(INTENTS, []) or []
        if any(r["what"].lower() == what.lower() and not r.get("done") for r in rows):
            return False
        rows.append({"id": uuid_hex(), "what": what, "at": int(time.time()), "followed": False, "done": False, "note": ""})
        jsonfile.save(INTENTS, rows[-100:])
    return True


@app.post("/v1/assistant/intents", dependencies=[Depends(manager_auth)])
async def intents_add(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{text} (a sentence like 'I want to look into a new GPU') or {what} -> remembered; two days later a research note is written and an alert asks if it helped."""
    import intent_memory
    what = str((body or {}).get("what") or intent_memory.extract(str((body or {}).get("text") or "")))[:80].strip()
    if len(what) < 3:
        raise HTTPException(400, "say what you want to look into, e.g. 'I want to look into a new GPU'")
    return {"ok": True, "what": what, "new": remember_intent(what)}


def uuid_hex() -> str:
    import uuid
    return uuid.uuid4().hex[:8]


@app.get("/v1/assistant/intents", dependencies=[Depends(manager_auth)])
async def intents_list() -> Any:  # noqa: ANN401
    return {"items": list(reversed(jsonfile.load(INTENTS, []) or []))[:30]}


@app.post("/v1/assistant/intents/{iid}/done", dependencies=[Depends(manager_auth)])
async def intents_done(iid: str) -> Any:  # noqa: ANN401
    with _lock:
        rows = jsonfile.load(INTENTS, []) or []
        for r in rows:
            if r["id"] == iid:
                r["done"] = True
        jsonfile.save(INTENTS, rows)
    return {"ok": True}


def _intents_followed(notes: dict[str, str]) -> None:
    """Marks them on a fresh copy: the lookups take a while, and the owner may have added or finished one meanwhile."""
    with _lock:
        rows = jsonfile.load(INTENTS, []) or []
        for r in rows:
            if r["id"] in notes:
                r["followed"] = True
                r["note"] = notes[r["id"]] or r.get("note", "")
        jsonfile.save(INTENTS, rows)


def _intent_follow_up() -> None:
    """Every 3 hours: intentions older than 2 days get a Wikipedia research note (when the topic is findable) and become an alert."""
    time.sleep(2400)
    while True:
        try:
            import intent_memory
            import research_notes
            import server_app
            rows = jsonfile.load(INTENTS, []) or []
            followed: dict[str, str] = {}                  # id -> note written
            for r in intent_memory.due(rows):
                note = ""
                try:
                    info = research_notes.lookup(r["what"])
                    folder = Path(server_app.NOTES_DIR) / "Research"
                    folder.mkdir(parents=True, exist_ok=True)
                    p = folder / research_notes.file_name(info["title"])
                    p.write_text(research_notes.markdown(r["what"], info, time.strftime("%Y-%m-%d")), encoding="utf-8")
                    note = str(p.relative_to(server_app.NOTES_DIR))
                except Exception:  # noqa: BLE001 - no note is fine: the reminder still goes out
                    pass
                followed[r["id"]] = note
            if followed:
                _intents_followed(followed)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(3 * 3600)


def _intent_alerts() -> list[dict[str, str]]:
    rows = [r for r in (jsonfile.load(INTENTS, []) or []) if r.get("followed") and not r.get("done")]
    return [{"id": f"intent:{r['id']}", "x": f"You wanted to look into '{r['what']}'." + (f" I wrote a note: {r['note']}." if r.get("note") else " Still on your mind?"),
             "actions": [{"label": "Done", "method": "POST", "path": f"/v1/assistant/intents/{r['id']}/done", "body": {}}]} for r in rows[:3]]


if _intent_alerts not in ALERT_SOURCES:
    ALERT_SOURCES.append(_intent_alerts)
threading.Thread(target=_intent_follow_up, name="intent-follow-up", daemon=True).start()


# ---------------------------------------------------------------- digital twin (round 4 #1)
def _twin() -> dict[str, Any]:
    import hardware_advisor
    import home_twin
    import server_app
    disks = [{"path": d["m"], "total_gb": d["t"] / 2**30, "free_gb": d["f"] / 2**30} for d in drives.current()]
    cont = [{"name": c.get("n"), "running": c.get("st") == "running"} for c in list(server_app.docker.containers.values())]
    return home_twin.snapshot(disks, cont, hardware_advisor.usb_slow_disks(), hardware_advisor.io_pressure())


@app.get("/v1/assistant/twin", dependencies=[Depends(manager_auth)])
async def twin_get() -> Any:  # noqa: ANN401
    """The server as plain data: disks (free/total), containers, slow links, I/O wait. Read-only."""
    return await asyncio.to_thread(_twin)


@app.post("/v1/assistant/twin/what-if", dependencies=[Depends(manager_auth)])
async def twin_what_if(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{type: move, gb, from, to} | {type: stop, container} | {type: start, container, memory_mb} -> {ok, free_after_gb, warnings}. Nothing is changed."""
    import home_twin
    return await asyncio.to_thread(lambda: home_twin.what_if(_twin(), body or {}))


# ---------------------------------------------------------------- delegated errands (round 4 #6): plan first, run only after Approve
ERRANDS = CONFIG_PATH.parent / "errands.json"


def _errand_handlers() -> dict[str, Any]:
    def gpu(on: bool):
        def f() -> str:
            import routes_gamingpc
            routes_gamingpc.pc.cfg["gpu_manual_stop"] = on
            routes_gamingpc.pc._save()
            return "background GPU jobs blocked" if on else "background GPU jobs allowed"
        return f

    def play() -> str:
        import routes_gamingpc
        pc = routes_gamingpc.pc
        if not pc.cfg.get("host"):
            raise RuntimeError("the gaming PC is not set up")
        pc.play = {"step": "waking", "msg": "Starting…", "t": int(time.time())}
        threading.Thread(target=pc.play_flow, daemon=True).start()
        return "waking the PC and starting Sunshine (watch Server > Gaming PC)"

    def queue_task(name: str) -> str:
        import assistant_routines as ar
        task = name.split(":", 1)[1]
        if task not in ar.QUEUE_SAFE:
            raise RuntimeError("not a safe task")
        rows = jsonfile.load(CONFIG_PATH.parent / "assistant-queue.json", []) or []
        if not any(r.get("task") == task and not r.get("done") for r in rows):
            rows.append({"id": uuid_hex(), "task": task, "at": int(time.time()), "done": False, "result": ""})
            jsonfile.save(CONFIG_PATH.parent / "assistant-queue.json", rows[-100:])
        return f"{task} queued for a quiet moment"

    def trip() -> str:
        import routes_assistant
        routes_assistant.db.add_event("trip_pack", "", "errand", "errand", {})
        return "the phone packs your reading next time it is on Wi-Fi"
    return {"gpu_block_on": gpu(True), "gpu_block_off": gpu(False), "gaming_play": play, "trip_pack": trip, "queue:*": queue_task}


def _errands() -> list[dict[str, Any]]:
    r = jsonfile.load(ERRANDS, []) or []
    return r if isinstance(r, list) else []


@app.get("/v1/errands", dependencies=[Depends(manager_auth)])
async def errands_list() -> Any:  # noqa: ANN401
    import errands
    return {"templates": {k: {"title": v["title"], "steps": [s["label"] for s in v["steps"]]} for k, v in errands.TEMPLATES.items()}, "plans": list(reversed(_errands()))[:20]}


@app.post("/v1/errands/plan", dependencies=[Depends(manager_auth)])
async def errands_plan(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{name} -> a plan with its steps; NOTHING runs until POST /v1/errands/{id}/approve."""
    import errands
    try:
        plan = errands.make_plan(str((body or {}).get("name") or ""))
    except KeyError:
        raise HTTPException(404, "unknown errand (see GET /v1/errands)") from None
    with _lock:
        jsonfile.save(ERRANDS, (_errands() + [plan])[-40:])
    return plan


@app.post("/v1/errands/{eid}/approve", dependencies=[Depends(manager_auth)])
async def errands_approve(eid: str) -> Any:  # noqa: ANN401
    import errands
    with _lock:                                    # taken before it runs, so a double tap cannot run it twice
        rows = _errands()
        plan = next((p for p in rows if p["id"] == eid), None)
        if plan is None:
            raise HTTPException(404, "no such plan")
        if plan["state"] != "planned":
            raise HTTPException(409, "this plan was already run or cancelled")
        todo = copy.deepcopy(plan)
        plan["state"] = "running"
        jsonfile.save(ERRANDS, rows)
    done = await asyncio.to_thread(errands.run_plan, todo, _errand_handlers())
    with _lock:
        jsonfile.save(ERRANDS, [done if p["id"] == eid else p for p in _errands()])
    return done


@app.post("/v1/errands/{eid}/cancel", dependencies=[Depends(manager_auth)])
async def errands_cancel(eid: str) -> Any:  # noqa: ANN401
    with _lock:
        rows = _errands()
        for p in rows:
            if p["id"] == eid and p["state"] == "planned":
                p["state"] = "cancelled"
        jsonfile.save(ERRANDS, rows)
    return {"ok": True}


# ---------------------------------------------------------------- second opinion (round 4 #7)
@app.post("/v1/assistant/second-opinion", dependencies=[Depends(manager_auth)])
async def second_opinion_route(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{kind, path?, paths?, gb?, to_trash?} -> {go, reasons}: a rule-based review that does not trust the planner (protected folders, no trash step, huge moves). Read-only."""
    import second_opinion
    return second_opinion.review(body or {})


# ---------------------------------------------------------------- firmware hub, read-only half (H3)
def _held_ports() -> set[str]:
    held = set()
    for link in ("/dev/homelab-lora",):                      # the Meshtastic radio bridge service owns this one
        try:
            held.add(str(Path(link).resolve()))
        except OSError:
            pass
    return held


@app.get("/v1/firmware/devices", dependencies=[Depends(manager_auth)])
async def firmware_devices() -> Any:  # noqa: ANN401
    """USB boards plugged into the server (ESP32, nRF52, RP2040...), what they are, and which one the radio bridge holds. Never flashes."""
    import firmware_hub
    from serial.tools import list_ports

    def work() -> list[dict[str, Any]]:
        ports = [{"device": p.device, "vid": p.vid, "pid": p.pid, "description": p.description} for p in list_ports.comports()]
        return firmware_hub.describe(ports, _held_ports())
    return {"items": await asyncio.to_thread(work)}


@app.post("/v1/firmware/identify", dependencies=[Depends(manager_auth)])
async def firmware_identify(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{port} -> the ESP chip type and MAC via esptool `chip_id` (read-only). Refused for the port the radio bridge holds."""
    import subprocess
    import firmware_hub
    port = str((body or {}).get("port") or "")
    esptool = Path.home() / ".platformio312/packages/tool-esptoolpy/esptool.py"
    if not esptool.is_file():
        raise HTTPException(409, "esptool is not installed (PlatformIO package tool-esptoolpy)")
    try:
        cmd = firmware_hub.chip_id_cmd(port, str(esptool))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if str(Path(port).resolve()) in _held_ports():
        raise HTTPException(409, "that port is in use by the radio bridge; stop the bridge first (owner decision)")
    cmd[0] = str(Path.home() / ".venvs/homelab-agent/bin/python")
    r = await asyncio.to_thread(lambda: subprocess.run(cmd, capture_output=True, text=True, timeout=40, check=False))
    text = (r.stdout + r.stderr)[-600:]
    chip = next((ln.split(":", 1)[1].strip() for ln in text.splitlines() if ln.startswith("Chip is") or ln.startswith("Detecting chip type")), "")
    return {"ok": r.returncode == 0, "chip": chip, "output": text[-300:]}


# ---------------------------------------------------------------- mini-apps on demand (round 4 #18): proposals only, the owner approves, OpenCode builds
PROPOSALS = CONFIG_PATH.parent / "mini-app-proposals.json"
IDEAS_FILE = Path.home() / "projects/kicad-projects/Homelab-github/docs/OPENCODE-IDEAS.md"


@app.post("/v1/assistant/mini-apps", dependencies=[Depends(manager_auth)])
async def mini_app_propose(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{idea} -> a proposal ('a tracker for my plants'). Nothing is built. GET lists them; POST /{id}/approve appends it to docs/OPENCODE-IDEAS.md for OpenCode;
    /{id}/discard removes it. Secrets in the text are replaced before it is stored."""
    import assistant_lifestyle as life
    idea = life.strip_secrets(str((body or {}).get("idea") or "").strip())[:300]
    if len(idea) < 8:
        raise HTTPException(400, "describe the mini-app in a sentence")
    with _lock:
        rows = jsonfile.load(PROPOSALS, []) or []
        row = {"id": uuid_hex(), "idea": idea, "at": int(time.time()), "state": "proposed"}
        rows.append(row)
        jsonfile.save(PROPOSALS, rows[-60:])
    return row


@app.get("/v1/assistant/mini-apps", dependencies=[Depends(manager_auth)])
async def mini_app_list() -> Any:  # noqa: ANN401
    return {"items": list(reversed(jsonfile.load(PROPOSALS, []) or []))[:30]}


@app.post("/v1/assistant/mini-apps/{pid}/{what}", dependencies=[Depends(manager_auth)])
async def mini_app_decide(pid: str, what: str) -> Any:  # noqa: ANN401
    if what not in ("approve", "discard"):
        raise HTTPException(404, "approve or discard")
    with _lock:
        rows = jsonfile.load(PROPOSALS, []) or []
        row = next((r for r in rows if r["id"] == pid), None)
        if row is None:
            raise HTTPException(404, "no such proposal")
        if row["state"] != "proposed":
            raise HTTPException(409, f"already {row['state']}")
        row["state"] = "approved" if what == "approve" else "discarded"
        if what == "approve":
            IDEAS_FILE.parent.mkdir(parents=True, exist_ok=True)
            with IDEAS_FILE.open("a", encoding="utf-8") as f:
                f.write(f"- [ ] ({time.strftime('%Y-%m-%d')}, owner-approved mini-app) {row['idea']}  - build as one small page/automation, extend an existing screen, add tests, simple English UI.\n")
        jsonfile.save(PROPOSALS, rows)
    return row
