"""Round 4 #7 second opinion: before the assistant does something that changes data, a DIFFERENT, rule-based checker reads the plan and says go or hold.

`review(action)` takes {kind, path?, paths?, gb?, target?} and returns {go, reasons[]}. The rules never trust the planner: protected folders, system paths,
deleting without a trash step, huge moves, and anything outside the allowed roots are held for the owner. Pure logic + tests; used by errands and skills
before they run a step that touches files, and callable on its own (`POST /v1/assistant/second-opinion`).
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any

def _homes() -> tuple[str, ...]:
    """The home folder, and every link in /home that leads to it (a server that moved keeps its old paths that way)."""
    home = Path.home()
    try:
        links = [str(p) for p in home.parent.iterdir() if p.is_symlink() and p.resolve() == home.resolve()]
    except OSError:
        links = []
    return (str(home), *sorted(links))


HOMES = _homes()
PROTECTED = ("/etc", "/boot", "/usr", "/var/lib", "/root", "/proc", "/sys", "/dev", "/run/media", "/fast/homelab-agent/secrets",
             *(f"{h}/{d}" for h in HOMES for d in (".ssh", ".config", ".claude", "homelab/agent", "projects/kicad-projects/Homelab-signing")))
ROOTS = (*HOMES, "/fast", "/hdd", "/srv/homelab-drive")
DESTRUCTIVE = {"delete", "remove", "rm", "wipe", "format", "overwrite"}
BIG_GB = 100.0


def _norm(p: str) -> str:
    return str(PurePosixPath("/" + str(p).lstrip("/")).as_posix()) if not str(p).startswith("/") else str(PurePosixPath(p))


def _under(p: str, base: str) -> bool:
    return p == base or p.startswith(base.rstrip("/") + "/")


def review(action: dict[str, Any]) -> dict[str, Any]:
    reasons: list[str] = []
    kind = str(action.get("kind") or "").lower()
    paths = [str(p) for p in ([action["path"]] if action.get("path") else []) + list(action.get("paths") or [])]
    for raw in paths:
        if ".." in PurePosixPath(raw).parts:
            reasons.append(f"{raw}: contains '..'")
            continue
        p = _norm(raw)
        if any(_under(p, b) for b in PROTECTED):
            reasons.append(f"{p}: a protected folder")
        elif not any(_under(p, r) for r in ROOTS):
            reasons.append(f"{p}: outside the folders the assistant may touch")
        elif p in ROOTS:
            reasons.append(f"{p}: that is a whole drive or home folder, not a file or sub-folder")
    if kind in DESTRUCTIVE and not action.get("to_trash"):
        reasons.append("this deletes without a trash step first (use a .trash folder)")
    if float(action.get("gb") or 0) > BIG_GB:
        reasons.append(f"{float(action['gb']):.0f} GB is a lot: the owner should approve it")
    if kind in DESTRUCTIVE and not paths:
        reasons.append("no path was given")
    return {"go": not reasons, "reasons": reasons}
