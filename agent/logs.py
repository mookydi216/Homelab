"""The agent's log for the phone's Manager → Logs screen (I14), with every secret masked.

The log can hold things that must never leave the PC: the master control code printed on the first
start, keys and tokens (if a library ever prints one), passwords in a failed command line. They are
replaced by "•••" before the lines are sent, by value (the secrets the agent knows) and by shape.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

MASK = "•••"
_SHAPES = [
    (re.compile(r"\b\d{10,15}\b"), MASK),                                         # master control codes
    (re.compile(r"\beyJ[\w-]{8,}(?:\.[\w-]+){0,2}"), MASK),                      # Cloudflare / JWT tokens
    (re.compile(r"(?i)\b(bearer)\s+[\w.~+/=-]{8,}"), r"\1 " + MASK),
    (re.compile(r"(?i)(?<![a-z])(password|passwd|pwd|token|secret|api[_-]?key|key)(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"),
     r"\1\2" + MASK),
    (re.compile(r"\b(?:sk|tok|pk)_[\w-]{16,}"), MASK),                           # session / sync keys
    # long random keys (secrets.token_urlsafe): 32+ letters and digits mixed, no spaces or slashes
    (re.compile(r"(?<![\w/.-])(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[\w-]{32,}(?![\w/.-])"), MASK),
]


def mask(text: str, secrets: list[str] | tuple[str, ...] = ()) -> str:
    """Hide every known secret value, then anything shaped like one."""
    for s in sorted((s for s in secrets if s and len(s) >= 6), key=len, reverse=True):
        text = text.replace(s, MASK)
    for pattern, repl in _SHAPES:
        text = pattern.sub(repl, text)
    return text


def tail_file(path: Path, lines: int) -> list[str]:
    """The last `lines` lines of a text file, without reading all of a big one."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        end = f.tell()
        f.seek(max(0, end - 400 * lines - 4096))
        return f.read().decode("utf-8", "replace").splitlines()[-lines:]


def agent_log(here: Path, config_dir: Path, lines: int) -> tuple[str, list[str]]:
    """(where it came from, lines): agent.log beside the agent / config, else the systemd journal."""
    for p in (config_dir / "agent.log", here / "agent.log"):
        if p.exists():
            return str(p), tail_file(p, lines)
    if os.name != "nt" and shutil.which("journalctl"):
        r = subprocess.run(["journalctl", "-u", "homelab-agent", "-n", str(lines), "--no-pager", "-o", "short-iso"],
                           capture_output=True, text=True, timeout=20, check=False)
        if r.returncode == 0:
            return "journalctl -u homelab-agent", r.stdout.splitlines()[-lines:]
    return "", []


# --------------------------------------------------------------------------- status helpers
LEVEL_WORDS = {"ERROR": "error", "WARNING": "warning", "WARN": "warning", "INFO": "info", "DEBUG": "debug"}


def log_level(line: str) -> str:
    """The level word of a log line (error / warning / info / debug), or 'message'."""
    s = str(line or "").upper()
    for level in ("ERROR", "WARNING", "WARN", "INFO", "DEBUG"):
        if level in s:
            return LEVEL_WORDS[level]
    return "message"


def level_mark(level: str) -> str:
    """A short marker for a log level, for a coloured list row."""
    return {"error": "[!]", "warning": "[~]", "info": "[i]", "debug": "[.]", "message": "[ ]"}.get(
        str(level), "[ ]")


def log_line(line: str) -> str:
    """A masked log line with a level marker, safe to send to the phone."""
    lv = log_level(line)
    return f"{level_mark(lv)} {mask(str(line))[:200]}"


def log_summary(lines: list[str]) -> dict[str, Any]:
    """A card for the Logs screen: line count and counts per level."""
    rows = lines or []
    counts = {"error": 0, "warning": 0, "info": 0, "debug": 0, "message": 0}
    for ln in rows:
        counts[log_level(ln)] += 1
    return {"lines": len(rows), **counts,
            "text": f"{len(rows)} lines, {counts['error']} error{'s' if counts['error'] != 1 else ''}"}


def find_lines(lines: list[str], words: list[str]) -> list[str]:
    """Log lines holding every search word (case-insensitive), masked before returning."""
    w = [str(x).lower() for x in (words or []) if str(x).strip()]
    if not w:
        return [mask(str(x)) for x in (lines or [])]
    return [mask(str(x)) for x in (lines or []) if all(t in str(x).lower() for t in w)]
