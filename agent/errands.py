"""Round 4 #6 delegated errands: a request like "get my room ready for gaming" becomes a PLAN the owner sees first, and only runs after Approve.

Templates are lists of steps, each naming a handler the route layer knows. `make_plan(name)` returns the plan (nothing runs); `run_plan(plan, handlers)`
runs every step in order and records ok/result per step - a failing step stops the rest. Only handlers in HANDLERS exist, so a plan can never do
more than these named things. Pure logic + tests; handlers are wired in routes_assistant_tools.py.
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Callable

TEMPLATES: dict[str, dict[str, Any]] = {
    "gaming": {"title": "Get ready for gaming", "steps": [
        {"handler": "gpu_block_on", "label": "Stop background GPU jobs on the gaming PC (AI, subtitles) so the games have the whole GPU"},
        {"handler": "gaming_play", "label": "Wake the gaming PC and start the streaming program (Sunshine)"}]},
    "after_gaming": {"title": "Back to normal after gaming", "steps": [
        {"handler": "gpu_block_off", "label": "Let background GPU jobs run again on the gaming PC"}]},
    "quiet_night": {"title": "Quiet-night upkeep", "steps": [
        {"handler": "queue:restore_drill", "label": "Test that the backup can be restored (when you are not using the system)"},
        {"handler": "queue:dub_radar", "label": "Check which anime episodes got an English dub"},
        {"handler": "queue:season_refresh", "label": "Refresh this season's anime list"},
        {"handler": "queue:code_check", "label": "Run the server's own tests and report any new failure"}]},
    "leaving": {"title": "Leaving home", "steps": [
        {"handler": "trip_pack", "label": "Ask the phone to pack your next manga chapters and episodes for the trip"}]},
}


def make_plan(name: str) -> dict[str, Any]:
    t = TEMPLATES.get(name)
    if t is None:
        raise KeyError(name)
    return {"id": uuid.uuid4().hex[:8], "name": name, "title": t["title"], "state": "planned", "created": int(time.time()),
            "steps": [{**s, "state": "pending", "result": ""} for s in t["steps"]]}


def run_plan(plan: dict[str, Any], handlers: dict[str, Callable[[], str]]) -> dict[str, Any]:
    if plan["state"] != "planned":
        raise ValueError("this plan was already run or cancelled")
    plan["state"] = "running"
    for s in plan["steps"]:
        fn = handlers.get(s["handler"]) or (handlers.get("queue:*") if s["handler"].startswith("queue:") else None)
        if fn is None:
            s["state"], s["result"] = "failed", "unknown step"
            break
        try:
            s["result"], s["state"] = str(fn(s["handler"]))[:160] if s["handler"].startswith("queue:") else str(fn())[:160], "done"
        except Exception as e:  # noqa: BLE001 - a failing step is a result; the remaining steps do not run
            s["state"], s["result"] = "failed", str(e)[:160]
            break
    plan["state"] = "done" if all(s["state"] == "done" for s in plan["steps"]) else "stopped"
    return plan
