"""pc_game_saves: found by folder (any store), sent only when the PC's copy changed, never written to the PC unless
restore_to_pc is called (and then the PC's files are archived first). Run: python test_pc_game_saves.py"""
from __future__ import annotations

import tarfile
import tempfile
from pathlib import Path

import pc_game_saves as p
import retro_sync


def setup() -> tuple[Path, p.PcGameSaves, retro_sync.RetroLibrary]:
    t = Path(tempfile.mkdtemp())
    user = t / "Users" / "me"
    sd = user / "AppData/Roaming/StardewValley/Saves/Farm_123"
    sd.mkdir(parents=True)
    (sd / "Farm_123").write_bytes(b"year1")
    (sd / "SaveGameInfo").write_bytes(b"info1")
    hk = user / "AppData/LocalLow/Team Cherry/Hollow Knight"
    hk.mkdir(parents=True)
    (hk / "user1.dat").write_bytes(b"hk")
    (hk / "steam_autocloud.vdf").write_bytes(b"steam")   # Steam's own file: never taken
    (hk / "Player.log").write_bytes(b"log")
    lib = retro_sync.RetroLibrary(t / "retro")
    return t, p.PcGameSaves(lib, t / "state.json", t / "archive", users=[user], device_id="pc-x"), lib


def test_found_and_sent_once() -> None:
    t, pcs, lib = setup()
    assert set(pcs.found()) == {"stardewvalley", "hollowknight"}
    assert pcs.backup() == {"stardewvalley": 2, "hollowknight": 1}
    assert "games/hollowknight/steam_autocloud.vdf" not in lib.save_manifest()
    assert pcs.backup() == {}, "unchanged files are not sent again"


def test_newer_handheld_progress_is_not_covered() -> None:
    t, pcs, lib = setup()
    pcs.backup()
    lib.save_put("games/stardewvalley/Farm_123/Farm_123", b"year2-from-handheld", "retro-r36h")
    assert pcs.backup() == {}, "the PC's copy did not change, so the handheld's newer save stays current"
    assert lib.save_get("games/stardewvalley/Farm_123/Farm_123")[0] == b"year2-from-handheld"
    st = {g["id"]: g for g in pcs.status()}
    assert st["stardewvalley"]["newer_elsewhere"] == 1
    pc_file = t / "Users/me/AppData/Roaming/StardewValley/Saves/Farm_123/Farm_123"
    assert pc_file.read_bytes() == b"year1", "the PC's save is never written by a backup"


def test_restore_only_when_asked_and_archived() -> None:
    t, pcs, lib = setup()
    pcs.backup()
    lib.save_put("games/stardewvalley/Farm_123/Farm_123", b"year2", "retro-r36h")
    out = pcs.restore_to_pc("stardewvalley")
    pc_file = t / "Users/me/AppData/Roaming/StardewValley/Saves/Farm_123/Farm_123"
    assert pc_file.read_bytes() == b"year2"
    with tarfile.open(out["undo"]) as tar:
        old = tar.extractfile("Saves/Farm_123/Farm_123")
        assert old is not None and old.read() == b"year1", "the PC's old save is in the undo archive"
    assert pcs.backup() == {}, "a restored file is not echoed back up"


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print("ok ", name)
    print(f"{n}/{n} pc game saves tests passed")
