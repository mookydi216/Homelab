"""Button layouts per game for the handhelds (2026-12-19, owner's pick 6). RetroArch reads them from
config/remaps/<core>/<game>.rmp; they travel with the settings the handhelds already fetch on each sync (pushed/retroarch/...).
A layout lists only the buttons that are changed. Steam games keep their layouts in Steam itself."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import jsonfile
from server_config import CONFIG_PATH

STATE = CONFIG_PATH.parent / "pad-layouts.json"
PAD = {"b": 0, "y": 1, "select": 2, "start": 3, "up": 4, "down": 5, "left": 6, "right": 7, "a": 8, "x": 9, "l": 10, "r": 11, "l2": 12, "r2": 13, "l3": 14, "r3": 15}
CORES = {"gba": ["mGBA", "gpSP", "VBA-M"], "gb": ["Gambatte", "mGBA"], "gbc": ["Gambatte", "mGBA"], "snes": ["Snes9x", "Snes9x 2010"], "nes": ["FCEUmm", "Nestopia"], "n64": ["Mupen64Plus-Next", "ParaLLEl N64"],
         "psx": ["PCSX-ReARMed", "SwanStation"], "megadrive": ["Genesis Plus GX", "PicoDrive"], "genesis": ["Genesis Plus GX", "PicoDrive"], "mastersystem": ["Genesis Plus GX"], "gamegear": ["Genesis Plus GX"],
         "arcade": ["FinalBurn Neo", "MAME 2003-Plus"], "fbneo": ["FinalBurn Neo"], "mame": ["MAME 2003-Plus"], "neogeo": ["FinalBurn Neo"], "nds": ["DeSmuME", "melonDS"], "psp": ["PPSSPP"], "dreamcast": ["Flycast"],
         "pcengine": ["Beetle PCE Fast"], "atari2600": ["Stella"], "wonderswan": ["Beetle WonderSwan"], "ngpc": ["Beetle NeoPop"]}


def parse(text: str) -> dict[str, str]:
    """"A=B, X = R2" -> {"a": "b", "x": "r2"}: the button you press = the button the game sees."""
    out = {}
    for part in re.split(r"[,;\n]+", text.lower()):
        if not part.strip():
            continue
        m = re.fullmatch(r"\s*(\w+)\s*(?:=|->|to)\s*(\w+)\s*", part)
        if not m or m[1] not in PAD or (m[2] not in PAD and m[2] != "off"):
            raise ValueError(f"I don't understand \"{part.strip()}\". Write it like A=B, X=R2. Buttons: " + ", ".join(x.upper() for x in PAD) + ", or OFF.")
        out[m[1]] = m[2]
    if not out:
        raise ValueError("Write at least one change, for example A=B, B=A.")
    return out


def rmp(changes: dict[str, str]) -> str:
    return "".join(f'input_player1_btn_{a} = "{PAD.get(b, -1)}"\n' for a, b in changes.items())


def files(pushed: Path, system: str, game: str) -> list[Path]:
    if system not in CORES:
        raise ValueError("Button layouts work for: " + ", ".join(sorted(CORES)) + ".")
    if not game or "/" in game or "\\" in game or game.startswith("."):
        raise ValueError("Type the game's file name without its ending.")
    return [pushed / "retroarch" / "config" / "remaps" / c / f"{game}.rmp" for c in CORES[system]]


def save(pushed: Path, system: str, game: str, text: str) -> dict[str, Any]:
    system, game = system.strip().lower(), re.sub(r"\.(zip|7z|gba|gbc|gb|sfc|smc|nes|n64|z64|chd|cue|iso|md|bin|pbp)$", "", game.strip(), flags=re.I)
    ch = parse(text)
    for f in files(pushed, system, game):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(rmp(ch))
    d = jsonfile.load(STATE, {}) or {}
    d[f"{system}/{game}"] = ch
    jsonfile.save(STATE, d)
    return {"message": f"Saved. The handhelds get it on their next sync, and it works the next time {game} is started."}


def remove(pushed: Path, key: str) -> dict[str, Any]:
    d = jsonfile.load(STATE, {}) or {}
    if key not in d:
        raise ValueError("no such layout")
    system, game = key.split("/", 1)
    for f in files(pushed, system, game):      # an empty file = the normal buttons; a missing one would never reach the handheld
        if f.exists():
            f.write_text("# normal buttons\n")
    d.pop(key)
    jsonfile.save(STATE, d)
    return {"message": "The normal buttons come back on the next sync."}


def rows() -> list[dict[str, str]]:
    return [{"key": k, "game": k.split("/", 1)[1], "line": k.split("/", 1)[0] + ": " + ", ".join(f"{a.upper()} = {b.upper()}" for a, b in v.items())} for k, v in sorted((jsonfile.load(STATE, {}) or {}).items())]
