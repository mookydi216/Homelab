"""H3 firmware hub, the safe half: find the boards plugged into the server and say what they are. It never flashes anything.

`describe(ports)` classifies pyserial's port list by USB vendor/product (Espressif, CH340, CP210x, FTDI, Nordic/Adafruit, ...), marks the ports another
service holds (the Meshtastic radio bridge), and gives the next safe step. `chip_id_cmd(port)` is the exact read-only esptool command used to identify an
ESP chip on a free port. Build / flash / erase stay a separate, owner-approved step (use the errands plan-then-approve pattern + second_opinion).
"""

from __future__ import annotations

from typing import Any

VENDORS = {0x303A: ("Espressif", "esp32"), 0x1A86: ("CH340 USB-serial", "esp32/esp8266 board"), 0x10C4: ("CP210x USB-serial", "esp32/esp8266 board"),
           0x0403: ("FTDI", "serial adapter"), 0x239A: ("Adafruit / nRF52", "nrf52"), 0x1915: ("Nordic", "nrf52"), 0x2886: ("Seeed", "nrf52 / rp2040"),
           0x2E8A: ("Raspberry Pi", "rp2040")}


def describe(ports: list[dict[str, Any]], held: set[str] | None = None) -> list[dict[str, Any]]:
    """ports: [{device, vid, pid, description, serial?}] -> [{device, vendor, family, description, busy, next}] for USB boards only."""
    held = held or set()
    out = []
    for p in ports:
        vid = p.get("vid")
        if not vid:
            continue                                   # built-in /dev/ttyS* ports and the like
        vendor, family = VENDORS.get(int(vid), (f"USB {int(vid):04x}", "unknown"))
        busy = p["device"] in held
        out.append({"device": p["device"], "vendor": vendor, "family": family, "description": str(p.get("description") or ""),
                    "id": f"{int(vid):04x}:{int(p.get('pid') or 0):04x}", "busy": busy,
                    "next": "in use by the radio bridge - leave it alone" if busy else
                            ("Identify the chip (read-only)" if family.startswith("esp") else "Identify (not an ESP chip: use its own tool)")})
    return out


def chip_id_cmd(port: str, esptool: str) -> list[str]:
    if not port.startswith(("/dev/ttyUSB", "/dev/ttyACM")) or ".." in port:
        raise ValueError("not a USB serial port")
    return ["python3", esptool, "--port", port, "--before", "default_reset", "--after", "no_reset", "chip_id"]
