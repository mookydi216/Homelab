#!/usr/bin/env python3
"""Provision a USB stick as a Homelab Pen — one command, run on your home PC with the pen plugged in.

It copies the pen app onto the stick, bundles the crypto wheels for an offline first run, writes a
launcher you start by hand, and pre-seeds the agent's address so setup only asks you for a password. It can
either KEEP whatever else is on the stick or WIPE it first.

    python provision.py <usb-path> [--wipe] [--base http://192.168.1.50:8791] [--name "Travel Pen"]
    python provision.py E:\\            --wipe          # Windows, erase the stick first
    python provision.py /media/me/USB   --base http://...:8791

Nothing here is stealthy: the pen leaves no trace on a borrowed PC by design, and this only writes to
the stick you name. It never touches the rest of your computer.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent
APP_FILES = [
    "pen.py", "webui.py", "core.py", "channel.py", "identity.py", "vault.py", "workspace.py",
    "run.sh", "run.bat", "Start Homelab Pen.bat", "homelab-pen.desktop",
    "workspace.example.toml", "README.md",
]
SKIP = {"__pycache__", ".runtime", "device.json", "device.bin", "preseed.json", "provision.py",
        "test_pen.py", "test_integration.py"}


def ask(q: str) -> bool:
    return input(f"{q} [y/N] ").strip().lower().startswith("y")


def wipe(dst: Path) -> None:
    print(f"\n!!  This ERASES everything on {dst}.")
    if not ask("Type y to erase it"):
        print("Keeping the stick's contents."); return
    for child in dst.iterdir():
        if child.name.lower() in ("system volume information", "$recycle.bin"):
            continue
        try:
            shutil.rmtree(child) if child.is_dir() else child.unlink()
        except OSError as e:
            print(f"  (couldn't remove {child.name}: {e})")
    print("Erased.")


def copy_app(pen_dir: Path) -> None:
    pen_dir.mkdir(parents=True, exist_ok=True)
    for name in APP_FILES:
        s = SRC / name
        if s.exists():
            shutil.copy2(s, pen_dir / name)
    tools_src = SRC / "tools"
    if tools_src.is_dir():
        shutil.copytree(tools_src, pen_dir / "tools", dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(*SKIP))
    print(f"Copied the pen app to {pen_dir}")


def bundle_wheels(pen_dir: Path) -> None:
    wheels = pen_dir / "wheels"
    wheels.mkdir(exist_ok=True)
    print("Downloading the crypto wheels for an offline first run…")
    try:
        subprocess.run([sys.executable, "-m", "pip", "download", "-q", "cryptography", "-d", str(wheels)],
                       check=True)
        print(f"  bundled offline wheels in {wheels}")
    except Exception as e:  # noqa: BLE001
        print(f"  (skipped wheels: {e}; the pen will fetch cryptography online on first run)")


def embed_runtime(pen_dir: Path) -> None:
    """Put a self-contained Python on the pen (Windows) so it runs INSTANTLY on any borrowed PC -
    no slow/fragile venv build per machine. Done once, here, where there's internet."""
    ps1 = pen_dir / "tools" / "fetch-runtime.ps1"
    if os.name != "nt" or not ps1.exists():
        return
    print("Embedding a self-contained Python on the pen (one-time; makes it instant everywhere)...")
    try:
        # Bulk-copying packages onto a slow USB stick can take several minutes; cap it so a
        # genuinely stuck run can't block forever (the pen still works via its venv fallback).
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1)],
                       check=True, timeout=1800)
    except Exception as e:  # noqa: BLE001
        print(f"  (couldn't embed the runtime: {e}; the pen will build one on first use instead)")
        return
    # Confirm the embedded Python can actually import cryptography before claiming success.
    embed_py = pen_dir / ".runtime-embed" / "python.exe"
    if embed_py.exists():
        try:
            subprocess.run([str(embed_py), "-c", "import cryptography"], check=True, timeout=300)
            print("  embedded runtime ready - the pen needs nothing on the borrowed PC.")
        except Exception as e:  # noqa: BLE001
            print(f"  (embedded runtime installed but cryptography did not import: {e}; "
                  "the pen will build one on first use instead)")
    else:
        print("  (embedded runtime not found after setup; the pen will build one on first use)")


def fetch_tools(pen_dir: Path) -> None:
    """Download the portable helper tools (RustDesk, Moonlight, QEMU) onto the pen so the Remote
    desktop / Linux VM features work on a borrowed PC with nothing installed. Windows only; large."""
    ps1 = pen_dir / "tools" / "fetch-tools.ps1"
    if os.name != "nt" or not ps1.exists():
        return
    print("Fetching portable tools (RustDesk / Moonlight / QEMU) — large, one time...")
    try:
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1)],
                       check=False, timeout=3600)
    except Exception as e:  # noqa: BLE001
        print(f"  (couldn't fetch the tools: {e}; run tools/fetch-tools.ps1 on the pen later)")


def write_launcher(root: Path, pen_rel: str) -> None:
    # A root launcher you start by hand. No autorun.inf: the pen never starts by itself.
    old = root / "autorun.inf"
    if old.exists():
        old.unlink()
    (root / "Start Homelab Pen.bat").write_text(
        "@echo off\r\n"
        f"cd /d \"%~dp0{pen_rel}\"\r\n"
        "call run.bat %*\r\n", encoding="utf-8")


def preseed(pen_dir: Path, base: str, name: str) -> None:
    data = {k: v for k, v in {"base": base, "name": name}.items() if v}
    if data:
        (pen_dir / "preseed.json").write_text(json.dumps(data, indent=2))
        print(f"Pre-seeded {', '.join(data)} — setup will fill these in for you.")


def main() -> None:
    ap = argparse.ArgumentParser(description="Provision a USB stick as a Homelab Pen.")
    ap.add_argument("usb", help="the mounted USB path, e.g. E:\\ or /media/you/USB")
    ap.add_argument("--wipe", action="store_true", help="erase the stick first (otherwise keep its files)")
    ap.add_argument("--base", default="", help="the agent's address to pre-seed, e.g. http://192.168.1.50:8791")
    ap.add_argument("--name", default="Travel Pen", help="a name for this pen")
    ap.add_argument("--no-wheels", action="store_true", help="don't bundle offline crypto wheels")
    ap.add_argument("--no-embed", action="store_true", help="don't put a self-contained Python on the pen (Windows)")
    ap.add_argument("--no-tools", action="store_true", help="don't download the portable helper tools (RustDesk/Moonlight/QEMU)")
    args = ap.parse_args()

    dst = Path(args.usb)
    if not dst.is_dir():
        sys.exit(f"{dst} is not a folder. Plug in the stick and give its mounted path.")

    if args.wipe:
        wipe(dst)

    pen_rel = "homelab-pen"
    pen_dir = dst / pen_rel
    copy_app(pen_dir)
    if not args.no_wheels:
        bundle_wheels(pen_dir)
    write_launcher(dst, pen_rel)
    preseed(pen_dir, args.base.strip(), args.name.strip())
    if not args.no_embed:
        embed_runtime(pen_dir)
    if not args.no_tools:
        fetch_tools(pen_dir)

    print("\nDone. On this pen:")
    print("  • Windows: open the stick and run 'Start Homelab Pen.bat'  (Linux/macOS: homelab-pen/run.sh)")
    print("  • It opens in your browser. Enter the five pairing words and ONE password, then approve on")
    print("    your phone/watch. That same password unlocks the pen and your home from now on.")
    print("  • Set the same password on the agent once:  python agent.py password")


if __name__ == "__main__":
    main()
