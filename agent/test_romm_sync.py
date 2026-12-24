"""2026-12-06: RomM <-> handheld save bridge (fake RomM, temp retro library)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import retro_sync
import romm_sync


class FakeRomm:
    def __init__(self) -> None:
        self.rows: dict[int, list[dict[str, Any]]] = {1: []}
        self.blobs: dict[int, bytes] = {}
        self.uploads: list[tuple[int, str, bytes]] = []

    def all_roms(self) -> list[dict[str, Any]]:
        return [{"id": 1, "fs_name": "Chrono Trigger.sfc", "platform_fs_slug": "snes"}]

    def saves(self, rid: int) -> list[dict[str, Any]]:
        return self.rows.get(rid, [])

    def save_bytes(self, s: dict[str, Any]) -> bytes:
        return self.blobs[s["id"]]

    def upload_save(self, rid: int, name: str, data: bytes) -> None:
        self.uploads.append((rid, name, data))
        sid = 100 + len(self.uploads)
        self.blobs[sid] = data
        self.rows[rid].append({"id": sid, "updated_at": 9_999_999_999})


class OneRequest(FakeRomm):
    def saves_by_rom(self) -> dict[int, list[dict[str, Any]]]:
        return self.saves_by_rom_id

    def saves(self, rid: int) -> list[dict[str, Any]]:
        raise AssertionError("asked per game")


def test_all_saves_come_in_one_request(tmp_path: Path) -> None:
    r = OneRequest()
    r.blobs[7] = b"web-save"
    r.saves_by_rom_id = {1: [{"id": 7, "updated_at": "2030-01-01T00:00:00Z"}]}
    lib = retro_sync.RetroLibrary(tmp_path / "retro")
    assert romm_sync.RommSync(r, lib, tmp_path / "s.json").run()["pulled"] == 1


def test_web_save_reaches_the_handheld_slot_and_back(tmp_path: Path) -> None:
    lib = retro_sync.RetroLibrary(tmp_path / "retro")
    r = FakeRomm()
    r.blobs[7] = b"web-save"
    r.rows[1] = [{"id": 7, "updated_at": "2030-01-01T00:00:00Z"}]
    sync = romm_sync.RommSync(r, lib, tmp_path / "state.json")
    assert sync.run()["pulled"] == 1
    data, meta = lib.save_get("snes/Chrono Trigger")
    assert data == b"web-save" and meta["updated_by"] == "romm"
    assert sync.run() == {"pulled": 0, "pushed": 0, "roms": 1, "errors": []}     # no bounce
    # a handheld pushes a newer save -> uploaded to RomM once
    r.rows[1] = [{"id": 7, "updated_at": "2001-01-01T00:00:00Z"}]
    lib.save_put("snes/Chrono Trigger", b"handheld", "r36h")
    sync.run()
    assert r.uploads and r.uploads[0][2] == b"handheld" and r.uploads[0][1] == "Chrono Trigger.srm"
    assert sync.run()["pushed"] == 0
