"""Gameplay clips (2026-12-19, owner's picks 4 and 5): finds what Game Bar, NVIDIA, AMD, OBS and Steam exported into the Windows
Videos folder, says so on the phone, and the phone plays, trims and keeps them (Files root "clips", read only)."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

import jsonfile
from server_config import CFG, CONFIG_PATH

EXT = {".mp4", ".mkv", ".mov", ".webm"}
STATE = CONFIG_PATH.parent / "game-clips.json"


def folder() -> Path | None:
    f = str((CFG.get("clips") or {}).get("folder") or "")
    if f:
        p = Path(f).expanduser()
        return p if p.is_dir() else None
    users = Path("/mnt/c/Users")
    try:
        c = [u / "Videos" for u in users.iterdir() if u.name not in ("Public", "Default", "All Users", "Default User") and (u / "Videos").is_dir()] if users.is_dir() else []
    except OSError:
        c = []
    return c[0] if c else None


def game_of(rel: Path) -> str:
    """"Hades 2026-12-19 21-04-11.mp4" or "Hades II/clip.mp4" -> the game's name."""
    if len(rel.parts) > 1 and rel.parts[0].lower() not in ("captures", "recordings", "radeon relive", "obs", "nvidia"):
        return rel.parts[0]
    n = re.sub(r"[ _.-]*\(?\d{4}[-_. ]\d{1,2}[-_. ]\d{1,2}.*$", "", rel.stem)
    n = re.sub(r"[ _-]*\d{1,2}_\d{1,2}_\d{4}.*$", "", n)
    return n.strip(" -_") or "Clip"


def rows(limit: int = 100, root: Path | None = None) -> list[dict[str, Any]]:
    d = root or folder()
    out = []
    for p in d.rglob("*") if d else []:
        try:
            if p.suffix.lower() in EXT and p.is_file():
                st, rel = p.stat(), p.relative_to(d)
                # a file that is still being recorded changes: leave it for the next look
                if st.st_size > 100_000 and time.time() - st.st_mtime > 20:
                    out.append({"root": "clips", "path": rel.as_posix(), "name": p.name, "game": game_of(rel), "size": st.st_size, "at": int(st.st_mtime)})
        except OSError:
            continue
    out.sort(key=lambda r: -r["at"])
    for r in out[:limit]:
        r["line"] = f"{time.strftime('%d %b %H:%M', time.localtime(r['at']))} · {r['size'] / 1e6:.0f} MB"
    return out[:limit]


def job(root: Path | None = None) -> dict[str, Any]:
    """Every few minutes: remember the newest clip, so the phone hears about one only once."""
    st = jsonfile.load(STATE, {}) or {}
    rs = rows(20, root)
    if "last" not in st:
        st = {"last": rs[0]["at"] if rs else int(time.time()), "new": []}
    new = [r for r in rs if r["at"] > st["last"]]
    if new:
        st = {"last": new[0]["at"], "new": [{"at": r["at"], "game": r["game"], "path": r["path"]} for r in new]}
    jsonfile.save(STATE, st)
    return st


def alerts() -> list[dict[str, str]]:
    n = [r for r in (jsonfile.load(STATE, {}) or {}).get("new") or [] if time.time() - r["at"] < 86400]
    if not n:
        return []
    return [{"id": f"clip:{n[0]['at']}", "x": f"New gameplay clip: {n[0]['game']}." if len(n) == 1 else f"{len(n)} new gameplay clips, the last from {n[0]['game']}."}]
