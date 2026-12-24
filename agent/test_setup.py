"""Smoke test for the setup wizard checklist (K): every item reads real server state, nothing new.
Run with the agent's venv python: python test_setup.py"""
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
os.environ["HOMELAB_RETRO"] = str(TMP / "retro")

import server_app as agent  # noqa: E402
agent.load_routes()
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(agent.app)
H = {"authorization": "Bearer testtoken"}


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemExit(f"FAIL: {msg}")
    print(f"  ok  {msg}")


r = c.get("/v1/setup/checklist", headers=H)
j = r.json()
check(r.status_code == 200 and j["total"] == len(j["items"]), "checklist loads with every item counted")
check(not any(i["ok"] for i in j["items"] if i["label"] == "Web password set"), "no web password yet reads as not-ok")
check(j["done"] < j["total"], "a fresh server isn't fully checked off")

# pair a device and watch "a manager device is paired" flip to ok
agent.security.enroll_device("phone-1", "Test Phone")  # first device enrolled = manager
r = c.get("/v1/setup/checklist", headers=H).json()
check(next(i for i in r["items"] if i["label"] == "A manager device is paired")["ok"], "pairing a manager flips that item to ok")

print("ALL OK")
