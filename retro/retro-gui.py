#!/usr/bin/env python3
"""Homelab Retro - the handheld app (R36H / dArkOS, Retroid Pocket 6 / Armada, any Linux handheld with pygame).

2026-12-17 redesign (owner: "make it more like a normal app with a similar theme to the phone app"): the phone app's
"Glass orbit" look - warm space sky, frosted cards, coral accent, rounded corners - in four tabs:

  Home    server status, Sync now, Continue playing (newest saves with box art), games waiting from the phone
  Games   the Homelab's library by system with box art; download / remove the local copy (the Homelab keeps it)
  Saves   every save on the Homelab, newest first; older versions (30 days) with the state screenshot; restore
  Device  auto sync, back up / restore all settings, upload games or BIOS, PC streaming, pair again, about

First start (not paired): finds the Homelab on the Wi-Fi and asks for the 8-digit code on a D-pad number pad.

Controls: D-pad / stick move · A select · B back · L1/R1 switch tabs · Y remove a game's copy ·
Start+Select quit (gptokeyb). Touch/mouse work too (Retroid). Everything that changes data runs retro-sync-client.py
as a subprocess (the same commands cron and the text menu use), so the app never has its own copy of the logic.

Run:  python3 retro-gui.py --fullscreen        (the Ports launcher does this)
      python3 retro-gui.py --shot out.png --tab games   (draw one frame to a file, for checking without a screen)
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import math
import os
import queue
import random
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

try:
    import pygame
except ImportError:
    sys.exit("Needs pygame: sudo apt-get install -y python3-pygame (install.sh does this for you)")

HERE = Path(__file__).resolve().parent
CLIENT_PATH = HERE / "retro-sync-client.py"
PY = sys.executable or "python3"
ART_CACHE = HERE / "art-cache"

# Glass orbit (phone app Theme.kt OrbitDark)
BG = (20, 12, 10)
SURF = (36, 23, 20)
SURF2 = (48, 32, 28)
TEXT = (243, 230, 226)
BODY = (220, 203, 198)
MUTE = (182, 160, 154)
ACC = (224, 111, 77)
ACC2 = (221, 186, 146)
GOOD = (143, 214, 160)
WARN = (242, 181, 107)
TABS = ["Home", "Games", "PC", "Saves", "Device"]
TEXT_SCALES = {"normal": 1.0, "large": 1.15, "larger": 1.3}   # 2026-12-18 (Q10)   # 2026-12-18: PC games tab

# 2026-12-17 (owner pick 7, Themes): the phone app's dark palettes (Theme.kt) - bg, surf, surf2, text, body, mute,
# acc, acc2, good, warn, second glow
THEMES: dict[str, tuple[str, tuple[tuple[int, int, int], ...]]] = {
    "steam": ("Steam (the quick panel)", ((12, 17, 24), (28, 35, 45), (35, 39, 47), (255, 255, 255), (201, 206, 212),
                                          (139, 146, 154), (26, 159, 255), (125, 200, 255), (125, 255, 138), (240, 138, 36), (26, 80, 130))),
    "orbit": ("Orbit (copper glass)", ((20, 12, 10), (36, 23, 20), (48, 32, 28), (243, 230, 226), (220, 203, 198),
                                       (182, 160, 154), (224, 111, 77), (221, 186, 146), (143, 214, 160), (242, 181, 107), (120, 70, 140))),
    "copper": ("Copper", ((15, 17, 21), (26, 29, 36), (36, 40, 50), (237, 230, 220), (214, 207, 196), (154, 148, 136),
                          (208, 138, 84), (79, 179, 169), (123, 196, 127), (224, 168, 79), (79, 179, 169))),
    "aurora": ("Aurora", ((7, 11, 23), (16, 24, 48), (24, 34, 63), (230, 236, 255), (205, 212, 238), (142, 154, 194),
                          (62, 224, 196), (167, 123, 255), (62, 224, 196), (255, 198, 110), (167, 123, 255))),
    "forest": ("Forest", ((22, 26, 19), (32, 37, 27), (42, 48, 34), (230, 225, 204), (208, 203, 182), (155, 154, 128),
                          (168, 184, 106), (201, 165, 78), (143, 179, 90), (217, 164, 65), (201, 165, 78))),
    "sunset": ("Sunset", ((22, 15, 18), (35, 25, 32), (46, 33, 41), (246, 233, 228), (222, 206, 201), (181, 156, 152),
                          (255, 138, 91), (255, 92, 147), (155, 216, 142), (255, 200, 87), (255, 92, 147))),
    "arcade": ("Arcade", ((7, 6, 11), (17, 14, 26), (26, 21, 38), (241, 236, 255), (214, 208, 236), (156, 143, 196),
                          (255, 63, 210), (47, 243, 255), (92, 255, 157), (255, 225, 77), (47, 243, 255))),
    "tonal": ("Calm blue", ((17, 20, 24), (29, 33, 41), (38, 43, 51), (227, 230, 236), (204, 208, 216), (154, 163, 178),
                            (165, 200, 255), (143, 224, 193), (143, 224, 193), (255, 212, 121), (143, 224, 193))),
}
GLOW2 = (120, 70, 140)


# the quick panel's highlight colours, in its order; 0 = the theme's own
ACCENTS = [("From the theme", None), ("Blue", (26, 159, 255)), ("Orange", (240, 138, 36)), ("Green", (63, 184, 79)),
           ("Red", (229, 72, 77)), ("Purple", (155, 107, 255)), ("Pink", (240, 98, 166))]


def apply_theme(name: str, accent: Any = 0) -> None:
    global BG, SURF, SURF2, TEXT, BODY, MUTE, ACC, ACC2, GOOD, WARN, GLOW2
    BG, SURF, SURF2, TEXT, BODY, MUTE, ACC, ACC2, GOOD, WARN, GLOW2 = THEMES.get(name, THEMES["orbit"])[1]
    n = int(accent) if str(accent).isdigit() else 0
    if 0 < n < len(ACCENTS):
        ACC = ACCENTS[n][1]

# 2026-12-17: handhelds disagree on which face button is "A" (the R36H reports them the other way round). Each layout:
# (short name, how the controller's keys are re-read, the line shown when picking). Select (Backspace) is always "back",
# so a wrong pick can always be undone.
BUTTON_LAYOUTS: dict[str, tuple[str, dict[str, str], str]] = {
    "standard": ("Standard", {}, "Standard - Retroid, Anbernic, Odin, Steam Deck, PC"),
    "swap_ab": ("A/B swapped", {"a": "b", "b": "a"}, "A/B swapped - R36H, some R36S clones"),
    "swap_abxy": ("A/B + X/Y swapped", {"a": "b", "b": "a", "x": "y", "y": "x"}, "A/B and X/Y swapped - Nintendo-style labels"),
}


def load_client() -> Any:  # noqa: ANN401
    spec = importlib.util.spec_from_file_location("retro_sync_client", CLIENT_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


client = load_client()


def ago(ts: float) -> str:
    if not ts:
        return "never"
    s = int(time.time() - ts)
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} h ago"
    return f"{s // 86400} d ago"


def size_text(n: int) -> str:
    return f"{n / 1e6:.0f} MB" if n >= 1_000_000 else f"{max(1, n // 1024)} KB"


def game_title(name: str) -> str:
    stem = name.rsplit("/", 1)[-1]
    stem = stem.rsplit(".", 1)[0] if "." in stem else stem
    for cut in (" (", " ["):
        if cut in stem:
            stem = stem.split(cut)[0]
    return stem


# 2026-12-18 (owner: "on the console it shows downloading, on the phone installed"): the Homelab's PC game states are
# wanted / downloading / ready / installed - "installed" (on the PC) also means its files are on the Homelab.
def pc_on_homelab(g: dict[str, Any]) -> bool:
    return g.get("status") in ("ready", "installed", "") or bool(g.get("steam_here"))


def pc_wait_text(g: dict[str, Any]) -> str:
    return {"downloading": "downloading on the Homelab", "wanted": "wanted - not downloaded yet",
            "ignored": "hidden on the Homelab"}.get(str(g.get("status")), "not on the Homelab yet")


# ----------------------------------------------------------------------------- background work
# 2026-12-18 (owner pick F6 "long jobs continue after a restart"): the running job is noted in a small file; if the
# handheld powers off or the app is killed mid-job, the next start continues it (copies resume from their .part).
JOB_FILE = HERE / ".job-running.json"
RESUMABLE = {"portmaster", "install", "pc", "sync", "upload-roms", "upload-bios", "gamelist-art"}


def _job_mark(title: str = "", args: list[str] | None = None, then: str = "", stdin: str = "") -> None:
    try:
        if title and args and args[0] in RESUMABLE and not stdin:
            JOB_FILE.write_text(json.dumps({"title": title, "args": args, "then": then, "pid": os.getpid()}))
        else:
            JOB_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def _job_left() -> dict[str, Any] | None:
    try:
        d = json.loads(JOB_FILE.read_text())
    except (OSError, ValueError):
        return None
    try:
        os.kill(int(d.get("pid") or 0), 0)
        return None          # that app is still running (a second copy): leave it alone
    except PermissionError:
        return None          # it exists (someone else's process): leave it alone
    except (OSError, ValueError):
        pass
    if not isinstance(d, dict) or (d.get("args") or [""])[0] not in RESUMABLE:
        return None
    want = ["retro-sync-client.py", *[str(a) for a in d["args"]]]
    for pid in os.listdir("/proc"):     # the job's own process outlived the app: it is still going, don't start twice
        if pid.isdigit():
            try:
                cmd = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            except OSError:
                continue
            parts = [c.decode(errors="replace") for c in cmd if c]
            if any(x.endswith("retro-sync-client.py") for x in parts) and parts[-len(d["args"]):] == want[1:]:
                return None
    return d


class Worker:
    """Runs data fetches and client commands off the drawing thread; results come back through a queue."""

    def __init__(self) -> None:
        self.results: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.job_lines: list[str] = []
        self.job_title = ""
        self.job_running = False
        self.job_code = 0
        self.job_args: list[str] = []
        self.job_started = 0.0
        self.waiting: list[tuple[str, list[str], str, str]] = []
        self.proc: Any = None
        self.on_start: Callable[[], None] | None = None
        self.progress = None
        self.rate = []

    def fetch(self, key: str, fn: Callable[[], Any]) -> None:
        def run() -> None:
            try:
                self.results.put((key, fn()))
            except BaseException as e:  # noqa: BLE001 - a fetch never kills the app
                self.results.put((key, e))
        threading.Thread(target=run, daemon=True).start()

    # 2026-12-18 (owner: "it stays stuck on Syncing forever... make it run in the background so I can do other stuff"):
    # jobs never block the app. One runs at a time; others wait in line. A job that goes quiet too long is stopped.
    TIMEOUTS = {"sync": 900, "update": 600, "set": 120, "bt": 120, "pair-code": 120}   # seconds; others: 1 h

    def job(self, title: str, args: list[str], then: str = "", _queued: bool = False, stdin: str = "") -> None:
        if not _queued and self.on_start:
            self.on_start()       # the sheet that asked for it closes; the job shows as a bar at the bottom
        if self.job_running:
            if not any(q[1] == args for q in self.waiting) and self.job_args != args:
                self.waiting.append((title, args, then, stdin))
            return
        self.job_title, self.job_lines, self.job_running, self.job_args = title, [], True, args
        _job_mark(title, args, then, stdin)
        self.job_started = time.time()
        self.progress: tuple[int, int, str, str, float] | None = None
        self.rate: list[tuple[float, int]] = []
        limit = self.TIMEOUTS.get(args[0] if args else "", 3600)

        def run() -> None:
            try:
                p = subprocess.Popen([PY, str(CLIENT_PATH), *args], cwd=HERE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, bufsize=1,
                                     stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                                     env={**os.environ, "HOMELAB_PROGRESS": "1"})
                self.proc = p
                if stdin and p.stdin is not None:
                    p.stdin.write(stdin)
                    p.stdin.close()
                timer = threading.Timer(limit, lambda: self._kill(f"stopped: took over {limit // 60} min"))
                timer.daemon = True
                timer.start()
                assert p.stdout is not None
                for line in p.stdout:
                    line = line.rstrip()
                    if line.startswith("@progress "):   # "@progress done total unit label" from the client
                        bits = line.split(" ", 4)
                        try:
                            self.progress = (int(bits[1]), int(bits[2]), bits[3] if len(bits) > 3 else "",
                                             bits[4] if len(bits) > 4 else "", time.time())
                        except ValueError:
                            pass
                        continue
                    if line:
                        self.job_lines.append(line)
                        del self.job_lines[:-40]
                self.job_code = p.wait()
                timer.cancel()
            except Exception as e:  # noqa: BLE001
                self.job_lines.append(f"couldn't start: {e}")
                self.job_code = 1
            self.proc = None
            self.job_running = False
            _job_mark()          # finished (or stopped): nothing to continue next time
            self.results.put(("job-done", then))
            if self.waiting:
                t, a, th, si = self.waiting.pop(0)
                self.job(t, a, th, _queued=True, stdin=si)
        threading.Thread(target=run, daemon=True).start()

    def _kill(self, why: str) -> None:
        p = getattr(self, "proc", None)
        if p and p.poll() is None:
            self.job_lines.append(why)
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()

    def stop(self) -> None:
        """Stop the running job (and drop the ones waiting)."""
        self.waiting.clear()
        self._kill("stopped by you")


# ----------------------------------------------------------------------------- the app
ARROWS = {pygame.K_UP: "up", pygame.K_DOWN: "down", pygame.K_LEFT: "left", pygame.K_RIGHT: "right"}


class Repeat:
    """A direction that is held goes on by itself, faster the longer it is held: 6 lines a second at first, up to 22, the
    same as in the quick panel."""

    def __init__(self) -> None:
        self.key, self.since, self.last, self.part = "", 0.0, 0.0, 0.0

    def start(self, key: str, now: float) -> None:
        if key in ARROWS.values():
            self.key, self.since, self.last, self.part = key, now, now, 0.0
        else:
            self.stop()   # another button ends it

    def stop(self, key: str = "") -> None:
        if not key or key == self.key:
            self.key = ""

    def due(self, now: float) -> list[str]:
        dt, self.last = min(now - self.last, 0.1), now
        held = now - self.since - 0.3
        if not self.key or held < 0:
            return []
        self.part += min(22.0, 6 + held * 6) * dt
        n = int(self.part)
        self.part -= n
        return [self.key] * n


def screen_turn() -> int:
    """Quarter turns the picture needs on this console's own panel."""
    by_hand = client.panel_conf().get("turn", "0")
    if by_hand in ("1", "2", "3", "4"):
        turn = int(by_hand) - 1
    else:
        m = re.search(r"fbcon=rotate:([0-3])", client._read(Path("/proc/cmdline")))
        turn = int(m.group(1)) if m else 0
    tv = any(client._read(p) == "connected" for p in Path("/sys/class/drm").glob("*HDMI*/status")) if turn else False
    return 0 if tv else turn


MENU_NAMES = {"a": "a", "b": "b", "x": "x", "y": "y", "leftshoulder": "l1", "rightshoulder": "r1", "lefttrigger": "l1",
              "righttrigger": "r1", "start": "start", "select": "select", "up": "up", "down": "down", "left": "left",
              "right": "right"}


def menu_buttons(name: str, files: tuple[str, ...] = ("/home/ark/.emulationstation/es_input.cfg",
                                                       "/etc/emulationstation/es_input.cfg")) -> dict[int, str]:
    """What the console's own menu calls this pad's buttons, {button number: action}; empty when it does not know the pad.
    The numbers are SDL's, the same as here. A d-pad that is a hat or an axis needs no list."""
    import xml.etree.ElementTree as ET
    want = " ".join(name.split())
    for f in files:
        try:
            pads = ET.parse(f).getroot().iter("inputConfig")
        except (OSError, ET.ParseError):
            continue
        for pad in pads:
            if " ".join(str(pad.get("deviceName")).split()) != want:
                continue
            btn: dict[int, str] = {}
            for i in pad.iter("input"):
                act, n = MENU_NAMES.get(str(i.get("name")).lower()), str(i.get("id"))
                if act and n.isdigit() and i.get("type") == "button":
                    btn.setdefault(int(n), act)
            if {"a", "b"} <= set(btn.values()):
                return btn
    return {}


