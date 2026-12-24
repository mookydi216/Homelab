"""The retro ROM library as a browsable catalogue, for the phone app's native "Retro games" screen
(routes in routes_retro.py, data on disk in retro_sync.RetroLibrary's folders).

Why this exists: `/v1/retro/roms` is the handhelds' sync listing - one flat list of every file
(5,256 entries / 450 KB here), hidden config folders included. The old web page rendered all of it as
one list, alphabetically, so on a phone the 378 "arcade" rows (plus `.game_config/*.cfg` junk) were all
you ever saw. This module gives the app what a shelf needs instead:

* **systems** with game counts, sizes, a display name, maker, colour and BIOS status;
* **games** per system (or across all), paged, searchable, sortable; only real game files (a ROM
  extension, nothing inside hidden folders); the sub-folder a game lives in is its "collection";
* **game detail** with the save slots that belong to it (matched by file stem, the way RetroArch names
  saves) and their kept versions with timestamps;
* **BIOS status** per system against a table of the well-known files and their MD5s (libretro docs);
* **box art** from thumbnails.libretro.com (libretro-thumbnails), matched by title against that
  system's folder listing, fetched lazily on one low-priority background thread and cached on disk
  (misses are remembered too, so nothing is asked twice);
* a small **activity log**, a per-device **last sync** record and a **send to device** queue that the
  handheld client (retro-sync-client.py `sync`) works through.
"""

from __future__ import annotations

import hashlib
import html
import io
import json
import os
import queue
import re
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import jsonfile
import retro_sync

# Game files: the sync library's ROM_EXT (anything there counts, at any depth outside hidden folders).
GAME_EXT = retro_sync.ROM_EXT

# id: (name, maker, colour, libretro-thumbnails playlists). Folder names as ES-DE / ROCKNIX / ArkOS use them.
SYSTEMS: dict[str, tuple[str, str, str, tuple[str, ...]]] = {
    "arcade": ("Arcade", "MAME / FBNeo", "#C0392B", ()),
    "mame": ("MAME", "Arcade", "#C0392B", ()),
    "fbneo": ("FinalBurn Neo", "Arcade", "#B03A2E", ()),
    "cps1": ("CPS-1", "Capcom", "#A93226", ()),
    "cps2": ("CPS-2", "Capcom", "#922B21", ()),
    "cps3": ("CPS-3", "Capcom", "#7B241C", ()),
    "neogeo": ("Neo Geo", "SNK", "#D4AC0D", ()),
    "model2": ("Model 2", "Sega", "#1F618D", ()),
    "naomi": ("NAOMI", "Sega", "#1A5276", ()),
    "atari2600": ("Atari 2600", "Atari", "#A04000", ("Atari - 2600",)),
    "atari5200": ("Atari 5200", "Atari", "#935116", ("Atari - 5200",)),
    "atari7800": ("Atari 7800", "Atari", "#873600", ("Atari - 7800",)),
    "atarilynx": ("Lynx", "Atari", "#6E2C00", ("Atari - Lynx",)),
    "atarijaguar": ("Jaguar", "Atari", "#784212", ("Atari - Jaguar",)),
    "c64": ("Commodore 64", "Commodore", "#5D6D7E", ("Commodore - 64",)),
    "amiga": ("Amiga", "Commodore", "#566573", ("Commodore - Amiga",)),
    "colecovision": ("ColecoVision", "Coleco", "#2E4053", ("Coleco - ColecoVision",)),
    "intellivision": ("Intellivision", "Mattel", "#4D5656", ("Mattel - Intellivision",)),
    "msx": ("MSX", "Microsoft", "#424949", ("Microsoft - MSX", "Microsoft - MSX2")),
    "dos": ("DOS", "PC", "#34495E", ("DOS",)),
    "pc": ("PC", "PC", "#34495E", ("DOS",)),
    "scummvm": ("ScummVM", "PC", "#27AE60", ("ScummVM",)),
    "ports": ("Ports", "PortMaster", "#16A085", ()),
    "pico8": ("PICO-8", "Lexaloffle", "#FF004D", ()),
    "nes": ("NES", "Nintendo", "#E74C3C", ("Nintendo - Nintendo Entertainment System",)),
    "famicom": ("Famicom", "Nintendo", "#E74C3C", ("Nintendo - Nintendo Entertainment System",)),
    "fds": ("Famicom Disk System", "Nintendo", "#CB4335", ("Nintendo - Family Computer Disk System",)),
    "snes": ("Super Nintendo", "Nintendo", "#7D3C98", ("Nintendo - Super Nintendo Entertainment System",)),
    "sfc": ("Super Famicom", "Nintendo", "#7D3C98", ("Nintendo - Super Nintendo Entertainment System",)),
    "n64": ("Nintendo 64", "Nintendo", "#239B56", ("Nintendo - Nintendo 64",)),
    "gb": ("Game Boy", "Nintendo", "#7D8C3C", ("Nintendo - Game Boy",)),
    "gbc": ("Game Boy Color", "Nintendo", "#8E44AD", ("Nintendo - Game Boy Color",)),
    "gba": ("Game Boy Advance", "Nintendo", "#5B2C6F", ("Nintendo - Game Boy Advance",)),
    "nds": ("Nintendo DS", "Nintendo", "#7F8C8D", ("Nintendo - Nintendo DS",)),
    "virtualboy": ("Virtual Boy", "Nintendo", "#B03A2E", ("Nintendo - Virtual Boy",)),
    "gameandwatch": ("Game & Watch", "Nintendo", "#B9770E", ("Handheld Electronic Game",)),
    "gamecube": ("GameCube", "Nintendo", "#4A235A", ("Nintendo - GameCube",)),
    "wii": ("Wii", "Nintendo", "#5D6D7E", ("Nintendo - Wii",)),
    "mastersystem": ("Master System", "Sega", "#2471A3", ("Sega - Master System - Mark III",)),
    "genesis": ("Genesis / Mega Drive", "Sega", "#1B2631", ("Sega - Mega Drive - Genesis", "Sega - 32X")),
    "megadrive": ("Mega Drive", "Sega", "#1B2631", ("Sega - Mega Drive - Genesis",)),
    "sega32x": ("32X", "Sega", "#212F3D", ("Sega - 32X",)),
    "segacd": ("Sega CD", "Sega", "#283747", ("Sega - Mega-CD - Sega CD",)),
    "gamegear": ("Game Gear", "Sega", "#17202A", ("Sega - Game Gear",)),
    "saturn": ("Saturn", "Sega", "#2C3E50", ("Sega - Saturn",)),
    "dreamcast": ("Dreamcast", "Sega", "#D35400", ("Sega - Dreamcast",)),
    "psx": ("PlayStation", "Sony", "#7F8C8D", ("Sony - PlayStation",)),
    "ps2": ("PlayStation 2", "Sony", "#1F3A93", ("Sony - PlayStation 2",)),
    "psp": ("PSP", "Sony", "#212121", ("Sony - PlayStation Portable",)),
    "pcengine": ("PC Engine / TurboGrafx", "NEC", "#CA6F1E", ("NEC - PC Engine - TurboGrafx 16",)),
    "pcenginecd": ("PC Engine CD", "NEC", "#BA4A00", ("NEC - PC Engine CD - TurboGrafx-CD",)),
    "ngp": ("Neo Geo Pocket", "SNK", "#B7950B", ("SNK - Neo Geo Pocket",)),
    "ngpc": ("Neo Geo Pocket Color", "SNK", "#9A7D0A", ("SNK - Neo Geo Pocket Color",)),
    "wonderswan": ("WonderSwan", "Bandai", "#616A6B", ("Bandai - WonderSwan",)),
    "wonderswancolor": ("WonderSwan Color", "Bandai", "#515A5A", ("Bandai - WonderSwan Color",)),
    "emulators": ("Emulators", "Launchers", "#566573", ()),
    "desktop": ("Desktop apps", "Launchers", "#566573", ()),
    "tools": ("Tools", "Launchers", "#566573", ()),
}
PALETTE = ("#2E86C1", "#28B463", "#CA6F1E", "#884EA0", "#C0392B", "#17A589", "#B7950B", "#5D6D7E")
NOT_GAMES = {"emulators", "desktop", "tools", "bios"}  # folders of launchers, not games: listed last

