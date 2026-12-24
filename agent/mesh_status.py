"""F4: one Home row for the mesh (T1000) devices, plus alerts for a silent or low-battery device.

`row(nodes, now)` -> {"text", "devices"} or None (nothing to show); `alerts(nodes, now)` -> [{id, x}].
nodes: mesh_hub nodes {id/num, name/long_name, battery, last_heard}. Tests: test_mesh_status.py.
"""

from __future__ import annotations

import time
from typing import Any

SILENT_S, LOW_BATT = 12 * 3600, 15


def _name(n: dict[str, Any]) -> str:
    u = n.get("user") or {}
    return str(n.get("name") or n.get("l") or n.get("long_name") or u.get("longName") or u.get("shortName") or n.get("id") or n.get("num") or "node")


def _batt(n: dict[str, Any]) -> int | None:
    v = n.get("battery", n.get("b", (n.get("deviceMetrics") or {}).get("batteryLevel")))
    try:
        return int(v) if v is not None and 0 <= int(v) <= 100 else None
    except (TypeError, ValueError):
        return None


def _ago(s: float) -> str:
    m = int(s / 60)
    return f"{m} min ago" if m < 90 else f"{m // 60} h ago" if m < 48 * 60 else f"{m // 1440} d ago"


def mine(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Only the owner's own devices (marked `me` or favourite in the mesh hub), not every node the radio ever heard."""
    return [n for n in nodes if n.get("me") or n.get("fav")]


def row(nodes: list[dict[str, Any]], now: float | None = None) -> dict[str, Any] | None:
    if not nodes:
        return None
    now = time.time() if now is None else now
    newest = max(float(n.get("last_heard") or 0) for n in nodes)
    bits = []
    for n in sorted(nodes, key=lambda n: -float(n.get("last_heard") or 0))[:2]:
        b = _batt(n)
        bits.append(_name(n) + (f" {b} %" if b is not None else ""))
    return {"devices": len(nodes), "text": f"Mesh: {len(nodes)} device{'s' if len(nodes) != 1 else ''} · " + ", ".join(bits) +
            (f" · heard {_ago(now - newest)}" if newest else "")}


def alerts(nodes: list[dict[str, Any]], now: float | None = None) -> list[dict[str, str]]:
    now = time.time() if now is None else now
    out = []
    for n in nodes:
        key, heard, b = str(n.get("id") or n.get("k") or n.get("num") or _name(n)), float(n.get("last_heard") or 0), _batt(n)
        if heard and now - heard > SILENT_S:
            out.append({"id": f"mesh:silent:{key}", "x": f"Mesh device {_name(n)} has been silent for {_ago(now - heard)[:-4]}"})
        if b is not None and b < LOW_BATT:
            out.append({"id": f"mesh:batt:{key}", "x": f"Mesh device {_name(n)} battery is low ({b} %)"})
    return out
