"""Round 4 #1 digital twin of the home server: a plain-data model (disks, containers, link speeds) and a "what if" calculator, so a change can be
tested on paper first ("what if I move 200 GB of films from the big drive to /fast?"). Read-only: nothing here changes the machine.
`snapshot(...)` builds the model; `what_if(twin, op)` answers {ok, free_after_gb, warnings[]}. Pure logic + tests.
"""

from __future__ import annotations

from typing import Any

MIN_FREE_GB = {"/fast": 8.0, "/hdd": 60.0}        # never plan below this much free space
FAST_MAX_PCT = 80                                   # /fast may not be filled above 80 %


def snapshot(disks: list[dict[str, Any]], containers: list[dict[str, Any]], usb_slow: list[dict[str, Any]], io_wait_pct: float) -> dict[str, Any]:
    """disks: [{path, total_gb, free_gb}], containers: [{name, running, memory_mb?}], usb_slow: hardware_advisor.usb_slow_disks()."""
    return {"disks": {d["path"]: {"total_gb": float(d["total_gb"]), "free_gb": float(d["free_gb"])} for d in disks},
            "containers": {c["name"]: {"running": bool(c.get("running")), "memory_mb": float(c.get("memory_mb") or 0)} for c in containers},
            "slow_links": [d["dev"] for d in usb_slow], "io_wait_pct": float(io_wait_pct)}


def what_if(twin: dict[str, Any], op: dict[str, Any]) -> dict[str, Any]:
    """op: {"type": "move", "gb": 200, "from": "/hdd", "to": "/fast"} | {"type": "stop", "container": "name"} | {"type": "start", "container": "name", "memory_mb": 800}."""
    warn: list[str] = []
    t = op.get("type")
    if t == "move":
        gb, src, dst = float(op.get("gb") or 0), str(op.get("from")), str(op.get("to"))
        disks = twin["disks"]
        if src not in disks or dst not in disks:
            return {"ok": False, "free_after_gb": None, "warnings": [f"unknown disk (known: {', '.join(disks)})"]}
        if gb <= 0:
            return {"ok": False, "free_after_gb": None, "warnings": ["the size must be above 0 GB"]}
        d = disks[dst]
        after = d["free_gb"] - gb
        if after < MIN_FREE_GB.get(dst, 5.0):
            warn.append(f"{dst} would have only {after:.0f} GB free (keep at least {MIN_FREE_GB.get(dst, 5.0):.0f} GB)")
        if dst == "/fast" and 100 * (d["total_gb"] - after) / max(d["total_gb"], 1) > FAST_MAX_PCT:
            warn.append(f"/fast would be above {FAST_MAX_PCT} % full")
        if disks[src]["free_gb"] + gb > disks[src]["total_gb"]:
            warn.append(f"{src} does not hold {gb:.0f} GB of that")
        if twin.get("slow_links") and src == "/hdd":
            warn.append(f"the copy is slow: the big drive is on a USB 2 link ({', '.join(twin['slow_links'])}); expect about 30 MB/s = {gb * 1024 / 30 / 3600:.1f} hours")
        return {"ok": not any("would have" in w or "above" in w or "does not hold" in w for w in warn), "free_after_gb": round(after, 1), "warnings": warn}
    if t in ("stop", "start"):
        name = str(op.get("container") or "")
        c = twin["containers"].get(name)
        if c is None and t == "stop":
            return {"ok": False, "free_after_gb": None, "warnings": [f"no container named {name}"]}
        if t == "start" and float(op.get("memory_mb") or 0) > 2000:
            warn.append("that needs more than 2 GB of memory; the server has little spare")
        return {"ok": not warn, "free_after_gb": None, "warnings": warn}
    return {"ok": False, "free_after_gb": None, "warnings": ["op.type must be move, stop or start"]}
