"""Review 2 #16 (2026-11-22): ask for an account; a manager approves (with chosen access) or turns it down.
Run with the agent's venv python: python test_profile_requests.py"""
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

import server_app as agent  # noqa: E402
agent.load_routes()
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(agent.app)
H = {"authorization": "Bearer testtoken"}


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemExit(f"FAIL: {msg}")
    print(f"  ok  {msg}")


check(c.post("/v1/profile/request", json={"name": "ana", "password": "x"}).status_code in (401, 403), "asking needs a paired device")
check(c.post("/v1/profile/request", headers=H, json={"name": "ana", "password": "123"}).status_code == 400, "short password refused")
r = c.post("/v1/profile/request", headers=H, json={"name": "ana", "password": "secret12", "want": ["books", "music", "bogus"], "note": "hi"})
check(r.status_code == 200 and r.json()["ok"], "a request is taken")
lst = c.get("/v1/manager/profile-requests", headers=H).json()["items"]
check(len(lst) == 1 and lst[0]["want"] == ["books", "music"] and "password" not in lst[0], "manager sees it, never the password")
check(oct((TMP / "profile-requests.json").stat().st_mode)[-3:] == "600", "the waiting file is private")
check(any(a["id"] == "acctreq:ana" for f in agent.ALERT_SOURCES for a in (f() if callable(f) else [])), "it raises an alert")
r = c.post("/v1/manager/profile-requests/ana", headers=H, json={"approve": True, "perms": ["view", "books", "stream"]})
check(r.status_code == 200, "approved")
check(agent.profiles.exists("ana"), "the account exists")
check(not agent.profiles.can_media("ana", "movies") and agent.profiles.can_media("ana", "music"), "films off, music on (as asked)")
check(c.get("/v1/manager/profile-requests", headers=H).json()["items"] == [], "nothing waiting any more")
c.post("/v1/profile/request", headers=H, json={"name": "bob", "password": "secret12"})
c.post("/v1/manager/profile-requests/bob", headers=H, json={"approve": False})
check(not agent.profiles.exists("bob"), "turned down: no account")
check(c.post("/v1/profile/request", headers=H, json={"name": "ana", "password": "secret12"}).status_code == 409, "an existing name is refused")
print("profile request tests passed")
