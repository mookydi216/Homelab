"""Retro catalogue (phone app "Retro games" screen): systems, paged games, detail, move/delete, BIOS status,
saves per game + restore, devices/queue, activity log, box-art lookup (network faked). Run: python3 -m pytest"""
from __future__ import annotations

import hashlib
import io
import os
import tempfile
from pathlib import Path

import pytest

TMP = Path(tempfile.mkdtemp())
(TMP / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n')
os.environ["HOMELAB_AGENT_CONFIG"] = str(TMP / "config.toml")
os.environ["HOMELAB_ACCESS"] = str(TMP / "access.json")
os.environ["HOMELAB_SECURITY"] = str(TMP / "security.json")
os.environ["HOMELAB_PROFILES"] = str(TMP / "profiles.json")
os.environ["HOMELAB_CLOUD"] = str(TMP / "cloud")
os.environ.setdefault("HOMELAB_RETRO", str(TMP / "retro"))

import retro_catalog as rc  # noqa: E402
import retro_sync  # noqa: E402


def _lib(tmp: Path) -> retro_sync.RetroLibrary:
    lib = retro_sync.RetroLibrary(tmp / "retro")
    roms = lib.roms
    for rel, data in {
        "arcade/1941.zip": b"a" * 10, "arcade/.game_config/1941.cfg": b"x",
        "gba/Pokemon Emerald.gba": b"g" * 300, "gba/Hacks (GameBoy Advance)/Metroid Hack.gba": b"h" * 20,
        "gba/readme.txt": b"no", "genesis/Battletoads.7z": b"b" * 50, "fds/Zelda no Densetsu.fds": b"f" * 5,
        "model2/scripts/x.lua": b"--", "model2/roms/vf2.zip": b"v" * 7,
    }.items():
        p = roms / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    (roms / "snes").mkdir()
    return lib


@pytest.fixture()
def cat(tmp_path: Path) -> rc.RetroCatalog:
    return rc.RetroCatalog(_lib(tmp_path), tmp_path / "art", portmaster=tmp_path / "pm")


def test_systems_counts_every_folder(cat: rc.RetroCatalog) -> None:
    by = {s["id"]: s for s in cat.systems()}
    assert set(by) == {"arcade", "gba", "genesis", "fds", "model2", "snes"}
    assert by["arcade"]["count"] == 1  # hidden .game_config is not a game
    assert by["gba"]["count"] == 2 and by["gba"]["size"] == 320  # readme.txt is not a game
    assert by["gba"]["folders"] == ["Hacks (GameBoy Advance)"]
    assert by["model2"]["count"] == 1  # the .lua script is not a game
    assert by["snes"]["count"] == 0
    assert by["gba"]["name"] == "Game Boy Advance" and by["gba"]["color"].startswith("#")
    assert by["fds"]["bios"] == {"ok": False, "missing": 1}


def test_games_paging_search_sort(cat: rc.RetroCatalog) -> None:
    allg = cat.games(limit=2)
    assert allg["total"] == 6 and len(allg["items"]) == 2
    assert cat.games(offset=2, limit=10)["items"][0]["title"] != allg["items"][0]["title"]
    gba = cat.games("gba", sort="size")
    assert [g["rom"] for g in gba["items"]] == ["Pokemon Emerald.gba", "Hacks (GameBoy Advance)/Metroid Hack.gba"]
    assert cat.games("gba", folder="")["total"] == 1
    assert cat.games("gba", folder="Hacks (GameBoy Advance)")["total"] == 1
    assert cat.games(q="poke EMER")["total"] == 1
    assert cat.games("arcade")["items"][0]["art"] == "no"  # arcade short names: no lookup
    assert cat.games("gba", q="pokemon")["items"][0]["art"] == "maybe"


def test_move_rename_delete(cat: rc.RetroCatalog) -> None:
    g = cat.move("gba", "Hacks (GameBoy Advance)/Metroid Hack.gba", "gba", "Metroid Fusion Hack.gba")
    assert g["rom"] == "Metroid Fusion Hack.gba"
    assert not (cat.lib.roms / "gba" / "Hacks (GameBoy Advance)").exists()  # empty collection folder pruned
    assert (cat.lib.roms / "gba").is_dir()
    with pytest.raises(FileExistsError):
        cat.move("gba", "Metroid Fusion Hack.gba", "gba", "Pokemon Emerald.gba")
    with pytest.raises(ValueError):
        cat.move("gba", "Metroid Fusion Hack.gba", "gba", "renamed.txt")
    with pytest.raises(FileNotFoundError):
        cat.move("gba", "../../etc/passwd", "gba", "x.gba")
    cat.move("genesis", "Battletoads.7z", "snes", "")
    assert cat.games("snes")["total"] == 1
    cat.delete("snes", "Battletoads.7z")
    assert cat.games("snes")["total"] == 0 and (cat.lib.roms / "snes").is_dir()
    kinds = [e["k"] for e in cat.log_tail()]
    assert kinds[:3] == ["delete", "move", "move"]


def test_bios_status(cat: rc.RetroCatalog) -> None:
    b = cat.lib.bios / "fds"
    b.mkdir(parents=True)
    (b / "disksys.rom").write_bytes(b"not the real bios")
    st = cat.bios_status("fds")
    assert st["files"][0]["state"] == "other" and st["ok"]  # present, other MD5: not missing
    rc.BIOS["testsys"] = [("t.bin", hashlib.md5(b"T").hexdigest(), "required", "")]
    try:
        (cat.lib.bios / "elsewhere").mkdir()
        (cat.lib.bios / "elsewhere" / "T.BIN").write_bytes(b"T")
        assert cat.bios_status("testsys")["files"][0]["state"] == "ok"  # found in another folder, case-insensitive
    finally:
        del rc.BIOS["testsys"]
    allb = cat.bios_all()
    assert [s["system"] for s in allb["systems"]] == ["fds", "gba", "genesis"]
    psx = cat.bios_status("psx")
    assert psx["missing"] == 1  # one-of group, none present


def test_saves_for_game_and_restore(cat: rc.RetroCatalog) -> None:
    lib = cat.lib
    lib.save_put("saves/gba/Pokemon Emerald.srm", b"one", "dev1", "R36")
    lib.save_put("saves/gba/Pokemon Emerald.srm", b"two", "dev1", "R36")
    lib.save_put("saves/other.srm", b"x", "dev2", "Deck")
    d = cat.game("gba", "Pokemon Emerald.gba")
    assert len(d["saves"]) == 1 and d["saves"][0]["version"] == 2
    assert d["saves"][0]["versions"][0]["version"] == 1 and d["saves"][0]["versions"][0]["ts"] > 0
    meta = cat.restore("saves/gba/Pokemon Emerald.srm", 1)
    assert meta["version"] == 3 and lib.save_get("saves/gba/Pokemon Emerald.srm")[0] == b"one"
    listed = cat.saves_list()
    assert listed[0]["game"] == {"system": "gba", "rom": "Pokemon Emerald.gba", "title": "Pokemon Emerald"}
    assert next(s for s in listed if s["slot"] == "saves/other.srm")["game"] is None


def test_devices_queue_portmaster(cat: rc.RetroCatalog, tmp_path: Path) -> None:
    keys = [{"id": "r36", "kind": "retro", "name": "R36 Ultra", "created": 1, "last": 5, "used": True},
            {"id": "ph", "kind": "phone", "name": "Phone", "created": 1, "last": 9, "used": True}]
    cat.seen("r36", "R36 Ultra", "sync")
    cat.queue_add("r36", "gba", "Pokemon Emerald.gba")
    cat.queue_add("r36", "gba", "Pokemon Emerald.gba")  # no duplicates
    with pytest.raises(FileNotFoundError):
        cat.queue_add("r36", "gba", "nope.gba")
    out = cat.devices(keys)
    assert [d["id"] for d in out["devices"]] == ["r36"]
    assert out["devices"][0]["last_sync"] > 0 and len(out["devices"][0]["queue"]) == 1
    assert cat.game("gba", "Pokemon Emerald.gba")["queued"] == ["r36"]
    assert out["portmaster"] is None
    (tmp_path / "pm" / "ports").mkdir(parents=True)
    (tmp_path / "pm" / "ports" / "Stardew.sh").write_text("#!/bin/sh")
    assert cat.devices(keys)["portmaster"]["ports"] == [{"name": "Stardew", "script": "Stardew.sh"}]
    assert cat.queue_remove("r36", "gba", "Pokemon Emerald.gba", done=True) == []
    assert cat.log_tail()[0]["k"] == "installed"


def test_look_command(cat: rc.RetroCatalog) -> None:
    """The phone picks a handheld's theme and highlight colour; the handheld says what it has now."""
    cat.remote_add("dev1", "look", "orbit 0")
    cat.remote_add("dev1", "look", "steam 6")
    for bad in ("", "steam", "steam 7", "Steam 1", "steam 1\n", "../x 1"):
        with pytest.raises(ValueError):
            cat.remote_add("dev1", "look", bad)
    assert [(i["action"], i["arg"]) for i in cat.remote_take("dev1")] == [("look", "steam 6")]     # only the last pick
    cat.report("dev1", {"theme": "steam", "accent": "6"})
    row = next(d for d in cat.devices([{"id": "dev1", "kind": "retro", "name": "R36H"}])["devices"])
    assert (row["report"]["theme"], row["report"]["accent"]) == ("steam", "6")


def test_title_matching() -> None:
    names = ["Legend of Zelda, The - The Minish Cap (Europe) (En,Fr,De,Es,It)",
             "Legend of Zelda, The - The Minish Cap (USA)", "Battletoads (USA, Europe)", "Battletoads (Japan)",
             "Battletoads & Double Dragon (USA)"]
    assert rc.best_thumb("The Legend of Zelda - The Minish Cap.gba", names) == "Legend of Zelda, The - The Minish Cap (USA)"
    assert rc.best_thumb("Battletoads.7z", names) == "Battletoads (USA, Europe)"
    assert rc.best_thumb("Battletoads and Double Dragon.zip", names) == "Battletoads & Double Dragon (USA)"
    assert rc.best_thumb("Unknown Game.zip", names) == ""
    assert rc.thumb_file_name("A&B: C?") == "A_B_ C_"


def test_box_art_fetch_and_cache(tmp_path: Path) -> None:
    from PIL import Image
    png = io.BytesIO()
    Image.new("RGB", (640, 480), (200, 10, 10)).save(png, "PNG")
    calls: list[str] = []

    def fake(url: str) -> bytes:
        calls.append(url)
        if url.endswith("/Named_Boxarts/"):
            return b'<a href="Pokemon%20-%20Emerald%20Version%20(USA%2C%20Europe).png">x</a>'
        if "Pokemon%20-%20Emerald" in url:
            return png.getvalue()
        raise OSError("404")

    cat = rc.RetroCatalog(_lib(tmp_path), tmp_path / "art", fetch=fake)
    (cat.lib.roms / "gba" / "Pokemon Emerald.gba").rename(cat.lib.roms / "gba" / "Pokemon - Emerald Version.gba")
    cat.invalidate()
    got = cat.art("gba", "Pokemon - Emerald Version.gba", wait=10)
    assert isinstance(got, bytes) and got[:2] == b"\xff\xd8"  # JPEG, resized
    with Image.open(io.BytesIO(got)) as im:
        assert im.width == rc.ART_WIDTH
    n = len(calls)
    assert cat.art("gba", "Pokemon - Emerald Version.gba") == got and len(calls) == n  # cached
    assert cat.art("gba", "Hacks (GameBoy Advance)/Metroid Hack.gba", wait=10) is None  # no match: remembered miss
    assert cat.art_state("gba", "Hacks (GameBoy Advance)/Metroid Hack.gba") == "no"
    assert cat.art("arcade", "1941.zip") is None


def test_routes() -> None:
    pytest.importorskip("fastapi")
    import server_app as agent
    agent.load_routes()
    from fastapi.testclient import TestClient
    import routes_retro

    root = agent.retro_library.root
    (root / "roms" / "gba").mkdir(parents=True, exist_ok=True)
    (root / "roms" / "gba" / "Route Test.gba").write_bytes(b"r" * 9)
    routes_retro.catalog.invalidate()
    c = TestClient(agent.app)
    h = {"authorization": "Bearer testtoken"}
    r = c.get("/v1/retro/systems", headers=h)
    assert r.status_code == 200 and any(s["id"] == "gba" and s["count"] >= 1 for s in r.json()["systems"])
    r = c.get("/v1/retro/games", params={"system": "gba", "q": "route"}, headers=h)
    assert r.json()["total"] == 1
    r = c.get("/v1/retro/game", params={"system": "gba", "rom": "Route Test.gba"}, headers=h)
    assert r.status_code == 200 and r.json()["size"] == 9
    assert c.get("/v1/retro/game", params={"system": "gba", "rom": "../x"}, headers=h).status_code == 404
    r = c.post("/v1/retro/game/move", json={"system": "gba", "rom": "Route Test.gba", "to_system": "gba",
                                             "to_rom": "Route Two.gba"}, headers=h)
    assert r.status_code == 200 and r.json()["rom"] == "Route Two.gba"
    assert c.get("/v1/retro/bios/status", headers=h).status_code == 200
    assert c.get("/v1/retro/saves/list", headers=h).json() == {"slots": []}
    assert c.get("/v1/retro/devices", headers=h).status_code == 200
    assert c.post("/v1/retro/queue/add", json={"device": "nobody", "system": "gba", "rom": "Route Two.gba"},
                  headers=h).status_code == 404
    assert c.post("/v1/retro/game/delete", json={"system": "gba", "rom": "Route Two.gba"}, headers=h).json() == {"ok": True}
    ev = c.get("/v1/retro/log", headers=h).json()["events"]
    assert ev[0]["k"] == "delete" and ev[1]["k"] == "move"
    assert c.get("/v1/retro/art", params={"system": "arcade", "rom": "x.zip"}, headers=h).status_code == 404
