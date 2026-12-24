"""Where each screen's VNC server lives (2026-11-26).

The web bridge (screen.py) already carries a host with every ticket. This small helper makes the target
list configurable so the gaming PC can be a screen without moving the server's own desktop, VM or
browser. ``gaming`` is only returned when a host is configured - an unpaired/off PC stays out of the
list instead of showing a broken button.
"""

from __future__ import annotations

from typing import Any

LOOPBACK = "127.0.0.1"
CONTROLLABLE = frozenset({"vm", "browser", "tor"})  # only these can be started/stopped by /v1/screen/{target}/{action}


def build(screen_cfg: dict[str, Any], gaming_host: str, vnc_port: int, browser_port: int,
          vm_port: int, tor_port: int = 5913) -> dict[str, tuple[str, int, str]]:
    """target -> (host, port, password). The first three targets keep their old loopback behavior."""
    out: dict[str, tuple[str, int, str]] = {
        "pc": (LOOPBACK, int(vnc_port), str(screen_cfg.get("vnc_password", ""))),
        "vm": (LOOPBACK, int(vm_port), ""),
        "browser": (LOOPBACK, int(browser_port), ""),
        # 2026-11-30: Tor Browser lives in its own small container, but the phone sees it like any other screen.
        "tor": (LOOPBACK, int(tor_port), ""),
    }
    host = str(gaming_host or "").strip()
    if host:
        out["gaming"] = (host, int(screen_cfg.get("gaming_vnc_port", 5900)),
                         str(screen_cfg.get("gaming_vnc_password", "")))
    return out


def permission(target: str) -> str:
    """The gaming PC uses the existing `screen` permission - no saved accounts need migrating."""
    if target == "vm":
        return "vm"
    if target in ("browser", "tor"):
        return "browser"   # an account that can use the remote browser can use Tor too; no account migration
    return "screen"
