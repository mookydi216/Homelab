#!/usr/bin/env python3
"""Make a Homelab Pen — the easy, one-click way.

Double-click `make-pen.bat` (Windows) or run `./make-pen.sh` (Linux/macOS) and this walks you
through it, asking only for what it genuinely needs and guessing everything it can:

  * finds the USB stick for you (and asks which, only if there's more than one),
  * fills in your agent's address automatically (tunnel if you have one, else home Wi-Fi),
  * keeps the stick's other files unless you choose to wipe it,
  * then copies the app, bundles the offline crypto, writes the launcher and (on Windows) a
    self-contained Python, and pre-seeds the address so the pen's own setup only asks for a password.

It's a friendly front-end to `provision.py` (which stays the scriptable, flag-driven version).
Nothing here is stealthy and it only ever writes to the one stick you confirm.
"""
from __future__ import annotations

import ipaddress
import os
import socket
import sys
from pathlib import Path

# The embeddable/venv Python used around here can start with this folder off sys.path; make
# sure our sibling modules (provision) import regardless of how we were launched.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import provision  # noqa: E402  (after the sys.path fix above)

HERE = Path(__file__).resolve().parent


# ---- small input helpers ----------------------------------------------------
def ask(prompt: str, default: str = "") -> str:
    """Ask a question; Enter accepts the default (shown in brackets)."""
    suffix = f" [{default}]" if default else ""
    try:
        got = input(f"{prompt}{suffix}: ").strip()
    except EOFError:
        got = ""
    return got or default


def ask_yes(prompt: str, default_yes: bool = False) -> bool:
    d = "Y/n" if default_yes else "y/N"
    try:
        got = input(f"{prompt} [{d}] ").strip().lower()
    except EOFError:
        got = ""
    if not got:
        return default_yes
    return got.startswith("y")


def choose(prompt: str, options: list[str]) -> int:
    """Pick one of several options by number. Returns the chosen index."""
    for i, o in enumerate(options, 1):
        print(f"   {i}) {o}")
    while True:
        got = input(f"{prompt} [1-{len(options)}]: ").strip()
        if got.isdigit() and 1 <= int(got) <= len(options):
            return int(got) - 1
        print("   Please type one of the numbers shown.")


# ---- USB detection ----------------------------------------------------------
def removable_drives_windows() -> list[str]:
    """Drive letters whose type is 'removable' (USB sticks), via the Win32 API (no shell-out)."""
    import ctypes

    DRIVE_REMOVABLE = 2
    k32 = ctypes.windll.kernel32
    drives: list[str] = []
    mask = k32.GetLogicalDrives()
    for i in range(26):
        if not (mask >> i) & 1:
            continue
        root = f"{chr(ord('A') + i)}:\\"
        if k32.GetDriveTypeW(ctypes.c_wchar_p(root)) == DRIVE_REMOVABLE:
            drives.append(root)
    return drives


def removable_drives_posix() -> list[str]:
    """Likely USB mount points on Linux/macOS: /media/<user>/*, /run/media/<user>/*, /Volumes/*."""
    found: list[str] = []
    bases = [Path("/media"), Path("/run/media"), Path("/Volumes")]
    user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
    for base in bases:
        if not base.is_dir():
            continue
        # /media/<user>/<label> and /media/<label>
        candidates = []
        for child in base.iterdir():
            if child.name == user and child.is_dir():
                candidates += [c for c in child.iterdir() if c.is_dir()]
            elif child.is_dir():
                candidates.append(child)
        for c in candidates:
            # mounted ones only: a left-over folder in /media is on this computer's own disk, and the stick may get wiped
            if c.name != "Macintosh HD" and os.path.ismount(str(c)):
                found.append(str(c))
    return list(dict.fromkeys(found))


def find_usb() -> str | None:
    """Return a confirmed USB path, or None if the user gives up."""
    while True:
        drives = removable_drives_windows() if os.name == "nt" else removable_drives_posix()
        if len(drives) == 1:
            d = drives[0]
            if ask_yes(f"Found a removable drive at {d}  — use this one?", default_yes=True):
                return d
            # fall through to manual
        elif len(drives) > 1:
            print("\nMore than one removable drive is plugged in:")
            idx = choose("Which one is the pen?", drives + ["(type a path myself)"])
            if idx < len(drives):
                return drives[idx]
        else:
            print("\nNo USB stick detected.")

        # Manual / retry path.
        print("Plug in the stick (or wait for it to mount), then:")
        opts = ["Look again", "Type the path myself", "Cancel"]
        pick = choose("What now?", opts)
        if pick == 0:
            continue
        if pick == 1:
            p = ask("USB path (e.g. E:\\ or /media/you/USB)")
            if p and Path(p).is_dir():
                return p
            print(f"   {p!r} isn't a folder I can see — try again.")
            continue
        return None


