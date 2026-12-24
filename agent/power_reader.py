"""2026-12-06 (P7): the server's power draw in watts, from real sensors only (never estimated).

* `cpu_w`: CPU package (incl. the Intel GPU) from RAPL, written by the root service tools/power/homelab-power.sh to
  /run/homelab-power.json (the counter itself is root-only).
* `plug_w`: the whole machine at the wall, when a Home Assistant smart-plug sensor is set: [power] ha_entity.
None when no sensor answers - the app then says so instead of showing a made-up number.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

RUN_FILE = Path("/run/homelab-power.json")


def read(ha_state: Callable[[str], Any] | None = None, entity: str = "", path: Path = RUN_FILE) -> dict[str, float | None]:  # noqa: ANN401
    cpu = None
    try:
        d = json.loads(path.read_text())
        if time.time() - float(d.get("t") or 0) < 60:
            cpu = round(float(d["cpu_w"]), 1)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    plug = None
    if entity and ha_state is not None:
        try:
            st = ha_state(entity)
            v = float((st or {}).get("state") if isinstance(st, dict) else st)
            plug = round(v, 1) if v >= 0 else None
        except Exception:  # noqa: BLE001 - Home Assistant away
            plug = None
    return {"cpu_w": cpu, "plug_w": plug}


def best(r: dict[str, float | None]) -> float | None:
    """The wall reading when there is one, else the CPU package."""
    return r.get("plug_w") if r.get("plug_w") is not None else r.get("cpu_w")
