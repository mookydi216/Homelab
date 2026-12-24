"""Physical TV link for the phone page: HDMI / DisplayPort outputs and HDMI-CEC.

The homelab server is connected directly to the TV, so this module controls the PC's physical outputs and,
where a CEC adapter is available, the TV itself: power on, standby, and "make this source active" (which makes
the TV switch to the HDMI input the server is on). DisplayPort has no CEC at all, so for a DP output we use
DDC/CI (`ddcutil setvcp 60`) when the display supports it and say plainly when it doesn't.

Nothing here pretends hardware exists: `link_state()` reports the configured ports, the displays the OS can
actually see, whether a CEC client/adapter is present, and whether DDC/CI is available. libCEC's `cec-client`
is expected on PATH (or at `cec_client` in [tv]); on a Raspberry Pi it works out of the box, on a PC it needs
a USB-CEC adapter.

  link_state()            full status for GET /v1/tv/link
  select(output, cec=…)   wake the TV + switch its input to the chosen HDMI port / change a DP input via DDC/CI
  cec_command(cmd, text)  on | standby | active_source | volume_up | volume_down | mute | osd
  detect()                displays currently seen by Windows (EnumDisplayMonitors) or Linux (xrandr --query)
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from typing import Any

PORT_RE = re.compile(r"^(?P<kind>hdmi|dp|displayport)(?P<n>[1-8])$")
# VCP 60 = input source. Standard values: DP1 0x0F, DP2 0x10, HDMI1 0x11, HDMI2 0x12 …
VCP_INPUT = {"hdmi1": 0x11, "hdmi2": 0x12, "hdmi3": 0x13, "hdmi4": 0x14,
             "dp1": 0x0F, "dp2": 0x10, "dp3": 0x1B, "dp4": 0x1C}

CEC_CMDS = {
    "on": "on 0", "power": "on 0", "power_on": "on 0", "wake": "on 0",
    "standby": "standby 0", "off": "standby 0", "power_off": "standby 0",
    "active_source": "as", "source": "as", "as": "as", "input": "as",
    "volume_up": "volup", "volup": "volup", "volume_down": "voldown", "voldown": "voldown",
    "mute": "mute",
}


class TvLinkError(Exception):
    """A friendly error the route turns into a 400 with a useful hint."""


def _cfg() -> dict[str, Any]:
    try:
        from server_config import CFG
    except Exception:  # noqa: BLE001 - unit tests can import this module on its own
        return {}
    return CFG.get("tv") or {}


def _int(v: Any, default: int) -> int:
    try:
        return max(1, min(8, int(v)))
    except (TypeError, ValueError):
        return default


def normalize(port: str) -> str:
    """'HDMI 1', 'hdmi1', 'displayport2' and 'DP2' all become 'hdmi1' / 'dp2'."""
    m = PORT_RE.match(str(port or "").strip().lower().replace(" ", "").replace("_", ""))
    if not m:
        raise TvLinkError("output must be an HDMI or DisplayPort number (hdmi1, dp1 …)")
    kind = "hdmi" if m.group("kind") == "hdmi" else "dp"
    return f"{kind}{m.group('n')}"


def port_list() -> list[dict[str, Any]]:
    c = _cfg()
    ports = []
    for n in range(1, _int(c.get("hdmi_ports"), 2) + 1):
        ports.append({"id": f"hdmi{n}", "label": f"HDMI {n}", "kind": "hdmi", "cec": True})
    for n in range(1, _int(c.get("dp_ports"), 1) + 1):
        ports.append({"id": f"dp{n}", "label": f"DisplayPort {n}", "kind": "displayport", "cec": False})
    return ports


def _run(cmd: list[str], *, stdin: str = "", timeout: int = 15) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=timeout, check=False)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except FileNotFoundError:
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    except OSError as e:  # noqa: BLE001
        return 1, str(e)


def detect() -> dict[str, Any]:
    """Which displays does the OS see right now (best effort, never raises)."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            found: list[dict[str, str]] = []
            cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                         ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
            def _each(_hmon: Any, _hdc: Any, _rect: Any, _data: Any) -> bool:  # noqa: ANN401
                found.append({"name": f"DISPLAY {len(found) + 1}"})
                return True
            user32.EnumDisplayMonitors(None, None, cb_type(_each), 0)
            return {"backend": "windows", "displays": found, "count": len(found)}
        except Exception as e:  # noqa: BLE001
            return {"backend": "windows", "displays": [], "count": 0, "error": str(e)[:120]}
    if shutil.which("xrandr"):
        code, out = _run(["xrandr", "--query"])
        if code == 0:
            displays = []
            for line in out.splitlines():
                m = re.match(r"^(\S+)\s+connected(?:\s+primary)?\s+(\d+x\d+[^ ]*)?", line)
                if m:
                    displays.append({"name": m.group(1), "mode": m.group(2) or ""})
            return {"backend": "xrandr", "displays": displays, "count": len(displays)}
    return {"backend": "none", "displays": [], "count": 0}


