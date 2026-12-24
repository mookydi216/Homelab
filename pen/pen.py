#!/usr/bin/env python3
"""Homelab Pen — a portable client you run from a USB stick on a borrowed computer.

Mode 1 only: it runs from the pen, connects to your *own* home agent, and leaves nothing
behind. It never installs anything on the borrowed machine and never keeps running after
you quit — when you exit (or the pen is pulled and the program stops), its app-owned temp
folder is wiped. Pre-existing files, OS logs and browser history are never touched.

To connect it asks for three things, so a lost or copied pen is useless on its own:
  1. the pen passphrase  (unlocks the device key + token stored encrypted on the pen)
  2. your home password   (checked by the agent; never sent in the clear)
  3. an Approve on your phone/watch

It can also hold your own files encrypted on the pen (the vault), usable with no network.

Everything the pen owns lives next to this script:
  device.json / device.bin   the pen's identity (public info / passphrase-locked secrets)
  vault/                      your encrypted files
Run it with ./run.sh (Linux/macOS) or run.bat (Windows), which keep it self-contained.
"""

from __future__ import annotations

import atexit
import base64
import getpass
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

# The embeddable Python shipped on the pen uses a pythonNNN._pth that disables the default
# path setup, so the folder holding this script is NOT on sys.path and the sibling modules
# below (channel, identity, vault, workspace) fail with ModuleNotFoundError. Put it back.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import channel
from channel import Agent, AgentError
from core import LEVELS, pw_proof
from identity import BadPassphrase, Identity
from vault import Vault, VaultLocked
from workspace import Workspace

HERE = Path(__file__).resolve().parent
PEN_DIR = Path(os.environ.get("PEN_HOME", HERE))        # where identity + vault live (the pen)

# An app-owned scratch dir on the borrowed machine, wiped when we exit. We never write
# personal data anywhere else on that machine.
TEMP = Path(tempfile.mkdtemp(prefix="homelab-pen-"))


def _cleanup() -> None:
    shutil.rmtree(TEMP, ignore_errors=True)


atexit.register(_cleanup)
for _name in ("SIGINT", "SIGTERM", "SIGHUP"):          # SIGHUP: the terminal window was closed
    try:
        signal.signal(getattr(signal, _name), lambda *_: sys.exit(0))
    except (AttributeError, ValueError, OSError):
        pass


# --------------------------------------------------------------------------- small UI helpers


def ask(prompt: str, default: str = "") -> str:
    out = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    return out or default


def secret(prompt: str) -> str:
    return getpass.getpass(f"{prompt}: ")


def menu(title: str, items: list[tuple[str, str]]) -> str:
    print(f"\n== {title} ==")
    for key, label in items:
        print(f"  [{key}] {label}")
    return input("> ").strip().lower()



# --------------------------------------------------------------------------- the client


