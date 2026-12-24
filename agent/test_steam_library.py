"""The PC page of the console's menu: reading Steam's own files and joining them with the Homelab's games."""
from __future__ import annotations

import json
import re
import struct
from pathlib import Path
from typing import Any

import pc_ports
import steam_library as sl

WORDS = ["appinfo", "appid", "common", "name", "type", "extended"]


def _app(appid: int, name: str, kind: str) -> bytes:
    def key(w: str) -> bytes:
        return struct.pack("<I", WORDS.index(w))
    common = b"\0" + key("common") + b"\1" + key("name") + name.encode() + b"\0\1" + key("type") + kind.encode() + b"\0\x08"
    return b"\7" * 20 + b"\0" * 4 + b"\0" + key("appinfo") + b"\2" + key("appid") + struct.pack("<I", appid) + common + b"\x08\x08"


def _shard(apps: list[bytes]) -> bytes:
    words = b"\0".join(w.encode() for w in WORDS) + b"\0"
    table, body = b"", b""
    for a in apps:
        table += struct.pack("<I", len(body)) + b"\0" * 76
        body += a
    head = b"*DV\7" + struct.pack("<7I", 1, 0, 256, len(apps), len(table), 0, len(words)) + b"\0" * 16
    return head + table + words + body


class FakeSteam:
    SKIP = re.compile("Redistributable")

    def __init__(self, root: Path) -> None:
        self.root = root

    def libraries(self) -> set[Path]:
        return {self.root / "steamapps"}

    def games(self) -> list[dict[str, Any]]:
        return [{"id": "10", "n": "Moss Kingdom", "sz": 5000, "t": 0}]


def _steam(tmp: Path) -> FakeSteam:
    (tmp / "appcache" / "appinfo").mkdir(parents=True)
    (tmp / "appcache" / "appinfo" / "appinfo_00.vdf").write_bytes(_shard([
        _app(10, "Moss Kingdom", "Game"), _app(20, "Tin Fox", "game"), _app(30, "Tin Fox Soundtrack", "Music"), _app(40, "Kite Demo", "Game")]))
    (tmp / "appcache" / "appinfo" / "appinfo_01.vdf").write_bytes(b"*DV\7" + b"\0" * 40)   # an empty one, as Steam makes them
    conf = tmp / "userdata" / "1" / "config"
    conf.mkdir(parents=True)
    t = "\t" * 5
    conf.joinpath("localconfig.vdf").write_text('"apps"\n\t\t\t\t{\n' + "".join(
        f'{t}"{a}"\n{t}{{\n{t}\t"LastPlayed"\t\t"{1700000000 + a}"\n{t}\t"playtime"\t\t"{a * 6}"\n{t}\t"sub"\n{t}\t{{\n{t}\t\t"playtime"\t\t"9999"\n{t}\t}}\n{t}}}\n'
        for a in (10, 20, 30, 40)) + "\t\t\t\t}\n")
    game = tmp / "steamapps" / "common" / "Moss"
    game.mkdir(parents=True)
    (tmp / "steamapps" / "appmanifest_10.acf").write_text('"appid" "10"\n"installdir" "Moss"\n')
    sl._seen = (0.0, [])
    return FakeSteam(tmp)


def _ports(tmp: Path) -> Path:
    f = tmp / "cat.json"
    f.write_text(json.dumps({"utils": {}, "ports": {"moss.zip": {
        "items": ["Moss.sh", "moss/"], "attr": {"title": "Moss", "inst": "into gamedata", "store": [{"gameurl": "https://store.steampowered.com/app/10/Moss/"}]}}}}))
    return f


def test_steam_and_homelab_games_in_one_list(tmp_path: Path) -> None:
    steam = _steam(tmp_path / "steam")
    mine = [{"id": "tin-fox", "title": "Tin Fox", "folder": "Tin Fox v1", "status": "ready", "size": 7, "appid": 0, "port": ""},
            {"id": "wish", "title": "Only wanted", "folder": "", "status": "wanted", "appid": 0, "port": ""}]
    rows = {r["id"]: r for r in sl.library(steam, mine, tmp_path / "pm", _ports(tmp_path))}
    assert set(rows) == {"steam:10", "steam:20"}   # no soundtrack, no demo, nothing that is only wanted
    moss, fox = rows["steam:10"], rows["steam:20"]
    assert (moss["port"], moss["items"], moss["files"], moss["played"]) == ("moss.zip", ["Moss.sh", "moss"], "ready", 60)
    assert (fox["source"], fox["folder"], fox["files"], fox["port"]) == ("homelab", "Tin Fox v1", "ready", "")


def test_take_starts_from_steams_folder(tmp_path: Path, monkeypatch: Any) -> None:
    steam = _steam(tmp_path / "steam")
    cache, pm = _ports(tmp_path), tmp_path / "pm"
    asked: list[Any] = []
    monkeypatch.setattr(pc_ports, "start", lambda *a, **k: asked.append((a[0], k)) or {"state": "working"})
    rows = sl.library(steam, [], pm, cache)
    assert sl.take(steam, "steam:10", rows, tmp_path, pm, cache, None) == {"state": "working"}
    assert asked == [("steam:10", {"src": tmp_path / "steam/steamapps/common/Moss", "zip_name": "moss.zip"})]
    assert "no version" in sl.take(steam, "steam:20", rows, tmp_path, pm, cache, None)["why"]
    assert sl.take(steam, "steam:99", rows, tmp_path, pm, cache, None)["state"] == "error"


def test_a_broken_file_is_skipped() -> None:
    good = _shard([_app(10, "Moss Kingdom", "Game"), _app(20, "Tin Fox", "Game")])
    assert sl.read_shard(good) == {10: ("Moss Kingdom", "game"), 20: ("Tin Fox", "game")}
    assert sl.read_shard(good[:-30]) == {10: ("Moss Kingdom", "game")}
    assert sl.read_shard(b"") == sl.read_shard(b"something else entirely, and long enough to look at....") == {}


def test_a_port_that_wants_another_version(tmp_path: Path, monkeypatch: Any) -> None:
    steam = _steam(tmp_path / "steam")
    cache, pm = _ports(tmp_path), tmp_path / "pm"
    cache.write_text(cache.read_text().replace("into gamedata", "In Steam's console: 'download_depot 10 11 555'. Copy it into gamefiles"))
    monkeypatch.setitem(pc_ports._jobs, "steam:10", {"state": "error", "why": "wrong version"})
    row = next(r for r in sl.library(steam, [], pm, cache) if r["id"] == "steam:10")
    assert "download_depot 10 11 555" in row["job"]["why"]
    depot = tmp_path / "steam/steamapps/content/app_10/depot_11"   # where Steam puts it
    depot.mkdir(parents=True)
    (depot / "game.x64").write_text("x")
    asked: list[Any] = []
    monkeypatch.setattr(pc_ports, "start", lambda *a, **k: asked.append(k["src"]) or {"state": "working"})
    rows = sl.library(steam, [], pm, cache)
    sl.take(steam, "steam:10", rows, tmp_path, pm, cache, None)
    assert asked == [depot]


def test_verdict() -> None:
    import port_agent
    assert port_agent.verdict("ok\n**DONE** - copied 3 files") == ("done", "copied 3 files")
    assert port_agent.verdict("FAILED: ./game is the Windows version") == ("failed", "your copy is the Windows version")
    assert port_agent.verdict("I could not say") == ("", "")
