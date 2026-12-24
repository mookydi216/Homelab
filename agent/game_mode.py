"""Game mode (2026-12-16): stop heavy, non-essential containers while a game runs on this PC's Windows side.

The homelab runs in WSL on the same laptop the owner games on. WSL's RAM is shared with the game, so while a game
is running the agent stops the containers listed in `[game_mode] stop` (Immich, Paperless, RomM, voice, Forgejo,
ESPHome by default: ~2.5 GB) and starts exactly those again a few minutes after the game closes.

How a game is recognised (cheap enough to poll every 30 s while gaming):
  * every few hours the game folders (Steam libraries, Xbox, Epic, + `[game_mode] game_dirs`) are scanned for .exe
    names (helpers, installers, crash reporters, launchers and Wallpaper Engine are skipped), cached in
    game-mode-index.json;
  * each poll runs Windows' tasklist.exe (~0.5 s) and looks for one of those names using >= `min_mb` of RAM,
    or any name in `[game_mode] processes` (emulators etc.).

Safety:
  * only containers that were running are stopped, and only those are started again (state in game-mode.json, so a
    restart of the agent or of WSL mid-game still brings them back once no game runs);
  * `docker stop -t 30` exits 0/143, which server_app.active_alerts() already treats as an on-purpose stop; HELD
    lets it skip these containers outright;
  * mode "auto" (default) | "on" (force game mode) | "off" (never stop anything), set from POST /v1/gamemode.

Outside WSL (no tasklist.exe) the feature reports itself unavailable and does nothing.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

TASKLIST = "/mnt/c/Windows/System32/tasklist.exe"

# Stop order: apps first, their databases last (started again in reverse, so databases come up first).
DEFAULT_STOP = [
    "immich_server", "immich_machine_learning", "paperless", "paperless-tika-1", "paperless-gotenberg-1", "romm",
    "wyoming-whisper", "wyoming-piper", "wyoming-openwakeword", "forgejo-runner", "forgejo", "esphome",
    "immich_redis", "immich_postgres", "paperless-broker-1", "romm-db",
]
DEFAULT_DIRS = [
    "/mnt/c/Program Files (x86)/Steam/steamapps/common", "/mnt/d/SteamLibrary/steamapps/common",
    "/mnt/e/SteamLibrary/steamapps/common", "/mnt/c/XboxGames", "/mnt/d/XboxGames",
    "/mnt/c/Program Files/Epic Games", "/mnt/d/Epic Games", "/mnt/c/GOG Games", "/mnt/d/GOG Games",
]
SKIP_DIRS = {"steamworks shared", "wallpaper_engine", "_commonredist", "redist", "directx", "support", "engine",
             "__installer", "installers"}
SKIP_EXE = re.compile(
    r"unins|crash|redist|setup|install|prereq|helper|updat|anticheat|battleye|beservice|cef|webengine|dxweb|dotnet"
    r"|7z|ffmpeg|python|report|launcher|restarter|diagnostic|compiler|encode|wallpaper|vshost|identifier|downloader"
    r"|apputil|fmod|editor|server|benchmark|config", re.I)
NEVER = {"steam.exe", "steamwebhelper.exe", "explorer.exe", "cmd.exe", "powershell.exe", "conhost.exe",
         "epicgameslauncher.exe", "gamebar.exe", "xboxpcapp.exe"}

HELD: set[str] = set()  # containers game mode has stopped right now (server_app skips alerts for them)
# 2026-12-18 (owner pick Q2 "one pause-everything-heavy button"): game mode "on" is that button. While it (or a detected
# game) holds things, ACTIVE is True: video/audiobook shrinking waits, and HOOKS run (qBittorrent switches to its
# alternative = slow speed limits - never paused, so nothing needs "resuming" afterwards).
ACTIVE = False
HOOKS: list[Any] = []


def _hooks(on: bool) -> None:
    global ACTIVE
    if ACTIVE == on:
        return
    ACTIVE = on
    for h in list(HOOKS):
        try:
            h(on)
        except Exception:  # noqa: BLE001 - a hook failing never stops game mode itself
            pass


def parse_tasklist(text: str) -> dict[str, int]:
    """tasklist /FO CSV /NH -> {exe name lower: largest RAM in MB}. Locale-proof: digits only in the memory field."""
    out: dict[str, int] = {}
    for row in csv.reader(io.StringIO(text)):
        if len(row) < 5:
            continue
        digits = re.sub(r"\D", "", row[4])
        mb = int(digits) // 1024 if digits else 0
        name = row[0].strip().lower()
        out[name] = max(out.get(name, 0), mb)
    return out


def scan_games(dirs: list[str], depth: int = 3) -> list[str]:
    """.exe names under the game folders (a few levels deep: the slow Windows disk is walked over 9p)."""
    names: set[str] = set()
    for root in dirs:
        if not os.path.isdir(root):
            continue
        base = root.rstrip("/").count("/")
        for d, sub, files in os.walk(root):
            if d.count("/") - base >= depth:
                sub[:] = []
            sub[:] = [s for s in sub if not s.startswith((".", "_")) and s.lower() not in SKIP_DIRS]
            for f in files:
                low = f.lower()
                if low.endswith(".exe") and not SKIP_EXE.search(low) and low not in NEVER:
                    names.add(low)
    return sorted(names)


class GameMode:
    def __init__(self, cfg: dict[str, Any], state_path: Path, index_path: Path,
                 run: Callable[[list[str], int], tuple[int, str]] | None = None,
                 now: Callable[[], float] = time.time, log: Callable[[str], None] | None = None) -> None:
        self.cfg = cfg
        self.state_path, self.index_path = state_path, index_path
        self.run = run or _run
        self.now = now
        self.log = log or (lambda m: print(f"game mode: {m}", flush=True))
        self.lock = threading.Lock()
        self.state: dict[str, Any] = {"mode": "auto", "held": [], "since": 0, "game": "", "last_seen": 0,
                                      "events": []}
        self.index: dict[str, Any] = {"names": [], "at": 0}
        self.seen_streak = 0
        self.live: dict[str, Any] = {"game": "", "mb": 0, "checked": 0, "error": ""}
        self._load()

    # ------------------------------------------------------------------ settings & files
    @property
    def available(self) -> bool:
        return os.path.exists(TASKLIST)

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled", True))

    def stop_list(self) -> list[str]:
        return list(self.cfg.get("stop") or DEFAULT_STOP)

    def _load(self) -> None:
        for path, attr in ((self.state_path, "state"), (self.index_path, "index")):
            try:
                getattr(self, attr).update(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
        HELD.clear()
        HELD.update(self.state.get("held") or [])

    def _save(self) -> None:
        self.state["events"] = self.state.get("events", [])[-30:]
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1), encoding="utf-8")
        tmp.replace(self.state_path)

    def _event(self, text: str) -> None:
        self.state.setdefault("events", []).append({"t": int(self.now()), "x": text})
        self.log(text)

    # ------------------------------------------------------------------ detection
    def refresh_index(self, force: bool = False) -> None:
        hours = float(self.cfg.get("rescan_hours", 6))
        if not force and self.index.get("names") and self.now() - self.index.get("at", 0) < hours * 3600:
            return
        dirs = list(self.cfg.get("game_dirs") or []) + DEFAULT_DIRS
        names = scan_games(dirs, int(self.cfg.get("scan_depth", 3)))
        self.index = {"names": names, "at": int(self.now()), "dirs": [d for d in dirs if os.path.isdir(d)]}
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.index, indent=1), encoding="utf-8")
        tmp.replace(self.index_path)

    def detect(self) -> tuple[str, int]:
        """(game exe, its RAM in MB) or ("", 0)."""
        code, out = self.run([TASKLIST, "/FO", "CSV", "/NH"], 20)
        if code != 0:
            raise RuntimeError(f"tasklist failed: {out[:200]}")
        procs = parse_tasklist(out)
        extra = {p.lower() if p.lower().endswith(".exe") else p.lower() + ".exe" for p in self.cfg.get("processes", [])}
        games = set(self.index.get("names") or [])
        min_mb = int(self.cfg.get("min_mb", 400))
        best = ("", 0)
        for name, mb in procs.items():
            if name in NEVER:
                continue
            if name in extra or (name in games and mb >= min_mb):
                if mb > best[1] or not best[0]:
                    best = (name, mb)
        return best

    # ------------------------------------------------------------------ containers
    def _running(self) -> set[str]:
        code, out = self.run(["docker", "ps", "--format", "{{.Names}}"], 30)
        return set(out.split()) if code == 0 else set()

    def pause(self, reason: str) -> None:
        _hooks(True)
        running = self._running()
        todo = [c for c in self.stop_list() if c in running and c not in HELD]
        if not todo:
            return
        HELD.update(todo)  # before stopping: no alert flashes while they go down
        code, out = self.run(["docker", "stop", "-t", "30", *todo], 240)
        if code != 0:
            self.log(f"docker stop: {out[:300]}")
        held = [c for c in self.stop_list() if c in HELD]
        self.state.update(held=held, since=int(self.now()))
        self._event(f"paused {len(todo)} containers ({reason})")
        self._save()

    def resume(self, reason: str) -> None:
        _hooks(False)
        held = list(self.state.get("held") or [])
        if not held:
            return
        code, out = self.run(["docker", "start", *reversed(held)], 300)
        if code != 0:
            self.log(f"docker start: {out[:300]}")
            # keep whatever did not start in the list, the next tick tries again
            running = self._running()
            held = [c for c in held if c not in running]
        else:
            held = []
        HELD.clear()
        HELD.update(held)
        self.state.update(held=held, since=0 if not held else self.state.get("since", 0))
        if not held:
            self._event(f"resumed containers ({reason})")
        self._save()

    def _playing(self, game: str) -> None:
        """What runs right now, for the other jobs (game_mode_state.playing). `state["game"]` is the LAST game."""
        if self.state.get("playing", "") != game:
            self.state["playing"] = game
            self._save()

    # ------------------------------------------------------------------ the loop's one step
    def tick(self) -> None:
        with self.lock:
            mode = self.state.get("mode", "auto")
            if not self.enabled or mode == "off":
                self._playing("")
                if self.state.get("held"):
                    self.resume("game mode off")
                return
            if mode == "on":
                self._playing("")
                self.pause("turned on by hand")
                return
            if not self.available:
                self._playing("")
                self.live["error"] = "tasklist.exe not reachable (not WSL?)"
                if self.state.get("held"):
                    self.resume("cannot see Windows")
                return
            self.refresh_index()
            game, mb = self.detect()
            self.live.update(game=game, mb=mb, checked=int(self.now()), error="")
            if game:
                self.seen_streak += 1
                self.state["game"], self.state["last_seen"] = game, int(self.now())
                self._playing(game)
                if self.seen_streak >= int(self.cfg.get("confirm_polls", 2)) and not self.state.get("held"):
                    self.pause(f"{game} running, {mb} MB")
                elif self.state.get("held"):
                    self.pause(f"{game} still running")  # picks up anything that came back (e.g. restarted by hand)
                return
            self.seen_streak = 0
            self._playing("")
            idle_s = self.now() - float(self.state.get("last_seen") or 0)
            if self.state.get("held") and idle_s >= float(self.cfg.get("resume_after_min", 5)) * 60:
                self.resume(f"no game for {int(idle_s // 60)} min")

    def set_mode(self, mode: str) -> None:
        if mode not in ("auto", "on", "off"):
            raise ValueError("mode is auto, on or off")
        with self.lock:
            self.state["mode"] = mode
            self._event(f"mode set to {mode}")
            self._save()
        self.tick()

    def status(self) -> dict[str, Any]:
        return {"available": self.available, "enabled": self.enabled, "mode": self.state.get("mode", "auto"),
                "paused": bool(self.state.get("held")), "held": list(self.state.get("held") or []),
                "since": self.state.get("since", 0), "game": self.live.get("game", ""), "game_mb": self.live.get("mb", 0),
                "last_game": self.state.get("game", ""), "last_seen": self.state.get("last_seen", 0),
                "checked": self.live.get("checked", 0), "error": self.live.get("error", ""),
                "known_games": len(self.index.get("names") or []), "stop": self.stop_list(),
                "resume_after_min": self.cfg.get("resume_after_min", 5), "events": self.state.get("events", [])[-10:]}


def _run(cmd: list[str], timeout: int) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    out = p.stdout.decode("utf-8", "replace") if p.returncode == 0 else (p.stderr or p.stdout).decode("utf-8", "replace")
    return p.returncode, out


def loop(gm: GameMode) -> None:
    time.sleep(20)
    while True:
        try:
            gm.tick()
        except Exception as e:  # noqa: BLE001
            gm.live["error"] = str(e)[:200]
            print(f"game mode: {e}", file=sys.stderr, flush=True)
        time.sleep(int(gm.cfg.get("poll_seconds", 30)))
