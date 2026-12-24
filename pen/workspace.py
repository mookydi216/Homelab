"""Portable workspaces you can launch from the pen, on a borrowed computer, without a
reboot and without installing anything on the host.

Two honest options, because "a full desktop OS from a stick while the host keeps running"
can only mean one of these:

  * **Linux VM (QEMU).** A real Linux desktop in a window, booted from a disk image ON THE
    PEN. Installed apps and settings persist in that image (`vm/<name>.qcow2`). No reboot,
    the host keeps running. You drop a portable QEMU in `pen/tools/` (or have it on PATH).
    Speed is limited by the USB — use a USB 3.x SSD, not a cheap flash stick — and hardware
    acceleration needs privileges the borrowed PC may not give (then it falls back to slow
    software emulation). A **Windows** guest is possible the same way but is heavy and
    licence-restricted, so this helper targets Linux.

  * **RustDesk to your own PC.** Often the better answer: don't drag an OS around — leave
    your real desktop at home and reach it. A portable RustDesk in `pen/tools/` connects to
    your home machine's RustDesk ID. Your apps, your files, full speed, nothing to persist
    on the pen.

Neither installs on the host. QEMU writes only to the pen image; RustDesk is pointed at a
config kept on the pen. What little either leaves in the host's temp is covered by the
pen's own temp-folder wipe on exit.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def find_tool(pen_dir: Path, names: list[str]) -> str | None:
    """Prefer a portable copy on the pen (pen/tools, or pen/tools/qemu), else whatever is on PATH."""
    for d in (pen_dir / "tools", pen_dir / "tools" / "qemu"):
        for name in names:
            cand = d / name
            if cand.exists():
                return str(cand)
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def default_accel() -> str:
    if sys.platform == "win32":
        return "whpx"          # needs Hyper-V / Windows Hypervisor Platform (privileged)
    if sys.platform == "darwin":
        return "hvf"
    return "kvm" if os.path.exists("/dev/kvm") else "tcg"


def qemu_argv(qemu: str, cfg: dict[str, Any], disk: Path, iso: str | None) -> list[str]:
    """Build the QEMU command for a persistent Linux VM booted from the pen."""
    accel = str(cfg.get("accel") or default_accel())
    argv = [
        qemu,
        "-name", str(cfg.get("name", "pen-linux")),
        "-m", str(cfg.get("ram_mb", 4096)),
        "-smp", str(cfg.get("cpus", 2)),
        "-accel", "tcg,thread=multi" if accel == "tcg" else accel,
        "-drive", f"file={disk},if=virtio,format=qcow2",
        "-device", "virtio-net,netdev=n0",
        "-netdev", "user,id=n0",      # host NAT: the VM gets internet, no host config needed
        "-vga", "virtio",
        "-display", str(cfg.get("display", "sdl" if sys.platform != "darwin" else "cocoa")),
        "-usb", "-device", "usb-tablet",   # pointer that tracks the host cursor
    ]
    if accel != "tcg":
        argv += ["-accel", "tcg,thread=multi"]  # QEMU takes the first that works: slow, but it starts on a PC that refuses the other
    if iso:
        argv += ["-cdrom", iso, "-boot", "menu=on"]
    return argv


def rustdesk_argv(rustdesk: str, cfg: dict[str, Any]) -> list[str]:
    """Build the RustDesk command, optionally auto-connecting to your home PC's ID."""
    argv = [rustdesk]
    peer = str(cfg.get("peer_id", "")).strip()
    if peer:
        argv += ["--connect", peer]
    return argv


class Workspace:
    def __init__(self, pen_dir: Path, cfg: dict[str, Any]) -> None:
        self.pen_dir = pen_dir
        self.cfg = cfg

    # ---- Linux VM ----

    def linux_vm(self, log=print, confirm=lambda q: True) -> None:
        vm_cfg = self.cfg.get("linux", {}) or {}
        qemu = find_tool(self.pen_dir, ["qemu-system-x86_64", "qemu-system-x86_64.exe"])
        if not qemu:
            log("QEMU isn't on this computer or the pen. Put a portable QEMU in pen/tools/, "
                "or install it. (It runs the Linux desktop in a window; the host keeps running.)")
            return
        vmdir = self.pen_dir / "vm"
        vmdir.mkdir(exist_ok=True)
        disk = vmdir / (str(vm_cfg.get("name", "pen-linux")) + ".qcow2")
        iso = str(vm_cfg.get("iso", "")).strip() or None
        if iso and not Path(iso).is_absolute():
            iso = str((self.pen_dir / iso))

        installing = False
        if not disk.exists():
            size = str(vm_cfg.get("disk_gb", 20)) + "G"
            if not confirm(f"No VM image yet. Create a {size} persistent image on the pen"
                           f"{' and boot the installer ISO' if iso else ''}?"):
                return
            qemu_img = find_tool(self.pen_dir, ["qemu-img", "qemu-img.exe"]) or "qemu-img"
            subprocess.run([qemu_img, "create", "-f", "qcow2", str(disk), size], check=True)
            if not iso:
                log("Image created. Set linux.iso in workspace.toml to a Linux ISO to install, "
                    "then launch again.")
                return
            installing = True
            log("Booting the installer. Install Linux onto the virtual disk; it persists on the pen.")

        argv = qemu_argv(qemu, vm_cfg, disk, iso if installing else None)
        log(f"Starting the Linux VM ({vm_cfg.get('accel') or default_accel()} acceleration). "
            "Close its window to stop. Everything you install stays in the pen image.")
        subprocess.Popen(argv, cwd=str(self.pen_dir))

    # ---- RustDesk to home ----

    def rustdesk(self, log=print) -> None:
        rd = find_tool(self.pen_dir, ["rustdesk", "rustdesk.exe", "RustDesk.exe"])
        if not rd:
            log("RustDesk isn't on this computer or the pen. Put a portable RustDesk in "
                "pen/tools/ to reach your home PC without installing anything here.")
            return
        rd_cfg = self.cfg.get("rustdesk", {}) or {}
        # Keep RustDesk's config on the pen so nothing is left in the host's profile.
        env = dict(os.environ)
        cfg_dir = self.pen_dir / "rustdesk-config"
        cfg_dir.mkdir(exist_ok=True)
        if sys.platform == "win32":
            env["APPDATA"] = str(cfg_dir)
        else:
            env["XDG_CONFIG_HOME"] = str(cfg_dir)
        peer = str(rd_cfg.get("peer_id", "")).strip()
        log(f"Launching RustDesk{f' → {peer}' if peer else ''}. Enter your home PC's one-time "
            "code when asked (or set a permanent password on the home side).")
        subprocess.Popen(rustdesk_argv(rd, rd_cfg), env=env, cwd=str(self.pen_dir))
