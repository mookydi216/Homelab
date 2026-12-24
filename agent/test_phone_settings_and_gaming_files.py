"""Phone-added Annas mirror settings + gaming-PC file access.

Run with the venv Python:  python test_phone_settings_and_gaming_files.py
No pytest and no real mirror / PC helper are needed: the network calls are replaced.
"""
from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

TMP = tempfile.mkdtemp(prefix="homelab-phone-test-")  # left on disk: agent background threads keep mesh.db open on Windows
CFG = Path(TMP) / "config.wifi-test.toml"
CFG.write_text('name = "test"\ntunnel = "none"\n', encoding="utf-8")
os.environ["HOMELAB_AGENT_CONFIG"] = str(CFG)

import server_app  # noqa: E402

server_app.load_routes()

import annas  # noqa: E402
import gaming_pc_files as gpc  # noqa: E402
import routes_files as rf  # noqa: E402
import routes_library as rl  # noqa: E402
from fastapi import HTTPException  # noqa: E402


class Req:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.headers = headers or {}


def test_annas_settings(tmp: Path) -> None:
    cfg = tmp / "config.toml"
    cfg.write_text('name = "test"\n\n[library]\nbooks = ["/tmp/books"]\n', encoding="utf-8")
    import server_config
    old_path = server_config.CONFIG_PATH
    old_rl_path = rl.CONFIG_PATH
    old_enabled, old_mirror = rl.finder.enabled, rl.finder.mirror
    old_search = annas.Annas.search
    server_config.CONFIG_PATH = cfg
    rl.CONFIG_PATH = cfg
    try:
        state = asyncio.run(rl.annas_get(Req()))
        assert state["enabled"] is False and state["mirror"] == ""

        for bad in ("http://mirror.example", "https://has space", "https://a\"b"):
            try:
                asyncio.run(rl.annas_set(Req(), {"enabled": True, "mirror": bad}))
                raise AssertionError(f"accepted {bad}")
            except HTTPException as e:
                assert e.status_code == 400

        annas.Annas.search = lambda self, q, timeout=20: [
            {"md5": "a" * 32, "title": "A book", "path": "/md5/" + "a" * 32, "format": "EPUB"}]
        saved = asyncio.run(rl.annas_set(Req(), {"enabled": True, "mirror": "https://mirror.example/"}))
        assert saved["enabled"] is True and saved["mirror"] == "https://mirror.example"
        assert "https://mirror.example/search?q=example" in saved["preview"]
        assert rl.finder.enabled is True and rl.finder.mirror == "https://mirror.example"
        text = cfg.read_text(encoding="utf-8")
        assert '[annas]' in text and 'enabled = true' in text and 'mirror = "https://mirror.example"' in text

        check = asyncio.run(rl.annas_check(Req(), {"mirror": "https://mirror.example", "q": "x"}))
        assert check["count"] == 1 and check["cards"][0]["md5"] == "a" * 32

        for coro in (lambda: rl.annas_get(Req({"x-profile-session": "s"})),
                     lambda: rl.annas_set(Req({"x-profile-session": "s"}), {"mirror": "https://x.example"}),
                     lambda: rl.annas_check(Req({"x-profile-session": "s"}), {"mirror": "https://x.example"})):
            try:
                asyncio.run(coro())
                raise AssertionError("an account changed the owner's mirror")
            except HTTPException as e:
                assert e.status_code == 403

        off = asyncio.run(rl.annas_set(Req(), {"enabled": False, "mirror": "https://mirror.example"}))
        assert off["enabled"] is False and rl.finder.enabled is False
    finally:
        annas.Annas.search = old_search
        rl.finder.enabled, rl.finder.mirror = old_enabled, old_mirror
        server_config.CONFIG_PATH = old_path
        rl.CONFIG_PATH = old_rl_path


def test_gaming_pc_file_bridge() -> None:
    rows = [{"id": "drive-g", "name": "GAMEBROTHER (G:)", "kind": "drive", "exists": True,
             "total": 1000, "free": 400}]
    entries = [{"name": "Game.ini", "dir": False, "size": 12, "mtime": 100, "kind": "document"}]
    hits = [{"root": "drive-g", "path": "Games/Game.ini", "name": "Game.ini", "dir": False,
             "size": 12, "mtime": 100, "kind": "document"}]
    calls: list[tuple[str, dict | None]] = []

    def fake_request(path: str, params: dict | None = None, timeout: float = 6.0, *, raw: bool = False):
        calls.append((path, params))
        if path == "/files/roots":
            return {"roots": rows}
        if path == "/files/list":
            return {"root": "drive-g", "path": params.get("path", ""), "entries": entries}
        if path == "/files/search":
            return {"q": params.get("q", ""), "total": 1, "offset": params.get("offset", 0), "results": hits}
        if path == "/files/read":
            return (b"123", {"x-file-size": "12"}) if raw else {"ok": True}
        raise AssertionError(path)

    old_state, old_request = gpc._state, gpc._request
    gpc._state = lambda: SimpleNamespace(cfg={"host": "192.168.1.159", "token": "x" * 32})
    gpc._request = fake_request
    gpc.refresh()
    try:
        found = gpc.roots()
        assert len(found) == 1 and found[0].id == "gpc:drive-g" and found[0].writable is False
        assert gpc.info("gpc:drive-g")["free"] == 400
        assert gpc.is_root("gpc:drive-g") and not gpc.is_root("downloads")

        listed = gpc.list_dir("gpc:drive-g", "Games", "name", False, False)
        assert listed["entries"][0]["name"] == "Game.ini"
        got, total, offset = gpc.search("Game", ["gpc:drive-g"], limit=10)
        assert total == 1 and offset == 0 and got[0]["root"] == "gpc:drive-g"
        data, head = gpc.read("gpc:drive-g", "Games/Game.ini", 0, 4)
        assert data == b"123" and head["x-file-size"] == "12"
        assert any(p == "/files/roots" for p, _ in calls)
        assert all(q.get("root", "drive-g") == "drive-g" for _, q in calls if q and "root" in q)
    finally:
        gpc._state, gpc._request = old_state, old_request
        gpc.refresh()


def test_search_merges_gaming_pc_hits() -> None:
    old_roots, old_search, old_froots = rf.index.search, rf.gpc.search, rf.files.roots
    rf.files.roots = lambda: [SimpleNamespace(id="local"), SimpleNamespace(id="gpc:drive-g")]
    rf.index.search = lambda *a: {"q": "x", "total": 1, "offset": 0,
                                  "results": [{"root": "local", "path": "a.txt", "name": "a.txt"}]}
    rf.gpc.search = lambda *a, **kw: ([{"root": "gpc:drive-g", "path": "b.txt", "name": "b.txt"}], 1, 0)
    try:
        out = asyncio.run(rf.files_search(q="x"))
        assert out["total"] == 2
        assert {r["root"] for r in out["results"]} == {"local", "gpc:drive-g"}
    finally:
        rf.index.search, rf.gpc.search, rf.files.roots = old_roots, old_search, old_froots


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    test_annas_settings(Path(TMP))
    test_gaming_pc_file_bridge()
    test_search_merges_gaming_pc_hits()
    print("annas settings + gaming PC file bridge: OK")
