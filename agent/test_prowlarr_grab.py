"""Two searches at once (films + series) must both stay grabbable (2026-11-22 bug: the second cleared the first).
Run with the agent's venv python: python test_prowlarr_grab.py"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
(TMP / "config.toml").write_text('name = "T"\ntoken = "testtoken"\n')
for k, v in {"HOMELAB_AGENT_CONFIG": "config.toml", "HOMELAB_ACCESS": "a.json", "HOMELAB_SECURITY": "s.json",
             "HOMELAB_PROFILES": "p.json", "HOMELAB_CLOUD": "cloud"}.items():
    os.environ[k] = str(TMP / v)
import server_app as agent  # noqa: E402
agent.load_routes()
import routes_arr as ra  # noqa: E402
import routes_torrents as rt  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

ra._FOUND_FILE = TMP / "found.json"
ra._found.clear(); ra._found_at.clear()


class P:
    def find(self, q, kind):
        return [{"title": f"{q} {kind}", "link": f"magnet:?xt={kind}", "size": 1, "seeders": 1, "indexer": "x"}]


added = []
ra.client = lambda name: P()


class Q:
    def add(self, urls, torrent=None, category=""):
        added.append((urls[0], category))
        return {"ok": True}


rt.client = lambda: Q()
c = TestClient(agent.app)
H = {"authorization": "Bearer testtoken"}
m = c.get("/v1/arr/prowlarr/search?q=expanse&kind=movies", headers=H).json()
s = c.get("/v1/arr/prowlarr/search?q=expanse&kind=tv", headers=H).json()
r1 = c.post("/v1/arr/prowlarr/grab", headers=H, json={"token": m["token"], "n": 0, "kind": "movies"})
r2 = c.post("/v1/arr/prowlarr/grab", headers=H, json={"token": s["token"], "n": 0, "kind": "tv"})
assert r1.status_code == 200 and r2.status_code == 200, (r1.text, r2.text)
assert added == [("magnet:?xt=movies", "movies"), ("magnet:?xt=tv", "tv")], added
print("  ok  both parallel searches stay grabbable")
ra._found.clear(); ra._found_at.clear()
import importlib  # noqa: E402
saved = (TMP / "found.json").read_text()
assert s["token"] in saved
print("  ok  results are kept on disk for a restart")
print("prowlarr grab tests passed")