# BIOS files per system, (file, md5 or "", "required" | "one-of" | "optional", note). MD5s from the libretro
# core docs (docs.libretro.com) - a different MD5 is shown as "other version", not as missing.
BIOS: dict[str, list[tuple[str, str, str, str]]] = {
    "gba": [("gba_bios.bin", "a860e8c0b6d573d191e4ec7db1b1e4f6", "optional", "gpSP needs it; mGBA plays without")],
    "gb": [("gb_bios.bin", "32fbbd84168d3482956eb3c5051637f5", "optional", "boot logo only")],
    "gbc": [("gbc_bios.bin", "dbfce9db9deaa2567f6a84fde55f9680", "optional", "boot logo only")],
    "fds": [("disksys.rom", "ca30b50f880eb660a320674ed365ef7a", "required", "Famicom Disk System BIOS")],
    "atari5200": [("5200.rom", "281f20ea4320404ec820fb7ec0693b38", "required", "")],
    "atari7800": [("7800 BIOS (U).rom", "0763f1ffb006ddbe32e52d497ee848ae", "optional", "a few games need it")],
    "atarilynx": [("lynxboot.img", "fcd403db69f54290b51035d82f835e7b", "required", "Handy core")],
    "colecovision": [("colecovision.rom", "2c66f5911e5b42b8ebe113403548eee7", "required", "")],
    "mastersystem": [("bios_E.sms", "840481177270d5642a14ca71ee72844c", "optional", ""),
                     ("bios_U.sms", "840481177270d5642a14ca71ee72844c", "optional", ""),
                     ("bios_J.sms", "24a519c53f67b00640d0048ef7089105", "optional", "")],
    "gamegear": [("bios.gg", "672e104c3be3a238301aceffc3b23fd6", "optional", "")],
    "genesis": [("bios_MD.bin", "45e298905a08f9cfb38fd504cd6dbc84", "optional", "TMSS boot screen")],
    "segacd": [("bios_CD_U.bin", "2efd74e3232ff260e371b99f84024f7f", "one-of", "USA"),
               ("bios_CD_E.bin", "e66fa1dc5820d254611fdcdba0662372", "one-of", "Europe"),
               ("bios_CD_J.bin", "278a9397d192149e84e820ac621a8edd", "one-of", "Japan")],
    "saturn": [("mpr-17933.bin", "3240872c70984b6cbfda1586cab68dbe", "one-of", "USA/Europe"),
               ("sega_101.bin", "85ec9ca47d8f6807718151cbcca8b964", "one-of", "Japan")],
    "dreamcast": [("dc_boot.bin", "e10c53c2f8b90bab96ead2d368858623", "required", "in bios/dc/ on most handhelds"),
                  ("dc_flash.bin", "0a93f7940c455905bea6e392dfde92a4", "required", "")],
    "psx": [("scph5501.bin", "490f666e1afb15b7362b406ed1cea246", "one-of", "USA"),
            ("scph5500.bin", "8dd7d5296a650fac7319bce665a6a53c", "one-of", "Japan"),
            ("scph5502.bin", "32736f17079d0b2b7024407c39bd3050", "one-of", "Europe"),
            ("scph1001.bin", "924e392ed05558ffdb115408c263dccf", "one-of", "USA (older)")],
    "pcenginecd": [("syscard3.pce", "38179df8f4ac870017db21ebcbf53114", "required", "CD games")],
    "pcengine": [("syscard3.pce", "38179df8f4ac870017db21ebcbf53114", "optional", "only for CD games")],
    "nds": [("bios7.bin", "df692a80a5b1bc90728bc3dfc76cd948", "optional", "melonDS plays most games without"),
            ("bios9.bin", "a392174eb3e572fed6447e956bde4b25", "optional", ""),
            ("firmware.bin", "", "optional", "")],
    "neogeo": [("neogeo.zip", "", "required", "FBNeo/MAME set, goes with the games")],
}

