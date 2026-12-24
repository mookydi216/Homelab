"""A5: failure replay - turn "something crashed" into a stored incident with a likely cause.

`classify(text)` recognises OOM kills, disk full, address in use, permission denied, missing file, connection refused, Gradle/AAPT
timeouts from log text; `incident(kind, source, log, metrics)` builds {id, when, kind, cause, fix, fix_action, log_tail}.
`fix_action` is only ever a name already in the assistant's action catalog (restart_container, free_space_plan, rerun_build).
Tests: test_incidents.py.
"""

from __future__ import annotations

import time
from typing import Any

RULES = (
    ("oom", ("out of memory", "oom-kill", "killed process", "memoryerror"), "It ran out of memory.", "Free RAM (stop idle models/Immich ML) and run it again.", "restart_container"),
    ("disk_full", ("no space left on device", "disk quota exceeded"), "The disk is full.", "Free space (see the space plan).", "free_space_plan"),
    ("port_busy", ("address already in use", "port is already allocated"), "A port is already taken.", "Stop the other program on that port, then restart.", "restart_container"),
    ("permission", ("permission denied",), "A file or socket is not allowed for this user.", "Check the file's owner and mode.", ""),
    ("missing_file", ("no such file or directory", "filenotfounderror"), "A file or folder it needs is gone.", "Restore it from the backup or recreate it.", ""),
    ("build_timeout", ("link timed out", "aapt2", "daemon disappeared"), "The Android build tools timed out (slow disk).", "Run the build again with the SDK on the SSD.", "rerun_build"),
    ("net", ("connection refused", "could not resolve", "name or service not known", "timed out"), "A network service did not answer.", "Check the other service is running, then restart.", "restart_container"),
)


def classify(text: str) -> tuple[str, str, str, str]:
    t = (text or "").lower()
    for kind, needles, cause, fix, action in RULES:
        if any(n in t for n in needles):
            return kind, cause, fix, action
    return "unknown", "I can't tell the cause from the log.", "Look at the last lines of the log.", ""


def incident(kind_hint: str, source: str, log: str, metrics: dict[str, Any] | None = None, now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    kind, cause, fix, action = classify(log)
    lines = [ln for ln in (log or "").splitlines() if ln.strip()][-12:]
    m = metrics or {}
    ctx = ", ".join(f"{k} {m[k]}" for k in ("cpu", "ram", "disk") if k in m)
    return {"id": f"{int(now)}:{source}", "when": now, "source": source, "trigger": kind_hint, "kind": kind,
            "cause": cause + (f" ({ctx})" if ctx else ""), "fix": fix, "fix_action": action, "log_tail": "\n".join(lines)}