class App:
    def __init__(self, fullscreen: bool, size: tuple[int, int] = (640, 480), headless: bool = False) -> None:
        pygame.init()
        if headless:
            self.screen = pygame.Surface(size)
        else:
            # 2026-12-18 (owner: "make it able to extend"): on a desktop (Armada/SteamOS desktop mode) the window can be
            # resized and maximised; F11 or Start+Select switches full screen.
            self.windowed_size = size
            self.fullscreen = fullscreen
            self.open_screen(fullscreen, size)
            pygame.display.set_caption("Homelab Retro")
            pygame.mouse.set_visible(not fullscreen)
        self.w, self.h = self.screen.get_size()
        self.k = min(self.w / 640, self.h / 480)  # everything is laid out for 640x480 and scaled
        self.fonts: dict[tuple[int, bool], Any] = {}
        first = client.State()
        client.look_sync(first)
        apply_theme(first.data.get("theme") or "orbit", first.data.get("accent"))
        self.look_seen, self.look_next = 0.0, 0.0
        self.sky = self._make_sky()
        self.dev: dict[str, Any] = {}        # battery, Wi-Fi, profile... (client.device_info)
        self.pc: list[dict[str, Any]] | None = None   # PC tab (client.pc_list)
        self.updates: list[str] = []
        self.updates_checked = False
        self.pc_filter = 0
        self.web_art: dict[str, Any] = {}
        self.favs: dict[str, Any] = {}
        self.worker = Worker()
        self.worker.on_start = lambda: setattr(self, "modal", None)
        self.tab = 0
        self.focus = 0          # index inside the current tab's focusable items
        self.sub = ""           # "" | "systems" (Games tab: the system chips row has focus)
        self.modal: dict[str, Any] | None = None
        self.toast = ("", 0.0)
        self.status: dict[str, Any] = {}
        self.systems: list[dict[str, Any]] = []
        self.system_i = 0
        self.games: dict[str, list[dict[str, Any]]] = {}
        self.slots: list[tuple[str, dict[str, Any]]] = []
        self.versions: dict[str, list[int]] = {}
        self.art: dict[str, Any] = {}
        self.art_wanted: set[str] = set()
        self.state = client.State()
        self.base = ""
        self.pair_code = ""
        self.pair_found: list[dict[str, Any]] = []
        self.checkup: dict[str, Any] | None = None
        self.space_next = False
        self.scroll = 0
        self.hit: list[tuple[Any, Callable[[], Any]]] = []
        self.running = True
        self.pads = self._open_pads()
        self.held: set[str] = set()
        self.repeat = Repeat()
        # Q5: open where it was left (tab, system, position)
        last = self.state.data.get("last_view") or {}
        if self.state.data.get("token") and isinstance(last, dict) and 0 <= int(last.get("tab", 0)) < len(TABS):
            self.tab, self.focus, self.system_i = int(last.get("tab", 0)), int(last.get("focus", 0)), int(last.get("system", 0))
        self.refresh_all()
        left = _job_left()
        if left and self.state.data.get("token"):
            self.say(f"Continuing: {left['title']}")
            self.worker.job(left["title"], list(left["args"]), str(left.get("then") or ""))

    # ------------------------------------------------------------------ helpers
    def s(self, v: float) -> int:
        return int(v * self.k)

    def font(self, px: int, bold: bool = False) -> Any:
        key = (px, bold)
        if key not in self.fonts:
            path = None
            for cand in (HERE / "fonts" / ("Inter-SemiBold.ttf" if bold else "Inter-Regular.ttf"),
                         Path("/usr/share/fonts/truetype/freefont/FreeSansBold.ttf" if bold else
                              "/usr/share/fonts/truetype/freefont/FreeSans.ttf"),
                         Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else
                              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")):
                if cand.exists():
                    path = str(cand)
                    break
            f = pygame.font.Font(path, max(6, int(self.s(px) * TEXT_SCALES.get(self.state_text_size(), 1.0))))
            if path is None:
                f.set_bold(bold)
            self.fonts[key] = f
        return self.fonts[key]

    def state_text_size(self) -> str:
        try:
            return str(client.State().data.get("text_size") or "normal") if not hasattr(self, "state") else \
                str(self.state.data.get("text_size") or "normal")
        except Exception:  # noqa: BLE001
            return "normal"

    def text(self, surf: Any, s: str, pos: tuple[int, int], px: int = 15, color: tuple[int, int, int] | None = None,
             bold: bool = False, maxw: int = 0, anchor: str = "topleft") -> Any:
        color = color or TEXT
        f = self.font(px, bold)
        if maxw and f.size(s)[0] > maxw:
            while s and f.size(s + "…")[0] > maxw:
                s = s[:-1]
            s += "…"
        img = f.render(s, True, color)
        r = img.get_rect(**{anchor: pos})
        surf.blit(img, r)
        return r

    def card(self, rect: Any, color: tuple[int, int, int] | None = None, alpha: int = 214, radius: int = 18,
             focused: bool = False) -> None:
        color = color or SURF
        r = pygame.Rect(rect)
        layer = pygame.Surface(r.size, pygame.SRCALPHA)
        pygame.draw.rect(layer, (*color, alpha), layer.get_rect(), border_radius=self.s(radius))
        pygame.draw.rect(layer, (255, 236, 228, 26), layer.get_rect(), width=1, border_radius=self.s(radius))  # glass edge
        self.screen.blit(layer, r)
        if focused:
            pygame.draw.rect(self.screen, ACC, r.inflate(self.s(4), self.s(4)), width=max(2, self.s(3)),
                             border_radius=self.s(radius + 2))

    def button(self, rect: Any, label: str, focused: bool, primary: bool = False) -> None:
        r = pygame.Rect(rect)
        if primary:
            pygame.draw.rect(self.screen, ACC, r, border_radius=self.s(14))
            if focused:
                pygame.draw.rect(self.screen, TEXT, r, width=max(2, self.s(3)), border_radius=self.s(14))
            self.text(self.screen, label, r.center, 16, BG, True, anchor="center")
        else:
            self.card(r, SURF2, 230, 14, focused)
            self.text(self.screen, label, r.center, 15, TEXT, False, r.w - self.s(16), anchor="center")

    def _make_sky(self) -> Any:
        """The phone's space backdrop, cheap enough for an RK3326: two soft glows + stars, drawn once."""
        small = pygame.Surface((64, 48))
        small.fill(BG)
        glow = pygame.Surface((64, 48), pygame.SRCALPHA)
        for (cx, cy, rad, col) in ((52, 2, 34, ACC), (4, 46, 30, GLOW2)):
            for i in range(rad, 0, -2):
                a = int(40 * (1 - i / rad) ** 1.6)
                pygame.draw.circle(glow, (*col, a), (cx, cy), i)
        small.blit(glow, (0, 0))
        sky = pygame.transform.smoothscale(small, (self.w, self.h))
        rnd = random.Random(7)
        for _ in range(int(140 * self.k)):
            x, y = rnd.randrange(self.w), rnd.randrange(self.h)
            b = rnd.randint(90, 230)
            sky.set_at((x, y), (b, b - 10, b - 20))
            if rnd.random() < 0.08:
                pygame.draw.circle(sky, (b, b - 10, b - 20), (x, y), max(1, self.s(1.2)))
        return sky

    def say(self, msg: str) -> None:
        self.toast = (msg, time.time() + 3.5)

    # ------------------------------------------------------------------ data
    def refresh_all(self) -> None:
        self.worker.fetch("status", self._status)
        self.worker.fetch("dev", lambda: client.device_info(self.state, True))
        if self.state.data.get("token"):
            self.worker.fetch("updates", lambda: client.update_check(self.state, self._base()))
        if self.state.data.get("token"):
            self.worker.fetch("pc", lambda: client.pc_list(self.state))
        self.favs = client.favorites()
        if self.state.data.get("token"):
            self.worker.fetch("library", self._library)
            self.worker.fetch("slots", self._slots)
        else:
            self.worker.fetch("discover", client.discover)

    def _status(self) -> dict[str, Any]:
        out = subprocess.run([PY, str(CLIENT_PATH), "status"], cwd=HERE, capture_output=True, text=True, timeout=60)
        return json.loads(out.stdout or "{}")

    def _base(self) -> str:
        if not self.base:
            self.base = client.first_working_server(self.state)
        return self.base

    def _library(self) -> list[dict[str, Any]]:
        systems = client.call(self.state, self._base(), "GET", "/v1/retro/systems")["systems"]
        return [s for s in systems if s.get("count") and s.get("kind", "games") == "games"]

    def _games(self, system: str) -> list[dict[str, Any]]:
        if system == "__fav":   # owner pick: favourites across every system (X on a game toggles it)
            return [{"rom": k.split("/", 1)[1], "_sys": k.split("/", 1)[0], "size": 0}
                    for k, _ in sorted(client.favorites().items(), key=lambda kv: -int(kv[1] or 0)) if "/" in k]
        r = client.call(self.state, self._base(), "GET", f"/v1/retro/games?system={client._q(system)}&limit=400")
        return r.get("games") or r.get("items") or []

    def _slots(self) -> list[tuple[str, dict[str, Any]]]:
        slots = client.call(self.state, self._base(), "GET", "/v1/retro/saves/manifest")["slots"]
        keep = [(k, v) for k, v in slots.items()
                if not k.startswith("backup/") and not k.endswith(".png") and k != "favorites.json"]
        return sorted(keep, key=lambda kv: -int(kv[1].get("updated_ts") or 0))

    def want_art(self, system: str, rom: str) -> Any:
        key = f"{system}/{rom}"
        if key in self.art:
            return self.art[key]
        if key not in self.art_wanted and len(self.art_wanted) < 400:
            self.art_wanted.add(key)
            self.worker.fetch("art:" + key, lambda: self._art(system, rom))
        return None

    def _art(self, system: str, rom: str) -> bytes | None:
        import hashlib
        ART_CACHE.mkdir(exist_ok=True)
        f = ART_CACHE / (hashlib.sha1(f"{system}/{rom}".encode()).hexdigest() + ".jpg")  # noqa: S324 - a file name
        if f.exists():
            return f.read_bytes() or None
        for _ in range(4):
            try:
                data = client.call(self.state, self._base(), "GET",
                                   f"/v1/retro/art?system={client._q(system)}&rom={client._q(rom)}")
            except Exception:  # noqa: BLE001 - 404: no art exists
                f.write_bytes(b"")
                return None
            if isinstance(data, (bytes, bytearray)) and data[:2] == b"\xff\xd8":
                f.write_bytes(data)
                return bytes(data)
            time.sleep(3)  # 202: the server is still fetching it
        return None

    def pump(self) -> None:
        while True:
            try:
                key, val = self.worker.results.get_nowait()
            except queue.Empty:
                return
            if key in ("startup", "startup-done"):
                self.startup_news(key, val)
                continue
            if isinstance(val, BaseException):
                if key == "status":
                    self.status = {"error": str(val)}
                elif not key.startswith("art:"):
                    self.say(f"Couldn't load: {str(val)[:60]}")
                continue
            if key == "status":
                self.status = val
            elif key == "dev":
                self.dev = val
            elif key == "pc":
                self.pc = val
            elif key == "updates":
                self.updates, self.updates_checked = list(val or []), True
            elif key.startswith("web:"):
                try:
                    self.web_art[key[4:]] = pygame.image.load(io.BytesIO(val), "art.jpg") if val else None
                except pygame.error:
                    self.web_art[key[4:]] = None
            elif key == "info":
                self.modal = {"kind": "info", "title": val[0], "lines": val[1]}
            elif key == "menu":
                self.menu(*val)
            elif key == "library":
                if self.favs:
                    val = [{"id": "__fav", "name": "★ Favourites", "count": len(self.favs)}, *val]
                self.systems = val
                if val:
                    self.worker.fetch("games:" + val[0]["id"], lambda s=val[0]["id"]: self._games(s))
            elif key.startswith("games:"):
                self.games[key[6:]] = val
            elif key == "slots":
                self.slots = val
            elif key.startswith("versions:"):
                self.versions[key[9:]] = val
            elif key.startswith("art:"):
                try:
                    self.art[key[4:]] = pygame.image.load(io.BytesIO(val), "art.jpg") if val else None
                except pygame.error:
                    self.art[key[4:]] = None
            elif key == "discover":
                self.pair_found = val
            elif key == "checkup":
                self.checkup = val
                if self.space_next:
                    self.space_next = False
                    self.act_device("a")
                else:
                    self.show_checkup(val)
            elif key == "job-done":
                self.job_open = False
                self.state = client.State()
                self.base = ""
                code = self.worker.job_code
                last = self.worker.job_lines[-1] if self.worker.job_lines else ""
                self.say(("Done. " if code == 0 else "Didn't finish: ") + last[:70])
                updated = any(ln.startswith("updated:") or "updated this app itself" in ln for ln in self.worker.job_lines)
                if val == "restart" and not updated and code == 0:
                    self.say("Homelab Retro is already up to date")
                if val == "restart" and updated:
                    self.say("Updated - restarting the app…")
                    self.draw()
                    self.show()
                    pygame.quit()   # start the new version of this app in place
                    os.execv(sys.executable, [sys.executable, str(HERE / "retro-gui.py"), *sys.argv[1:]])
                self.refresh_all()
                for sid in list(self.games):
                    self.worker.fetch("games:" + sid, lambda sid=sid: self._games(sid))

    # ------------------------------------------------------------------ per-tab items
    def home_items(self) -> list[str]:
        return ["sync", *(["phones"] if self.audio_dev() else []), *[f"cont{i}" for i in range(min(3, len(self.slots)))],
                *(["conflict"] if self.status.get("conflicts") else [])]

    # 2026-12-18 (E2): paired Bluetooth headphones, one press from Home
    def audio_dev(self) -> dict[str, Any] | None:
        return next((d for d in (self.dev.get("bt_devices") or []) if d.get("audio") and d.get("paired")), None)

    def toggle_phones(self) -> None:
        d = self.audio_dev()
        if d:
            verb = "disconnect" if d.get("connected") else "connect"
            self.worker.job(f"{'Disconnecting' if d.get('connected') else 'Connecting'} {d['name']}", ["bt", verb, d["mac"]], "close")

    # 2026-12-18 (Q6 resume a game, N2 play together): start a game right from the app
    def game_menu(self, system: str, rom: str, extra: list[tuple[str, Callable[[], Any]]] | None = None) -> None:
        items: list[tuple[str, Callable[[], Any]]] = []
        if self.on_handheld(system, rom):
            items += [("Play", lambda: self.play(system, rom)),
                      ("Play together - host (other handheld joins)", lambda: self.play(system, rom, "host")),
                      ("Play together - join the other handheld", lambda: self.join_netplay(system, rom))]
        self.menu(game_title(rom), items + (extra or []))

    def join_netplay(self, system: str, rom: str) -> None:
        def go(ip: str) -> None:
            ip = ip.strip()
            self.state.data["netplay_ip"] = ip
            self.state.save()
            self.play(system, rom, f"join:{ip}")
        self.keyboard("Other handheld's address (it shows it when hosting)", go)
        if self.modal:
            self.modal["text"] = str(self.state.data.get("netplay_ip") or "192.168.")
            self.modal["r"], self.modal["c"] = 0, 0

    def play(self, system: str, rom: str, netplay: str = "") -> None:
        cmd = client.launch_command(self.state, system, rom, netplay)
        if not cmd:
            self.say("Can't start this one from here - open it from the game menu" if not netplay else
                     "Play together needs RetroArch for this system")
            return
        if netplay == "host":
            self.modal = {"kind": "confirm", "title": "Hosting - tell the other handheld:",
                          "text": f"My address is {client.lan_ip() or '?'}. Both need the same game. On the other one: "
                                  f"Home › this game › Play together - join. In the game, Select+Start quits as usual.",
                          "yes": "Start", "on_yes": lambda: self._run_game(cmd)}
            return
        self._run_game(cmd)

    def _run_game(self, cmd: str) -> None:
        self.modal = None
        self.remember_view()
        size = self.screen.get_size()
        pygame.display.quit()          # the game gets the screen; this app waits and comes back after
        try:
            subprocess.run(["sh", "-c", cmd], check=False)
        finally:
            pygame.display.init()
            if getattr(self, "fullscreen", True) or not hasattr(self, "windowed_size"):
                self.open_screen(True)
            else:
                self.open_screen(False, size)
            self.repeat.stop()
            self.held.clear()
            pygame.joystick.quit()
            pygame.joystick.init()
            self.pads = self._open_pads()
            self.worker.job("Syncing", ["sync"])     # the new save goes up right away

    def device_rows(self) -> list[tuple[str, str, str]]:
        st = self.status
        dv = self.dev
        w = dv.get("wifi") or {}
        bat = dv.get("battery")
        return [("wifi", "Wi-Fi", (f"{w.get('ssid') or 'not connected'}" + (f" · {w['dbm']} dBm" if w.get("dbm") else ""))),
                ("power", "Power & screen", (f"{bat} %" if bat is not None else "") +
                 (f" · {dv['time_left_min'] // 60} h {dv['time_left_min'] % 60:02d} left" if dv.get("time_left_min") else "")),
                ("profile", "Performance", {"powersave": "Battery saver", "performance": "Fast"}.get(dv.get("governor") or "", "Balanced")
                 if dv else ""),
                ("bt", "Bluetooth controllers", "On" if dv.get("bt_on") else "Off" if dv else ""),
                ("quick", "Quick menu (hold Select 2 s in a game)", "On" if self.state.data.get("quick_menu") else "Off"),
                *([("panel", "Quick panel over games", {"installed": "Installed · Start + X"}.get(client.quickpanel_state(), "Install"))]
                  if client.quickpanel_state() else []),
                *([("homeapp", "Homelab Home menu", {"installed": "Installed"}.get(client.homeapp_state(), "Install"))]
                  if client.homeapp_state() else []),
                *([("startup", "Startup picture", {"one": "Your picture", "random": "Random"}.get(
                    str(self.state.data.get("startup_mode")), "Original"))] if client.startup_fits() else []),
                ("control", "Control from the phone (SSH)", "On" if self.state.data.get("phone_control") else "Off"),
                ("controls", "Controls help", "hotkeys · stick"),
                ("syncopts", "Sync choices", self.sync_summary()),
                ("theme", "Theme", THEMES.get(self.state.data.get("theme") or "orbit", THEMES["orbit"])[0]),
                ("accent", "Highlight colour", ACCENTS[int(self.state.data.get("accent") or 0) % len(ACCENTS)][0]),
                ("textsize", "Text size", str(self.state.data.get("text_size") or "normal").capitalize()),
                ("setup", "Set-up checklist", "for a new handheld"),
                ("shots", "Screenshots", f"{len(self.screenshots())}"),
                ("health", "Device health", f"{len(dv.get('warnings') or [])} warnings" if dv.get("warnings") else "OK" if dv else ""),
                ("buttons", "Buttons", BUTTON_LAYOUTS.get(self.state.data.get("buttons", "standard"), BUTTON_LAYOUTS["standard"])[0]),
                ("auto", "Auto sync every 20 min", "On" if st.get("auto_sync") else "Off"),
                ("backup", "Back up all settings now", ago(st.get("last_backup", 0))),
                ("restore", "Restore all settings", "from the Homelab"),
                ("upload", "Upload my games", "home Wi-Fi only"),
                ("bios", "Upload BIOS files", ""),
                ("stream", "Stream from the PC", "Moonlight"),
                ("update", "Update Homelab Retro", f"{len(self.updates)} update(s) ready" if self.updates else "up to date"
                 if self.updates_checked else "check"),
                ("pair", "Pair with a Homelab again", ""),
                ("checkup", "Check BIOS and games", "what's missing"),
                ("art", "Box art in the game menus", "EmulationStation"),
                ("ports", "Get PortMaster ports", "home Wi-Fi"),
                ("space", "Free up space", f"{int(st.get('free') or 0) / 1e9:.1f} GB free"),
                ("cheevos", "RetroAchievements", self.cheevos_state()),
                ("about", "About this handheld", st.get("device") or "")]

    def current_games(self) -> list[dict[str, Any]]:
        if not self.systems:
            return []
        return self.games.get(self.systems[self.system_i]["id"], [])

    def on_handheld(self, system: str, name: str) -> bool:
        return (client.rom_root(self.state) / system / name).exists()

    # ------------------------------------------------------------------ input
    def resized(self, w: int, h: int) -> None:
        """Lay everything out again for a new window size (all drawing scales from 640x480)."""
        self.w, self.h = max(320, w), max(240, h)
        self.k = min(self.w / 640, self.h / 480)
        self.fonts.clear()
        self.sky = self._make_sky()

    # Some consoles have their panel built in on its side or upside down (RGB10, Miniloong Pocket 1, A10 Mini V4). The
    # kernel knows which way; the quick panel's setting "Turn the screen" goes first. Everything is drawn upright into
    # self.screen and turned when it is shown. A TV is never turned.
    def open_screen(self, full: bool, size: tuple[int, int] = (0, 0)) -> None:
        self.window = pygame.display.set_mode((0, 0) if full else size, pygame.FULLSCREEN if full else pygame.RESIZABLE)
        self.turn = screen_turn() if full else 0
        w, h = self.window.get_size()
        self.screen = pygame.Surface((h, w) if self.turn & 1 else (w, h)).convert() if self.turn else self.window

    def show(self) -> None:
        if getattr(self, "turn", 0):   # 1 = the picture's top is on the panel's right side
            self.window.blit(pygame.transform.rotate(self.screen, -90 * self.turn), (0, 0))
        pygame.display.flip()

    def follow_panel(self) -> None:
        """The look was changed in the quick panel while this app is open."""
        if time.time() < self.look_next:
            return
        self.look_next = time.time() + 2
        try:
            at = client.PANEL_CONF.stat().st_mtime
        except OSError:
            return
        if at == self.look_seen:
            return
        self.look_seen = at
        if client.look_sync(self.state):
            self.new_look()

    def new_look(self) -> None:
        apply_theme(self.state.data.get("theme") or "orbit", self.state.data.get("accent"))
        self.fonts.clear()
        self.sky = self._make_sky()

    def change_look(self, **values: Any) -> None:
        self.state.data.update(values)
        self.state.save()
        client.look_sync(self.state)
        self.new_look()

    def toggle_fullscreen(self) -> None:
        self.fullscreen = not getattr(self, "fullscreen", False)
        if self.fullscreen:
            self.windowed_size = (self.w, self.h)
            self.open_screen(True)
        else:
            self.open_screen(False, getattr(self, "windowed_size", (960, 720)))
        self.resized(*self.screen.get_size())

    # 2026-12-18 (owner: "L1/R1 and A/B aren't working, I can't move around or close the app on the R36H"): the buttons
    # reached the app only through gptokeyb (pad -> keys). When it isn't running, the app now reads the controller
    # itself: buttons by RetroArch's own autoconfig for this pad, D-pad by hat/stick/buttons.
    def _open_pads(self) -> list[Any]:
        try:
            pygame.joystick.init()
            pads = [pygame.joystick.Joystick(i) for i in range(pygame.joystick.get_count())]
            found = next(((j, m) for j in pads for m in [menu_buttons(j.get_name())] if m), None)
            if found:   # this console's own menu knows its buttons: read them here, without the helper that makes keys of them
                subprocess.run(["pkill", "-f", "gptokeyb.*homelab-retro.gptk"], capture_output=True)
                found[0].init()
                self.padmap = found[1]
                if not self.state.data.get("buttons_found"):   # a swap chosen for the old, guessed buttons is not needed now
                    self.state.data.update(buttons="standard", buttons_found=True)
                    self.state.save()
                return [found[0]]
            if subprocess.run(["pgrep", "-f", "gptokeyb"], capture_output=True).returncode == 0:
                return []    # gptokeyb already turns the pad into keys: reading it here too would double every press
            pads = [pygame.joystick.Joystick(i) for i in range(pygame.joystick.get_count())]
            for j in pads:
                j.init()
            self.padmap = self._pad_buttons(pads[0].get_name() if pads else "")
            return pads
        except Exception:  # noqa: BLE001
            return []

    def _pad_buttons(self, name: str) -> dict[int, str]:
        """{button number: action} from RetroArch's autoconfig for this pad (what the owner already uses in games)."""
        want = {"a": "a", "b": "b", "x": "x", "y": "y", "l": "l1", "r": "r1", "l2": "l1", "r2": "r1",
                "start": "start", "select": "select", "up": "up", "down": "down", "left": "left", "right": "right"}
        best: dict[int, str] = {}
        try:
            for d in client.retroarch_dirs():
                for f in sorted((d / "autoconfig").rglob("*.cfg")) if (d / "autoconfig").is_dir() else []:
                    t = f.read_text(errors="replace")
                    dev = next((ln.split("=", 1)[1].strip().strip('"') for ln in t.splitlines() if ln.startswith("input_device ")), "")
                    if name and dev and dev.lower() != name.lower():
                        continue
                    m: dict[int, str] = {}
                    for ln in t.splitlines():
                        k, _, v = ln.partition("=")
                        k, v = k.strip(), v.strip().strip('"')
                        if k.startswith("input_") and k.endswith("_btn") and v.isdigit() and k[6:-4] in want:
                            m[int(v)] = want[k[6:-4]]
                    if len(m) > len(best):
                        best = m
                    if name and dev:
                        return best
        except Exception:  # noqa: BLE001
            pass
        # SDL's usual order when there is no RetroArch config
        return best or {0: "a", 1: "b", 2: "x", 3: "y", 4: "l1", 5: "r1", 6: "select", 7: "start"}

    def _pad_action(self, ev: Any) -> str:
        if ev.type == pygame.JOYBUTTONDOWN:
            a = getattr(self, "padmap", {}).get(ev.button, "")
            if a in ("a", "b", "x", "y"):   # the owner's A/B layout (Device › Buttons) applies here too
                a = BUTTON_LAYOUTS.get(self.state.data.get("buttons", "standard"), BUTTON_LAYOUTS["standard"])[1].get(a, a)
            if a:
                self.held.add(a)
            return a
        if ev.type == pygame.JOYBUTTONUP:
            a = getattr(self, "padmap", {}).get(ev.button, "")
            self.held.discard(a)
            self.repeat.stop(a)
            return ""
        if ev.type == pygame.JOYHATMOTION:
            x, y = ev.value
            a = "left" if x < 0 else "right" if x > 0 else "up" if y > 0 else "down" if y < 0 else ""
            if not a:
                self.repeat.stop()
            return a
        if ev.type == pygame.JOYAXISMOTION and ev.axis in (0, 1):
            key = f"axis{ev.axis}"
            if abs(ev.value) < 0.6:
                if key in self.held:
                    self.held.discard(key)
                    self.repeat.stop()
                return ""
            if key in self.held:
                return ""
            self.held.add(key)
            return ("right" if ev.value > 0 else "left") if ev.axis == 0 else ("down" if ev.value > 0 else "up")
        return ""

    def handle(self, ev: Any) -> None:
        if ev.type == pygame.QUIT:
            self.running = False
            return
        if ev.type in (pygame.JOYBUTTONDOWN, pygame.JOYBUTTONUP, pygame.JOYHATMOTION, pygame.JOYAXISMOTION):
            a = self._pad_action(ev)
            if {"start", "select"} <= self.held:   # Start+Select: close the app, always
                self.running = False
                return
            if a == "select":
                a = "b"
            if a and a != "start":
                self.repeat.start(a, time.monotonic())
                self.act(a)
            elif a == "start":
                self.act("start")
            return
        if ev.type in (getattr(pygame, "VIDEORESIZE", -1), getattr(pygame, "WINDOWSIZECHANGED", -2)):
            if getattr(self, "turn", 0):
                return
            self.screen = self.window = pygame.display.get_surface()
            self.resized(*self.screen.get_size())
            return
        if ev.type == pygame.KEYDOWN and (ev.key == pygame.K_F11 or
                                          (ev.key == pygame.K_s and pygame.key.get_pressed()[pygame.K_BACKSPACE])):
            if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"):
                self.toggle_fullscreen()     # a desktop (R6): full screen on/off
            else:
                self.running = False         # a handheld screen (R36H): Start+Select closes the app
            return
        if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
            for rect, action in self.hit:
                if rect.collidepoint(ev.pos):
                    action()
                    return
            return
        if ev.type == pygame.KEYUP:
            self.repeat.stop(ARROWS.get(ev.key, "-"))
            return
        if ev.type != pygame.KEYDOWN:
            return
        k = ev.key
        if pygame.K_0 <= k <= pygame.K_9 and not self.state.data.get("token"):
            self.pair_code = (self.pair_code + chr(k))[:8]
            return
        act = {pygame.K_UP: "up", pygame.K_DOWN: "down", pygame.K_LEFT: "left", pygame.K_RIGHT: "right",
               pygame.K_RETURN: "a", pygame.K_KP_ENTER: "a", pygame.K_SPACE: "a",
               pygame.K_ESCAPE: "b", pygame.K_BACKSPACE: "b",
               pygame.K_PAGEUP: "l1", pygame.K_q: "l1", pygame.K_PAGEDOWN: "r1", pygame.K_e: "r1",
               pygame.K_x: "x", pygame.K_y: "y", pygame.K_TAB: "r1", pygame.K_s: "start"}.get(k)
        if act and k in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_ESCAPE, pygame.K_x, pygame.K_y):
            act = BUTTON_LAYOUTS.get(self.state.data.get("buttons", "standard"), BUTTON_LAYOUTS["standard"])[1].get(act, act)
        if act:
            self.repeat.start(act, time.monotonic())
            self.act(act)

    def act(self, a: str) -> None:
        if a == "start" and self.worker.job_running and not self.modal and self.state.data.get("token"):
            w = self.worker
            self.menu(f"{w.job_title} · {int(time.time() - w.job_started)} s",
                      [("Show what it's doing", lambda: setattr(self, "job_open", True)),
                       ("Keep going in the background", lambda: setattr(self, "job_open", False)),
                       (f"Stop {w.job_title.lower()}", w.stop)])
            return
        if getattr(self, "job_open", False) and a in ("a", "b"):
            self.job_open = False
            return
        if not self.state.data.get("token"):
            self.act_pair(a)
            return
        if self.modal:
            self.act_modal(a)
            return
        if a in ("l1", "r1"):
            self._tab((self.tab + (1 if a == "r1" else -1)) % len(TABS))
            return
        getattr(self, f"act_{TABS[self.tab].lower()}")(a)

    def act_home(self, a: str) -> None:
        n = len(self.home_items())
        if a in ("down", "right"):
            self.focus = min(n - 1, self.focus + 1)
        elif a in ("up", "left"):
            self.focus = max(0, self.focus - 1)
        elif a == "a":
            item = self.home_items()[self.focus]
            if item == "sync":
                self.worker.job("Syncing", ["sync"])
            elif item == "phones":
                self.toggle_phones()
            elif item == "conflict":
                self.open_conflict()
            else:
                self.continue_menu(int(item[4:]))
        elif a == "b":
            self.modal = {"kind": "confirm", "title": "Close Homelab Retro?", "text": "", "yes": "Close",
                          "on_yes": self.quit}

    def game_action(self, system: str, name: str, size: int) -> None:
        if self.on_handheld(system, name):
            def remove() -> None:
                self.modal = {"kind": "confirm", "title": game_title(name), "art": f"{system}/{name}",
                              "text": "Remove this copy? The Homelab keeps the game and your saves stay.",
                              "yes": "Remove copy",
                              "on_yes": lambda: self.worker.job("Removing", ["remove", system, name], "close")}
            self.game_menu(system, name, [("Remove this copy", remove)])
            return
        need, have = self.battery_need(size)
        text = f"{size_text(size)}. Download it to this handheld? (home Wi-Fi)"
        if need is not None:
            text += f" Uses about {need} % battery" + (f" - you have {have} %." if have is not None else ".")
        low = need is not None and have is not None and not self.dev.get("charging") and have - need < 15
        self.modal = {"kind": "confirm", "title": game_title(name), "art": f"{system}/{name}",
                      "text": ("Low battery: plug in first, or download anyway. " if low else "") + text,
                      "yes": "Download anyway" if low else "Download",
                      "on_yes": lambda: self.download(system, name, override=low)}

    def download(self, system: str, name: str, override: bool = False) -> None:
        if override:     # Q7: the client's own low-battery stop is skipped for this one download
            os.environ["HOMELAB_BATTERY_OVERRIDE"] = "1"
        self.worker.job(f"Downloading {game_title(name)}", ["install", system, name], "close")
        if override:
            threading.Timer(3, lambda: os.environ.pop("HOMELAB_BATTERY_OVERRIDE", None)).start()

    def battery_need(self, size: int) -> tuple[int | None, int | None]:
        """(% of battery this download takes, % now) from the last measured speed and this handheld's drain rate."""
        dv = self.dev
        have = dv.get("battery")
        left = dv.get("time_left_min")
        if have is None or not left or dv.get("charging"):
            return None, have
        mbps = float(self.state.data.get("last_dl_mbps") or 3.0)
        minutes = size / 1e6 / max(0.3, mbps) / 60
        per_min = have / max(1, left)
        return max(1, round(minutes * per_min * 1.3)), have   # Wi-Fi at full tilt drains ~30 % faster than idle

    # 2026-12-18 (E1): search every game on the Homelab with the on-screen keyboard
    def search(self) -> None:
        def find(q: str) -> None:
            q = q.strip().lower()
            if not q:
                return

            def run() -> tuple[str, list[tuple[str, Callable[[], Any]]]]:
                rows = client.call(self.state, self._base(), "GET", "/v1/retro/roms")["roms"]
                hits = [r for r in rows if q in game_title(r["name"]).lower() or q in r["name"].lower()][:40]
                items = [(f"{game_title(r['name'])} · {r['system']}" + (" · here" if self.on_handheld(r["system"], r["name"]) else ""),
                          lambda r=r: self.game_action(r["system"], r["name"], int(r.get("size") or 0))) for r in hits]
                return (f"“{q}”: {len(hits)} game{'s' if len(hits) != 1 else ''}",
                        items or [("Nothing found - search again", self.search)])
            self.say("Searching…")
            self.worker.fetch("menu", run)
        self.keyboard("Search games", find)

    def continue_menu(self, i: int) -> None:
        slot = self.slots[i][0]
        system, _, rest = slot.partition("/")
        rom = self.rom_for_slot(system, rest)

        def versions() -> None:
            self.tab, self.focus = TABS.index("Saves"), i
            self.open_slot(slot)
        if rom and self.on_handheld(system, rom):
            self.game_menu(system, rom, [("Save versions", versions)])
        else:
            versions()

    def act_games(self, a: str) -> None:
        games = self.current_games()
        cols = 4
        if self.sub == "systems" or not games:
            if a == "left" and self.systems:
                self.select_system(self.system_i - 1)
            elif a == "right" and self.systems:
                self.select_system(self.system_i + 1)
            elif a in ("down", "a") and games:
                self.sub = ""
            return
        if a == "left":
            self.focus = max(0, self.focus - 1)
        elif a == "right":
            self.focus = min(len(games) - 1, self.focus + 1)
        elif a == "down":
            self.focus = min(len(games) - 1, self.focus + cols)
        elif a == "up":
            if self.focus < cols:
                self.sub = "systems"
            else:
                self.focus -= cols
        elif a == "x":
            g = games[self.focus]
            key = f"{g.get('_sys') or self.systems[self.system_i]['id']}/{g.get('rom') or g.get('name')}"
            on = client.toggle_favorite(key)
            self.favs = client.favorites()
            self.say(("★ Added to favourites" if on else "Removed from favourites") + " - they sync to your other handhelds")
            if "__fav" in self.games:
                self.games["__fav"] = self._games("__fav")
            if self.favs and not any(sd["id"] == "__fav" for sd in self.systems):
                self.systems.insert(0, {"id": "__fav", "name": "★ Favourites", "count": len(self.favs)})
                self.system_i += 1
        elif a == "y":
            self.search()
        elif a == "a":
            g = games[self.focus]
            self.game_action(g.get("_sys") or self.systems[self.system_i]["id"], g.get("rom") or g.get("name"),
                             int(g.get("size") or 0))
        elif a == "b":
            self.sub = "systems"

    # ------------------------------------------------------------------ 2026-12-17: conflicts (idea 8), check-up (11, 12, 14)
    def open_conflict(self) -> None:
        c = (self.status.get("conflicts") or [None])[0]
        if not c:
            return
        name = Path(c["file"]).name
        self.modal = {"kind": "pick", "title": f"Two different saves: {game_title(name)}",
                      "items": [f"Keep the newer one from {c.get('from') or 'the other device'}",
                                "Keep this handheld's (it becomes the newest everywhere)"], "i": 0,
                      "on_pick": lambda it: self.worker.job("Settling the save", ["resolve", c["slot"],
                                                                                 "local" if it.startswith("Keep this") else "server"], "close")}

    def _checkup(self) -> dict[str, Any]:
        out = subprocess.run([PY, str(CLIENT_PATH), "checkup"], cwd=HERE, capture_output=True, text=True, timeout=300)
        if out.returncode != 0:
            raise RuntimeError((out.stderr or out.stdout).strip().splitlines()[-1] if (out.stderr or out.stdout).strip() else "check failed")
        return json.loads(out.stdout or "{}")

    def show_checkup(self, c: dict[str, Any]) -> None:
        bios = c.get("bios") or []
        need = [b for b in bios if not b.get("here") and b.get("need") in ("required", "one-of")]
        lines = [f"BIOS: {len(bios) - len([b for b in bios if not b.get('here')])} of {len(bios)} here"
                 + (f" · {len(need)} needed missing" if need else "")]
        lines += [f"  · {b['system']}: {b['name']} ({'on the Homelab' if b.get('server') == 'ok' else 'missing everywhere'})" for b in need[:4]]
        here = c.get("only_here") or []
        lines.append(f"Games only on this handheld: {len(here)}" + (" - upload them from Device" if here else " - all backed up"))
        lines += [f"  · {g['system']}: {game_title(g['name'])}" for g in here[:4]]
        sp = c.get("space") or []
        lines.append(f"Not played in 90 days and safe on the Homelab: {len(sp)}" + (f" ({size_text(sum(g['size'] for g in sp))}) - Free up space" if sp else ""))
        self.modal = {"kind": "info", "title": "This handheld", "lines": lines}

    def select_system(self, i: int) -> None:
        if not self.systems:
            return
        self.system_i = i % len(self.systems)
        self.focus, self.scroll = 0, 0
        sid = self.systems[self.system_i]["id"]
        if sid not in self.games:
            self.worker.fetch("games:" + sid, lambda: self._games(sid))

    def open_slot(self, slot: str) -> None:
        self.modal = {"kind": "versions", "slot": slot, "i": 0}
        self.worker.fetch("versions:" + slot, lambda: client.call(
            self.state, self._base(), "GET", f"/v1/retro/saves/history?slot={client._q(slot)}")["versions"])

    def act_saves(self, a: str) -> None:
        n = len(self.slots)
        if a == "down":
            self.focus = min(n - 1, self.focus + 1)
        elif a == "up":
            self.focus = max(0, self.focus - 1)
        elif a == "a" and n:
            self.open_slot(self.slots[self.focus][0])
        elif a == "b":
            self._tab(0)

    # the quick panel's settings that matter while playing; it takes them over within a few seconds
    PANEL_ROWS = (("fps", "Frame limit", 10, tuple(str(n) for n in range(10, 61, 5))), ("lock", "Use the frame limit", 0, ("Off", "On")),
                  ("auto", "Auto power", 0, ("Off", "On")), ("tdp", "Power limit", 0, ("Off", "On")),
                  ("cpu", "Processor limit", 3, ("Low", "Mid", "High", "Full")),
                  ("hud", "Numbers over games", 0, ("Off", "Frame rate", "More", "All")),
                  ("wifiidle", "Wi-Fi off when not used", 1, ("Off", "On")),
                  ("btidle", "Bluetooth off when not used", 1, ("Off", "On")),
                  ("same", "Same look here and there", 1, ("Off", "On")))

    def panel_menu(self, at: int = 0) -> None:
        now = client.panel_conf()
        items: list[tuple[str, Callable[[], Any]]] = []
        for i, (key, label, none, names) in enumerate(self.PANEL_ROWS):
            has = now.get(key, now.get("auto", "") if key == "lock" else "")  # auto power brings the limit with it
            if key == "fps":    # kept as the number itself
                n = names.index(has) if has in names else none
            else:
                n = int(has) if has.isdigit() and int(has) < len(names) else none
            to = (n + 1) % len(names)

            def change(key: str = key, value: Any = names[to] if key == "fps" else to, i: int = i) -> None:
                if not client.panel_put(**{key: value}):
                    self.say("The quick panel's settings could not be saved")
                self.panel_menu(i)
            items.append((f"{label}: {names[n]}", change))
        self.menu("Quick panel (Start + X)", [*items, ("Remove the quick panel…", lambda: self.act_device("a", remove=True))])
        self.modal["i"] = at

    def act_device(self, a: str, remove: bool = False) -> None:
        rows = self.device_rows()
        if a == "down":
            self.focus = min(len(rows) - 1, self.focus + 1)
        elif a == "up":
            self.focus = max(0, self.focus - 1)
        elif a == "b":
            self._tab(0)
        elif a == "a":
            key = rows[self.focus][0]
            if self.act_device_more(key):
                return
            if key == "buttons":
                names = list(BUTTON_LAYOUTS)
                cur = self.state.data.get("buttons", "standard")
                self.modal = {"kind": "pick", "title": "Button layout (Select always goes back)",
                              "items": [BUTTON_LAYOUTS[n][2] for n in names], "i": names.index(cur) if cur in names else 0,
                              "on_pick": lambda label: self.set_buttons(names[[BUTTON_LAYOUTS[n][2] for n in names].index(label)])}
            elif key == "auto":
                self.set_auto_sync(not self.status.get("auto_sync"))
            elif key == "startup":
                self.open_startup()
            elif key == "homeapp":
                there = client.homeapp_state() == "installed"
                self.modal = {"kind": "confirm", "title": "Back to the console's own menu?" if there else "Install Homelab Home?",
                              "text": "Homelab Home is taken away, its settings stay. The menu restarts once." if there else
                                      "A new menu with your games, their saves and videos. The console's own menu stays "
                                      "and you can go back any time. The menu restarts once.",
                              "yes": "Remove" if there else "Install",
                              "on_yes": lambda: self.worker.job("Removing Homelab Home" if there else "Installing Homelab Home",
                                                                ["homeapp", "remove" if there else "install"], "close")}
            elif key == "panel":
                there = client.quickpanel_state() == "installed"
                if there and not remove:
                    self.panel_menu()
                    return
                self.modal = {"kind": "confirm", "title": "Remove the quick panel?" if there else "Install the quick panel?",
                              "text": "Its settings stay. The console's menu restarts once."
                                      if there else
                                      "Start + X then opens brightness, sound, Wi-Fi, Bluetooth, shaders and more over the menu "
                                      "or any game. The console's menu restarts once.",
                              "yes": "Remove" if there else "Install",
                              "on_yes": lambda: self.worker.job("Removing the quick panel" if there else "Installing the quick panel",
                                                                ["quickpanel", "remove" if there else "install"], "close")}
            elif key == "backup":
                self.worker.job("Backing up settings", ["backup"])
            elif key == "restore":
                self.modal = {"kind": "confirm", "title": "Restore all settings?",
                              "text": "RetroArch, hotkeys, core options, remaps and EmulationStation settings come back "
                                      "from the newest backup. The current files go into an undo archive first.",
                              "yes": "Restore",
                              "on_yes": lambda: self.worker.job("Restoring settings", ["restore-backup"], "close")}
            elif key == "upload":
                self.modal = {"kind": "pick", "title": "Upload which system?", "items": self.local_systems(), "i": 0,
                              "on_pick": lambda s: self.worker.job(f"Uploading {s}", ["upload-roms", "--system", s], "close")}
            elif key == "bios":
                bios = next((str(p) for p in (Path("/roms/bios"), Path("/roms2/bios"), Path.home() / "bios") if p.is_dir()), "")
                if bios:
                    self.worker.job("Uploading BIOS", ["upload-bios", "--dir", bios])
                else:
                    self.say("No BIOS folder found")
            elif key == "stream":
                self.worker.job("PC streaming", ["streaming"])
            elif key == "update":
                self.worker.job("Updating Homelab Retro", ["update"], "restart")
            elif key == "pair":
                self.modal = {"kind": "confirm", "title": "Pair again?",
                              "text": "This handheld forgets its Homelab key and asks for a new 8-digit code. "
                                      "Saves and games stay.", "yes": "Pair again", "on_yes": self.unpair}
            elif key == "checkup":
                self.say("Checking…")
                self.worker.fetch("checkup", self._checkup)
            elif key == "art":
                self.worker.job("Adding box art", ["gamelist-art"])
            elif key == "ports":
                def pick_ports() -> tuple[str, list[tuple[str, Callable[[], Any]]]]:
                    out = subprocess.run([PY, str(CLIENT_PATH), "portmaster", "--list"], cwd=HERE, capture_output=True,
                                         text=True, timeout=120)
                    ports = json.loads(out.stdout or "[]")
                    return ("Copy which port?", [(f"{p['name']} · {size_text(p['size'])}" +
                                                  (" · here" if p["here"] == p["files"] else ""),
                                                  lambda n=p["name"]: self.worker.job(f"Copying {n}", ["portmaster", "--only", n]))
                                                 for p in ports])
                self.menu("PortMaster ports", [("Copy all ports", lambda: self.worker.job("Copying ports", ["portmaster"])),
                                               ("Pick one port…", lambda: (self.say("Asking the Homelab…"),
                                                                          self.worker.fetch("menu", pick_ports)))])
            elif key == "textsize":
                def use(v: str) -> None:
                    self.change_look(text_size=v)
                self.menu("Text size", [("Normal", lambda: use("normal")), ("Large", lambda: use("large")),
                                        ("Larger", lambda: use("larger"))])
            elif key == "setup":
                self.setup_checklist()
            elif key == "space":
                sp = (self.checkup or {}).get("space")
                if sp is None:
                    self.space_next = True
                    self.say("Checking which games could go…")
                    self.worker.fetch("checkup", self._checkup)
                elif not sp:
                    self.say("Nothing to free: every game was played lately or isn't on the Homelab")
                else:
                    items = [f"{g['system']}/{g['name']}" for g in sp]
                    self.modal = {"kind": "pick", "title": "Remove which copy? (the Homelab keeps it)", "i": 0,
                                  "items": [f"{game_title(i.split('/', 1)[1])} · {size_text(g['size'])}" for i, g in zip(items, sp)],
                                  "on_pick": lambda label: self._remove_pick(label, items, sp)}
            elif key == "cheevos":
                self.modal = {"kind": "info", "title": "RetroAchievements", "lines": [
                    f"Now: {self.cheevos_state()}",
                    "Sign in once inside RetroArch:",
                    "  Menu › Settings › Achievements › turn on, then",
                    "  enter your RetroAchievements name and password.",
                    "RetroArch keeps only a sign-in token, never the password.",
                    "That token is in the settings backup, so a restore",
                    "or a second handheld (Restore all settings) is signed in too."]}
            elif key == "about":
                st = self.state.data
                self.modal = {"kind": "info", "title": "About this handheld", "lines": [
                    f"Name: {st.get('device_name')}", f"ID: {st.get('device_id')}",
                    f"Games: {client.rom_root(self.state)}", f"Saves: {st.get('save_root') or HERE}",
                    f"Server: {self.status.get('server') or 'not reachable'}",
                    f"Free space: {int(self.status.get('free') or 0) / 1e9:.1f} GB"]}

    # ------------------------------------------------------------------ 2026-12-17: owner picks, round 2
    def menu(self, title: str, items: list[tuple[str, Callable[[], Any]]]) -> None:
        """A list of choices; each runs its action. Built on the "pick" sheet."""
        labels = [lbl for lbl, _ in items]
        acts = dict(items)
        def pick(lbl: str) -> None:
            self.modal = None     # the choice closes the sheet; an action that opens another sheet sets its own
            acts[lbl]()
        self.modal = {"kind": "pick", "title": title, "items": labels, "i": 0, "on_pick": pick}

    def setting(self, key: str, value: str, label: str = "") -> None:
        self.worker.job(label or "Saving", ["set", key, value], "close")

    def sync_summary(self) -> str:
        d = self.state.data
        bits = ["all systems" if not d.get("sync_systems") else f"{len(d['sync_systems'])} systems"]
        if d.get("sync_states") is False:
            bits.append("no states")
        if d.get("conflict_rule") == "newest":
            bits.append("newest wins")
        if d.get("sync_net") == "home":
            bits.append("home only")
        return " · ".join(bits)

    def screenshots(self) -> list[Path]:
        try:
            return sorted((f for d in client.SHOT_DIRS if d.is_dir() for f in d.glob("*.png")),
                          key=lambda f: -f.stat().st_mtime)
        except OSError:
            return []

    def info_later(self, title: str, fn: Callable[[], list[str]]) -> None:
        self.say("Checking…")
        self.worker.fetch("info", lambda: (title, fn()))

    # 2026-12-18 (owner: "a way to connect to the internet through the Homelab Retro app instead of the built-in Wi-Fi
    # app, as it isn't that good"): networks in range, strongest first; a password is typed on the on-screen keyboard
    # and goes to the client on stdin (never on a command line, never saved by this app - NetworkManager keeps it).
    def wifi_networks(self) -> None:
        def scan() -> tuple[str, list[tuple[str, Callable[[], Any]]]]:
            nets = client.wifi_scan()
            items: list[tuple[str, Callable[[], Any]]] = []
            for n in nets:
                tag = "connected" if n["connected"] else ("saved" if n["saved"] else ("open" if not n["secure"] else ""))
                label = f"{n['ssid']} · {n['signal']} % · {n['band']}" + (f" · {tag}" if tag else "")
                items.append((label, lambda n=n: self.wifi_pick(n)))
            if not items:
                items = [("No networks found - try again", self.wifi_networks)]
            return ("Wi-Fi networks (strongest first)", items + [("Scan again", self.wifi_networks)])
        self.say("Looking for networks…")
        self.worker.fetch("menu", scan)

    def wifi_connect(self, ssid: str, password: str = "") -> None:
        self.worker.job(f"Connecting to {ssid}", ["wifi", "connect", ssid], "close", stdin=password + "\n" if password else "")

    def wifi_pick(self, n: dict[str, Any]) -> None:
        ssid = n["ssid"]
        ask = lambda: self.keyboard(f"Password for {ssid}", lambda pw: self.wifi_connect(ssid, pw), secret=True)  # noqa: E731
        forget = ("Forget this network", lambda: self.worker.job(f"Forgetting {ssid}", ["wifi", "forget", ssid], "close"))
        if n["connected"]:
            self.menu(ssid, [("Reconnect", lambda: self.wifi_connect(ssid)), ("Type the password again", ask), forget])
        elif n["saved"]:
            self.menu(ssid, [("Connect", lambda: self.wifi_connect(ssid)), ("Connect with a new password", ask), forget])
        elif not n["secure"]:
            self.wifi_connect(ssid)
        else:
            ask()

    # ---- on-screen keyboard (D-pad + A types, B deletes, X caps, Y shows/hides, Start done)
    KEY_ROWS = [list("1234567890"), list("qwertyuiop"), list("asdfghjkl@"), list("zxcvbnm-_."),
                list("!#$%&*+=?/"), ["Caps", "Space", "Del", "Show", "Done"]]

    def keyboard(self, title: str, on_done: Callable[[str], Any], secret: bool = False) -> None:
        self.modal = {"kind": "keys", "title": title, "text": "", "r": 1, "c": 0, "caps": False,
                      "secret": secret, "show": False, "on_done": on_done}

    def act_keys(self, a: str) -> None:
        m = self.modal
        assert m is not None
        rows = self.KEY_ROWS
        if a in ("up", "down"):
            m["r"] = (m["r"] + (1 if a == "down" else -1)) % len(rows)
            m["c"] = min(m["c"], len(rows[m["r"]]) - 1)
        elif a in ("left", "right"):
            m["c"] = (m["c"] + (1 if a == "right" else -1)) % len(rows[m["r"]])
        elif a == "b":
            if m["text"]:
                m["text"] = m["text"][:-1]
            else:
                self.modal = None
        elif a == "x":
            m["caps"] = not m["caps"]
        elif a == "y":
            m["show"] = not m["show"]
        elif a in ("l1", "r1"):      # quick jump to Done / back to letters
            m["r"], m["c"] = (len(rows) - 1, 4) if a == "r1" else (1, 0)
        elif a == "start":
            self.keys_done()
        elif a == "a":
            k = rows[m["r"]][m["c"]]
            if k == "Caps":
                m["caps"] = not m["caps"]
            elif k == "Space":
                m["text"] += " "
            elif k == "Del":
                m["text"] = m["text"][:-1]
            elif k == "Show":
                m["show"] = not m["show"]
            elif k == "Done":
                self.keys_done()
            elif len(m["text"]) < 63:
                m["text"] += k.upper() if m["caps"] else k

    def keys_done(self) -> None:
        m = self.modal
        assert m is not None
        text = m["text"]
        if m.get("secret") and len(text) < 8:
            self.say("Wi-Fi passwords are at least 8 characters")
            return
        self.modal = None
        m["on_done"](text)

    def draw_keys(self, r: Any, x: int, y: int) -> None:
        m = self.modal
        assert m is not None
        self.text(self.screen, m["title"], (x, y), 17, TEXT, True, r.w - self.s(40))
        box = pygame.Rect(x, y + self.s(30), r.w - self.s(40), self.s(36))
        self.card(box, SURF2, 240, 10)
        shown = m["text"] if (m["show"] or not m.get("secret")) else "*" * len(m["text"])
        self.text(self.screen, (shown or " ") + "|", (box.x + self.s(12), box.centery), 16, TEXT,
                  maxw=box.w - self.s(24), anchor="midleft")
        top = box.bottom + self.s(10)
        gap = self.s(5)
        kh = max(self.s(22), (r.bottom - self.s(34) - top) // len(self.KEY_ROWS) - gap)
        for ri, row in enumerate(self.KEY_ROWS):
            kw = (box.w - gap * (len(row) - 1)) // len(row)
            for ci, k in enumerate(row):
                kr = pygame.Rect(x + ci * (kw + gap), top + ri * (kh + gap), kw, kh)
                on = ri == m["r"] and ci == m["c"]
                lit = (k == "Caps" and m["caps"]) or (k == "Show" and m["show"])
                self.card(kr, (70, 36, 26) if lit else SURF2, 235, 8, focused=on)
                label = k.upper() if (m["caps"] and len(k) == 1) else k
                self.text(self.screen, label, kr.center, 14 if len(k) == 1 else 12, TEXT, anchor="center")
        self.text(self.screen, "A type · B delete · X caps · Y show · R1 go to Done · Start done",
                  (x, r.bottom - self.s(26)), 12, MUTE)

    # 2026-12-18 (N20): everything a new handheld needs, in order, each step one press away
    def setup_checklist(self) -> None:
        st, dv, d = self.status, self.dev, self.state.data
        bios_missing = len(((self.checkup or {}).get("bios_missing")) or []) if self.checkup else None
        steps: list[tuple[bool | None, str, Callable[[], Any]]] = [
            (bool((dv.get("wifi") or {}).get("ssid")), "Wi-Fi connected", self.wifi_networks),
            (bool(d.get("token")), "Paired with the Homelab", lambda: self.say("Already paired")),
            (bool(d.get("last_restore")), "Settings from your other handheld",
             lambda: self.worker.job("Restoring settings", ["restore-backup"], "close")),
            (bool(st.get("auto_sync")), "Auto sync on", lambda: self.set_auto_sync(True)),
            (bool(st.get("last_sync")), "First sync (saves + BIOS)", lambda: self.worker.job("Syncing", ["sync"])),
            (None if bios_missing is None else bios_missing == 0, "BIOS files complete",
             lambda: (self.say("Checking…"), self.worker.fetch("checkup", self._checkup))),
            (None, "Box art in the game menus", lambda: self.worker.job("Adding box art", ["gamelist-art"])),
            (None, "PortMaster ports", lambda: self.worker.job("Copying ports", ["portmaster"])),
            (bool(dv.get("bt_devices")), "Bluetooth controller or headphones", lambda: self.act_device_more("bt")),
        ]
        mark = {True: "[done]", False: "[todo]", None: "[ - ]"}
        self.menu("Set-up checklist (A runs a step)", [(f"{mark[ok]} {label}", fn) for ok, label, fn in steps])

    def act_device_more(self, key: str) -> bool:
        d = self.state.data
        dv = self.dev
        if key == "wifi":
            def details() -> list[str]:
                w = client.wifi_info()
                return [f"Network: {w.get('ssid') or '-'}", f"Signal: {w.get('signal', '-')} % · {w.get('dbm', '-')} dBm",
                        f"Channel {w.get('channel', '-')} · {w.get('bitrate', '-')}", f"Sleep between data: {w.get('powersave', '-')} · strength {w.get('txpower', '-')}",
                        f"Node: {w.get('bssid') or '-'}" + (" (locked)" if d.get("wifi_node") else ""),
                        "Weak? Full strength, no sleep, or lock to the nearest node."]

            def speed() -> list[str]:
                r = client.speedtest(self.state, self._base())
                return [f"Down: {r.get('down_mbps', '-')} Mbit/s", f"Up: {r.get('up_mbps', '-')} Mbit/s",
                        f"Ping: {r.get('ms', '-')} ms", f"Via: {r.get('via') or self._base()}"]

            def nodes() -> tuple[str, list[tuple[str, Callable[[], Any]]]]:
                w = client.wifi_info()
                ns = client.wifi_nodes(w.get("ssid") or "")
                items = [(f"{n.get('signal', '?')} % · ch {n.get('channel', '?')} · {n.get('bssid')}",
                          lambda b=n.get("bssid"): self.setting("node", b, "Locking to that node")) for n in ns if n.get("bssid")]
                return ("Stick to which node? (strongest first)", items + [("Unlock (roam freely)", lambda: self.setting("node", "off", "Unlocking"))])
            def power() -> None:
                """Strength and sleep. The same settings as in the quick panel, where that is installed."""
                now = client.wifi_settings(client.State())
                ps = now["sleep"] == "1" if now["sleep"] is not None else (dv.get("wifi") or {}).get("powersave") == "on"
                names = client.WIFI_STRENGTH
                to = names[(names.index(now["strength"]) + 1) % len(names)]
                items = [(f"Strength: {now['strength'].capitalize()}", lambda: self.setting("wifi-strength", to, f"Wi-Fi strength: {to}")),
                         (f"Sleep between data: {'On' if ps else 'Off'}",
                          lambda: self.setting("wifi-powersave", "off" if ps else "on", "Wi-Fi sleep"))]
                if now["panel"]:
                    items.append((f"Off while you play: {'On' if now['game'] else 'Off'}",
                                  lambda: self.setting("wifi-game", "off" if now["game"] else "on", "Wi-Fi off while you play")))
                self.menu("Wi-Fi power (A changes)", items)
            self.menu("Wi-Fi", [("Connect to a network…", self.wifi_networks),
                                ("Power: strength and sleep…", power),
                                ("Details", lambda: self.info_later("Wi-Fi", details)),
                                ("Speed test to the Homelab", lambda: self.info_later("Speed test", speed)),
                                ("Stick to the nearest node…", lambda: (self.say("Looking for nodes…"),
                                                                       self.worker.fetch("menu", nodes)))])
        elif key == "power":
            self.menu("Power & screen", [
                *[(f"Brightness {v} %", lambda v=v: self.setting("brightness", str(v), "Brightness")) for v in (20, 40, 60, 80, 100)],
                *[(f"Volume {v} %", lambda v=v: self.setting("volume", str(v), "Volume")) for v in (0, 30, 60, 90)],
                *[(f"Sleep timer {m} min", lambda m=m: self.setting("sleep", str(m), "Sleep timer")) for m in (15, 30, 60, 90)],
                ("Sleep timer off", lambda: self.setting("sleep", "off", "Sleep timer"))])
        elif key == "profile":
            def pick(name: str, label: str) -> None:
                self.modal = {"kind": "confirm", "title": f"{label}?",
                              "text": {"saver": "Slower CPU, longer battery. Fine for 8- and 16-bit games.",
                                       "balanced": "The firmware's normal setting.",
                                       "performance": "Full CPU speed for PS1/N64/PSP. Uses more battery and runs warmer."}[name],
                              "yes": "Use it", "on_yes": lambda: self.setting("profile", name, label)}
            self.menu("Performance", [("Battery saver", lambda: pick("saver", "Battery saver")),
                                      ("Balanced", lambda: pick("balanced", "Balanced")),
                                      ("Fast", lambda: pick("performance", "Fast"))])
        elif key == "bt":
            def scan() -> tuple[str, list[tuple[str, Callable[[], Any]]]]:
                out = subprocess.run([PY, str(CLIENT_PATH), "bt", "scan"], cwd=HERE, capture_output=True, text=True, timeout=40).stdout
                found = json.loads(out.strip().splitlines()[-1] if out.strip() else "[]")
                return ("Pair which one? (put the controller in pairing mode)",
                        [(f"{f['name']} · {f['mac']}", lambda m=f["mac"]: self.worker.job("Pairing", ["bt", "pair", m], "close"))
                         for f in found] or [("Nothing found - try again", lambda: setattr(self, "modal", None))])

            def paired() -> tuple[str, list[tuple[str, Callable[[], Any]]]]:
                items: list[tuple[str, Callable[[], Any]]] = []
                for dvc in client.bt_devices():
                    m = dvc["mac"]
                    state = "connected" if dvc.get("connected") else "paired"
                    items.append((f"{dvc['name']} · {state}", lambda m=m, n=dvc["name"], c=dvc.get("connected"): self.menu(n, [
                        ("Disconnect" if c else "Connect", lambda: self.worker.job("Bluetooth", ["bt", "disconnect" if c else "connect", m], "close")),
                        ("Forget", lambda: self.worker.job("Bluetooth", ["bt", "remove", m], "close"))])))
                return ("Your controllers", items or [("None paired yet", lambda: setattr(self, "modal", None))])
            self.menu("Bluetooth controllers", [
                ("Scan and pair a controller", lambda: (self.say("Scanning 12 s…"), self.worker.fetch("menu", scan))),
                ("Paired controllers", lambda: self.worker.fetch("menu", paired)),
                ("Turn Bluetooth " + ("off" if dv.get("bt_on") else "on"),
                 lambda: self.worker.job("Bluetooth", ["bt", "off" if dv.get("bt_on") else "on"], "close"))])
        elif key == "quick":
            self.setting("quick-menu", "off" if d.get("quick_menu") else "on", "Quick menu")
        elif key == "control":
            if d.get("phone_control"):
                self.setting("phone-control", "off", "Control from the phone")
            else:
                self.modal = {"kind": "confirm", "title": "Control from the phone?",
                              "text": "The manager's phone can then open a terminal on this handheld, at home or away. "
                                      "It keeps a line to your Homelab open, which uses a little battery.",
                              "yes": "Turn on", "on_yes": lambda: self.setting("phone-control", "on", "Control from the phone")}
        elif key == "controls":
            self.menu("Controls", [
                ("Hotkey guide", lambda: self.info_later("Hotkeys (hold Select or the hotkey button)", client.hotkey_guide)),
                ("Quick menu buttons", lambda: setattr(self, "modal", {"kind": "info", "title": "Quick menu", "lines": [
                    "In a game, hold Select for 2 seconds:", "  Up: save state and sync now", "  Down: sleep timer 30 min on/off",
                    "  Left / Right: brightness", "  L1 / R1: volume", "Turn it on in Device › Quick menu."]})),
                *[(f"Stick dead zone {v} %", lambda v=v: self.setting("deadzone", str(v), "Dead zone")) for v in (0, 5, 10, 15, 20)]])
        elif key == "syncopts":
            systems = self.local_systems()
            chosen = set(d.get("sync_systems") or [])

            def pick_systems() -> None:
                items = [("All systems", lambda: self.setting("systems", "all", "Sync choices"))]
                for sname in systems:
                    on = not chosen or sname in chosen
                    new = (chosen or set(systems)) ^ {sname}
                    items.append((f"{'☑' if on else '☐'} {sname}", lambda n=new: self.setting("systems", ",".join(sorted(n)) or "all", "Sync choices")))
                self.menu("Which systems sync saves?", items)
            self.menu("Sync choices", [
                ("Systems…", pick_systems),
                ("Save states: " + ("off → turn on" if d.get("sync_states") is False else "on → turn off"),
                 lambda: self.setting("sync-states", "on" if d.get("sync_states") is False else "off", "Sync choices")),
                ("Two saves differ: " + ("newest wins → ask me" if d.get("conflict_rule") == "newest" else "ask me → newest wins"),
                 lambda: self.setting("conflict", "ask" if d.get("conflict_rule") == "newest" else "newest", "Sync choices")),
                ("Network: " + ("home Wi-Fi only → anywhere" if d.get("sync_net") == "home" else "anywhere → home Wi-Fi only"),
                 lambda: self.setting("net", "any" if d.get("sync_net") == "home" else "home", "Sync choices"))])
        elif key == "theme":
            def use(name: str) -> None:
                self.change_look(theme=name)
                self.modal = None
                self.say(f"Theme: {THEMES[name][0]}")
            self.menu("Theme (from the phone app)", [(label, lambda n=n: use(n)) for n, (label, _) in THEMES.items()])
        elif key == "accent":
            self.menu("Highlight colour", [(name, lambda n=n: self.change_look(accent=str(n))) for n, (name, _) in enumerate(ACCENTS)])
        elif key == "shots":
            shots = self.screenshots()
            if not shots:
                self.say("No screenshots yet - take one with the RetroArch screenshot hotkey")
                return True

            def one(f: Path) -> None:
                self.menu(f.name, [
                    ("View", lambda: setattr(self, "modal", {"kind": "image", "title": f.name, "path": str(f)})),
                    ("Send to the phone now", lambda: self.worker.job("Sending", ["sync"], "close")),
                    ("Delete", lambda: setattr(self, "modal", {"kind": "confirm", "title": "Delete this screenshot?",
                                                               "text": "It goes from this handheld. A copy already sent to the Homelab stays there.",
                                                               "yes": "Delete", "on_yes": lambda: (f.unlink(missing_ok=True),
                                                                                                   setattr(self, "modal", None),
                                                                                                   self.say("Deleted"))}))])
            self.menu(f"Screenshots ({len(shots)})", [(f"{time.strftime('%d %b %H:%M', time.localtime(f.stat().st_mtime))} · {f.stem[:40]}",
                                                       lambda f=f: one(f)) for f in shots[:60]])
        elif key == "health":
            def lines() -> list[str]:
                i = client.device_info(self.state, True)
                self.dev = i
                out = [f"Battery: {i.get('battery', '-')} %" + (f" · holds {int(i['wear'] * 100)} % of new" if i.get("wear") else ""),
                       f"Temperature: {i.get('temp_c', '-')} °C · CPU: {i.get('governor', '-')}",
                       f"SD card errors since boot: {i.get('sd_errors', 0)}",
                       f"Free space: {int(i.get('free') or 0) / 1e9:.1f} GB · up {i.get('uptime_h', 0)} h",
                       f"Saves waiting to go up: {i.get('unsent_saves', 0)}"]
                return out + ([("⚠ " + w) for w in i.get("warnings") or []] or ["No problems found."])
            self.info_later("Device health", lines)
        else:
            return False
        return True

    # ------------------------------------------------------------------ 2026-12-18: PC games tab
    PC_FILTERS = ("All", "Playable here", "From the Homelab")

    def pc_games(self) -> list[dict[str, Any]]:
        rows = self.pc or []
        steam = client.has_steam()

        def here(r: dict[str, Any]) -> bool:
            return bool(r.get("steam_here") or r.get("copied") or r.get("port_here"))
        if self.pc_filter == 1:
            rows = [r for r in rows if here(r)]
        elif self.pc_filter == 2:
            rows = [r for r in rows if not r.get("only_here")]
        if not steam:   # R36H: only what PortMaster can run is useful, but show the rest greyed (stream it)
            rows = sorted(rows, key=lambda r: (not r.get("port"), r.get("title", "").lower()))
        return sorted(rows, key=lambda r: (not here(r), not pc_on_homelab(r))) if self.pc_filter == 0 else rows

    def web_img(self, url: str) -> Any:
        if not url:
            return None
        if url in self.web_art:
            return self.web_art[url]
        self.web_art[url] = None

        def get() -> bytes | None:
            ART_CACHE.mkdir(parents=True, exist_ok=True)
            f = ART_CACHE / ("web-" + hashlib.sha1(url.encode()).hexdigest()[:16] + ".jpg")
            if f.exists():
                return f.read_bytes()
            req = urllib.request.Request(url, headers={"User-Agent": "HomelabRetro"})
            with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - Steam's public pictures
                data = r.read(4 << 20)
            f.write_bytes(data)
            return data
        self.worker.fetch("web:" + url, get)
        return None

    def act_pc(self, a: str) -> None:
        games = self.pc_games()
        cols = 3
        if a == "x":
            self.pc_filter = (self.pc_filter + 1) % len(self.PC_FILTERS)
            self.focus = self.scroll = 0
            return
        if a == "y":
            self.pc = None
            self.worker.fetch("pc", lambda: client.pc_list(self.state))
            self.say("Refreshing…")
            return
        if a == "b":
            self._tab(0)
            return
        if not games:
            return
        if a == "left":
            self.focus = max(0, self.focus - 1)
        elif a == "right":
            self.focus = min(len(games) - 1, self.focus + 1)
        elif a == "down":
            self.focus = min(len(games) - 1, self.focus + cols)
        elif a == "up":
            self.focus = max(0, self.focus - cols)
        elif a == "a":
            self.pc_menu(games[self.focus])

    def pc_menu(self, g: dict[str, Any]) -> None:
        title = g.get("title") or "?"
        aid = str(g.get("appid") or "")
        folder = g.get("folder") or ""
        gb = f"{int(g.get('size') or 0) / 1e9:.1f} GB" if g.get("size") else ""
        items: list[tuple[str, Callable[[], Any]]] = []

        def refresh_after(label: str, args: list[str]) -> Callable[[], Any]:
            return lambda: (self.worker.job(label, args, "close"), setattr(self, "pc", None))
        if client.has_steam():
            if g.get("steam_here"):
                items.append(("Play", lambda: (self.worker.job("Starting in Steam", ["pc", "play", aid], "close"))))
            elif aid and aid != "0":
                items.append(("Install with Steam (from your library)", refresh_after("Opening Steam", ["pc", "install", aid])))
                items.append(("Steam store page", refresh_after("Opening Steam", ["pc", "store", aid])))
            if folder and g.get("copied"):
                items.append(("Unpack (if needed) + add to Steam", refresh_after(f"Adding {title} to Steam", ["pc", "add", folder])))
            if folder and pc_on_homelab(g) and not g.get("only_here"):
                items.append((("✓ Copied - copy again / update" if g.get("copied") else f"Copy from the Homelab {gb} + add to Steam"),
                              lambda: setattr(self, "modal", {
                                  "kind": "confirm", "title": f"Copy {title}?",
                                  "text": f"{gb} from the Homelab to this handheld's card (home Wi-Fi), then it's unpacked and added "
                                          "to Steam as a non-Steam game, with Proton set for a Windows game.",
                                  "yes": "Copy", "on_yes": refresh_after(f"Copying {title}", ["pc", "get", folder])})))
        else:
            if g.get("port_here"):
                items.append(("✓ In Ports - play it from EmulationStation › Ports", lambda: setattr(self, "modal", None)))
            if g.get("port") and g.get("staged"):
                items.append(("Copy the port now", refresh_after("Copying PortMaster ports", ["portmaster"])))
            elif g.get("port") and folder:
                job = (g.get("job") or {}).get("state")
                items.append(("Preparing on the Homelab…" if job == "working" else "Prepare the port on the Homelab",
                              refresh_after("Asking the Homelab", ["pc", "port", folder])))
            on = self.state.data.get("auto_ports") is not False
            items.append((f"New ports copy by themselves on sync: {'on → turn off' if on else 'off → turn on'}",
                          lambda: self.setting("auto-ports", "off" if on else "on", "Saving")))
        if not items:
            why = (pc_wait_text(g).capitalize() + "." if not pc_on_homelab(g) else
                   "PortMaster has no port of this game, so it can't run on this handheld. Stream it from the PC with "
                   "Device › Stream from the PC." if not client.has_steam() else "Nothing to do for this one yet.")
            self.modal = {"kind": "info", "title": title, "lines": self.wrap(why, self.w - self.s(140), 15)}
            return
        self.menu(title, items)

    def draw_pc(self) -> None:
        top = self.s(52)
        x = self.s(16)
        for i, label in enumerate(self.PC_FILTERS):
            f = self.font(13, i == self.pc_filter)
            w = f.size(label)[0] + self.s(22)
            r = pygame.Rect(x, top, w, self.s(28))
            if i == self.pc_filter:
                pygame.draw.rect(self.screen, ACC, r, width=1, border_radius=self.s(10))
            self.text(self.screen, label, r.center, 13, ACC if i == self.pc_filter else MUTE, i == self.pc_filter, anchor="center")
            self.hit.append((r, lambda i=i: (setattr(self, "pc_filter", i), setattr(self, "focus", 0), setattr(self, "scroll", 0))))
            x += w + self.s(6)
        where = "Steam" if client.has_steam() else "PortMaster"
        self.text(self.screen, f"X filter · Y refresh · {where}", (self.w - self.s(16), top + self.s(14)), 12, MUTE, anchor="midright")
        games = self.pc_games()
        y0 = top + self.s(40)
        if self.pc is None:
            self.text(self.screen, "Loading PC games…", (self.s(18), y0), 14, MUTE)
            return
        if not games:
            self.card((self.s(16), y0, self.w - self.s(32), self.s(70)))
            self.text(self.screen, "Nothing here. Add PC games on the phone (Watch › PC games).", (self.s(32), y0 + self.s(26)), 14, MUTE)
            return
        cols, gap = 3, self.s(10)
        cw = (self.w - self.s(32) - gap * (cols - 1)) // cols
        art_h = int(cw * 215 / 460)
        ch = art_h + self.s(52)
        rows_visible = max(1, (self.h - y0 - self.s(10)) // (ch + gap))
        row = self.focus // cols
        self.scroll = min(max(self.scroll, row - rows_visible + 1), row)
        for i, g in enumerate(games[self.scroll * cols:(self.scroll + rows_visible) * cols], self.scroll * cols):
            cx = self.s(16) + (i % cols) * (cw + gap)
            cy = y0 + (i // cols - self.scroll) * (ch + gap)
            cr = pygame.Rect(cx, cy, cw, ch)
            self.card(cr, focused=i == self.focus, radius=14)
            ar = pygame.Rect(cx + self.s(5), cy + self.s(5), cw - self.s(10), art_h - self.s(4))
            pygame.draw.rect(self.screen, SURF2, ar, border_radius=self.s(10))
            img = self.web_img(g.get("header") or "")
            if img:
                pic = pygame.transform.smoothscale(img, ar.size)
                self.screen.blit(pic, ar)
            else:
                self.text(self.screen, (g.get("title") or "?")[:18], ar.center, 13, MUTE, anchor="center", maxw=ar.w - self.s(10))
            self.text(self.screen, g.get("title") or "", (cx + self.s(9), ar.bottom + self.s(6)), 13, TEXT, True, cw - self.s(18))
            if g.get("steam_here"):
                tag, col = "Play · in Steam here", GOOD
            elif g.get("port_here"):
                tag, col = "✓ in Ports", GOOD
            elif g.get("copied"):
                tag, col = "✓ copied", GOOD
            elif not pc_on_homelab(g):
                tag, col = pc_wait_text(g), MUTE
            elif client.has_steam():
                tag, col = ("install with Steam" if g.get("appid") else "copy from the Homelab"), ACC2
            elif g.get("port"):
                tag, col = ("port ready - copy" if g.get("staged") else "PortMaster port"), ACC2
            else:
                tag, col = "no port - stream it", MUTE
            self.text(self.screen, tag, (cx + self.s(9), ar.bottom + self.s(26)), 12, col, maxw=cw - self.s(18))
            self.hit.append((cr, lambda i=i: (setattr(self, "focus", i), self.act_pc("a"))))

    def set_buttons(self, name: str) -> None:
        self.state.data["buttons"] = name
        self.state.save()
        self.modal = None
        self.say(f"Buttons: {BUTTON_LAYOUTS[name][0]} - press A to check")

    def cheevos_state(self) -> str:
        """RetroArch's own RetroAchievements sign-in (idea 17): read from retroarch.cfg, never stored by this app."""
        for d in client.retroarch_dirs():
            cfg = d / "retroarch.cfg"
            try:
                text = cfg.read_text(errors="replace")
            except OSError:
                continue
            on = 'cheevos_enable = "true"' in text
            user = next((ln.split("=", 1)[1].strip().strip('"') for ln in text.splitlines() if ln.startswith("cheevos_username")), "")
            return f"on · {user}" if on and user else "on" if on else "off"
        return "no RetroArch"

    def _remove_pick(self, label: str, items: list[str], sp: list[dict[str, Any]]) -> None:
        i = [f"{game_title(x.split('/', 1)[1])} · {size_text(g['size'])}" for x, g in zip(items, sp)].index(label)
        system, name = items[i].split("/", 1)
        self.checkup = None
        self.worker.job(f"Removing {game_title(name)}", ["remove", system, name], "close")

    def local_systems(self) -> list[str]:
        root = client.rom_root(self.state)
        skip = {"bios", "ports", "tools", "bgmusic", "videos", "themes", "homelab-retro", "screenshots", "backup"}
        if not root.is_dir():
            return []
        return sorted(d.name for d in root.iterdir() if d.is_dir() and d.name.lower() not in skip
                      and not d.name.startswith(".") and any(f.is_file() for f in d.iterdir()))

    def set_auto_sync(self, on: bool) -> None:
        out = subprocess.run(["crontab", "-l"], capture_output=True, text=True).stdout
        lines = [ln for ln in out.splitlines() if "retro-sync.sh" not in ln]
        if on:
            lines.append(f"*/20 * * * * {HERE}/retro-sync.sh >> {HERE}/retro-sync.log 2>&1")
        subprocess.run(["crontab", "-"], input="\n".join(lines) + "\n", text=True)
        self.status["auto_sync"] = on
        self.say(f"Auto sync {'on' if on else 'off'}")

    def unpair(self) -> None:
        self.state.data["token"] = ""
        self.state.save()
        self.modal = None
        self.pair_code = ""
        self.focus = 0
        self.worker.fetch("discover", client.discover)

    def act_modal(self, a: str) -> None:
        m = self.modal
        assert m is not None
        if m["kind"] == "keys":
            self.act_keys(a)
            return
        if a == "b":
            self.modal = None
            return
        if m["kind"] == "confirm":
            if a in ("left", "right", "up", "down"):
                m["no"] = not m.get("no", False)
            elif a == "a":
                if m.get("no"):
                    self.modal = None
                else:
                    m["on_yes"]()
        elif m["kind"] == "pick":
            if a == "down":
                m["i"] = min(len(m["items"]) - 1, m["i"] + 1)
            elif a == "up":
                m["i"] = max(0, m["i"] - 1)
            elif a == "a" and m["items"]:
                m["on_pick"](m["items"][m["i"]])
        elif m["kind"] == "versions":
            vs = self.versions.get(m["slot"], [])
            if a == "down":
                m["i"] = min(len(vs), m["i"] + 1)
            elif a == "up":
                m["i"] = max(0, m["i"] - 1)
            elif a == "a" and m["i"] > 0:
                v, slot = vs[m["i"] - 1], m["slot"]
                dest = Path(self.state.data.get("save_root") or HERE) / slot
                self.modal = {"kind": "confirm", "title": f"Use version {v}?",
                              "text": "This handheld's copy is replaced. It's kept beside it as .before-restore.",
                              "yes": "Use this save", "on_yes": lambda: self.restore(slot, v, dest)}
        elif m["kind"] == "startup":
            self.act_startup(m, a)
        elif m["kind"] in ("info", "image") and a == "a":
            self.modal = None

    # ---- startup picture: a sheet of tiles - the console's own, Random, then the phone's pictures
    def open_startup(self) -> None:
        d = self.state.data
        self.modal = {"kind": "startup", "i": 0, "rows": client.startup_pictures(), "thumbs": {}, "note": "Looking for new pictures…",
                      "mode": d.get("startup_mode") or "original", "pick": d.get("startup_pick"), "out": set(d.get("startup_out") or [])}
        self.worker.fetch("startup", lambda: client.startup_sync(client.State()))

    def startup_news(self, key: str, val: Any) -> None:
        self.state = client.State()
        m = self.modal
        if not m or m["kind"] != "startup":
            if key == "startup-done":
                self.say(str(val)[:80])
            return
        d = self.state.data
        m.update(rows=client.startup_pictures(), mode=d.get("startup_mode") or "original", pick=d.get("startup_pick"),
                 out=set(d.get("startup_out") or []))
        m["i"] = min(m["i"], len(m["rows"]) + 1)
        if key == "startup-done":
            m["busy"], m["note"] = False, str(val)[:80]
        elif not m.get("busy"):
            m["note"] = ("Can't reach the Homelab - these are the pictures already here" if isinstance(val, BaseException)
                         else "" if m["rows"] else "Add pictures in the phone app: Games › Handhelds › Startup pictures")

    def startup_do(self, m: dict[str, Any], *args: str) -> None:
        def run() -> str:
            p = subprocess.run([PY, str(CLIENT_PATH), "startup", *args], cwd=HERE, capture_output=True, text=True, timeout=120)
            return ((p.stdout + p.stderr).strip().splitlines() or ["It did not work"])[-1]
        m["busy"], m["note"] = True, "One moment…"
        self.worker.fetch("startup-done", run)

    def act_startup(self, m: dict[str, Any], a: str) -> None:
        n = len(m["rows"]) + 2
        step = {"left": -1, "right": 1, "up": -4, "down": 4}.get(a)
        if step:
            if not m.get("busy"):
                m["note"] = ""
            m["i"] = m["i"] + step if 0 <= m["i"] + step < n else (n - 1 if step == 4 and m["i"] // 4 < (n - 1) // 4 else m["i"])
        elif a == "a" and not m.get("busy"):
            if m["i"] == 0:
                self.startup_do(m, "original")
            elif m["i"] == 1:
                if not m["rows"]:
                    m["note"] = "Add pictures in the phone app first"
                elif m["mode"] == "random" and m["pick"] in {r["id"] for r in m["rows"]}:
                    self.startup_do(m, "use", m["pick"])      # off again: the last one stays
                else:
                    self.startup_do(m, "random")
            else:
                pid = m["rows"][m["i"] - 2]["id"]
                if m["mode"] != "random":
                    self.startup_do(m, "use", pid)
                elif pid not in m["out"] and len({r["id"] for r in m["rows"]} - m["out"]) == 1:
                    m["note"] = "Random needs at least one picture"
                else:
                    m["out"] ^= {pid}
                    self.state.data["startup_out"] = sorted(m["out"])
                    self.state.save()

    def draw_startup(self, m: dict[str, Any], r: Any, x: int, y: int) -> None:
        self.text(self.screen, "Startup picture", (x, y), 19, TEXT, True)
        gap, cols = self.s(10), 4
        tw = (r.w - self.s(40) - gap * (cols - 1)) // cols
        th, lh = tw * 3 // 4, self.s(24)
        top, step = y + self.s(38), th + lh + self.s(6)
        fit = max(1, (r.bottom - self.s(36) - top) // step)
        first = max(0, m["i"] // cols - fit + 1)
        rnd = m["mode"] == "random"
        for i in range(first * cols, min(len(m["rows"]) + 2, (first + fit) * cols)):
            q = pygame.Rect(x + (i % cols) * (tw + gap), top + (i // cols - first) * step, tw, th)
            row = m["rows"][i - 2] if i > 1 else None
            key, name = (row["id"], row["name"]) if row else (("original", "Original") if i == 0 else ("random", "Random"))
            if row or i == 0:
                if key not in m["thumbs"]:
                    try:
                        src = client.STARTUP_DIR / f"{key}.jpg" if row else (client.LOGO_FIRST if client.LOGO_FIRST.exists() else client.LOGO)
                        pic = pygame.image.load(str(src))
                        k = max(tw / pic.get_width(), th / pic.get_height())
                        flat = pygame.Surface(pic.get_size(), 0, 24)
                        flat.blit(pic, (0, 0))
                        pic = pygame.transform.smoothscale(flat, (max(tw, int(pic.get_width() * k + .5)), max(th, int(pic.get_height() * k + .5))))
                        m["thumbs"][key] = pic.subsurface(((pic.get_width() - tw) // 2, (pic.get_height() - th) // 2, tw, th)).copy()
                    except (pygame.error, OSError, ValueError):
                        m["thumbs"][key] = None
                if m["thumbs"][key]:
                    self.screen.blit(m["thumbs"][key], q)
                else:
                    pygame.draw.rect(self.screen, SURF2, q)
            else:
                pygame.draw.rect(self.screen, SURF2, q)
                self.text(self.screen, "On" if rnd else "Off", q.center, 18, ACC if rnd else MUTE, True, anchor="center")
            on = (m["mode"] == "original") if i == 0 else rnd if i == 1 else (key not in m["out"] if rnd else m["mode"] == "one" and key == m["pick"])
            if i == m["i"]:
                pygame.draw.rect(self.screen, TEXT, q.inflate(self.s(6), self.s(6)), self.s(3), border_radius=self.s(4))
            if on and i != 1:
                c = (q.right - self.s(14), q.y + self.s(14))
                pygame.draw.circle(self.screen, ACC, c, self.s(10))
                u = self.s(10) / 10
                pygame.draw.lines(self.screen, (255, 255, 255), False, [(c[0] - 4 * u, c[1]), (c[0] - u, c[1] + 4 * u), (c[0] + 5 * u, c[1] - 4 * u)],
                                  max(2, self.s(2)))
            self.text(self.screen, name, (q.x, q.bottom + self.s(5)), 12, TEXT if on else MUTE, maxw=tw)
            self.hit.append((q, lambda i=i: (m.update(i=i), self.act_startup(m, "a"))))
        hint = ("A turn random on or off" if m["i"] == 1 else "A use this one" if m["i"] == 0 or not rnd else "A in or out of random") + " · B close"
        self.text(self.screen, m["note"] or hint, (x, r.bottom - self.s(28)), 12, MUTE, maxw=r.w - self.s(40))

    def restore(self, slot: str, v: int, dest: Path) -> None:
        if dest.exists():
            dest.replace(dest.with_name(dest.name + ".before-restore"))
        self.worker.job("Restoring save", ["saves-restore", slot, str(v), "--out", str(dest)], "close")

    def act_pair(self, a: str) -> None:
        keys = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "del", "0", "ok"]
        i = self.focus
        if a == "left":
            self.focus = i - 1 if i % 3 else i
        elif a == "right":
            self.focus = i + 1 if i % 3 != 2 else i
        elif a == "up":
            self.focus = i - 3 if i >= 3 else i
        elif a == "down":
            self.focus = i + 3 if i < 9 else i
        elif a == "b":
            self.pair_code = self.pair_code[:-1]
        elif a == "start":
            self.do_pair()
        elif a == "a":
            key = keys[i]
            if key == "del":
                self.pair_code = self.pair_code[:-1]
            elif key == "ok":
                self.do_pair()
            else:
                self.pair_code = (self.pair_code + key)[:8]
                if len(self.pair_code) == 8:
                    self.focus = 11
        elif a in ("x", "y"):
            self.pair_found = []
            self.worker.fetch("discover", client.discover)

    def do_pair(self) -> None:
        if len(self.pair_code) < 6:
            self.say("Type the 8 digits first")
            return
        lan = next((f["url"] for f in self.pair_found if f.get("pairing")), "auto")
        self.worker.job("Connecting to your Homelab", ["pair-code", "--code", self.pair_code, "--lan", lan])
        self.pair_code = ""

    def quit(self) -> None:
        self.remember_view()
        self.running = False

    def remember_view(self) -> None:
        try:
            self.state.data["last_view"] = {"tab": self.tab, "focus": self.focus, "system": self.system_i}
            self.state.save()
        except Exception:  # noqa: BLE001
            pass

    def _tab(self, i: int) -> None:
        self.tab, self.focus, self.sub, self.scroll, self.modal = i, 0, "", 0, None
        self.remember_view()

    # ------------------------------------------------------------------ drawing
    def draw(self) -> None:
        self.hit = []
        self.screen.blit(self.sky, (0, 0))
        if not self.state.data.get("token"):
            self.draw_pair()
        else:
            self.draw_tabs()
            getattr(self, f"draw_{TABS[self.tab].lower()}")()
        if self.modal:
            self.draw_modal()
        if self.worker.job_running:
            if getattr(self, "job_open", False):
                self.draw_job()
            elif not self.state.data.get("token"):
                self.draw_job_pill()   # the pairing screen has no tab bar
        msg, until = self.toast
        if msg and time.time() < until:
            f = self.font(14)
            w = min(self.w - self.s(40), f.size(msg)[0] + self.s(28))
            r = pygame.Rect(0, 0, w, self.s(34))
            if self.modal:      # 2026-12-18 (F8): above the sheet, never over its hint line
                r.midtop = (self.w // 2, self.s(6))
            else:
                r.midbottom = (self.w // 2, self.h - self.s(48))
            self.card(r, SURF2, 245, 17)
            self.text(self.screen, msg, r.center, 14, TEXT, maxw=w - self.s(20), anchor="center")

    def draw_tabs(self) -> None:
        x, y = self.s(16), self.s(12)
        for i, name in enumerate(TABS):
            f = self.font(15, i == self.tab)
            w = f.size(name)[0] + self.s(26)
            r = pygame.Rect(x, y, w, self.s(30))
            if i == self.tab:
                pygame.draw.rect(self.screen, ACC, r, border_radius=self.s(15))
            self.text(self.screen, name, r.center, 15, BG if i == self.tab else MUTE, i == self.tab, anchor="center")
            self.hit.append((r, lambda i=i: self._tab(i)))
            x += w + self.s(4)
        st = self.status
        bits = []
        if st.get("battery") is not None:
            bits.append(f"{st['battery']}%{' charging' if st.get('charging') else ''}")
        if st.get("free"):
            bits.append(f"{int(st['free']) / 1e9:.0f} GB free")
        bits.append(time.strftime("%H:%M"))
        if self.worker.job_running:
            # 2026-12-18 (owner: "the progress bar on top in all pages, so I know it's running and can do other stuff"):
            # the running job takes the status corner of the tab bar - on every page - with its bar and numbers.
            self.draw_job_top(pygame.Rect(x + self.s(8), y - self.s(4), self.w - x - self.s(24), self.s(38)))
            self.draw_hint()
            return
        self.text(self.screen, "  ·  ".join(bits), (self.w - self.s(16), y + self.s(15)), 13, MUTE, anchor="midright")
        self.draw_hint()

    def draw_hint(self) -> None:
        hint = {"Home": "A select · L1/R1 tabs · B close", "Games": "A download / play · X favourite · Y search · up: systems",
                "Saves": "A versions · B back", "Device": "A select · B back",
                "PC": "A open · X filter · Y refresh · B back"}.get(TABS[self.tab], "")
        if self.worker.job_running:
            hint = "Start: see or stop " + self.worker.job_title.lower() + "  ·  " + hint
        self.text(self.screen, hint, (self.w // 2, self.h - self.s(8)), 12, MUTE, maxw=self.w - self.s(16), anchor="midbottom")

    def draw_home(self) -> None:
        st = self.status
        r = pygame.Rect(self.s(16), self.s(54), self.w - self.s(32), self.s(96))
        self.card(r)
        self.text(self.screen, "Homelab", (r.x + self.s(16), r.y + self.s(12)), 20, TEXT, True)
        if st.get("server"):
            line, col = f"● Online · {'home Wi-Fi' if st.get('via') == 'home' else 'tunnel (slower)'}", GOOD
        elif st:
            line, col = "● Can't reach the Homelab right now", WARN
        else:
            line, col = "Looking for the Homelab…", MUTE
        self.text(self.screen, line, (r.x + self.s(16), r.y + self.s(42)), 14, col)
        dv = self.dev
        bat = ""
        if dv.get("battery") is not None:
            bat = f" · battery {dv['battery']} %" + (" charging" if dv.get("charging") else
                                                     f", {dv['time_left_min'] // 60} h {dv['time_left_min'] % 60:02d} left" if dv.get("time_left_min") else "")
        if dv.get("sleep_at"):
            bat += f" · sleeps {time.strftime('%H:%M', time.localtime(dv['sleep_at']))}"
        self.text(self.screen, f"Last sync {ago(st.get('last_sync', 0))}{bat}",
                  (r.x + self.s(16), r.y + self.s(66)), 13, MUTE, maxw=r.w - self.s(170))
        b = pygame.Rect(0, 0, self.s(132), self.s(46))
        b.midright = (r.right - self.s(16), r.centery)
        items = self.home_items()
        cur = items[self.focus] if self.focus < len(items) else ""
        ph = self.audio_dev()
        if ph:
            b.midright = (r.right - self.s(16), r.y + self.s(30))
            pb = pygame.Rect(0, 0, self.s(132), self.s(34))
            pb.midright = (r.right - self.s(16), r.y + self.s(72))
            self.button(pb, ("Disconnect " if ph.get("connected") else "") + "Headphones", cur == "phones")
            self.hit.append((pb, self.toggle_phones))
        self.button(b, "Sync now", cur == "sync", primary=True)
        self.hit.append((b, lambda: self.worker.job("Syncing", ["sync"])))
        y = r.bottom + self.s(14)
        self.text(self.screen, "Continue playing", (self.s(18), y), 16, TEXT, True)
        y += self.s(26)
        cards = self.slots[:3]
        if not cards:
            self.card((self.s(16), y, self.w - self.s(32), self.s(70)))
            self.text(self.screen, "Saves show up here after your first sync.", (self.s(32), y + self.s(26)), 14, MUTE)
        cw = (self.w - self.s(32) - self.s(24)) // 3
        for i, (slot, meta) in enumerate(cards):
            cr = pygame.Rect(self.s(16) + i * (cw + self.s(12)), y, cw, self.s(196))
            self.card(cr, focused=cur == f"cont{i}")
            system, _, rest = slot.partition("/")
            self.cover(pygame.Rect(cr.x + self.s(8), cr.y + self.s(8), cw - self.s(16), self.s(124)),
                       system, self.rom_for_slot(system, rest))
            self.text(self.screen, game_title(rest), (cr.x + self.s(10), cr.y + self.s(140)), 14, TEXT, True, cw - self.s(20))
            self.text(self.screen, f"{system.upper()} · {ago(float(meta.get('updated_ts') or 0))}",
                      (cr.x + self.s(10), cr.y + self.s(162)), 12, MUTE, maxw=cw - self.s(20))
            who = meta.get("updated_by_label") or ""
            if who:
                self.text(self.screen, who, (cr.x + self.s(10), cr.y + self.s(178)), 11, MUTE, maxw=cw - self.s(20))
            self.hit.append((cr, lambda i=i: self.continue_menu(i)))
        conflicts = st.get("conflicts") or []
        if conflicts:   # 2026-12-17 (idea 8): two different saves of one game - the owner picks
            cr = pygame.Rect(self.s(16), self.h - self.s(64), self.w - self.s(32), self.s(34))
            self.card(cr, (90, 40, 20), 230, 12, focused=self.home_items()[self.focus] == "conflict" if self.focus < len(self.home_items()) else False)
            self.text(self.screen, f"⚠ {len(conflicts)} save{'s' if len(conflicts) > 1 else ''} changed on two devices · A to choose",
                      (cr.x + self.s(14), cr.centery), 13, TEXT, maxw=cr.w - self.s(28), anchor="midleft")
            self.hit.append((cr, self.open_conflict))
        unsent = int(dv.get("unsent_saves") or 0)
        if unsent and not conflicts and not st.get("server"):   # owner pick 9: the offline queue
            ur = pygame.Rect(self.s(16), self.h - self.s(64), self.w - self.s(32), self.s(34))
            self.card(ur, (70, 36, 26), 220, 12)
            self.text(self.screen, f"{unsent} save{'s' if unsent > 1 else ''} waiting · they go up as soon as the Homelab is reachable",
                      (ur.x + self.s(14), ur.centery), 13, TEXT, maxw=ur.w - self.s(28), anchor="midleft")
            conflicts = [1]   # the queue banner below would sit in the same spot
        warns = dv.get("warnings") or []
        if warns and not conflicts:
            wr = pygame.Rect(self.s(16), self.h - self.s(64), self.w - self.s(32), self.s(34))
            self.card(wr, (90, 40, 20), 230, 12)
            self.text(self.screen, "⚠ " + warns[0] + " · Device › Device health", (wr.x + self.s(14), wr.centery), 13, TEXT,
                      maxw=wr.w - self.s(28), anchor="midleft")
            conflicts = [1]
        if self.updates and not conflicts:   # 2026-12-18: a new version of this app is on the Homelab
            ur = pygame.Rect(self.s(16), self.h - self.s(64), self.w - self.s(32), self.s(34))
            self.card(ur, (40, 70, 50), 225, 12)
            self.text(self.screen, "⬆ A new Homelab Retro is ready · tap here or Device › Update Homelab Retro",
                      (ur.x + self.s(14), ur.centery), 13, TEXT, maxw=ur.w - self.s(28), anchor="midleft")
            self.hit.append((ur, lambda: self.worker.job("Updating Homelab Retro", ["update"], "restart")))
            conflicts = [1]
        q = int(st.get("queue") or 0)
        if q and not conflicts:
            qr = pygame.Rect(self.s(16), self.h - self.s(64), self.w - self.s(32), self.s(34))
            self.card(qr, (70, 36, 26), 220, 12)
            x0 = qr.x + self.s(8)
            for it in (st.get("queue_items") or [])[:4]:    # Q4: small box art of what's coming
                self.cover(pygame.Rect(x0, qr.y + self.s(3), self.s(28), self.s(28)), str(it.get("system")), str(it.get("rom")))
                x0 += self.s(32)
            self.text(self.screen, f"{q} game{'s' if q > 1 else ''} waiting from your phone · they download on the next sync",
                      (x0 + self.s(6), qr.centery), 13, TEXT, maxw=qr.right - x0 - self.s(20), anchor="midleft")

    def rom_for_slot(self, system: str, save_name: str) -> str:
        base = game_title(save_name)
        for g in self.games.get(system, []):
            name = g.get("rom") or g.get("name") or ""
            if game_title(name) == base:
                return name
        return save_name.rsplit(".", 1)[0]

    def cover(self, r: Any, system: str, rom: str) -> None:
        img = self.want_art(system, rom)
        pygame.draw.rect(self.screen, SURF2, r, border_radius=self.s(10))
        if img:
            iw, ih = img.get_size()
            scale = min(r.w / iw, r.h / ih)
            pic = pygame.transform.smoothscale(img, (max(1, int(iw * scale)), max(1, int(ih * scale))))
            self.screen.blit(pic, pic.get_rect(center=r.center))
        else:
            self.text(self.screen, game_title(rom)[:2].upper() or "?", r.center, 26, MUTE, True, anchor="center")

    def draw_games(self) -> None:
        x, y = self.s(16), self.s(52)
        if not self.systems:
            self.card((self.s(16), y, self.w - self.s(32), self.s(90)))
            msg = ("The Homelab's game library is empty. Upload your games from the Device tab." if self.status.get("server")
                   else "The Homelab can't be reached." if self.status.get("error") else "Loading the library…")
            self.text(self.screen, msg, (self.s(32), y + self.s(34)), 14, MUTE, maxw=self.w - self.s(64))
            return
        start = max(0, self.system_i - 3)
        for i, sysd in enumerate(self.systems[start:start + 7], start):
            label = sysd.get("name") or sysd["id"]
            f = self.font(13, i == self.system_i)
            w = min(f.size(label)[0] + self.s(22), self.s(190))
            r = pygame.Rect(x, y, w, self.s(28))
            chosen = i == self.system_i
            if chosen:
                pygame.draw.rect(self.screen, ACC, r, width=0 if self.sub == "systems" else 1, border_radius=self.s(10))
            self.text(self.screen, label, r.center, 13, (BG if self.sub == "systems" else ACC) if chosen else MUTE,
                      chosen, w - self.s(10), anchor="center")
            self.hit.append((r, lambda i=i: self.select_system(i)))
            x += w + self.s(4)
        games = self.current_games()
        sysd = self.systems[self.system_i]
        top = y + self.s(40)
        if not games:
            self.text(self.screen, "Loading…", (self.s(18), top + self.s(10)), 14, MUTE)
            return
        cols, gap = 4, self.s(10)
        cw = (self.w - self.s(32) - gap * (cols - 1)) // cols
        ch = self.s(176)
        rows_visible = max(1, (self.h - top - self.s(24)) // (ch + gap))
        row = self.focus // cols
        self.scroll = min(max(self.scroll, row - rows_visible + 1), row)
        for i, g in enumerate(games[self.scroll * cols:(self.scroll + rows_visible) * cols], self.scroll * cols):
            cx = self.s(16) + (i % cols) * (cw + gap)
            cy = top + (i // cols - self.scroll) * (ch + gap)
            name = g.get("rom") or g.get("name") or ""
            gsys = g.get("_sys") or sysd["id"]
            cr = pygame.Rect(cx, cy, cw, ch)
            self.card(cr, focused=(i == self.focus and self.sub != "systems"))
            self.cover(pygame.Rect(cx + self.s(6), cy + self.s(6), cw - self.s(12), self.s(110)), gsys, name)
            fav = f"{gsys}/{name}" in self.favs
            self.text(self.screen, ("★ " if fav else "") + game_title(name), (cx + self.s(8), cy + self.s(122)), 13,
                      WARN if fav else TEXT, True, cw - self.s(16))
            here = self.on_handheld(gsys, name)
            self.text(self.screen, "✓ on handheld" if here else size_text(int(g.get('size') or 0)),
                      (cx + self.s(8), cy + self.s(146)), 12, GOOD if here else MUTE)
            self.hit.append((cr, lambda i=i: (setattr(self, "focus", i), setattr(self, "sub", ""), self.act_games("a"))))
        self.text(self.screen, f"{len(games)} games · X favourite", (self.w - self.s(16), self.h - self.s(14)), 12, MUTE, anchor="midright")

    def draw_saves(self) -> None:
        top = self.s(52)
        if not self.slots:
            self.card((self.s(16), top, self.w - self.s(32), self.s(80)))
            self.text(self.screen, "No saves on the Homelab yet. They go up on every sync.", (self.s(32), top + self.s(30)), 14, MUTE)
            return
        rh = self.s(48)
        visible = max(1, (self.h - top - self.s(30)) // (rh + self.s(6)))
        self.scroll = min(max(self.scroll, self.focus - visible + 1), self.focus)
        for i, (slot, meta) in enumerate(self.slots[self.scroll:self.scroll + visible], self.scroll):
            r = pygame.Rect(self.s(16), top + (i - self.scroll) * (rh + self.s(6)), self.w - self.s(32), rh)
            self.card(r, focused=i == self.focus, radius=14)
            system, _, rest = slot.partition("/")
            self.text(self.screen, game_title(rest) or slot, (r.x + self.s(14), r.y + self.s(6)), 15, TEXT, True,
                      r.w - self.s(220))
            self.text(self.screen, f"{system.upper()} · {rest.rsplit('.', 1)[-1]}", (r.x + self.s(14), r.y + self.s(27)), 12, MUTE)
            who = meta.get("updated_by_label") or ""
            self.text(self.screen, f"{ago(float(meta.get('updated_ts') or 0))}{' · ' + who if who else ''}",
                      (r.right - self.s(14), r.centery), 12, MUTE, maxw=self.s(190), anchor="midright")
            self.hit.append((r, lambda i=i, s=slot: (setattr(self, "focus", i), self.open_slot(s))))

    def draw_device(self) -> None:
        top = self.s(52)
        rh = self.s(40)
        rows = self.device_rows()
        visible = max(1, (self.h - top - self.s(28)) // (rh + self.s(4)))
        self.scroll = min(max(self.scroll, self.focus - visible + 1), self.focus)
        for i, (_, label, value) in enumerate(rows[self.scroll:self.scroll + visible], self.scroll):
            r = pygame.Rect(self.s(16), top + (i - self.scroll) * (rh + self.s(4)), self.w - self.s(32), rh)
            self.card(r, focused=i == self.focus, radius=12)
            self.text(self.screen, label, (r.x + self.s(14), r.centery), 15, TEXT, anchor="midleft")
            col = GOOD if value == "On" else ACC2 if value == "Off" else MUTE
            self.text(self.screen, value, (r.right - self.s(14), r.centery), 13, col, maxw=self.s(200), anchor="midright")
            self.hit.append((r, lambda i=i: (setattr(self, "focus", i), self.act_device("a"))))

    def draw_pair(self) -> None:
        self.text(self.screen, "Connect to your Homelab", (self.s(24), self.s(26)), 22, TEXT, True)
        found = self.pair_found
        where = (f"Found on this Wi-Fi: {found[0]['url'].split('//')[1].split(':')[0]}" if found
                 else "Looking for the Homelab… (X: again)")
        y = self.s(66)
        for i, line in enumerate((where, "Phone: Server › Manager › Pair a device", "PC: agent.py pair --code",
                                  "Then type the 8 digits here:")):
            self.text(self.screen, line, (self.s(24), y), 13, (GOOD if found else WARN) if i == 0 else MUTE,
                      maxw=self.s(320))
            y += self.s(20)
        bx = self.s(24)
        for i in range(8):
            r = pygame.Rect(bx + i * self.s(38) + (self.s(12) if i >= 4 else 0), self.s(160), self.s(32), self.s(46))
            self.card(r, focused=i == len(self.pair_code) and len(self.pair_code) < 8, radius=8)
            if i < len(self.pair_code):
                self.text(self.screen, self.pair_code[i], r.center, 24, TEXT, True, anchor="center")
        self.text(self.screen, "A type · B delete · Start connect", (self.s(24), self.s(224)), 12, MUTE)
        keys = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "⌫", "0", "OK"]
        kw, kh, g = self.s(70), self.s(58), self.s(8)
        x0, y0 = self.w - self.s(24) - 3 * kw - 2 * g, self.s(140)
        for i, key in enumerate(keys):
            r = pygame.Rect(x0 + (i % 3) * (kw + g), y0 + (i // 3) * (kh + g), kw, kh)
            if i == self.focus:
                pygame.draw.rect(self.screen, ACC, r, border_radius=self.s(12))
                self.text(self.screen, key, r.center, 22, BG, True, anchor="center")
            else:
                self.card(r, SURF2 if key in ("⌫", "OK") else SURF, 225, 12)
                self.text(self.screen, key, r.center, 22 if key.isdigit() else 16, TEXT, anchor="center")
            self.hit.append((r, lambda i=i: (setattr(self, "focus", i), self.act_pair("a"))))

    def draw_modal(self) -> None:
        m = self.modal
        assert m is not None
        dim = pygame.Surface((self.w, self.h), pygame.SRCALPHA)
        dim.fill((8, 4, 3, 170))
        self.screen.blit(dim, (0, 0))
        r = pygame.Rect(0, 0, self.w - self.s(80), self.h - self.s(90))
        r.center = (self.w // 2, self.h // 2)
        self.card(r, SURF, 248, 22)
        x, y = r.x + self.s(20), r.y + self.s(18)
        if m["kind"] == "keys":
            self.draw_keys(r, x, y)
        elif m["kind"] == "versions":
            slot = m["slot"]
            system, _, rest = slot.partition("/")
            self.text(self.screen, game_title(rest), (x, y), 18, TEXT, True, r.w - self.s(40))
            vs = self.versions.get(slot)
            meta = dict(self.slots).get(slot, {})
            rows = ["now"] + [str(v) for v in (vs or [])]
            first = max(0, m["i"] - 6)
            for i, label in enumerate(rows[first:first + 7], first):
                rr = pygame.Rect(x, y + self.s(36) + (i - first) * self.s(36), self.s(260), self.s(30))
                self.card(rr, SURF2 if i else (70, 36, 26), 235, 10, focused=i == m["i"])
                text = f"Now · {ago(float(meta.get('updated_ts') or 0))}" if i == 0 else f"Version {label}"
                self.text(self.screen, text, (rr.x + self.s(12), rr.centery), 14, TEXT, anchor="midleft")
                if i == 0:
                    self.text(self.screen, "current", (rr.right - self.s(10), rr.centery), 12, ACC, anchor="midright")
            if vs is None:
                self.text(self.screen, "Loading versions…", (x, y + self.s(76)), 13, MUTE)
            elif not vs:
                self.text(self.screen, "No older versions kept yet.", (x, y + self.s(76)), 13, MUTE)
            pr = pygame.Rect(r.right - self.s(250), y + self.s(36), self.s(230), self.s(172))
            shot = self.local_shot(slot)
            pygame.draw.rect(self.screen, SURF2, pr, border_radius=self.s(12))
            if shot:
                iw, ih = shot.get_size()
                sc = min(pr.w / iw, pr.h / ih)
                pic = pygame.transform.smoothscale(shot, (int(iw * sc), int(ih * sc)))
                self.screen.blit(pic, pic.get_rect(center=pr.center))
            else:
                self.cover(pr, system, self.rom_for_slot(system, rest))
            self.text(self.screen, "Kept 30 days on the Homelab", (pr.x, pr.bottom + self.s(10)), 12, MUTE)
            self.text(self.screen, "A use this version · B close", (x, r.bottom - self.s(30)), 12, MUTE)
        elif m["kind"] in ("confirm", "info"):
            self.text(self.screen, m["title"], (x, y), 19, TEXT, True, r.w - self.s(40))
            ty = y + self.s(40)
            tx = x
            if m.get("art"):
                system, _, rom = m["art"].partition("/")
                self.cover(pygame.Rect(x, ty, self.s(150), self.s(150)), system, rom)
                tx = x + self.s(166)
            for line in (m.get("lines") or self.wrap(m.get("text", ""), r.right - tx - self.s(20), 15)):
                self.text(self.screen, line, (tx, ty), 15, TEXT if m["kind"] == "info" else BODY, maxw=r.right - tx - self.s(20))
                ty += self.s(24)
            if m["kind"] == "confirm":
                bw = self.s(150)
                no = pygame.Rect(r.right - self.s(20) - 2 * bw - self.s(10), r.bottom - self.s(66), bw, self.s(46))
                yes = pygame.Rect(r.right - self.s(20) - bw, r.bottom - self.s(66), bw, self.s(46))
                self.button(no, "Cancel", bool(m.get("no")))
                self.button(yes, m.get("yes", "OK"), not m.get("no"), primary=True)
                self.hit = [(no, lambda: setattr(self, "modal", None)), (yes, m["on_yes"])]
            else:
                self.text(self.screen, "A or B close", (x, r.bottom - self.s(30)), 12, MUTE)
        elif m["kind"] == "startup":
            self.draw_startup(m, r, x, y)
        elif m["kind"] == "image":
            self.text(self.screen, m["title"], (x, y), 15, TEXT, True, r.w - self.s(40))
            if "img" not in m:
                try:
                    m["img"] = pygame.image.load(m["path"])
                except (pygame.error, OSError):
                    m["img"] = None
            pr = pygame.Rect(x, y + self.s(30), r.w - self.s(40), r.h - self.s(80))
            if m["img"] is not None:
                iw, ih = m["img"].get_size()
                sc = min(pr.w / iw, pr.h / ih)
                pic = pygame.transform.smoothscale(m["img"], (max(1, int(iw * sc)), max(1, int(ih * sc))))
                self.screen.blit(pic, pic.get_rect(center=pr.center))
            else:
                self.text(self.screen, "Can't open this picture.", (x, pr.y), 14, MUTE)
            self.text(self.screen, "A or B close", (x, r.bottom - self.s(26)), 12, MUTE)
        elif m["kind"] == "pick":
            self.text(self.screen, m["title"], (x, y), 19, TEXT, True, r.w - self.s(40))
            items = m["items"] or ["(no games found on this handheld)"]
            first = max(0, m["i"] - 7)
            for i, it in enumerate(items[first:first + 8], first):
                rr = pygame.Rect(x, y + self.s(40) + (i - first) * self.s(36), r.w - self.s(40), self.s(30))
                self.card(rr, SURF2, 235, 10, focused=i == m["i"])
                self.text(self.screen, it, (rr.x + self.s(12), rr.centery), 14, TEXT, maxw=rr.w - self.s(24), anchor="midleft")

    def local_shot(self, slot: str) -> Any:
        """RetroArch's own state screenshot (savestate_thumbnail_enable) next to the state file, if there is one."""
        p = Path(self.state.data.get("save_root") or HERE) / (slot + ".png")
        if p.exists():
            try:
                return pygame.image.load(str(p))
            except pygame.error:
                return None
        return None

    def wrap(self, text: str, width: int, px: int) -> list[str]:
        f, out, line = self.font(px), [], ""
        for word in text.split():
            t = (line + " " + word).strip()
            if f.size(t)[0] > width and line:
                out.append(line)
                line = word
            else:
                line = t
        return out + ([line] if line else [])

    def job_progress(self) -> tuple[float | None, str]:
        """(fraction or None, "45% · 120 of 260 MB · 3.1 MB/s · ~1 min left") for the running job."""
        w = self.worker
        el = int(time.time() - w.job_started)
        took = f"{el // 60} min {el % 60:02d} s" if el >= 60 else f"{el} s"
        pr = w.progress
        if not pr or pr[1] <= 0:
            return None, took
        done, total, unit, label, _t = pr
        frac = max(0.0, min(1.0, done / total))
        if unit == "bytes":
            now = time.time()
            w.rate = [x for x in w.rate if now - x[0] < 8] + [(now, done)]
            speed = (w.rate[-1][1] - w.rate[0][1]) / max(0.5, w.rate[-1][0] - w.rate[0][0]) if len(w.rate) > 1 else 0
            mb = lambda b: f"{b / 1e9:.1f} GB" if total >= 1e9 else f"{b / 1e6:.0f} MB"  # noqa: E731
            left = f" · ~{max(1, int((total - done) / speed / 60))} min left" if speed > 1e4 else ""
            text = f"{int(frac * 100)}% · {mb(done)} of {mb(total)}" + (f" · {speed / 1e6:.1f} MB/s" if speed > 1e4 else "") + left
        else:
            text = f"step {min(done + 1, total)} of {total}"
        return frac, text + (f" · {label}" if label else "") + f" · {took}"

    def draw_bar(self, r: Any, frac: float | None) -> None:
        pygame.draw.rect(self.screen, SURF, r, border_radius=r.h // 2)
        if frac is None:   # no numbers from this job: a moving stripe, so it's clearly still working
            span = r.w // 4
            x = int((time.time() * 0.6 % 1.0) * (r.w + span)) - span
            fill = pygame.Rect(r.x + max(0, x), r.y, min(span, r.w - max(0, x), span + x), r.h)
        else:
            fill = pygame.Rect(r.x, r.y, max(r.h, int(r.w * frac)), r.h)
        if fill.w > 0:
            pygame.draw.rect(self.screen, ACC, fill, border_radius=r.h // 2)

    def draw_job_top(self, r: Any) -> None:
        w = self.worker
        frac, ptext = self.job_progress()
        more = f" +{len(w.waiting)}" if w.waiting else ""
        self.card(r, SURF2, 240, 12)
        pct = f"{int(frac * 100)}%" if frac is not None else ""
        self.text(self.screen, f"{w.job_title}{more}", (r.x + self.s(10), r.y + self.s(4)), 12, TEXT, True, maxw=r.w - self.s(60))
        if pct:
            self.text(self.screen, pct, (r.right - self.s(10), r.y + self.s(4)), 12, ACC, True, anchor="topright")
        detail = ptext if w.progress else (w.job_lines[-1].strip() if w.job_lines else ptext)
        if pct and detail.startswith(pct + " · "):
            detail = detail[len(pct) + 3:]
        self.text(self.screen, detail, (r.x + self.s(10), r.y + self.s(19)), 10, MUTE, maxw=r.w - self.s(20))
        self.draw_bar(pygame.Rect(r.x + self.s(8), r.bottom - self.s(6), r.w - self.s(16), self.s(3)), frac)

    def draw_job_pill(self) -> None:
        """The job in the background: a small pill at the bottom, the app stays usable (Start = details / stop)."""
        w = self.worker
        line = (w.job_lines[-1] if w.job_lines else "starting").strip()
        more = f" (+{len(w.waiting)} waiting)" if w.waiting else ""
        frac, ptext = self.job_progress()
        msg = f"{w.job_title}…{more}  " + (ptext if w.progress else line)
        width = self.w - self.s(60)
        r = pygame.Rect(0, 0, width, self.s(34))
        r.midbottom = (self.w // 2, self.h - self.s(22))
        self.card(r, SURF2, 235, 13)
        t = time.time() * 3
        for i in range(3):
            a = (math.sin(t - i) + 1) / 2
            col = tuple(int(ACC[c] * a + SURF2[c] * (1 - a)) for c in range(3))
            pygame.draw.circle(self.screen, col, (r.x + self.s(14) + i * self.s(9), r.centery), self.s(3))
        self.text(self.screen, msg, (r.x + self.s(44), r.y + self.s(4)), 12, TEXT, maxw=r.w - self.s(56))
        self.draw_bar(pygame.Rect(r.x + self.s(44), r.bottom - self.s(10), r.w - self.s(58), self.s(5)), frac)
        self.text(self.screen, "Start: details / stop", (r.centerx, r.y - self.s(4)), 10, MUTE, anchor="midbottom")

    def draw_job(self) -> None:
        r = pygame.Rect(self.s(30), self.h - self.s(190), self.w - self.s(60), self.s(160))
        self.card(r, SURF, 250, 20)
        self.text(self.screen, self.worker.job_title + "…", (r.x + self.s(18), r.y + self.s(14)), 17, TEXT, True)
        t = time.time() * 3
        for i in range(3):
            a = (math.sin(t - i) + 1) / 2
            col = tuple(int(ACC[c] * a + SURF2[c] * (1 - a)) for c in range(3))
            pygame.draw.circle(self.screen, col, (r.right - self.s(60) + i * self.s(16), r.y + self.s(26)), self.s(5))
        frac, ptext = self.job_progress()
        self.draw_bar(pygame.Rect(r.x + self.s(18), r.y + self.s(44), r.w - self.s(36), self.s(8)), frac)
        self.text(self.screen, ptext, (r.x + self.s(18), r.y + self.s(56)), 12, ACC, maxw=r.w - self.s(36))
        y = r.y + self.s(76)
        for line in self.worker.job_lines[-3:]:
            self.text(self.screen, line.strip(), (r.x + self.s(18), y), 12, MUTE, maxw=r.w - self.s(36))
            y += self.s(20)
        self.text(self.screen, "A/B: hide (it keeps going) · Start: stop", (r.centerx, r.bottom - self.s(8)), 11, MUTE, anchor="midbottom")

    # ------------------------------------------------------------------ loop
    def run(self) -> None:
        clock = pygame.time.Clock()
        last_status = time.time()
        while self.running:
            for ev in pygame.event.get():
                self.handle(ev)
            self.pump()
            if time.time() - last_status > 30 and not self.worker.job_running:
                last_status = time.time()
                self.worker.fetch("status", self._status)
            for a in self.repeat.due(time.monotonic()):
                self.act(a)
            self.follow_panel()
            self.draw()
            self.show()
            clock.tick(30)
        pygame.quit()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--fullscreen", action="store_true")
    p.add_argument("--shot", help="draw to this PNG instead of a window (checks the look without a screen)")
    p.add_argument("--tab", default="home", choices=[t.lower() for t in TABS] + ["pair", "versions", "confirm", "checkup"])
    p.add_argument("--focus", type=int, default=0)
    p.add_argument("--size", default="640x480")
    p.add_argument("--wait", type=float, default=6, help="--shot: seconds to let data load first")
    p.add_argument("--keys", default="", help="--shot: actions to press first, e.g. a,down,a")
    p.add_argument("--theme", default="", help="--shot: draw with this theme")
    a = p.parse_args()
    a.size_given = any(x.startswith("--size") for x in sys.argv[1:])
    if a.shot:
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
        w, h = (int(v) for v in a.size.split("x"))
        pygame.display.init()
        pygame.display.set_mode((1, 1))
        app = App(False, (w, h), headless=True)
        end = time.time() + a.wait
        while time.time() < end:
            app.pump()
            time.sleep(0.1)
        if a.tab == "pair":
            app.state.data["token"] = ""
            app.pair_code, app.focus = "4831", 6
        elif a.tab == "versions" and app.slots:
            app.tab = TABS.index("Saves")
            app.open_slot(app.slots[0][0])
            for _ in range(30):
                app.pump()
                time.sleep(0.1)
        elif a.tab == "checkup":
            app.tab, app.focus = TABS.index("Device"), 9
            app.worker.fetch("checkup", app._checkup)
            for _ in range(200):
                app.pump()
                if app.modal:
                    break
                time.sleep(0.1)
        elif a.tab == "confirm":
            app.tab, app.sub = 1, ""
            app.act_games("a")
        else:
            app.tab = [t.lower() for t in TABS].index(a.tab)
            app.focus = a.focus
        if a.theme:
            apply_theme(a.theme)
            app.sky = app._make_sky()
        for k in [k for k in a.keys.split(",") if k]:
            app.act(k)
            for _ in range(80 if k == "a" else 1):
                app.pump()
                time.sleep(0.05)
        app.pump()
        app.draw()
        pygame.image.save(app.screen, a.shot)
        print("wrote", a.shot)
        return
    if not a.fullscreen and not a.size_given and (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        # a desktop: start as a big window that fits the screen (resizable; F11 = full screen)
        pygame.display.init()
        info = pygame.display.Info()
        w, h = (info.current_w or 1280), (info.current_h or 800)
        App(False, (max(640, int(w * 0.8)), max(480, int(h * 0.8)))).run()
        return
    App(a.fullscreen).run()


if __name__ == "__main__":
    main()