def cec_binary() -> str:
    return str(_cfg().get("cec_client") or "") or shutil.which("cec-client") or shutil.which("cec-client.exe") or ""


def cec_adapters() -> list[str]:
    b = cec_binary()
    if not b:
        return []
    code, out = _run([b, "-l"])
    if code:
        return []
    return [ln.strip()[:120] for ln in out.splitlines()
            if ln.strip() and not ln.lower().startswith(("no devices", "libcec", "===", "cec"))][:8]


def cec_command(command: str, text: str = "") -> dict[str, Any]:
    """Send one CEC command to the TV through libCEC's cec-client."""
    key = str(command or "").strip().lower()
    if key == "osd":
        raw = "osd " + (" ".join(str(text or "").split()) or "Homelab")[:60]      # one line: a second would be a second command
    elif key in CEC_CMDS:
        raw = CEC_CMDS[key]
    else:
        raise TvLinkError("unknown CEC command (on, standby, active_source, volume_up, volume_down, mute, osd)")
    b = cec_binary()
    if not b:
        raise TvLinkError("HDMI-CEC isn't available on this server: install libCEC (cec-client) and plug in a CEC adapter")
    code, out = _run([b, "-s", "-d", "1"], stdin=raw + "\n")
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    return {"ok": code == 0, "command": raw, "detail": lines[-1][:200] if lines else "",
            "hint": "" if code == 0 else "CEC failed - is a USB-CEC adapter connected to the server?"}


def select(output: str, *, cec: bool | None = None) -> dict[str, Any]:
    """Wake the TV and point it at the chosen physical output; report exactly what happened."""
    pid = normalize(output)
    ports = {p["id"]: p for p in port_list()}
    if pid not in ports:
        raise TvLinkError("that output isn't configured on this server (check [tv] hdmi_ports / dp_ports)")
    port = ports[pid]
    use_cec = bool(_cfg().get("cec_enabled", True)) if cec is None else bool(cec)
    actions: list[dict[str, Any]] = []
    hints: list[str] = []
    if use_cec and port["kind"] == "hdmi":
        for cmd in ("on", "active_source"):
            try:
                actions.append(cec_command(cmd))
            except TvLinkError as e:
                hints.append(str(e))
                break
        if not actions:
            hints.append("Switch the TV's HDMI input with its remote for now.")
    elif port["kind"] == "displayport":
        hints.append("DisplayPort carries no HDMI-CEC. Use the TV's Input button, or DDC/CI if the display supports it.")
        vcp = VCP_INPUT.get(pid)
        if vcp is not None and shutil.which("ddcutil"):
            code, out = _run(["ddcutil", "setvcp", "60", hex(vcp)])
            actions.append({"ok": code == 0, "command": f"ddcutil setvcp 60 {hex(vcp)}",
                            "detail": out.strip()[-200:], "hint": "" if code == 0 else "The display didn't accept DDC/CI"})
        else:
            hints.append("ddcutil isn't installed, so the DP input can't be changed from here.")
    else:
        hints.append("HDMI-CEC is off in TV settings; switch the input with the TV's remote.")
    return {"output": pid, "port": port, "actions": actions, "hints": hints}


def link_state() -> dict[str, Any]:
    c = _cfg()
    try:
        output = normalize(c.get("output") or "hdmi1")
    except TvLinkError:
        output = "hdmi1"
    detected = detect()
    ports = port_list()
    for p in ports:
        p["selected"] = p["id"] == output
        if detected.get("backend") == "xrandr":
            kind = "DP-" if p["kind"] == "displayport" else "HDMI-"
            name = re.compile(rf"(?<![A-Za-z]){kind}{p['id'][-1]}(?!\d)")       # eDP-1 is a laptop's own screen
            p["connected"] = any(name.search(d["name"]) for d in detected["displays"])
        else:
            p["connected"] = None       # Windows counts monitors but not their port names
    return {"output": output, "ports": ports, "detected": detected,
            "cec": {"enabled": bool(c.get("cec_enabled", True)), "client": bool(cec_binary()), "adapters": cec_adapters()},
            "ddc": bool(shutil.which("ddcutil")),
            "hint": "HDMI carries CEC (TV power, input, volume). DisplayPort does not."}