class Pen:
    def __init__(self) -> None:
        self.identity = Identity(PEN_DIR)
        self.vault = Vault(PEN_DIR / "vault")
        self.workspace = Workspace(PEN_DIR, _load_workspace_cfg())
        self.agent: Agent | None = None
        self.sess: str = ""
        self.level: str = ""

    def workspace_menu(self) -> None:
        while True:
            c = menu("Portable workspace (no reboot, nothing installed on this PC)",
                     [("l", "Linux desktop VM (runs from the pen, apps persist)"),
                      ("r", "RustDesk to my home PC (reach my own desktop)"), ("b", "back")])
            if c == "b":
                return
            elif c == "l":
                self.workspace.linux_vm(log=print, confirm=lambda q: ask(f"{q} (y/n)", "y").lower() == "y")
            elif c == "r":
                self.workspace.rustdesk(log=print)

    # ---- locating the agent (direct Wi-Fi first, then its saved tunnel address) ----

    def _resolve_base(self) -> str:
        lan = self._find_on_lan()
        if lan:
            return lan
        if self.identity.url:
            return self.identity.url
        raise AgentError(0, "Can't find your home agent. Connect to its Wi-Fi, or set a tunnel address.")

    def _find_on_lan(self) -> str:
        """Confirm the saved LAN address still answers with our (channel) fingerprint."""
        want = channel.Channel(self.identity.token).fingerprint if self.identity.token else ""
        saved = self.identity.public.get("lan", "")
        if saved and want:
            info = channel.hello(saved, timeout=1.5)
            if info and info.get("fp") == want:
                return saved
        return ""  # a full LAN scan is offered interactively in setup, kept simple here

    # ---- setup: pair + enrol (first use of a pen) ----

    def setup(self) -> None:
        print("\nSet up this pen against your home agent.")
        print("On the agent run its pairing command first (./pair.sh or 'agent.py pair'),")
        print("and make sure a home password is set ('agent.py password').")
        seed = {}
        try:
            seed = json.loads((PEN_DIR / "preseed.json").read_text())
        except (OSError, ValueError):
            pass
        base = ask("Agent address on your Wi-Fi (e.g. http://192.168.1.50:8791)", seed.get("base", ""))
        info = channel.hello(base, timeout=3.0)
        if not info:
            print("No agent answered there."); return
        print(f"Found: {info.get('name', base)}  (fingerprint {info.get('fp')})")
        words = ask("The five pairing words")
        try:
            secret_data = channel.pair(base, words)
        except AgentError as e:
            print(f"Pairing failed: {e.detail}"); return

        name = ask("A name for this pen", "Travel Pen")
        password = secret("Choose a password — it unlocks the pen AND your home (memorise it)")
        if password != secret("Repeat the password"):
            print("They didn't match."); return
        print("Use this same password on the agent (run 'agent.py password' there to set it).")
        # One password: it encrypts the pen's key/token locally and proves the home password.
        self.identity.create(password, token=secret_data["token"],
                             url=secret_data.get("url", ""), name=name)
        self.identity.public["lan"] = base
        (PEN_DIR / "device.json").write_text(json.dumps(self.identity.public, indent=2))

        # enrol this pen's public key with the agent (same password + signature + approval)
        self.agent = Agent(base, self.identity.token)
        try:
            self._ceremony("enroll", name=name, password=password, pub=self.identity.public["pub"])
        except AgentError as e:
            print(f"Enrolment failed: {e.detail}"); return
        print("\nThis pen is enrolled. From now on it needs that one password and your "
              "phone/watch approval to connect.")

    # ---- the three-factor ceremony (shared by enrol and connect) ----

    def _ceremony(self, kind: str, *, name: str = "", password: str,
                  pub: str = "", level: str = "view") -> dict[str, Any]:
        assert self.agent is not None
        ch = self.agent.call("GET", "/v1/access/challenge")
        challenge = base64.b64decode(ch["challenge"])
        if ch.get("set_pw"):
            raise AgentError(400, "No home password is set on the agent. Run 'agent.py password' there.")
        sig = base64.b64encode(self.identity.sign(challenge)).decode()
        body = {"cid": ch["cid"], "pw": pw_proof(ch, challenge, password), "sig": sig}
        if kind == "enroll":
            r = self.agent.call("POST", "/v1/access/enroll", {**body, "pub": pub, "name": name})
        else:
            r = self.agent.call("POST", "/v1/access/connect", {**body, "fp": self.identity.public["fp"], "level": level})
        print("Waiting for approval on your phone/watch…  (Approve to continue)")
        return self.agent.call("POST", "/v1/access/await", {"aid": r["await"]}, timeout=130)

    # ---- connect a session ----

    def connect(self, level: str) -> bool:
        if not self.identity.exists:
            print("This pen isn't set up yet — choose Setup first."); return False
        password = secret("Password")
        if not self.identity.unlocked:
            try:
                self.identity.unlock(password)
            except BadPassphrase:
                print("Wrong password."); return False
        base = self._resolve_base()
        self.agent = Agent(base, self.identity.token, self.identity.public.get("name", ""))
        try:
            out = self._ceremony("connect", password=password, level=level)
        except AgentError as e:
            print(f"Denied: {e.detail}"); return False
        self.sess, self.level = out["sess"], out["level"]
        route = "Wi-Fi" if base == self.identity.public.get("lan") else "tunnel"
        print(f"Connected to {out.get('name') or base} — level {self.level}, via {route}. "
              f"Session lasts {out['ttl'] // 60} min of activity.")
        return True

    def disconnect(self) -> None:
        if self.agent and self.sess:
            try:
                self.agent.call("POST", "/v1/access/disconnect", {"sess": self.sess})
            except Exception:  # noqa: BLE001
                pass
        self.sess = self.level = ""

    # ---- features ----

    def dashboard(self) -> None:
        ov = self.agent.call("GET", f"/v1/pen/overview?sess={self.sess}")  # type: ignore[union-attr]
        h = ov.get("h", {})
        print(f"\n{ov.get('n', 'home')}: CPU {h.get('cpu', '?')}%  RAM {h.get('mem', '?')}%  "
              f"up {h.get('up', '?')}")
        pen = ov.get("pen", {})
        print(f"files: {'on' if pen.get('files') else 'off'}   terminal: "
              f"{'on' if pen.get('shell') else 'off'}   enrolled pens: {pen.get('dev', 0)}")
        for a in ov.get("al", []):
            if not a["id"].startswith("access:"):
                print(f"  ! {a['x']}")

    def remote_desktop(self) -> None:
        """Make sure Sunshine is up on the home PC, then launch Moonlight here from the pen."""
        ov = self.agent.call("GET", f"/v1/pen/overview?sess={self.sess}")  # type: ignore[union-attr]
        g = ov.get("g")
        if g is None:
            print("This home PC has no Sunshine/remote-desktop set up."); return
        if g.get("service") != "running":
            print("Starting Sunshine on the home PC…")
            try:
                self.agent.call("POST", "/v1/pen/gaming/start", {"sess": self.sess})  # type: ignore[union-attr]
            except AgentError as e:
                print(f"Couldn't start it: {e.detail}"); return
        host = ov.get("net", {}).get("ip") or self.identity.public.get("lan", "").split("//")[-1].split(":")[0]
        moon = shutil.which("moonlight") or shutil.which("Moonlight") or _bundled_moonlight()
        if not moon:
            print(f"Moonlight isn't on this computer or the pen. Install it, then connect to {host}.")
            print("Tip: put a portable Moonlight at pen/tools/moonlight for a no-install launch.")
            return
        print(f"Launching Moonlight → {host} (pair in Moonlight if it's the first time)…")
        try:
            subprocess.Popen([moon, "stream", host, "Desktop"])
        except OSError as e:
            print(f"Couldn't launch Moonlight: {e}. Open it yourself and connect to {host}.")

    def terminal(self) -> None:
        info = self.agent.call("GET", f"/v1/shell?sess={self.sess}")  # type: ignore[union-attr]
        if not info.get("on"):
            print("The terminal is turned off on the home agent (set shell = true there)."); return
        print(f"Remote shell ({info.get('shell')}) at {info.get('cwd')}. Type 'exit' to leave.")
        while True:
            cmd = input(f"{self.agent.name}$ ").strip()  # type: ignore[union-attr]
            if cmd in ("exit", "quit"):
                return
            if not cmd:
                continue
            try:
                r = self.agent.call("POST", "/v1/shell/run", {"sess": self.sess, "cmd": cmd}, timeout=130)  # type: ignore[union-attr]
                sys.stdout.write(r.get("out", ""))
                if r.get("code"):
                    print(f"[exit {r['code']}]")
            except AgentError as e:
                print(f"error: {e.detail}")

    def files(self) -> None:
        roots = self.agent.call("GET", f"/v1/files?sess={self.sess}")  # type: ignore[union-attr]
        shares = roots.get("shares", [])
        if not shares:
            print("No shared folders are configured on the home agent ([[shares]] in config)."); return
        for i, s in enumerate(shares):
            print(f"  {i}. {s['name']}{' (writable)' if s['writable'] else ' (read-only)'}")
        share = shares[int(ask('Share number', '0'))]["name"]
        rel = ""
        while True:
            lst = self.agent.call("GET", f"/v1/files/list?share={quote(share)}&path={quote(rel)}&sess={self.sess}")  # type: ignore[union-attr]
            print(f"\n{share}/{rel}")
            entries = lst.get("entries", [])
            for e in entries:
                print(f"  {'[dir] ' if e['dir'] else '      '}{e['n']}  ({e['size']} B)")
            c = menu(f"{share}/{rel}", [("o", "open folder"), ("u", "up"),
                                       ("g", "download a file"), ("p", "upload a file"), ("b", "back")])
            if c == "b":
                return
            elif c == "u":
                rel = rel.rsplit("/", 1)[0] if "/" in rel else ""
            elif c == "o":
                rel = (rel + "/" + ask("folder name")).strip("/")
            elif c == "g":
                name = ask("file name to download")
                data = self.agent.call("GET", f"/v1/files/get?share={quote(share)}&path={quote((rel+'/'+name).strip('/'))}&sess={self.sess}")  # type: ignore[union-attr]
                out = TEMP / Path(name).name
                out.write_bytes(data if isinstance(data, bytes) else b"")
                print(f"Saved to {out} (inside the pen's temp folder; wiped on exit). Move it where you want.")
            elif c == "p":
                src = Path(ask("local file to upload"))
                if not src.is_file():
                    print("No such file."); continue
                self.agent.call("POST", "/v1/files/put", {"sess": self.sess, "share": share,  # type: ignore[union-attr]
                    "path": (rel + "/" + src.name).strip("/"),
                    "data": base64.b64encode(src.read_bytes()).decode()})
                print("Uploaded.")

    # ---- the local vault (works with no network) ----

    def vault_menu(self) -> None:
        if not self.vault.exists:
            if ask("No vault on this pen yet. Create one? (y/n)", "y").lower() != "y":
                return
            p = secret("Choose a vault passphrase")
            if p != secret("Repeat"):
                print("They didn't match."); return
            self.vault.create(p)
        if not self.vault.unlocked:
            try:
                self.vault.unlock(secret("Vault passphrase"))
            except VaultLocked:
                print("Wrong passphrase."); return
        while True:
            for e in self.vault.list():
                print(f"  {e['id'][:8]}  {e['name']}  ({e['size']} B)")
            c = menu("Vault (encrypted files on the pen)",
                     [("a", "add a file"), ("x", "extract a file"), ("r", "remove a file"), ("b", "back")])
            if c == "b":
                self.vault.lock(); return
            elif c == "a":
                src = Path(ask("file to store"))
                if src.is_file():
                    self.vault.add_path(src); print("Stored, encrypted.")
                else:
                    print("No such file.")
            elif c == "x":
                fid = _match(self.vault, ask("id (first 8 chars)"))
                if fid:
                    out = self.vault.extract(fid, TEMP)
                    print(f"Extracted to {out} (temp; wiped on exit). Move it where you want.")
            elif c == "r":
                fid = _match(self.vault, ask("id to remove"))
                if fid:
                    self.vault.remove(fid); print("Removed.")


