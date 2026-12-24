#!/usr/bin/env python3
"""One installer for the Homelab agent — Linux, macOS or Windows.

Run it from the agent folder (it's also carried on the pen):

    python3 setup-server.py        (Linux / macOS)
    python  setup-server.py        (Windows — it will ask for Administrator)

It asks what you want (name, shared folders, terminal on/off), writes
config.toml, then runs the right system installer for your OS:
  * Linux/macOS -> install.sh      (service, Wake-on-LAN, sudoers, cloudflared, all tools)
  * Windows     -> install-windows.ps1 (Sunshine, Wake-on-LAN, firewall, startup task)
Finally it prints the pairing words for your watch / phone / pen.

Nothing here is silent: it prompts before anything that needs your password or admin rights.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "config.toml"


def ask(prompt: str, default: str = "") -> str:
    out = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    return out or default


def quoted(text: str) -> str:
    """A TOML string: a Windows path is full of backslashes, a name may hold a quote."""
    return json.dumps(text, ensure_ascii=False)


def yes(prompt: str, default: bool = False) -> bool:
    d = "Y/n" if default else "y/N"
    out = input(f"{prompt} ({d}): ").strip().lower()
    return default if not out else out.startswith("y")


def build_config() -> bool:
    """Write config.toml from a few questions. Returns True when it did (a fresh install)."""
    if CONFIG.exists():
        print(f"\nKeeping your existing {CONFIG.name} (delete it to reconfigure from scratch).")
        return False
    print("\n— Settings —")
    import socket
    name = ask("A name for this computer", socket.gethostname())
    tunnel = ask("Access away from home: quick (free tunnel) / none (home Wi-Fi only)", "quick")
    shell = yes("Allow a remote terminal from the pen? (off is safer)", False)

    shares = []
    if yes("Add a shared folder the pen/phone can browse?", True):
        while True:
            path = ask("  Folder path (e.g. ~/share)")
            if path:
                sh_name = ask("  Name for it", Path(os.path.expanduser(path)).name or "Share")
                writable = yes("  Allow uploads/changes to it?", True)
                shares.append((sh_name, os.path.expanduser(path), writable))
            if not yes("Add another folder?", False):
                break

    # All top-level keys first, then tables (TOML requires this order).
    lines = [
        f"name = {quoted(name)}",
        "port = 8791",
        f"tunnel = {quoted(tunnel)}",
        f'token = "{secrets.token_urlsafe(24)}"',
        "claude = true",
        "auto_apps = true",
        "disk_alert_percent = 90",
        "temp_alert_c = 85",
        f"shell = {'true' if shell else 'false'}",
    ]
    for sh_name, path, writable in shares:
        lines += ["", "[[shares]]", f"name = {quoted(sh_name)}", f"path = {quoted(path)}",
                  f"writable = {'true' if writable else 'false'}"]
    CONFIG.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(CONFIG, 0o600)
    except OSError:
        pass
    print(f"  wrote {CONFIG}")
    return True


def run_platform_installer(fresh: bool) -> None:
    print("\n— System install —")
    if os.name == "nt":
        ps1 = HERE / "install-windows.ps1"
        print("Launching the Windows installer (it will ask for Administrator)…")
        cmd = ("Start-Process powershell -Verb RunAs -Wait -ArgumentList "
               f"'-ExecutionPolicy','Bypass','-File','{ps1}'")
        subprocess.run(["powershell", "-NoProfile", "-Command", cmd], check=False)
        # Pairing words, once the service is up.
        print("\n— Pairing words —")
        subprocess.run([sys.executable, str(HERE / "agent.py"), "pair"], check=False)
    else:
        sh = HERE / "install.sh"
        os.chmod(sh, 0o755)
        print("Running install.sh (it will ask for your sudo password where needed)…\n")
        # The config we just wrote still counts as a fresh install (all questions), not a re-run.
        env = {**os.environ, "HOMELAB_FRESH": "1" if fresh else "0"}
        subprocess.run(["bash", str(sh)], check=False, env=env)  # install.sh prints pairing words itself


def main() -> None:
    print("=" * 56)
    print("  Homelab agent — one-step install")
    print("=" * 56)
    if sys.version_info < (3, 11):
        print("Python 3.11+ is required."); sys.exit(1)
    # Both platform installers ask for the pen's home password themselves on a fresh install.
    run_platform_installer(build_config())
    print("\nDone. Add the server on your watch/phone with the words above, or set up the pen.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nCancelled.")
