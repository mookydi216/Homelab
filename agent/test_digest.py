"""Smoke test for the weekly fleet digest (M). Run with the agent's venv python: python test_digest.py"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
(TMP / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n')
os.environ["HOMELAB_AGENT_CONFIG"] = str(TMP / "config.toml")
os.environ["HOMELAB_ACCESS"] = str(TMP / "access.json")
os.environ["HOMELAB_SECURITY"] = str(TMP / "security.json")
os.environ["HOMELAB_PROFILES"] = str(TMP / "profiles.json")
os.environ["HOMELAB_CLOUD"] = str(TMP / "cloud")
RETRO = TMP / "retro"
os.environ["HOMELAB_RETRO"] = str(RETRO)

import server_app as agent  # noqa: E402
agent.load_routes()
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(agent.app)
H = {"authorization": "Bearer testtoken"}


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemExit(f"FAIL: {msg}")
    print(f"  ok  {msg}")


r = c.get("/v1/digest/week", headers=H)
j = r.json()
check(r.status_code == 200, "GET /v1/digest/week")
check(j["retro"] == {"active_days": 0, "saves_synced": 0}, "no retro activity yet reads as zero, not an error")
check(j["screenshots"] is None, "untracked screenshots stay None, never a fabricated zero")

c.post("/v1/retro/saves/put", params={"slot": "snes/game"}, headers={**H, "x-device-id": "d1"}, content=b"save")
r = c.get("/v1/digest/week", headers=H).json()
check(r["retro"]["active_days"] == 1 and r["retro"]["saves_synced"] == 1, "a save push today shows up in this week's digest")

print("ALL OK")
