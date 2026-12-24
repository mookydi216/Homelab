#!/usr/bin/env python3
"""Homelab Retro - full-screen D-pad menu for dArkOS/ArkOS handhelds (2026-12-17, owner: "make an actual UI for it
like the Bluetooth manager").

The same blue `dialog` screens BT Manager and the other dArkOS tools use, driven by the D-pad through gptokeyb
(started by the "Homelab Retro.sh" Ports launcher, which also sets the console font and hands tty1 over). Nothing
here re-implements sync: data comes from retro-sync-client.py imported as a module, and the long jobs (sync,
install, upload) run that same script as a subprocess with its output shown live in a dialog box.

Run by hand for a quick look over SSH (needs a real terminal):  python3 retro-tui.py --tty "$(tty)"
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CLIENT_PATH = HERE / "retro-sync-client.py"
LOG_PATH = HERE / "retro-sync.log"
TITLE = "Homelab Retro"
PY = sys.executable or "python3"


def load_client() -> Any:  # noqa: ANN401
    spec = importlib.util.spec_from_file_location("retro_sync_client", CLIENT_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


client = load_client()


# ----------------------------------------------------------------------------- dialog plumbing
class Ui:
    def __init__(self, tty: str) -> None:
        self.tty = tty
        self.backtitle = f"{TITLE} · Homelab"

    def _run(self, args: list[str]) -> tuple[int, str]:
        """dialog draws on the tty and writes the choice to stderr (the same split BT Manager's `2>&1 >tty` uses)."""
        with open(self.tty, "r") as tin, open(self.tty, "w") as tout:
            p = subprocess.run(["dialog", "--backtitle", self.backtitle, *args], stdin=tin, stdout=tout,
                               stderr=subprocess.PIPE, text=True, check=False)
        return p.returncode, p.stderr.strip()

    def menu(self, title: str, text: str, items: list[tuple[str, str]], cancel: str = "Back",
             default: str = "") -> str | None:
        if not items:
            return None
        h = min(len(items), 12)
        args = ["--title", title, "--cancel-label", cancel, "--ok-label", "Select"]
        if default:
            args += ["--default-item", default]
        args += ["--menu", text, str(min(h + 9, 22)), "56", str(h)]
        for tag, label in items:
            args += [tag, label]
        code, out = self._run(args)
        return out if code == 0 else None

    def msg(self, title: str, text: str, h: int = 10) -> None:
        self._run(["--title", title, "--msgbox", text, str(h), "56"])

    def yesno(self, title: str, text: str) -> bool:
        return self._run(["--title", title, "--yes-label", "Yes", "--no-label", "No", "--yesno", text, "9", "52"])[0] == 0

    def info(self, text: str) -> None:
        with open(self.tty, "w") as tout:
            subprocess.run(["dialog", "--backtitle", self.backtitle, "--infobox", text, "5", "48"], stdout=tout, check=False)

    def job(self, title: str, argv: list[str]) -> int:
        """Run a client command; its output scrolls by live in a box, OK when it ends."""
        cmd = " ".join(shlex.quote(a) for a in argv) + " 2>&1; code=$?; echo; echo \"(finished, code $code)\"; exit $code"
        with open(self.tty, "r") as tin, open(self.tty, "w") as tout:
            sh = subprocess.Popen(["sh", "-c", cmd], stdout=subprocess.PIPE, cwd=HERE)
            # stdin is the job's output here, so the OK button's keys come from the tty through --input-fd
            subprocess.run(["dialog", "--input-fd", str(tin.fileno()), "--backtitle", self.backtitle, "--title", title,
                            "--programbox", "20", "60"], stdin=sh.stdout, stdout=tout, stderr=subprocess.DEVNULL,
                           pass_fds=(tin.fileno(),), check=False)
        return sh.wait()

    def text(self, title: str, path: Path) -> None:
        self._run(["--title", title, "--exit-label", "Back", "--textbox", str(path), "20", "60"])


def client_cmd(*args: str) -> list[str]:
    return [PY, str(CLIENT_PATH), *args]


# ----------------------------------------------------------------------------- facts about this device
def ago(ts: float) -> str:
    if not ts:
        return "never"
    s = int(time.time() - ts)
    if s < 0:
        return "just now (clock off)"
    return "just now" if s < 60 else f"{s // 60} min ago" if s < 3600 else f"{s // 3600} h ago" if s < 86400 else f"{s // 86400} d ago"


def auto_sync_on() -> bool:
    out = subprocess.run(["crontab", "-l"], capture_output=True, text=True, check=False).stdout
    return any("retro-sync.sh" in line and not line.lstrip().startswith("#") for line in out.splitlines())


def set_auto_sync(on: bool) -> None:
    out = subprocess.run(["crontab", "-l"], capture_output=True, text=True, check=False).stdout
    lines = [ln for ln in out.splitlines() if "retro-sync.sh" not in ln]
    if on:
        lines.append(f"*/20 * * * * {HERE}/retro-sync.sh >> {LOG_PATH} 2>&1")
    subprocess.run(["crontab", "-"], input="\n".join(lines) + "\n", text=True, check=False)


def server_status(st: Any) -> tuple[str, str]:  # noqa: ANN401
    """(base url or "", human line)."""
    if not st.data.get("token"):
        return "", "not paired"
    try:
        base = client.first_working_server(st)
    except Exception as e:  # noqa: BLE001
        return "", f"offline ({str(e)[:40]})"
    how = "tunnel (slow)" if base.rstrip("/") == (st.data.get("tunnel_url") or "").rstrip("/") else "home network"
    return base, f"online · {how}"


def last_sync() -> float:
    try:
        return LOG_PATH.stat().st_mtime if "sync: done" in LOG_PATH.read_text(errors="replace")[-4000:] else 0
    except OSError:
        return 0


# ----------------------------------------------------------------------------- screens
def screen_games(ui: Ui, st: Any, base: str) -> None:  # noqa: ANN401
    ui.info("Asking the Homelab for its game library...")
    try:
        roms = client.call(st, base, "GET", "/v1/retro/roms")["roms"]
    except Exception as e:  # noqa: BLE001
        ui.msg("Games", f"Could not get the library:\n{e}")
        return
    if not roms:
        ui.msg("Games", "The Homelab's game library is empty.\n\nUse 'Upload my games' to send this handheld's games up.")
        return
    root = client.rom_root(st)
    systems = sorted({r["system"] for r in roms})
    pick_sys = ""
    while True:
        items = []
        for s in systems:
            n = sum(1 for r in roms if r["system"] == s)
            have = sum(1 for r in roms if r["system"] == s and (root / s / r["name"]).exists())
            items.append((s, f"{n} games · {have} on this handheld"))
        pick_sys = ui.menu("Get games", "Pick a system:", items, default=pick_sys) or ""
        if not pick_sys:
            return
        games = [r for r in roms if r["system"] == pick_sys]
        tags = {str(i + 1): g for i, g in enumerate(games)}
        pick = ""
        while True:
            items = [(t, ("* " if (root / pick_sys / g["name"]).exists() else "  ") + g["name"][:40]
                      + f"  {g['size'] / 1e6:.0f} MB") for t, g in tags.items()]
            pick = ui.menu(f"{pick_sys}", "* = already on this handheld", items, default=pick) or ""
            if not pick:
                break
            g = tags[pick]
            if (root / pick_sys / g["name"]).exists():
                if ui.yesno("Remove", f"{g['name']}\n\nis on this handheld. Remove the local copy?\n(The Homelab keeps it.)"):
                    ui.job("Removing", client_cmd("remove", pick_sys, g["name"]))
            elif ui.yesno("Download", f"{g['name']}\n{g['size'] / 1e6:.0f} MB\n\nDownload it to this handheld?"):
                ui.job(f"Downloading {pick_sys}", client_cmd("install", pick_sys, g["name"]))


def local_systems(st: Any) -> list[tuple[str, int]]:  # noqa: ANN401
    root = client.rom_root(st)
    skip = {"bios", "ports", "tools", "bgmusic", "videos", "themes", "homelab-retro", "screenshots", "backup"}
    out = []
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if d.is_dir() and d.name.lower() not in skip and not d.name.startswith("."):
            n = sum(1 for f in d.iterdir() if f.is_file() and not f.name.startswith("."))
            if n:
                out.append((d.name, n))
    return out


def screen_upload(ui: Ui, st: Any) -> None:  # noqa: ANN401
    systems = local_systems(st)
    items = [(s, f"{n} files") for s, n in systems]
    pick = ui.menu("Upload my games", "Send one system's games to the Homelab\n(home Wi-Fi only, resumes if stopped):", items)
    if pick and ui.yesno("Upload", f"Upload every '{pick}' game to the Homelab?\nBig systems take a while; keep the handheld awake."):
        ui.job(f"Uploading {pick}", client_cmd("upload-roms", "--system", pick))


def screen_saves(ui: Ui, st: Any, base: str) -> None:  # noqa: ANN401
    try:
        slots = client.call(st, base, "GET", "/v1/retro/saves/manifest")["slots"]
    except Exception as e:  # noqa: BLE001
        ui.msg("Saves", f"Could not get the saves list:\n{e}")
        return
    if not slots:
        ui.msg("Saves", "No saves on the Homelab yet.\nThey go up by themselves on every sync.")
        return
    names = sorted(slots, key=lambda s: -int(slots[s].get("updated_ts", 0) or 0))[:60]
    tags = {str(i + 1): s for i, s in enumerate(names)}
    items = [(t, f"{s[:38]}  v{slots[s]['version']} · {ago(float(slots[s].get('updated_ts') or 0))}") for t, s in tags.items()]
    pick = ui.menu("Saves on the Homelab", "Newest first. Pick one to see older versions:", items)
    if not pick:
        return
    slot = tags[pick]
    try:
        versions = client.call(st, base, "GET", f"/v1/retro/saves/history?slot={client._q(slot)}")["versions"]
    except Exception as e:  # noqa: BLE001
        ui.msg("Saves", f"Could not get its history:\n{e}")
        return
    if not versions:
        ui.msg(slot[:40], "No earlier versions are kept for this save.")
        return
    v = ui.menu(slot[:40], "Restore which version onto this handheld?\n(the current file is kept as .before-restore)",
                [(str(x), f"version {x}") for x in sorted(versions, reverse=True)])
    if v and ui.yesno("Restore", f"Replace this handheld's copy of\n{slot}\nwith version {v}?"):
        dest = Path(st.data.get("save_root") or HERE) / slot.split("/", 1)[-1] if st.data.get("profile") else \
            Path(st.data.get("save_root") or HERE) / slot
        if dest.exists():
            dest.replace(dest.with_name(dest.name + ".before-restore"))
        ui.job("Restoring", client_cmd("saves-restore", slot, v, "--out", str(dest)))


def screen_settings(ui: Ui, st: Any) -> None:  # noqa: ANN401
    while True:
        st = client.State()
        on = auto_sync_on()
        items = [("auto", f"Auto sync every 20 min: {'ON' if on else 'OFF'}"),
                 ("profile", f"Save profile: {st.data.get('profile') or 'shared'}"),
                 ("folders", "Where games and saves are"),
                 ("log", "Show the sync log"),
                 ("about", "About this handheld")]
        pick = ui.menu("Settings", "", items)
        if not pick:
            return
        if pick == "auto":
            set_auto_sync(not on)
            ui.msg("Auto sync", f"Auto sync is now {'ON' if not on else 'OFF'}.", 6)
        elif pick == "profile":
            ui.msg("Profiles", "Profiles keep separate saves for people sharing a handheld.\n\n"
                   f"Now: {st.data.get('profile') or 'shared'}\n\nChange it over SSH:\n  retro-sync-client.py profile <name>", 12)
        elif pick == "folders":
            globs = " ".join(st.data.get("save_glob") or client.SAVES_GLOB_DEFAULT)
            ui.msg("Folders", f"Games: {client.rom_root(st)}\nSaves: {st.data.get('save_root') or HERE}\nSave files: {globs}", 12)
        elif pick == "log":
            if LOG_PATH.exists():
                ui.text("Sync log", LOG_PATH)
            else:
                ui.msg("Sync log", "No automatic sync has run yet.", 6)
        elif pick == "about":
            servers = "\n".join("  " + s for s in st.data.get("servers") or []) or "  (none)"
            ui.msg("About", f"Device: {st.data.get('device_name')}\nID: {st.data.get('device_id')}\n"
                   f"Paired: {'yes' if st.data.get('token') else 'no'}\nServers:\n{servers}", 14)


def main_menu(ui: Ui) -> None:
    last = ""
    while True:
        st = client.State()
        ui.info("Looking for the Homelab...")
        base, line = server_status(st)
        head = (f"Server: {line}\nLast sync: {ago(last_sync())}   Auto sync: {'on' if auto_sync_on() else 'off'}")
        if not st.data.get("token"):
            ui.msg(TITLE, "This handheld isn't paired with a Homelab yet.\n\nPair it once over SSH:\n"
                   "  cd /roms/homelab-retro\n  sh install.sh --server http://<pc>:8791 --words '...'\n\n"
                   "(the five words come from 'agent.py pair' on the server)", 14)
            return
        items = [("1", "Sync now"), ("2", "Continue playing"), ("3", "Get games from the Homelab"),
                 ("4", "Upload my games"), ("5", "Saves and backups"), ("6", "Stream from the PC"),
                 ("7", "Settings")]
        last = ui.menu(TITLE, head, items, cancel="Exit", default=last) or ""
        if not last:
            return
        needs = last in ("2", "3", "5", "6")
        if needs and not base:
            ui.msg(TITLE, f"The Homelab can't be reached right now:\n{line}", 8)
            continue
        if last == "1":
            ui.job("Syncing", client_cmd("sync"))
        elif last == "2":
            out = subprocess.run(client_cmd("continue"), capture_output=True, text=True, cwd=HERE, check=False)
            ui.msg("Continue playing", (out.stdout or out.stderr or "Nothing yet.").strip()[:600], 12)
        elif last == "3":
            screen_games(ui, st, base)
        elif last == "4":
            screen_upload(ui, st)
        elif last == "5":
            screen_saves(ui, st, base)
        elif last == "6":
            out = subprocess.run(client_cmd("streaming"), capture_output=True, text=True, cwd=HERE, check=False)
            tail = (out.stdout or out.stderr).strip().splitlines()[-4:]
            ui.msg("Stream from the PC", "\n".join(tail) or "No answer.", 12)
        elif last == "7":
            screen_settings(ui, st)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--tty", default=os.environ.get("HOMELAB_TTY", "/dev/tty1"))
    p.add_argument("--selftest", action="store_true", help="print what the menu would show, without drawing it")
    a = p.parse_args()
    if a.selftest:
        st = client.State()
        print("paired:", bool(st.data.get("token")), "| server:", server_status(st)[1], "| auto sync:", auto_sync_on(),
              "| last sync:", ago(last_sync()), "| local systems:", len(local_systems(st)))
        return
    try:
        main_menu(Ui(a.tty))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
