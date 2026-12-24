"""Memory guard (owner 2026-12-18, picks F1 + F10: "start-when-needed / auto-stop unneeded services when memory is low").

The laptop Homelab runs ~30 containers in a WSL VM with a fixed memory limit; when it ran out (02:46) the kernel killed
whatever it liked and everything restarted. Every minute this looks at MemAvailable:

- under LOW_MB: stop ONE container from PARK_ORDER (least useful first) that is running, remember it, wait a minute,
  look again - so only as much is stopped as needed;
- over HIGH_MB for CALM_S: start ONE container this guard stopped (most useful first), and so on.

It never stops anything outside PARK_ORDER, never starts a container it didn't stop itself (one the owner stopped
stays stopped), and its state (memory-guard.json) survives restarts. Off: [memory_guard] enabled = false.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

LOW_MB = 900
HIGH_MB = 2500
CALM_S = 600
# least useful first; nothing that holds data being written mid-task (databases, qBittorrent, Jellyfin, Immich server)
PARK_ORDER = ["esphome", "wyoming-openwakeword", "wyoming-piper", "wyoming-whisper", "forgejo-runner", "lidarr",
              "paperless-gotenberg-1", "paperless-tika-1", "ring-mqtt", "forgejo", "immich_machine_learning",
              "homelab-whatsapp", "paperless"]


def mem_available_mb() -> int:
    for ln in Path("/proc/meminfo").read_text().splitlines():
        if ln.startswith("MemAvailable:"):
            return int(ln.split()[1]) // 1024
    return 10**6


def _docker(*args: str) -> tuple[int, str]:
    try:
        p = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=90)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


class MemoryGuard:
    def __init__(self, state_path: Path, enabled: bool = True, log: Callable[[str], None] = print,
                 mem: Callable[[], int] = mem_available_mb, docker: Callable[..., tuple[int, str]] = _docker) -> None:
        self.path, self.enabled, self.log, self.mem, self.docker = state_path, enabled, log, mem, docker
        self.calm_since = 0.0

    def _state(self) -> dict[str, Any]:
        try:
            d = json.loads(self.path.read_text())
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, d: dict[str, Any]) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1))
        tmp.replace(self.path)

    def running(self) -> set[str]:
        code, out = self.docker("ps", "--format", "{{.Names}}")
        return set(out.split()) if code == 0 else set()

    def status(self) -> dict[str, Any]:
        st = self._state()
        return {"enabled": self.enabled, "available_mb": self.mem(), "low_mb": LOW_MB, "high_mb": HIGH_MB,
                "parked": st.get("parked", []), "history": (st.get("history") or [])[-20:]}

    def tick(self) -> str:
        if not self.enabled:
            return ""
        st = self._state()
        parked: list[str] = st.setdefault("parked", [])
        hist: list[dict[str, Any]] = st.setdefault("history", [])
        avail = self.mem()
        did = ""
        if avail < LOW_MB:
            self.calm_since = 0.0
            up = self.running()
            victim = next((c for c in PARK_ORDER if c in up), "")
            if victim and self.docker("stop", "-t", "20", victim)[0] == 0:
                if victim not in parked:  # the owner may have started it again by hand meanwhile
                    parked.append(victim)
                did = f"stopped {victim} ({avail} MB free)"
        elif avail > HIGH_MB and parked:
            try:
                import game_mode   # a game is running: game mode keeps its own containers stopped, leave those alone
                held = set(game_mode.HELD)
            except Exception:  # noqa: BLE001
                held = set()
            parked[:] = [c for c in parked if c not in held] + [c for c in parked if c in held]
            self.calm_since = self.calm_since or time.time()
            if time.time() - self.calm_since >= CALM_S:
                free = [c for c in parked if c not in held] or parked
                back = min(free, key=lambda c: -PARK_ORDER.index(c) if c in PARK_ORDER else 0)
                if self.docker("start", back)[0] == 0:
                    parked.remove(back)
                    did = f"started {back} again ({avail} MB free)"
                    self.calm_since = time.time()      # one at a time, 10 min apart
        else:
            self.calm_since = 0.0
        if did:
            hist.append({"t": int(time.time()), "what": did})
            del hist[:-100]
            self._save(st)
            self.log("memory_guard: " + did)
        return did