# ---- agent address detection ------------------------------------------------
def lan_ip() -> str | None:
    """This machine's primary LAN IP (no traffic actually leaves; it just picks the route)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        ipaddress.ip_address(ip)
        return ip
    except Exception:
        return None


def agent_dirs() -> list[Path]:
    """Places the agent might live, best-guess order."""
    cands = [
        HERE.parent / "agent",                      # repo layout: homelab-watch/agent
        Path(r"C:\ProgramData\HomelabAgent"),       # Windows live install
        Path.home() / "homelab-agent",              # a common manual spot
        Path.home() / "homelab-watch" / "agent",
    ]
    out, seen = [], set()
    for c in cands:
        try:
            r = c.resolve()
        except Exception:
            r = c
        if r not in seen and c.is_dir():
            seen.add(r); out.append(c)
    return out


def read_toml_port(cfg: Path) -> int:
    try:
        import tomllib
        return int(tomllib.loads(cfg.read_text(encoding="utf-8")).get("port", 8791))
    except Exception:
        # tolerate a very simple `port = NNNN` line without a TOML parser
        try:
            for line in cfg.read_text(errors="ignore").splitlines():
                s = line.strip()
                if s.startswith("port") and "=" in s:
                    return int(s.split("=", 1)[1].split("#", 1)[0].strip())
        except Exception:
            pass
        return 8791


def detect_bases() -> list[str]:
    """Candidate agent addresses, best-first: a live tunnel URL, then home-Wi-Fi URLs."""
    bases: list[str] = []
    port = 8791
    for d in agent_dirs():
        tun = d / "tunnel-url.txt"
        if tun.is_file():
            u = tun.read_text(errors="ignore").strip()
            if u.startswith("http"):
                bases.append(u)
        cfg = d / "config.toml"
        if cfg.is_file():
            port = read_toml_port(cfg)
    ip = lan_ip()
    if ip:
        bases.append(f"http://{ip}:{port}")
    return list(dict.fromkeys(bases))


def choose_base() -> str:
    bases = detect_bases()
    print("\nHow will the pen reach your home agent?")
    print("  (A permanent tunnel on your own domain is best for a borrowed PC — but any of these work;")
    print("   back on home Wi-Fi the pen can relearn the address.)")
    options = bases + ["(type a different address)"]
    idx = choose("Pick the address to pre-seed", options)
    if idx < len(bases):
        return bases[idx]
    return ask("Agent address (e.g. https://homelab.yourdomain.com)")


# ---- the flow ---------------------------------------------------------------
def main() -> None:
    print("=" * 68)
    print("  Make a Homelab Pen")
    print("=" * 68)
    print("I'll find the stick and your agent address, then build the pen.\n")

    dst = find_usb()
    if not dst:
        print("\nCancelled — nothing was written.")
        return
    dst_path = Path(dst)

    name = ask("\nA name for this pen", default="Travel Pen")
    base = choose_base()

    wipe = ask_yes(f"\nErase everything on {dst} first? (No = keep your other files)", default_yes=False)

    print("\n" + "-" * 68)
    print(f"  Stick:   {dst}")
    print(f"  Name:    {name}")
    print(f"  Agent:   {base or '(none — you can set it on the pen)'}")
    print(f"  Files:   {'ERASE the stick first' if wipe else 'keep your other files'}")
    print("-" * 68)
    if not ask_yes("Make the pen now?", default_yes=True):
        print("Cancelled — nothing was written.")
        return

    # --- do it, reusing provision.py's building blocks ---
    if wipe:
        provision.wipe(dst_path)

    pen_rel = "homelab-pen"
    pen_dir = dst_path / pen_rel
    provision.copy_app(pen_dir)
    provision.bundle_wheels(pen_dir)
    provision.write_launcher(dst_path, pen_rel)
    provision.preseed(pen_dir, base.strip(), name.strip())
    provision.embed_runtime(pen_dir)  # no-op off Windows / if the runtime script is absent
    provision.fetch_tools(pen_dir)    # RustDesk / Moonlight / QEMU portable (Windows; large, one time)

    print("\n" + "=" * 68)
    print("  Done! Your pen is ready.")
    print("=" * 68)
    print("Next, enrol it ONCE (do this at home):")
    print("  1. Open the stick and run 'Start Homelab Pen.bat' (Windows) or homelab-pen/run.sh.")
    print("  2. A page opens in your browser with the address already filled in.")
    print("  3. Enter the five pairing words, a name, and ONE password, then approve on your watch/phone.")
    print("     (Get the five words on the agent PC: run 'pair.bat', or  agent.py pair.)")
    print("     Set the SAME password on the agent once:  agent.py password")
    print("\nAfter that, on any borrowed PC: plug in, run the launcher, pick a level, type your one")
    print("password, approve on your watch/phone. Quitting wipes its temp folder — nothing is left behind.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nCancelled.")