INDEX_TTL = 60.0
LOG_MAX = 500
ART_HOST = "https://thumbnails.libretro.com"
# 2026-12-17: thumbnails.libretro.com now serves empty folder pages (every game became a "miss"); the same images
# live in the libretro-thumbnails GitHub repos (one repo per playlist, spaces -> "_"), used when the host has nothing.
ART_GH_TREE = "https://api.github.com/repos/libretro-thumbnails/{repo}/git/trees/master?recursive=1"
ART_GH_RAW = "https://raw.githubusercontent.com/libretro-thumbnails/{repo}/master/Named_Boxarts/{file}.png"
ART_INDEX_DAYS = 30
ART_MISS_DAYS = 14
ART_WIDTH = 320  # box art is resized to this width (JPEG) - a phone grid needs no 400 KB PNGs


def system_info(sid: str) -> dict[str, Any]:
    name, maker, color, playlists = SYSTEMS.get(sid.lower(), ("", "", "", ()))
    if not name:
        name = sid.replace("_", " ").title()
        color = PALETTE[int(hashlib.md5(sid.encode()).hexdigest(), 16) % len(PALETTE)]
    return {"id": sid, "name": name, "maker": maker, "color": color, "art": bool(playlists),
            "kind": "apps" if sid.lower() in NOT_GAMES else "games"}


_TAGS = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]")


def title_key(name: str) -> str:
    """A ROM or thumbnail name reduced for matching: no extension, no (region)/[tags], ", The" moved to the
    front, "&" as "and", lowercase letters and digits only. "Legend of Zelda, The - Minish Cap (USA).gba" and
    "The Legend of Zelda - The Minish Cap" both end up "thelegendofzeldaminishcap"-like keys."""
    base = name.rsplit("/", 1)[-1]
    for ext in (".png", ".jpg"):
        if base.lower().endswith(ext):
            base = base[: -len(ext)]
    stem, dot, ext = base.rpartition(".")
    if dot and len(ext) <= 4 and " " not in ext:
        base = stem
    base = _TAGS.sub("", base)
    m = re.match(r"^(.*?),\s*(the|a|an)\b(.*)$", base, re.I)
    if m:
        base = f"{m.group(2)} {m.group(1)}{m.group(3)}"
    base = base.replace("&", " and ").replace("_", " ")
    key = re.sub(r"[^a-z0-9]+", "", base.lower())
    return re.sub(r"^the", "", key)


_REGION_RANK = (("usa", 0), ("world", 1), ("europe", 2), ("en", 3), ("japan", 5))


def _region_rank(name: str) -> int:
    tags = " ".join(re.findall(r"\(([^)]*)\)", name)).lower()
    best = 4
    for word, rank in _REGION_RANK:
        if re.search(rf"\b{word}\b", tags):
            best = min(best, rank)
    return best + (2 if re.search(r"\b(beta|proto|demo|sample|hack)\b", tags) else 0)


def best_thumb(rom: str, names: list[str]) -> str:
    """The listing entry (without .png) that best fits this ROM, "" when none does."""
    want = title_key(rom)
    if not want:
        return ""
    stem = rom.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    exact = [n for n in names if n == stem]
    if exact:
        return exact[0]
    hits = [n for n in names if title_key(n) == want]
    return min(hits, key=lambda n: (_region_rank(n), len(n))) if hits else ""


def thumb_file_name(name: str) -> str:
    """libretro-thumbnails replaces these characters with "_" in file names."""
    return re.sub(r'[&*/:`<>?\\|"]', "_", name)


