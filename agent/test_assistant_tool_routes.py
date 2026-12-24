"""Errands and intentions keep what was added while a slow step ran (tmp dirs only)."""
from __future__ import annotations

import asyncio
import os
import tempfile
import time
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="homelab-asstools-"))
_TMP.joinpath("config.toml").write_text('name = "T"\ntoken = "t"\n', encoding="utf-8")
for k, v in {"HOMELAB_AGENT_CONFIG": "config.toml", "HOMELAB_ACCESS": "access.json", "HOMELAB_SECURITY": "security.json",
             "HOMELAB_PROFILES": "profiles.json", "HOMELAB_CLOUD": "cloud"}.items():
    os.environ.setdefault(k, str(_TMP / v))
os.environ.setdefault("HOMELAB_FILES_INDEX", "0")

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

import jsonfile  # noqa: E402
import routes_assistant_tools as rt  # noqa: E402


def test_a_plan_made_while_another_runs_is_kept_and_nothing_runs_twice(monkeypatch):
    monkeypatch.setattr(rt, "ERRANDS", _TMP / "errands.json")
    runs = []

    async def main():
        first = await rt.errands_plan({"name": "gaming"})

        def play():
            runs.append(1)
            time.sleep(0.3)
            return "waking"
        monkeypatch.setattr(rt, "_errand_handlers", lambda: {"gpu_block_on": lambda: "blocked", "gaming_play": play})
        job = asyncio.create_task(rt.errands_approve(first["id"]))
        await asyncio.sleep(0.1)
        with pytest.raises(HTTPException):
            await rt.errands_approve(first["id"])
        second = await rt.errands_plan({"name": "gaming"})
        assert (await job)["state"] == "done"
        states = {p["id"]: p["state"] for p in rt._errands()}
        assert states == {first["id"]: "done", second["id"]: "planned"} and runs == [1]
        await rt.errands_cancel(second["id"])
        assert rt._errands()[1]["state"] == "cancelled"
    asyncio.run(main())


def test_follow_up_marks_only_its_own_rows(monkeypatch):
    monkeypatch.setattr(rt, "INTENTS", _TMP / "intents.json")
    assert rt.remember_intent("a new GPU") and rt.remember_intent("a kayak")
    a, b = jsonfile.load(rt.INTENTS, [])
    rt._intents_followed({a["id"]: "Research/GPU.md"})
    a, b = jsonfile.load(rt.INTENTS, [])
    assert a["followed"] and a["note"] == "Research/GPU.md" and not b["followed"]


def test_hardware_tip_is_worked_out_once(monkeypatch):
    calls = []
    monkeypatch.setattr(rt, "_advice", lambda: calls.append(1) or [{"part": "RAM", "gain": "g", "why": "w"}])
    monkeypatch.setattr(rt, "_tip", (0.0, []))
    assert rt._advice_alerts() == rt._advice_alerts() and rt._advice_alerts()[0]["x"].startswith("Hardware tip: RAM")
    assert calls == [1]


def test_predict_and_status_count_events():
    import routes_assistant as ra
    ra.db.add_event("watch", "Dune")
    for _ in range(60):
        ra.db.add_event("sensors", "", "x")
    assert ra.db.count_events(time.time() - 60) == 61
    reply = asyncio.run(ra.ask_intent(None, "how many films did I watch today", True))["reply"]
    assert "Dune" in reply
