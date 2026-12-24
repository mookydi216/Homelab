"""PC-game save bridge (2026-11-15): keeps a PC game's save folder on THIS server (e.g. Steam's Stardew Valley
saves) in step with the Homelab's retro save slots, so a handheld running the same game (PortMaster on the R36H)
and Steam (here, and through Steam Cloud on the gaming PC) share one save.

Slots: "games/<game>/<save folder>/<file>" - the same names the handheld's retro-sync-client uses for its
`game-save` folders. Newest change wins; nothing is ever lost: the server keeps the last versions of every slot
(retro_sync SAVE_HISTORY) and an overwritten local file is kept as "<file>.homelab-<time>.bak".

Run by the user service `homelab-game-saves` (every 2 minutes). Config: game-saves.json next to this file,
{"stardewvalley": "~/.config/StardewValley/Saves"} (the default). Never touches a save while the game runs.

Steam Cloud cycle (2026-11-30): Steam only syncs a game's cloud saves when the game starts and exits. So, at most
every 3 hours (or 10 minutes after a handheld save arrived), when Steam runs here, the game is installed and nobody
is playing it (here or on the gaming PC), the bridge starts the game on the server's desktop for ~40 s and closes it:
Steam downloads the PC's newer save before the start and uploads the handheld's after the exit.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import jsonfile  # noqa: E402
import retro_sync  # noqa: E402

DEVICE = "server-steam"
CONF = HERE / "game-saves.json"
STATE = HERE / "game-saves-state.json"
DEFAULT = {"stardewvalley": "~/.config/StardewValley/Saves"}
RUNNING = {"stardewvalley": ("StardewValley", "Stardew Valley")}
STEAM_APP = {"stardewvalley": 413150}
STEAM_DIR = Path.home() / ".steam" / "debian-installation"
CYCLE_S = 3 * 3600
PUSH_AFTER_S = 600


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def game_running(game: str) -> bool:
    names = RUNNING.get(game, ())
    try:
        out = subprocess.run(["ps", "-eo", "comm,args"], capture_output=True, text=True, timeout=5).stdout
    except OSError:
        return False
    return any(n in out for n in names)


def sync_once(lib: retro_sync.RetroLibrary, games: dict[str, str], state: dict) -> list[str]:
    log: list[str] = []
    manifest = lib.save_manifest()
    for game, folder in games.items():
        root = Path(os.path.expanduser(folder))
        if game_running(game):
            log.append(f"{game}: running - not touching its saves now")
            continue
        prefix = f"games/{game}/"
        known = state.setdefault(game, {})
        # local -> server: a file that changed since we last saw it
        if root.is_dir():
            for f in sorted(root.glob("*/*")):
                if not f.is_file() or ".homelab-" in f.name:
                    continue
                slot = prefix + f.relative_to(root).as_posix()
                data = f.read_bytes()
                h = sha(data)
                if known.get(slot, {}).get("sha") == h:
                    continue
                if manifest.get(slot, {}).get("sha256") == h:
                    known[slot] = {"sha": h, "version": manifest[slot]["version"]}
                    continue
                meta = lib.save_put(slot, data, DEVICE, "Server (Steam)")
                known[slot] = {"sha": h, "version": meta["version"]}
                manifest[slot] = meta
                log.append(f"{game}: sent {slot} (v{meta['version']})")
        # server -> local: a newer version someone else (the handheld) made
        for slot, meta in manifest.items():
            if not slot.startswith(prefix) or meta.get("updated_by") == DEVICE:
                continue
            have = known.get(slot, {})
            if have.get("version", -1) >= meta["version"]:
                continue
            data, _ = lib.save_get(slot)
            dest = root / slot[len(prefix):]
            if dest.exists():
                if sha(dest.read_bytes()) == meta.get("sha256"):
                    known[slot] = {"sha": meta.get("sha256"), "version": meta["version"]}
                    continue
                dest.replace(dest.with_name(f"{dest.name}.homelab-{int(time.time())}.bak"))
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(f"{dest.name}.homelab-part")     # half a save here would be sent back as the newest one
            tmp.write_bytes(data)
            tmp.replace(dest)
            known[slot] = {"sha": sha(data), "version": meta["version"]}
            state.setdefault("_cloud", {}).setdefault(game, {})["push_at"] = time.time() + PUSH_AFTER_S
            log.append(f"{game}: got {slot} (v{meta['version']} from {meta.get('updated_by_label') or meta.get('updated_by')})")
    return log


# ---------------------------------------------------------------- Steam Cloud cycle
def steam_running() -> bool:
    try:
        out = subprocess.run(["pgrep", "-f", "steamrt64/steam"], capture_output=True, text=True, timeout=5).stdout
    except OSError:
        return False
    return bool(out.strip())


def steam_installed(appid: int) -> bool:
    """True when Steam has the game fully installed in one of its libraries."""
    roots = [STEAM_DIR]
    try:
        roots += [Path(p) for p in re.findall(r'"path"\s+"([^"]+)"', (STEAM_DIR / "steamapps" / "libraryfolders.vdf").read_text())]
    except OSError:
        pass
    for r in roots:
        m = r / "steamapps" / f"appmanifest_{appid}.acf"
        try:
            if re.search(r'"StateFlags"\s+"4"', m.read_text()):
                return True
        except OSError:
            continue
    return False


def pc_playing() -> bool:
    """The gaming PC helper's game list (through the local agent); unknown counts as not playing."""
    try:
        import tomllib
        import urllib.request
        cfg = tomllib.loads((HERE / "config.toml").read_text())
        req = urllib.request.Request(f"http://127.0.0.1:{int(cfg.get('port', 8791))}/v1/gamingpc",
                                     headers={"Authorization": "Bearer " + cfg["token"]})
        with urllib.request.urlopen(req, timeout=20) as r:
            st = json.load(r)
        games = (st.get("helper") or {}).get("games") or []
        return any("stardew" in json.dumps(g).lower() for g in games)
    except Exception:  # noqa: BLE001
        return False


