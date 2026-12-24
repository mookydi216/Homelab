"""PC game saves on the Homelab (2026-12-17, owner: "Stardew Valley stuff and other non-Steam games also get synced
saves, with auto detection and find ... Check first for already existing saves from Steam. Never override a Steam
save unless told to. Make sure it works with non-GOG/Steam games or games not owned through Steam").

The Windows PC the server runs on (WSL, /mnt/c) is scanned for the standard save folder of each known game - the
folder a game uses no matter which store sold it, so Steam, GOG, itch.io and DRM-free copies are all found the same
way. Every file is kept on the Homelab as a retro save slot "games/<game>/<path>", with the same 30-day version
history as console saves, and handhelds that run the same game (PortMaster ports, e.g. Stardew Valley) share it.

ONE-WAY BY DEFAULT: the PC's own save files are only ever READ. A file goes up only when the PC's copy changed since
this module last sent it (so an older PC save never covers newer handheld progress). Writing back onto the PC happens
only through `restore_to_pc` (the owner's explicit "copy to PC"), and the PC's current files are archived first.
"""
from __future__ import annotations

import hashlib
import os
import re
import tarfile
import time
from pathlib import Path
from typing import Any

import jsonfile

# id: (name, [save folders relative to the Windows user folder], file patterns kept)
GAMES: dict[str, tuple[str, list[str], list[str]]] = {
    "stardewvalley": ("Stardew Valley", ["AppData/Roaming/StardewValley/Saves"], ["*/*"]),
    "terraria": ("Terraria", ["Documents/My Games/Terraria"], ["Players/*.plr", "Worlds/*.wld", "Worlds/*.twld",
                                                                   "Players/*/*.map"]),
    "hollowknight": ("Hollow Knight", ["AppData/LocalLow/Team Cherry/Hollow Knight"], ["user*.dat"]),
    "silksong": ("Hollow Knight: Silksong", ["AppData/LocalLow/Team Cherry/Hollow Knight Silksong"],
                 ["*/user*.dat", "user*.dat"]),
    "celeste": ("Celeste", ["AppData/Local/Celeste/Saves", "Documents/Celeste/Saves"], ["*.celeste"]),
    "isaac": ("The Binding of Isaac: Rebirth", ["Documents/My Games/Binding of Isaac Rebirth"],
              ["persistentgamedata*.dat", "gamestate*.dat", "options.ini"]),
    "undertale": ("Undertale", ["AppData/Local/UNDERTALE"], ["file*", "undertale.ini", "config.ini"]),
    "deltarune": ("Deltarune", ["AppData/Local/DELTARUNE"], ["filech*", "dr.ini", "config_*.ini"]),
    "balatro": ("Balatro", ["AppData/Roaming/Balatro"], ["*/*.jkr", "settings.jkr"]),
    "holocure": ("HoloCure", ["AppData/Local/HoloCure"], ["save*.dat"]),
    "rainworld": ("Rain World", ["AppData/LocalLow/Videocult/Rain World"], ["sav*", "expCore*"]),
    "noita": ("Noita", ["AppData/LocalLow/Nolla_Games_Noita/save00"], ["player.xml", "world_state.xml", "persistent/*"]),
    # 2026-12-18: keeps its saves next to its program (copied from the R6 to C:\\Users\\<user>\\Games\\BLACK SOULS)
    "blacksouls": ("BLACK SOULS", ["Games/BLACK SOULS/BLACK SOULS"], ["Save*.rvdata2"]),
    "domekeeper": ("Dome Keeper", ["AppData/Roaming/Godot/app_userdata/Dome Keeper"], ["*.save", "savegame*"]),
}
IN_GAME_FOLDER = {"blacksouls"}   # the folder is the whole game: only the save files are archived, never the game
SKIP_SUFFIX = (".log", ".vdf", ".tmp", ".bak", ".old", ".dmp", ".mdmp", ".csv")
# 2026-12-18 (owner: "a bunch of weird files in the saves page"): logs, crash dumps, Steam's cloud marker are not saves
JUNK = re.compile(r"(^|/)(steam_autocloud\.vdf|crash[^/]*|[^/]*log[^/]*\.txt|output_log[^/]*|[^/]*\.(log|csv|dmp|mdmp|tmp))$", re.I)


def is_junk(rel: str) -> bool:
    return bool(JUNK.search(rel))


MAX_FILE = 64 << 20
# 2026-12-17 (owner: "look for more possible games"): games found through the Ludusavi manifest (save_manifest.py).
# A found folder must stay small and specific - never a generic container of many games or a game's whole data.
EXTRA_MAX_FILES = 400
EXTRA_MAX_BYTES = 256 << 20
GENERIC = {"documents/my games", "documents/saved games", "saved games", "appdata/local/packages", "appdata/locallow",
           "appdata/roaming", "appdata/local", "appdata/roaming/godot", "appdata/roaming/godot/app_userdata",
           "appdata/roaming/renpy", "appdata/local/temp", "appdata/locallow/unity", "documents"}


