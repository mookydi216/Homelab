"""Tests for routes_gamingpc.py (the PC helper is stood in for) - run: python test_routes_gamingpc.py"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
(TMP / "movies" / "Up (2009)").mkdir(parents=True)
(TMP / "movies" / "Up (2009)" / "Up (2009).mkv").write_bytes(b"v")
(TMP / "config.toml").write_text(f'name = "T"\ntoken = "tok"\n[library]\nmovies = ["{TMP / "movies"}"]\n')
os.environ.update(HOMELAB_AGENT_CONFIG=str(TMP / "config.toml"), HOMELAB_ACCESS=str(TMP / "a.json"), HOMELAB_SECURITY=str(TMP / "s.json"),
                  HOMELAB_PROFILES=str(TMP / "p.json"), HOMELAB_CLOUD=str(TMP / "cloud"), HOMELAB_FILES_INDEX="0")

import server_app as agent  # noqa: E402

agent.load_routes()
import routes_gamingpc as r  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from test_gaming_pc import FakePC  # noqa: E402

c = TestClient(agent.app)
H = {"authorization": "Bearer tok"}
F = FakePC()
r.pc.http, r.pc.tcp = F.http, F.tcp
r.pc.magic = lambda mac, bc: True


def test_setup_pair_and_controls():
    F.on = True
    st = c.get("/v1/gamingpc", headers=H).json()
    assert st["paired"] is False and "Not set up" in st["line"]
    assert c.post("/v1/gamingpc/settings", headers=H, json={"host": "1.2.3.4"}).status_code == 400
    assert c.post("/v1/gamingpc/pair", headers=H, json={"code": "000000", "host": "192.168.1.152"}).status_code == 400
    st = c.post("/v1/gamingpc/pair", headers=H, json={"code": "123456", "host": "192.168.1.152"}).json()
    assert st["paired"] and st["online"] and st["mac"] == "aa:bb:cc:dd:ee:ff" and "token" not in st
    assert "gaming-pc" in r.compute.state["nodes"]
    assert c.post("/v1/gamingpc/settings", headers=H, json={"auto_sleep": True, "idle_minutes": 30}).json()["idle_minutes"] == 30
    assert c.post("/v1/gamingpc/sunshine", headers=H).status_code == 200 and F.sunshine
    assert c.post("/v1/gamingpc/sleep", headers=H).json() == {"ok": True} and not F.on
    assert c.post("/v1/gamingpc/wake", headers=H).json() == {"sent": True}
    assert c.post("/v1/gamingpc/sleep").status_code == 401


def test_autosubs_queue():
    films = c.get("/v1/library/movies", headers=H).json()
    items = films.get("items", films) if isinstance(films, dict) else films
    iid = items[0]["id"]
    F.on = False  # PC off: the film waits in the queue
    assert c.post(f"/v1/autosubs/{iid}/make", headers=H).json()["position"] == 0
    st = c.get("/v1/autosubs", headers=H).json()
    assert st["queue"][0]["id"] == iid and st["enabled"] is False
    assert c.post("/v1/autosubs/settings", headers=H, json={"enabled": True}).json()["enabled"] is True
    assert c.delete(f"/v1/autosubs/{iid}", headers=H).json() == {"removed": True}
    assert c.post("/v1/autosubs/nope/make", headers=H).status_code == 404


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
    print(f"ok - {len(fns)} tests")
