"""2026-12-06 (owner: "make the ROM game sync go through RomM"): RomM and the Homelab retro library share ONE ROM
folder (~/Games/Retro/roms, mounted into RomM), so ROMs never need copying. What still needs a bridge is SAVES:

* a save made in RomM's web player (EmulatorJS) -> the handhelds' save slot `<system>/<rom stem>` (retro_sync), so
  the R36H / Retroid picks it up on its next sync;
* a save pushed by a handheld -> uploaded to RomM for that ROM, so the web player continues from it.

The newer side wins; the version history in retro_sync keeps the older one (nothing is lost). A small state file
remembers the last sha256 seen on each side so a save is never bounced back and forth.
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any, Callable

import jsonfile

DEVICE = "romm"


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _ts(s: Any) -> float:  # noqa: ANN401
    """RomM's ISO time (or a number) -> epoch seconds."""
    if isinstance(s, (int, float)):
        return float(s)
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def slot_for(platform_fs_slug: str, rom_fs_name: str) -> str:
    stem = Path(str(rom_fs_name or "")).stem.strip()
    return f"{str(platform_fs_slug or 'unknown').strip()}/{stem}" if stem else ""


class RommSync:
    """`client` is a romm.Romm; `lib` a retro_sync.RetroLibrary; `state_path` a small JSON file."""

    def __init__(self, client: Any, lib: Any, state_path: Path, clock: Callable[[], float] = time.time) -> None:  # noqa: ANN401
        self.c, self.lib, self.path, self.clock = client, lib, Path(state_path), clock

    def _state(self) -> dict[str, Any]:
        s = jsonfile.load(self.path, {})
        return s if isinstance(s, dict) else {}

    def run(self) -> dict[str, Any]:
        st = self._state()
        seen: dict[str, dict[str, str]] = st.get("seen") or {}
        pulled = pushed = 0
        errors: list[str] = []
        manifest = self.lib.save_manifest()
        roms = self.c.all_roms()
        ask_all = getattr(self.c, "saves_by_rom", None)
        every = ask_all() if ask_all else None          # one request instead of one per game, when RomM can do it
        by_slot = {slot_for(r.get("platform_fs_slug", ""), r.get("fs_name", "")): r for r in roms}
        for slot, rom in by_slot.items():
            if not slot:
                continue
            try:
                saves = every.get(rom["id"], []) if every is not None else self.c.saves(rom["id"])
                newest = max(saves, key=lambda s: _ts(s.get("updated_at"))) if saves else None
                meta = manifest.get(slot) or {}
                mark = seen.get(slot) or {}
                romm_ts = _ts(newest.get("updated_at")) if newest else 0.0
                local_ts = float(meta.get("updated_ts") or 0)
                key = f"{newest.get('id')}@{romm_ts:.0f}" if newest else ""
                if newest and romm_ts > local_ts and key != mark.get("romm"):
                    data = self.c.save_bytes(newest)
                    if data and _sha(data) != meta.get("sha256"):
                        out = self.lib.save_put(slot, data, DEVICE, "RomM web player")
                        pulled += 1
                        mark = {**mark, "sha": out["sha256"]}
                    mark = {**mark, "romm": key}
                elif meta and local_ts > romm_ts and meta.get("updated_by") != DEVICE and meta.get("sha256") != mark.get("sha"):
                    data, _ = self.lib.save_get(slot)
                    self.c.upload_save(rom["id"], f"{Path(rom.get('fs_name', 'game')).stem}.srm", data)
                    pushed += 1
                    mark = {**mark, "sha": meta.get("sha256", "")}
                if mark:
                    seen[slot] = mark
            except Exception as e:  # noqa: BLE001 - one game's problem never stops the others
                errors.append(f"{slot}: {str(e)[:120]}")
        st.update(seen=seen, last=int(self.clock()), pulled=pulled, pushed=pushed, errors=errors[:20], roms=len(roms))
        jsonfile.save(self.path, st, indent=1, private=False)
        return {"pulled": pulled, "pushed": pushed, "roms": len(roms), "errors": errors[:20]}