def windows_users() -> list[Path]:
    root = Path("/mnt/c/Users")
    if not root.is_dir():
        return []
    return [u for u in root.iterdir() if u.is_dir() and u.name not in ("Public", "Default", "Default User", "All Users")
            and (u / "AppData").is_dir()]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class PcGameSaves:
    def __init__(self, library: Any, state_path: Path, archive_dir: Path, users: list[Path] | None = None,  # noqa: ANN401
                 device_id: str = "pc", device_label: str = "PC", manifest_cache: Path | None = None) -> None:
        self.manifest_cache = manifest_cache   # None = only the built-in GAMES (tests)
        self.too_big: dict[str, str] = {}
        self.lib = library            # retro_sync.RetroLibrary (save_put / save_get / save_manifest)
        self.state_path = state_path  # {slot: sha256 last sent from the PC}
        self.archive_dir = archive_dir
        self.users = users
        self.device_id, self.device_label = device_id, device_label

    def _users(self) -> list[Path]:
        return self.users if self.users is not None else windows_users()

    def found(self, fresh: bool = False) -> dict[str, dict[str, Any]]:
        """{game: {name, folder, files: {rel: Path}}} for every known game with a save folder on this PC. The page
        reuses the last scan (a full scan with the manifest's games takes ~25 s on the Windows mount)."""
        cached = getattr(self, "_found_cache", None)
        if not fresh and cached and time.time() - cached[0] < 15 * 60:
            return cached[1]
        out = self._scan()
        self._found_cache = (time.time(), out)
        self.last_scan = time.time()
        return out

    def _scan(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for user in self._users():
            for gid, (name, folders, pats) in GAMES.items():
                for rel in folders:
                    folder = user / rel
                    if not folder.is_dir():
                        continue
                    files = {}
                    for pat in pats:
                        for f in folder.glob(pat):
                            if f.is_file() and not f.name.endswith(SKIP_SUFFIX) and not is_junk(f.name) and f.stat().st_size <= MAX_FILE:
                                files[f.relative_to(folder).as_posix()] = f
                    if files:
                        out[gid] = {"name": name, "folder": folder, "files": files}
                        break
        if self.manifest_cache is not None:
            try:
                self._found_extra(out)
            except Exception:  # noqa: BLE001 - the built-in games are found regardless
                pass
        return out

    def _extra_games(self) -> dict[str, tuple[str, list[tuple[str, str]]]]:
        """{id: (name, [(folder, pattern)])} from the manifest, minus the built-in games."""
        import save_manifest
        known = {n.lower() for n, _f, _p in GAMES.values()} | set(GAMES)
        out: dict[str, tuple[str, list[tuple[str, str]]]] = {}
        for name, folder, pat in save_manifest.index(self.manifest_cache, fetch=False) if self.manifest_cache else []:
            gid = save_manifest.slug(name)
            if name.lower() in known or gid in known or (not pat and folder.lower() in GENERIC):
                continue
            out.setdefault(gid, (name, []))[1].append((folder, pat))
        return out

    def _found_extra(self, out: dict[str, dict[str, Any]]) -> None:
        extra = self._extra_games()
        for user in self._users():
            listing: dict[str, set[str]] = {}

            def has(parts: list[str]) -> bool:
                # cheap first check on the 9P mount: is the folder's first level-2/3 name there at all?
                for depth in range(1, min(len(parts), 3) + 1):
                    parent = "/".join(parts[:depth - 1])
                    if parent not in listing:
                        try:
                            listing[parent] = {p.name.lower() for p in (user / parent).iterdir()} if (user / parent).is_dir() else set()
                        except OSError:
                            listing[parent] = set()
                    if parts[depth - 1].lower() not in listing[parent]:
                        return False
                return True

            used = {str(g["folder"]).lower() for g in out.values()}
            for gid, (name, locs) in extra.items():
                if gid in out:
                    continue
                files: dict[str, Path] = {}
                base: Path | None = None
                for folder, pat in locs:
                    if not has(folder.split("/")) or not (user / folder).is_dir():
                        continue
                    root = user / folder
                    base = base or root
                    for f in (root.glob(pat) if pat else root.rglob("*")):
                        if f.is_dir() and pat:
                            sub = list(f.rglob("*"))
                        else:
                            sub = [f]
                        for x in sub:
                            if x.is_file() and not x.name.endswith(SKIP_SUFFIX) and not is_junk(x.name) and x.stat().st_size <= MAX_FILE:
                                try:
                                    files[x.relative_to(base).as_posix()] = x
                                except ValueError:
                                    files[(Path(folder.split("/")[-1]) / x.relative_to(root)).as_posix()] = x
                        if len(files) > EXTRA_MAX_FILES:
                            break
                if not files or base is None or str(base).lower() in used:
                    continue   # nothing there, or the same folder as a game already listed (HoloCure / "HoloCure - ...")
                total = sum(f.stat().st_size for f in files.values())
                if len(files) > EXTRA_MAX_FILES or total > EXTRA_MAX_BYTES:
                    self.too_big[gid] = f"{name}: {len(files)} files, {total >> 20} MB - skipped"
                    continue
                out[gid] = {"name": name, "folder": base, "files": files, "found_by": "manifest"}
                used.add(str(base).lower())

    def backup(self) -> dict[str, int]:
        """Send every PC save file that changed since the last time. {game: files sent}."""
        sent_state: dict[str, str] = jsonfile.load(self.state_path, {}) or {}
        sent: dict[str, int] = {}
        for gid, g in self.found(fresh=True).items():
            for rel, f in g["files"].items():
                slot = f"games/{gid}/{rel}"
                try:
                    data = f.read_bytes()
                except OSError:
                    continue  # the game has it open right now: next round
                h = _sha(data)
                if sent_state.get(slot) == h:
                    continue
                self.lib.save_put(slot, data, self.device_id, self.device_label)
                sent_state[slot] = h
                sent[gid] = sent.get(gid, 0) + 1
        jsonfile.save(self.state_path, sent_state, indent=1, private=False)
        return sent

    def status(self) -> list[dict[str, Any]]:
        """Per game: where it is, and whether the Homelab holds newer progress than the PC (from a handheld)."""
        manifest = self.lib.save_manifest()
        sent_state: dict[str, str] = jsonfile.load(self.state_path, {}) or {}
        found = self.found()
        out = []
        for gid in sorted(set(found) | {s.split("/")[1] for s in manifest if s.startswith("games/")}):
            g = found.get(gid)
            slots = {s: m for s, m in manifest.items() if s.startswith(f"games/{gid}/")}
            newer = [s for s, m in slots.items() if m.get("updated_by") != self.device_id and m.get("sha256")
                     and m.get("sha256") != sent_state.get(s)]
            out.append({"id": gid, "name": (g or {}).get("name") or GAMES.get(gid, (gid,))[0], "auto": bool((g or {}).get("found_by")),
                        "on_pc": bool(g), "folder": str(g["folder"]) if g else "", "files": len(slots),
                        "updated": max((int(m.get("updated_ts") or 0) for m in slots.values()), default=0),
                        "newer_elsewhere": len(newer)})
        return out

    def restore_to_pc(self, gid: str) -> dict[str, Any]:
        """The owner asked: put the Homelab's newest copy of this game's saves onto the PC. The PC's current save
        files are archived first (archive_dir/<game>-<time>.tar.gz), so this is always undoable."""
        g = self.found(fresh=True).get(gid)
        if g is None:
            dests = [u / GAMES[gid][1][0] for u in self._users()] if gid in GAMES else []
            if not dests:
                raise FileNotFoundError(gid)
            folder = dests[0]
        else:
            folder = g["folder"]
        manifest = self.lib.save_manifest()
        slots = [s for s in manifest if s.startswith(f"games/{gid}/")]
        if not slots:
            raise FileNotFoundError(f"no {gid} saves on the Homelab")
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        archive = self.archive_dir / f"{gid}-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            if gid in IN_GAME_FOLDER:
                for rel, f in (g or {}).get("files", {}).items():
                    tar.add(f, arcname=f"{folder.name}/{rel}")
            elif folder.is_dir():
                tar.add(folder, arcname=folder.name)
        sent_state: dict[str, str] = jsonfile.load(self.state_path, {}) or {}
        written = 0
        for slot in slots:
            rel = slot[len(f"games/{gid}/"):]
            if not rel or ".." in Path(rel).parts or rel.startswith("/"):
                continue
            data, _meta = self.lib.save_get(slot)
            dest = folder / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".homelab-new")
            tmp.write_bytes(data)
            os.replace(tmp, dest)
            sent_state[slot] = _sha(data)  # it is the PC's copy now: no echo back up
            written += 1
        jsonfile.save(self.state_path, sent_state, indent=1, private=False)
        return {"game": gid, "files": written, "folder": str(folder), "undo": str(archive)}


def loop(pcs: PcGameSaves, every: float = 1800, log: Any = print) -> None:  # noqa: ANN401
    while True:
        if pcs.manifest_cache is not None:
            try:   # weekly refresh of the save-location list (keeps the old one when offline)
                import save_manifest
                save_manifest.index(pcs.manifest_cache, fetch=True)
            except Exception as e:  # noqa: BLE001
                log(f"pc game saves: manifest {e}")
        try:
            sent = pcs.backup()
            if sent:
                log(f"pc game saves: sent {sent}")
        except Exception as e:  # noqa: BLE001 - never stops the agent
            log(f"pc game saves: {e}")
        time.sleep(every)