def _match(vault: Vault, prefix: str) -> str | None:
    hits = [e["id"] for e in vault.list() if e["id"].startswith(prefix)]
    if len(hits) == 1:
        return hits[0]
    print("No single match." if hits else "Not found.")
    return None


def _load_workspace_cfg() -> dict[str, Any]:
    import tomllib
    path = PEN_DIR / "workspace.toml"
    if path.exists():
        try:
            return tomllib.loads(path.read_text())
        except Exception:  # noqa: BLE001
            pass
    return {}


def _bundled_moonlight() -> str | None:
    for name in ("moonlight", "moonlight.exe", "Moonlight.exe"):
        cand = PEN_DIR / "tools" / name
        if cand.exists():
            return str(cand)
    return None


# --------------------------------------------------------------------------- top-level loop


def main() -> None:
    pen = Pen()
    print("Homelab Pen — portable, Mode 1. Nothing is installed on this computer; the pen's "
          "temp files are wiped when you quit.")
    try:
        while True:
            connected = bool(pen.sess)
            base = [("c", "Connect (level: view/files/shell)")] if not connected else [
                ("d", "Dashboard"), ("r", "Remote desktop"), ("t", "Terminal"),
                ("f", "Files"), ("x", "Disconnect")]
            c = menu("Connected: " + (pen.level if connected else "no"),
                     base + [("v", "Vault (files on the pen)"), ("w", "Portable workspace (VM / RustDesk)"),
                             ("s", "Setup / re-pair"), ("q", "Quit")])
            if c == "q":
                break
            try:
                if c == "s":
                    pen.setup()
                elif c == "v":
                    pen.vault_menu()
                elif c == "w":
                    pen.workspace_menu()
                elif not connected and c == "c":
                    lvl = ask("Level (view/files/shell)", "files")
                    pen.connect(lvl if lvl in LEVELS else "files")
                elif connected and c == "d":
                    pen.dashboard()
                elif connected and c == "r":
                    pen.remote_desktop()
                elif connected and c == "t":
                    pen.terminal()
                elif connected and c == "f":
                    pen.files()
                elif connected and c == "x":
                    pen.disconnect(); print("Disconnected.")
            except EOFError:
                raise
            except Exception as e:  # noqa: BLE001 - a lost network or a mistyped number must not end the session
                print(f"error: {getattr(e, 'detail', '') or e}")
    finally:
        pen.disconnect()
        _cleanup()
        print("Bye — pen temp folder wiped.")


if __name__ == "__main__":
    main()