class RetroCatalog:
    def __init__(self, lib: retro_sync.RetroLibrary, art_dir: str | Path, portmaster: str | Path | None = None,
                 fetch: Any = None) -> None:  # noqa: ANN401
        self.lib = lib
        self.art_dir = Path(art_dir)
        self.portmaster = Path(portmaster) if portmaster else None
        self.log_path = lib.root / "log.json"
        self.devices_path = lib.root / "devices.json"
        self.queue_path = lib.root / "queue.json"
        self._lock = threading.RLock()
        self._index: list[dict[str, Any]] | None = None
        self._index_at = 0.0
        self._md5: dict[str, tuple[float, int, str]] = {}
        self._fetch = fetch or self._http_get
        self._art_q: queue.Queue[tuple[str, str]] = queue.Queue()
        self._art_wait: dict[tuple[str, str], threading.Event] = {}
        self._art_thread: threading.Thread | None = None
        self._listings: dict[str, list[str]] = {}

    # ----------------------------------------------------------------------------- index

    def invalidate(self) -> None:
        with self._lock:
            self._index = None

    def index(self) -> list[dict[str, Any]]:
        with self._lock:
            if self._index is not None and time.time() - self._index_at < INDEX_TTL:
                return self._index
        out: list[dict[str, Any]] = []
        roms = self.lib.roms
        if roms.is_dir():
            for sysdir in sorted(roms.iterdir()):
                if not sysdir.is_dir() or sysdir.is_symlink() or sysdir.name.startswith("."):
                    continue
                for dirpath, dirnames, filenames in os.walk(sysdir):
                    dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
                    for fn in filenames:
                        if fn.startswith(".") or Path(fn).suffix.lower() not in GAME_EXT:
                            continue
                        f = Path(dirpath) / fn
                        try:
                            if f.is_symlink():
                                continue
                            st = f.stat()
                        except OSError:
                            continue
                        rel = f.relative_to(sysdir).as_posix()
                        folder = rel.rsplit("/", 1)[0] if "/" in rel else ""
                        out.append({"system": sysdir.name, "rom": rel, "title": Path(fn).stem, "folder": folder,
                                    "ext": f.suffix.lower().lstrip("."), "size": st.st_size, "mtime": int(st.st_mtime)})
        with self._lock:
            self._index, self._index_at = out, time.time()
        return out

    def systems(self) -> list[dict[str, Any]]:
        by: dict[str, dict[str, Any]] = {}
        for g in self.index():
            s = by.setdefault(g["system"], {"count": 0, "size": 0, "newest": 0, "folders": set()})
            s["count"] += 1
            s["size"] += g["size"]
            s["newest"] = max(s["newest"], g["mtime"])
            if g["folder"]:
                s["folders"].add(g["folder"].split("/", 1)[0])
        if self.lib.roms.is_dir():  # empty system folders show too (somewhere to upload into)
            for d in self.lib.roms.iterdir():
                if d.is_dir() and not d.name.startswith("."):
                    by.setdefault(d.name, {"count": 0, "size": 0, "newest": 0, "folders": set()})
        out = []
        for sid, s in by.items():
            info = system_info(sid)
            bios = self.bios_status(sid) if sid.lower() in BIOS else None
            out.append({**info, "count": s["count"], "size": s["size"], "newest": s["newest"],
                        "folders": sorted(s["folders"]),
                        "bios": None if bios is None else {"ok": bios["ok"], "missing": bios["missing"]}})
        out.sort(key=lambda s: (s["kind"] != "games", s["name"].lower()))
        return out

    def games(self, system: str = "", q: str = "", folder: str | None = None, sort: str = "name",
              offset: int = 0, limit: int = 60) -> dict[str, Any]:
        items = self.index()
        if system:
            items = [g for g in items if g["system"] == system]
        if folder is not None:
            items = [g for g in items if g["folder"] == folder or g["folder"].startswith(folder + "/")] if folder else \
                [g for g in items if not g["folder"]]
        words = [w for w in re.split(r"\s+", q.lower().strip()) if w]
        if words:
            items = [g for g in items if all(w in g["rom"].lower() for w in words)]
        if sort == "size":
            items = sorted(items, key=lambda g: -g["size"])
        elif sort == "recent":
            items = sorted(items, key=lambda g: -g["mtime"])
        else:
            items = sorted(items, key=lambda g: (g["title"].lower(), g["rom"]))
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        page = [{**g, "art": self.art_state(g["system"], g["rom"])} for g in items[offset:offset + limit]]
        return {"total": len(items), "offset": offset, "items": page}

    def find(self, system: str, rom: str) -> dict[str, Any] | None:
        p = self._path(system, rom)
        if not p.is_file():
            return None
        st = p.stat()
        folder = rom.rsplit("/", 1)[0] if "/" in rom else ""
        return {"system": system, "rom": rom, "title": p.stem, "folder": folder, "ext": p.suffix.lower().lstrip("."),
                "size": st.st_size, "mtime": int(st.st_mtime)}

    def _path(self, system: str, rom: str) -> Path:
        if not system or "/" in system or system.startswith("."):
            raise FileNotFoundError(system)
        try:
            return retro_sync._safe_rel(self.lib.roms, f"{system}/{rom}")
        except ValueError:
            raise FileNotFoundError(rom) from None

    # ----------------------------------------------------------------------------- game detail / changes

    def game(self, system: str, rom: str) -> dict[str, Any]:
        g = self.find(system, rom)
        if g is None:
            raise FileNotFoundError(rom)
        return {**g, "system_info": system_info(system), "art": self.art_state(system, rom),
                "saves": self.saves_for(rom), "queued": self.queued_for(system, rom), "playtime": self.playtime(system, rom),
                "install_cmd": f'retro-sync-client.py install {system} "{rom}"'}

    def move(self, system: str, rom: str, to_system: str, to_rom: str) -> dict[str, Any]:
        src = self._path(system, rom)
        if not src.is_file():
            raise FileNotFoundError(rom)
        to_system = (to_system or system).strip()
        to_rom = (to_rom or rom).strip()
        if "/" not in to_rom and Path(to_rom).suffix.lower() not in GAME_EXT:
            raise ValueError("keep a ROM extension (.zip, .gba, ...)")
        dst = self._path(to_system, to_rom)
        if dst.exists():
            raise FileExistsError(to_rom)
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.replace(dst)
        self._prune_empty(src.parent)
        self.invalidate()
        self.log("move", f"{system}/{rom} -> {to_system}/{to_rom}")
        return self.find(to_system, to_rom) or {}

    def delete(self, system: str, rom: str) -> None:
        p = self._path(system, rom)
        if not p.is_file():
            raise FileNotFoundError(rom)
        p.unlink()
        self._prune_empty(p.parent)
        self.invalidate()
        self.log("delete", f"{system}/{rom}")

    def _prune_empty(self, d: Path) -> None:
        """Remove now-empty collection folders, never the system folder itself."""
        roms = self.lib.roms.resolve()
        d = d.resolve()
        while d != roms and d.parent != roms and roms in d.parents:
            try:
                d.rmdir()
            except OSError:
                return
            d = d.parent

    # ----------------------------------------------------------------------------- saves

    def _versions(self, slot: str) -> list[dict[str, Any]]:
        d = self.lib.saves / slot
        out = []
        for f in d.glob("v*.bin"):
            if f.stem[1:].isdigit():
                st = f.stat()
                out.append({"version": int(f.stem[1:]), "ts": int(st.st_mtime), "size": st.st_size})
        return sorted(out, key=lambda v: -v["version"])

    def saves_list(self, q: str = "") -> list[dict[str, Any]]:
        manifest = self.lib.save_manifest()
        out = []
        for slot, meta in manifest.items():
            if q and q.lower() not in slot.lower():
                continue
            if slot.startswith(("shots/", "backup/")) and not q:   # 2026-12-17: screenshots / settings backups are not saves
                continue
            out.append({"slot": slot, **meta, "game": self._game_for_slot(slot), "versions": self._versions(slot)})
        out.sort(key=lambda s: -int(s.get("updated_ts", 0)))
        return out

    def saves_games(self, q: str = "") -> list[dict[str, Any]]:
        """2026-12-18 (owner: "make the saves tab look way better", "weird files"): saves grouped per game - a PC game
        (games/<id>/...) or a console game (by its save's name) - with a picture, newest first. Logs, crash dumps,
        screenshots and Steam's cloud marker are left out of the list (they stay stored, nothing is deleted)."""
        import json as _j
        import re as _re
        from pathlib import Path as _P
        junk = _re.compile(r"(^|/)(steam_autocloud\.vdf|crash[^/]*|[^/]*log[^/]*\.txt|output_log[^/]*|[^/]*\.(log|csv|dmp|mdmp|tmp|png|jpg|bak))$", _re.I)
        cfg = _P(str(self.devices_path)).parent
        art, names = {}, {}
        for f in (cfg / "pcsaves-art.json", _P.home() / "homelab/agent/pcsaves-art.json"):
            try:
                art = _j.loads(f.read_text())
                break
            except (OSError, ValueError):
                continue
        try:
            import pc_game_saves as _pgs
            names = {gid: n for gid, (n, _f, _p) in _pgs.GAMES.items()}
            import save_manifest as _sm
            idx = next((p for p in (cfg / "save-manifest-index.json", _P.home() / "homelab/agent/save-manifest-index.json") if p.is_file()), None)
            if idx:
                for n, _f, _p in _j.loads(idx.read_text()):
                    names.setdefault(_sm.slug(n), n)
        except Exception:  # noqa: BLE001
            pass
        groups: dict[str, dict[str, Any]] = {}
        for slot, meta in self.lib.save_manifest().items():
            if slot.startswith(("shots/", "backup/")) or slot == "favorites.json" or junk.search(slot):
                continue
            if slot.startswith("games/") and slot.count("/") >= 2:
                gid = slot.split("/")[1]
                key, title, kind, system, rom = "pc:" + gid, names.get(gid) or gid.replace("-", " ").title(), "pc", "PC", ""
            else:
                g = self._game_for_slot(slot)
                stem = _save_stem(slot) or _P(slot).stem
                if g:
                    key, title, system, rom = f"{g['system']}:{g['rom']}", g["title"], g["system"], g["rom"]
                else:
                    parts = slot.split("/")
                    system = parts[0] if len(parts) > 1 and parts[0] not in ("saves", "states") else ""
                    key, title, rom = "save:" + stem, stem, ""
                kind = "retro"
            row = groups.setdefault(key, {"key": key, "kind": kind, "title": title, "system": system, "rom": rom,
                                          "art": art.get(title, "") if kind == "pc" else "", "files": 0, "updated": 0,
                                          "by": "", "slots": []})
            row["files"] += 1
            ts = int(meta.get("updated_ts") or 0)
            if ts >= row["updated"]:
                row["updated"], row["by"] = ts, meta.get("updated_by_label") or ""
            row["slots"].append({"slot": slot, "updated_ts": ts, "by": meta.get("updated_by_label") or "",
                                 "size": meta.get("size") or 0, "version": meta.get("version") or 0})
        out = list(groups.values())
        if q:
            ql = q.lower()
            out = [g for g in out if ql in g["title"].lower() or any(ql in s["slot"].lower() for s in g["slots"])]
        for g in out:
            g["slots"].sort(key=lambda s: -s["updated_ts"])
            g["slots"] = g["slots"][:200]
        out.sort(key=lambda g: -g["updated"])
        return out

    def _game_for_slot(self, slot: str) -> dict[str, str] | None:
        key = _save_stem(slot)
        if not key:
            return None
        for g in self.index():
            if g["title"].lower() == key:
                return {"system": g["system"], "rom": g["rom"], "title": g["title"]}
        return None

    def saves_for(self, rom: str) -> list[dict[str, Any]]:
        stem = Path(rom).stem.lower()
        out = []
        for slot, meta in self.lib.save_manifest().items():
            if _save_stem(slot) == stem:
                out.append({"slot": slot, **meta, "versions": self._versions(slot)})
        out.sort(key=lambda s: -int(s.get("updated_ts", 0)))
        return out

    def restore(self, slot: str, version: int, who: str = "phone") -> dict[str, Any]:
        """An earlier version becomes the newest one again (as a NEW version, so every device pulls it on its
        next sync and nothing is lost: the version it replaces is kept like any other overwrite)."""
        data = self.lib.save_get_version(slot, int(version))
        meta = self.lib.save_put(slot, data, "restore", f"restored v{int(version)} ({who})"[:60])
        self.log("restore", f"{slot}: v{int(version)} is current again (now v{meta['version']})")
        return meta

    # ----------------------------------------------------------------------------- BIOS

    def _md5_of(self, p: Path) -> str:
        st = p.stat()
        key = str(p)
        hit = self._md5.get(key)
        if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
            return hit[2]
        h = hashlib.md5()  # noqa: S324 - matching the published BIOS checksums, not security
        with p.open("rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
        self._md5[key] = (st.st_mtime, st.st_size, h.hexdigest())
        return h.hexdigest()

    def _bios_files(self) -> dict[str, list[Path]]:
        """Every file under bios/, by lower-case file name (a BIOS dropped in the wrong system folder still counts)."""
        out: dict[str, list[Path]] = {}
        if self.lib.bios.is_dir():
            for f in self.lib.bios.rglob("*"):
                if f.is_file() and not f.is_symlink() and not f.name.endswith(".part"):
                    out.setdefault(f.name.lower(), []).append(f)
        return out

    def bios_status(self, system: str, files: dict[str, list[Path]] | None = None) -> dict[str, Any]:
        files = self._bios_files() if files is None else files
        rows = []
        for name, md5, need, note in BIOS.get(system.lower(), []):
            found = files.get(name.lower(), [])
            pref = [f for f in found if f.parent.name == system] or found
            state, got_md5, where = "missing", "", ""
            if pref:
                f = pref[0]
                where = f.relative_to(self.lib.bios).as_posix()
                try:
                    got_md5 = self._md5_of(f)
                except OSError:
                    got_md5 = ""
                state = "ok" if not md5 or got_md5 == md5 else "other"
            rows.append({"file": name, "md5": md5, "need": need, "note": note, "state": state, "found_md5": got_md5,
                         "path": where, "upload_name": f"{system}/{name}"})
        req = [r for r in rows if r["need"] == "required"]
        one = [r for r in rows if r["need"] == "one-of"]
        missing = sum(1 for r in req if r["state"] == "missing") + (1 if one and all(r["state"] == "missing" for r in one) else 0)
        return {"system": system, **system_info(system), "files": rows, "missing": missing, "ok": missing == 0}

    def bios_all(self) -> dict[str, Any]:
        have = {s["id"] for s in self.systems()}
        files = self._bios_files()
        systems = sorted({s for s in BIOS if s in have} | {p.parent.name for ps in files.values() for p in ps
                                                            if p.parent != self.lib.bios and p.parent.name in BIOS})
        listed = {r.lower() for s in systems for r, *_ in BIOS.get(s, [])}
        extra = sorted(p.relative_to(self.lib.bios).as_posix() for n, ps in files.items() for p in ps if n not in listed)
        return {"systems": [self.bios_status(s, files) for s in systems], "other_files": extra,
                "known": sorted(BIOS)}

    # ----------------------------------------------------------------------------- activity log, devices, queue

    def log(self, kind: str, text: str, device: str = "") -> None:
        with self._lock:
            rows = jsonfile.load(self.log_path, []) or []
            rows.append({"t": int(time.time()), "k": kind, "x": text[:300], "dev": device[:60]})
            jsonfile.save(self.log_path, rows[-LOG_MAX:], indent=None, private=False)

    def log_tail(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = jsonfile.load(self.log_path, []) or []
        return list(reversed(rows[-max(1, min(int(limit), LOG_MAX)):]))

    def seen(self, device_id: str, label: str = "", what: str = "sync") -> None:
        """A handheld talked to us (every sync starts with /v1/retro/time): remember when, for "last sync"."""
        if not device_id:
            return
        with self._lock:
            d = jsonfile.load(self.devices_path, {}) or {}
            row = d.setdefault(device_id, {})
            row["last_" + what] = int(time.time())
            if label:
                row["label"] = label[:60]
            jsonfile.save(self.devices_path, d, indent=1, private=False)

    REPORT_KEYS = ("battery", "charging", "free", "total", "app", "platform", "clock_ok", "games", "emulators",
                   # 2026-12-17 (owner: Wi-Fi tools, power & screen, performance, device health, offline queue)
                   "time_left_min", "wifi_ssid", "wifi_signal", "wifi_dbm", "wifi_channel", "wifi_bitrate",
                   "wifi_powersave", "temp_c", "battery_wear", "sd_errors", "governor", "brightness", "volume",
                   "bt_on", "uptime_h", "unsent_saves", "warnings", "theme", "accent", "sleep_at", "playing")

    # ---- 2026-12-17 (owner: "phone remote"): commands the phone queues for a handheld; it takes them on its next check
    REMOTE_ACTIONS = ("sync", "logs", "restart", "speedtest", "health", "sleep_timer", "cancel_sleep", "upload_roms", "update",
                      "look")          # arg: "<theme> <highlight colour 0-6>", the names retro-gui.py and the quick panel share
    LOOK = re.compile(r"[a-z]{2,20} [0-6]")

    def remote_add(self, device_id: str, action: str, arg: str = "") -> list[dict[str, Any]]:
        if action not in self.REMOTE_ACTIONS:
            raise ValueError(action)
        if action == "look" and not self.LOOK.fullmatch(arg):
            raise ValueError(arg)
        with self._lock:
            d = jsonfile.load(self.devices_path, {}) or {}
            row = d.setdefault(device_id, {})
            items = [i for i in row.get("remote", []) if i.get("action") != action][-9:]
            items.append({"id": f"{int(time.time() * 1000)}", "action": action, "arg": str(arg)[:40], "at": int(time.time())})
            row["remote"] = items
            jsonfile.save(self.devices_path, d, indent=1, private=False)
        return items

    def remote_take(self, device_id: str) -> list[dict[str, Any]]:
        with self._lock:
            d = jsonfile.load(self.devices_path, {}) or {}
            row = d.get(device_id) or {}
            items = [i for i in row.get("remote", []) if time.time() - int(i.get("at", 0)) < 86400]
            if row.get("remote"):
                row["remote"] = []
                jsonfile.save(self.devices_path, d, indent=1, private=False)
        return items

    def remote_result(self, device_id: str, action: str, text: str) -> None:
        with self._lock:
            d = jsonfile.load(self.devices_path, {}) or {}
            row = d.setdefault(device_id, {})
            res = [r for r in row.get("remote_results", []) if r.get("action") != action][-5:]
            res.append({"action": action[:20], "text": str(text)[-12000:], "at": int(time.time())})
            row["remote_results"] = res
            jsonfile.save(self.devices_path, d, indent=1, private=False)

    # ---- 2026-12-17 (owner idea 6): notes per game ("where I am, what's next"), shared by the handhelds and the phone
    def notes(self) -> dict[str, Any]:
        return jsonfile.load(self.lib.root / "notes.json", {}) or {}

    def note_set(self, game: str, text: str, by: str) -> dict[str, Any]:
        game = str(game or "").strip()[:300]
        if not game or "\0" in game:
            raise ValueError("game")
        with self._lock:
            n = self.notes()
            if str(text or "").strip():
                n[game] = {"text": str(text)[:4000], "at": int(time.time()), "by": by[:60]}
            else:
                n.pop(game, None)
            jsonfile.save(self.lib.root / "notes.json", n, indent=1, private=False)
        return n

    def played(self, limit: int = 30) -> list[dict[str, Any]]:
        """Recently played (owner: favourites & recents), newest first, from the play time the handhelds send."""
        pt = (jsonfile.load(self.devices_path, {}) or {}).get("_playtime", {})
        rows = [{"game": g, **v} for g, v in pt.items() if isinstance(v, dict)]
        rows.sort(key=lambda r: -int(r.get("last") or 0))
        return rows[:limit]

    def report(self, device_id: str, data: dict[str, Any]) -> None:
        """2026-12-17 (owner idea 18): what a handheld says about itself on each sync - battery, free space, app
        version - shown on the phone's Handhelds page and used for "is there room for this game"."""
        if not device_id:
            return
        clean = {k: data[k] for k in self.REPORT_KEYS if k in data and isinstance(data[k], (int, float, str, bool))}
        with self._lock:
            d = jsonfile.load(self.devices_path, {}) or {}
            d.setdefault(device_id, {})["report"] = {**clean, "at": int(time.time())}
            jsonfile.save(self.devices_path, d, indent=1, private=False)

    def add_playtime(self, device_id: str, minutes: dict[str, Any]) -> None:
        """2026-12-17 (retro idea 9): minutes played per game ("gba/Pokemon Emerald.gba"), summed over every handheld."""
        with self._lock:
            d = jsonfile.load(self.devices_path, {}) or {}
            pt = d.setdefault("_playtime", {})
            for game, m in (minutes or {}).items():
                if isinstance(game, str) and len(game) < 300 and isinstance(m, (int, float)) and 0 < m < 24 * 60:
                    row = pt.setdefault(game, {"minutes": 0.0, "last": 0, "by": ""})
                    row["minutes"] = round(row["minutes"] + float(m), 1)
                    row["last"], row["by"] = int(time.time()), device_id
            jsonfile.save(self.devices_path, d, indent=1, private=False)

    def playtime(self, system: str, rom: str) -> dict[str, Any]:
        pt = (jsonfile.load(self.devices_path, {}) or {}).get("_playtime", {})
        return pt.get(f"{system}/{rom}") or {}

    def devices(self, keys: list[dict[str, Any]]) -> dict[str, Any]:
        seen = jsonfile.load(self.devices_path, {}) or {}
        q = jsonfile.load(self.queue_path, {}) or {}
        saves = self.lib.save_manifest()
        out = []
        for k in keys:
            if k.get("kind") != "retro":
                continue
            did = k.get("id", "")
            s = seen.get(did, {})
            mine = [m for m in saves.values() if m.get("updated_by") == did]
            out.append({"id": did, "name": k.get("name") or s.get("label") or did[:12], "paired": k.get("created", 0),
                        "last_seen": k.get("last", 0), "last_sync": s.get("last_sync", 0), "last_save": s.get("last_save", 0),
                        "saves": len(mine), "queue": q.get(did, []), "report": s.get("report") or {},
                        "remote": s.get("remote") or [], "remote_results": s.get("remote_results") or []})
        out.sort(key=lambda d: -max(d["last_sync"], d["last_seen"] or 0))
        return {"devices": out, "portmaster": self.portmaster_info()}

    def portmaster_info(self) -> dict[str, Any] | None:
        root = self.portmaster
        if root is None or not root.is_dir():
            return None
        ports_dir = root / "ports"
        ports = []
        if ports_dir.is_dir():
            for f in sorted(ports_dir.glob("*.sh")):
                ports.append({"name": f.stem, "script": f.name})
        tools = root / "tools" / "PortMaster.sh"
        return {"path": str(root), "installer": tools.is_file(), "ports": ports,
                "readme": (root / "READ ME FIRST.txt").is_file()}

    def queue_add(self, device: str, system: str, rom: str) -> list[dict[str, Any]]:
        if self.find(system, rom) is None:
            raise FileNotFoundError(rom)
        with self._lock:
            q = jsonfile.load(self.queue_path, {}) or {}
            items = [i for i in q.get(device, []) if not (i["system"] == system and i["rom"] == rom)]
            items.append({"system": system, "rom": rom, "ts": int(time.time())})
            q[device] = items
            jsonfile.save(self.queue_path, q, indent=1, private=False)
        self.log("send", f"{system}/{rom} queued for a handheld", device)
        return items

    def queue_remove(self, device: str, system: str, rom: str, done: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            q = jsonfile.load(self.queue_path, {}) or {}
            items = [i for i in q.get(device, []) if not (i["system"] == system and i["rom"] == rom)]
            q[device] = items
            if not items:
                q.pop(device, None)
            jsonfile.save(self.queue_path, q, indent=1, private=False)
        if done:
            self.log("installed", f"{system}/{rom} is on the handheld now", device)
        return items

    def queue_for(self, device: str) -> list[dict[str, Any]]:
        q = jsonfile.load(self.queue_path, {}) or {}
        return list(q.get(device, []))

    def queued_for(self, system: str, rom: str) -> list[str]:
        q = jsonfile.load(self.queue_path, {}) or {}
        return [d for d, items in q.items() if any(i["system"] == system and i["rom"] == rom for i in items)]

    # ----------------------------------------------------------------------------- box art

    def _art_key(self, system: str, rom: str) -> Path:
        h = hashlib.sha1(f"{system}/{rom}".encode()).hexdigest()  # noqa: S324 - a cache file name
        return self.art_dir / system / h[:2] / h

    def art_state(self, system: str, rom: str) -> str:
        """"yes" (cached), "no" (no box art for it, or none to look up), "maybe" (not looked up yet)."""
        if not system_info(system)["art"]:
            return "no"
        k = self._art_key(system, rom)
        if k.with_suffix(".jpg").is_file():
            return "yes"
        miss = k.with_suffix(".miss")
        try:
            if time.time() - miss.stat().st_mtime < ART_MISS_DAYS * 86400:
                return "no"
        except OSError:
            pass
        return "maybe"

    def art(self, system: str, rom: str, wait: float = 8.0) -> bytes | None | str:
        """JPEG bytes; None = there is none; "pending" = still being fetched (ask again in a moment)."""
        state = self.art_state(system, rom)
        k = self._art_key(system, rom)
        if state == "yes":
            return k.with_suffix(".jpg").read_bytes()
        if state == "no":
            return None
        key = (system, rom)
        with self._lock:
            ev = self._art_wait.get(key)
            if ev is None:
                ev = self._art_wait[key] = threading.Event()
                self._art_q.put(key)
            self._ensure_worker()
        ev.wait(wait)
        state = self.art_state(system, rom)
        if state == "yes":
            return k.with_suffix(".jpg").read_bytes()
        return None if state == "no" else "pending"

    def _ensure_worker(self) -> None:
        if self._art_thread is None or not self._art_thread.is_alive():
            self._art_thread = threading.Thread(target=self._art_worker, name="retro-art", daemon=True)
            self._art_thread.start()

    def _art_worker(self) -> None:
        try:  # idle priority: Linux threads have their own nice value
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)
        except (AttributeError, OSError):
            pass
        while True:
            try:
                key = self._art_q.get(timeout=120)
            except queue.Empty:
                return
            try:
                self._fetch_art(*key)
            except Exception:  # noqa: BLE001 - one bad lookup never stops the worker
                self._mark_miss(*key)
            finally:
                with self._lock:
                    ev = self._art_wait.pop(key, None)
                if ev:
                    ev.set()

    def _mark_miss(self, system: str, rom: str) -> None:
        k = self._art_key(system, rom)
        k.parent.mkdir(parents=True, exist_ok=True)
        k.with_suffix(".miss").write_text("")

    @staticmethod
    def _http_get(url: str) -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": "homelab-retro/1"})
        with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 - fixed https host
            return r.read(8 * 1024 * 1024)

    def _listing(self, playlist: str) -> list[str]:
        if playlist in self._listings:
            return self._listings[playlist]
        cache = self.art_dir / "_lists" / (re.sub(r"[^A-Za-z0-9]+", "_", playlist) + ".json")
        names = None
        try:
            if time.time() - cache.stat().st_mtime < ART_INDEX_DAYS * 86400:
                names = jsonfile.load(cache, None) or None  # an empty list (the dead host) is fetched again
        except OSError:
            pass
        if names is None:
            names = []
            try:
                url = f"{ART_HOST}/{urllib.parse.quote(playlist)}/Named_Boxarts/"
                page = self._fetch(url).decode("utf-8", "replace")
                names = sorted({html.unescape(urllib.parse.unquote(m))[:-4]
                                for m in re.findall(r'href="([^"?/]+\.png)"', page)})
            except Exception:  # noqa: BLE001 - the host is gone or empty: GitHub below
                names = []
            if not names:
                tree = json.loads(self._fetch(ART_GH_TREE.format(repo=playlist.replace(" ", "_"))))
                names = sorted(t["path"][len("Named_Boxarts/"):-4] for t in tree.get("tree", [])
                               if t["path"].startswith("Named_Boxarts/") and t["path"].endswith(".png"))
            cache.parent.mkdir(parents=True, exist_ok=True)
            jsonfile.save(cache, names, indent=None, private=False)
        self._listings[playlist] = names
        return names

    def _fetch_art(self, system: str, rom: str) -> None:
        if self.art_state(system, rom) != "maybe":
            return
        for playlist in SYSTEMS.get(system.lower(), ("", "", "", ()))[3]:
            hit = best_thumb(rom, self._listing(playlist))
            if not hit:
                continue
            url = f"{ART_HOST}/{urllib.parse.quote(playlist)}/Named_Boxarts/{urllib.parse.quote(thumb_file_name(hit))}.png"
            try:
                data = self._fetch(url)
            except Exception:  # noqa: BLE001
                data = b""
            if not data.startswith(b"\x89PNG"):
                data = self._fetch(ART_GH_RAW.format(repo=playlist.replace(" ", "_"),
                                                     file=urllib.parse.quote(thumb_file_name(hit))))
            jpg = _to_jpeg(data)
            k = self._art_key(system, rom)
            k.parent.mkdir(parents=True, exist_ok=True)
            tmp = k.with_suffix(".tmp")
            tmp.write_bytes(jpg)
            tmp.replace(k.with_suffix(".jpg"))
            return
        self._mark_miss(system, rom)


def _save_stem(slot: str) -> str:
    """"saves/gba/Pokemon Emerald.srm" -> "pokemon emerald" (RetroArch names saves and states after the ROM)."""
    base = slot.rsplit("/", 1)[-1]
    base = re.sub(r"\.(srm|sav|state\d*|auto|png|mcd|mcr|dsv|eep|fla|sra)$", "", base, flags=re.I)
    base = re.sub(r"\.state\d*$", "", base, flags=re.I)
    return base.lower()


def _to_jpeg(data: bytes) -> bytes:
    try:
        from PIL import Image
    except ImportError:
        return data
    with Image.open(io.BytesIO(data)) as im:
        im = im.convert("RGB")
        if im.width > ART_WIDTH:
            im = im.resize((ART_WIDTH, max(1, round(im.height * ART_WIDTH / im.width))), Image.LANCZOS)
        out = io.BytesIO()
        im.save(out, "JPEG", quality=82, optimize=True)
        return out.getvalue()


def size_label(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


# --------------------------------------------------------------------------- status helpers
def art_word(state: str) -> str:
    """A friendly word for a game's cover-art state."""
    return {"ready": "has art", "missing": "no art", "pending": "fetching", "failed": "not found"}.get(
        str(state or ""), str(state or "unknown"))


def game_line(game: dict[str, Any]) -> str:
    """One line for a game in the catalog: title, system and size."""
    g = game or {}
    title = str(g.get("title") or g.get("name") or "?")[:50]
    bits = [title]
    if g.get("system"):
        bits.append(str(g["system"]))
    if g.get("size"):
        bits.append(size_label(int(g["size"])))
    return " - ".join(bits)


def bios_line(status: dict[str, Any]) -> str:
    """One line for a system's BIOS status: name and have / missing count."""
    s = status or {}
    have, need = int(s.get("have") or 0), int(s.get("total") or 0)
    word = f"{have}/{need} files"
    if s.get("missing"):
        word += f" - missing {', '.join(str(x) for x in s['missing'][:3])}"
    return f"{s.get('name') or s.get('system') or 'system'}: {word}"


def catalog_summary(systems: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for the retro catalog: systems and total games."""
    rows = systems or []
    games = sum(int(s.get("games") or s.get("count") or 0) for s in rows)
    return {"systems": len(rows), "games": games,
            "text": f"{len(rows)} system{'s' if len(rows) != 1 else ''}, {games} game{'s' if games != 1 else ''}"}


def queue_line(item: dict[str, Any]) -> str:
    """One line for a queued game-sync item: device, game and state."""
    i = item or {}
    where = f"{i.get('system', '?')}/{i.get('rom', '?')}"
    state = "done" if i.get("done") else "queued"
    return f"{i.get('device', '?')} - {where} - {state}"
