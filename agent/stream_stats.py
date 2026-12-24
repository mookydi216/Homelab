"""Best-effort Sunshine streaming-quality counters, read from the Sunshine log.

Sunshine's serverinfo API only reports state (FREE/BUSY) and the current game; it does not expose
bitrate, latency/RTT, dropped-frame or FPS counters. The paired-PC helper reports only a boolean
`streaming`. This module therefore parses the tail of a Sunshine log file for numbers a human would
recognise as those counters. If a build does not log them, nothing is reported (available=False) -
we never fabricate a number. Host/state/game stats come from host_monitor and are added by the route.
"""

from __future__ import annotations

import os
import re
import socket
from pathlib import Path
from typing import Any

READ_CAP = 256 * 1024  # only the last ~256 KB of the log is ever read
NO_DATA_HINT = ("This Sunshine build does not expose bitrate/latency/dropped-frame counters; "
                "only host stats are available.")

# Line "triggers" keep the value regexes conservative: a plain number in a log is never a counter.
_BITRATE_LINE = re.compile(r"bitrate|kbps|kb/s|kbit|mbps|mb/s|mbit", re.I)
_BITRATE = re.compile(
    r"(?:bitrate\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(kbps|kb/s|kbits?/s|mbps|mb/s|mbits?/s)?"
    r"|(\d+(?:\.\d+)?)\s*(kbps|kb/s|kbits?/s|mbps|mb/s|mbits?/s))",
    re.I,
)
_LATENCY_LINE = re.compile(r"latency|rtt|round[- ]trip", re.I)
_LATENCY = re.compile(r"(?:latency|rtt|round[- ]trip)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:ms|milliseconds?)?\b", re.I)
_DROPPED_LINE = re.compile(r"dropped|lost\s+frames?|frame\s+loss", re.I)
_DROPPED = re.compile(r"(?:dropped|lost)[^\d\n]{0,20}?(\d+)\b", re.I)
_FPS_LINE = re.compile(r"\bfps\b", re.I)
_FPS = re.compile(r"(?:fps\s*[:=]?\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*fps\b)", re.I)
_SESSION = re.compile(r"\bsession\s*[:=]?\s*([0-9a-fA-F][0-9a-fA-F-]{5,})\b")


def host() -> str:
    """The machine whose Sunshine log we are reading."""
    try:
        return socket.gethostname()
    except Exception:  # noqa: BLE001
        return ""


def _candidate_logs() -> list[Path]:
    """Known Sunshine log locations, platform-specific."""
    out: list[Path] = []
    if os.name == "nt":
        pd = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
        out.append(Path(pd) / "Sunshine" / "sunshine.log")
        la = os.environ.get("LOCALAPPDATA")
        if la:
            out.append(Path(la) / "Sunshine" / "sunshine.log")
        out.append(Path(r"C:\Program Files\Sunshine\sunshine.log"))
    else:
        out.append(Path.home() / ".local" / "share" / "sunshine" / "sunshine.log")
        out.append(Path("/var/log/sunshine.log"))
    return out


def _tail_lines(path: Path, cap: int = READ_CAP) -> list[str]:
    """Newest lines first, from at most the last `cap` bytes of `path`."""
    with path.open("rb") as fh:
        try:
            size = fh.seek(0, os.SEEK_END)
        except OSError:
            size = 0
        fh.seek(max(0, size - cap))
        raw = fh.read(cap)
    return raw.decode("utf-8", errors="replace").splitlines()[::-1]


def collect() -> dict[str, Any]:
    """Return the counters we can actually read; zeros and empty strings mean 'unknown'."""
    result: dict[str, Any] = {
        "available": False, "source": "none",
        "bitrate_kbps": 0, "latency_ms": 0, "dropped_frames": 0, "fps": 0,
        "session": "", "host": host(), "hint": NO_DATA_HINT,
    }

    lines: list[str] = []
    for path in _candidate_logs():
        try:
            if path.is_file():
                lines = _tail_lines(path)
                break
        except Exception:  # noqa: BLE001 - logs can be locked, short-lived or unreadable
            continue
    if not lines:
        return result

    bitrate: int | None = None
    latency: int | None = None
    dropped: int | None = None
    fps_val: int | None = None
    session = ""
    for line in lines:
        if bitrate is None and _BITRATE_LINE.search(line):
            m = _BITRATE.search(line)
            if m:
                by_keyword = m.group(1) is not None
                raw = m.group(1) if by_keyword else m.group(3)
                unit = (m.group(2) if by_keyword else m.group(4)) or ""
                try:
                    val = float(str(raw).replace(",", ""))
                    if unit.lower().startswith("m"):  # Mb/s -> kb/s
                        val *= 1000
                    bitrate = int(round(val))  # a bare "bitrate: N" is kBits/s in Sunshine logs
                except (TypeError, ValueError):
                    pass
        if latency is None and _LATENCY_LINE.search(line):
            m = _LATENCY.search(line)
            if m:
                try:
                    latency = int(round(float(m.group(1).replace(",", ""))))
                except (TypeError, ValueError):
                    pass
        if dropped is None and _DROPPED_LINE.search(line):
            m = _DROPPED.search(line)
            if m:
                dropped = int(m.group(1))
        if fps_val is None and _FPS_LINE.search(line):
            m = _FPS.search(line)
            if m:
                raw = m.group(1) if m.group(1) is not None else m.group(2)
                try:
                    fps_val = int(round(float(str(raw).replace(",", ""))))
                except (TypeError, ValueError):
                    pass
        if not session:
            m = _SESSION.search(line)
            if m:
                session = m.group(1)[:64]

    result["bitrate_kbps"] = bitrate if bitrate is not None else 0
    result["latency_ms"] = latency if latency is not None else 0
    result["dropped_frames"] = dropped if dropped is not None else 0
    result["fps"] = fps_val if fps_val is not None else 0
    result["session"] = session
    result["available"] = any(v is not None for v in (bitrate, latency, dropped, fps_val))
    if result["available"]:
        result["source"] = "sunshine-log"
        result["hint"] = ""
    return result
