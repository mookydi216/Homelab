"""Round 4 #15 hardware advisor: suggest the upgrade that would help THIS machine, from its own numbers.

`advise(history, usb_disks, io_pressure)` -> [{part, why, gain}] best first. Inputs: the 14 days of samples from anomaly_radar (load,
mem_free_pct, fast_free_gb, hdd_free_gb), the rotational disks found on a USB 2 link, and the share of time tasks wait for the disk.
Pure logic + tests; `usb_slow_disks()` reads /sys (Linux) and `io_pressure()` reads /proc/pressure/io.
"""

from __future__ import annotations

import statistics
from pathlib import Path
from typing import Any


def usb_slow_disks(sys_block: Path = Path("/sys/block")) -> list[dict[str, Any]]:
    """Block devices behind a USB link of 480 Mbit/s or less."""
    out = []
    for dev in sorted(sys_block.glob("sd*")):
        try:
            real = (dev / "device").resolve()
            parts = real.parts
            if "usb" not in "/".join(parts):
                continue
            # walk up to the USB device that has a `speed` file
            p = real
            speed = ""
            for _ in range(8):
                if (p / "speed").is_file():
                    speed = (p / "speed").read_text().strip()
                    break
                p = p.parent
            rot = (dev / "queue/rotational").read_text().strip() == "1"
            if speed and float(speed) <= 480:
                out.append({"dev": dev.name, "speed_mbit": float(speed), "rotational": rot})
        except (OSError, ValueError):
            continue
    return out


def io_pressure(path: str = "/proc/pressure/io") -> float:
    """Percent of the last 5 minutes in which tasks waited for disk (some avg300)."""
    try:
        for part in Path(path).read_text().splitlines()[0].split():
            if part.startswith("avg300="):
                return float(part.split("=")[1])
    except (OSError, ValueError, IndexError):
        pass
    return 0.0


def advise(history: list[dict[str, float]], usb_disks: list[dict[str, Any]], io_wait_pct: float) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for d in usb_disks:
        if io_wait_pct >= 20:
            out.append({"part": f"USB 3 cable or adapter for {d['dev']}", "gain": "5 to 10 times faster reads and writes",
                        "why": f"{d['dev']} runs at {int(d['speed_mbit'])} Mbit/s (USB 2) and tasks wait for the disk {io_wait_pct:.0f} % of the time."})
    col = lambda k: [float(h[k]) for h in history if k in h]  # noqa: E731
    mem = col("mem_free_pct")
    if len(mem) >= 100 and statistics.fmean(mem) < 12:
        out.append({"part": "More RAM (32 GB)", "gain": "fewer slowdowns when builds, Immich and Jellyfin run together",
                    "why": f"Free memory averages {statistics.fmean(mem):.0f} % over the last days."})
    fast = col("fast_free_gb")
    if len(fast) >= 100 and statistics.fmean(fast) < 12:
        out.append({"part": "Bigger NVMe SSD or move cache to the big drive", "gain": "room for builds and the hot library cache",
                    "why": f"/fast has {statistics.fmean(fast):.0f} GB free on average."})
    hdd = col("hdd_free_gb")
    if len(hdd) >= 100 and statistics.fmean(hdd) < 100:
        out.append({"part": "A second large drive", "gain": "room for films and manga", "why": f"The big drive has {statistics.fmean(hdd):.0f} GB free on average."})
    return out