def cloud_due(game: str, state: dict, now: float) -> bool:
    c = state.setdefault("_cloud", {}).setdefault(game, {})
    return now - float(c.get("last", 0)) >= CYCLE_S or 0 < float(c.get("push_at", 0)) <= now


def cloud_cycle(game: str, state: dict, run=subprocess.run, now: float | None = None) -> str:
    """Start the game through Steam for ~40 s and close it, so Steam syncs its cloud saves both ways."""
    now = now or time.time()
    appid = STEAM_APP.get(game)
    if not appid or not cloud_due(game, state, now):
        return ""
    if not steam_running() or not steam_installed(appid) or game_running(game) or pc_playing():
        return ""
    c = state["_cloud"][game]
    c.update(last=now, push_at=0)
    env = {**os.environ, "DISPLAY": os.environ.get("HOMELAB_STEAM_DISPLAY", ":10.0"), "SDL_AUDIODRIVER": "dummy"}
    run([str(STEAM_DIR / "steam.sh"), "-silent", "-applaunch", str(appid)], env=env, timeout=60,
        capture_output=True, check=False)
    for _ in range(60):            # Steam syncs the cloud, then starts the game (up to ~2 minutes)
        if game_running(game):
            break
        time.sleep(2)
    else:
        return f"{game}: Steam didn't start the game for the cloud sync (a Steam dialog may be waiting)"
    time.sleep(40)
    names = RUNNING.get(game, ())
    for n in names:
        run(["pkill", "-TERM", "-f", n], timeout=10, capture_output=True, check=False)
    for _ in range(30):
        if not game_running(game):
            break
        time.sleep(1)
    time.sleep(15)                 # Steam uploads changed saves after the game exits
    return f"{game}: Steam Cloud sync cycle done"


def main() -> int:
    lib = retro_sync.RetroLibrary(Path(os.environ.get("HOMELAB_RETRO", HERE / "retro")))
    every = float(sys.argv[sys.argv.index("--every") + 1]) if "--every" in sys.argv else 120.0
    while True:
        games = json.loads(CONF.read_text()) if CONF.exists() else DEFAULT
        state = jsonfile.load(STATE, {}) or {}     # empty after a full disk (2026-11-23): start over instead of crashing
        before = json.dumps(state)
        try:
            for line in sync_once(lib, games, state):
                print(line, flush=True)
            for game in games:
                line = cloud_cycle(game, state)
                if line:
                    print(line, flush=True)
                    for line2 in sync_once(lib, games, state):   # pick up what Steam just downloaded
                        print(line2, flush=True)
        except Exception as e:  # noqa: BLE001 - one bad pass must not stop the service
            print(f"save bridge: {e}", flush=True)
        if json.dumps(state) != before:
            jsonfile.save(STATE, state)
        if "--once" in sys.argv:
            return 0
        time.sleep(every)


if __name__ == "__main__":
    raise SystemExit(main())
