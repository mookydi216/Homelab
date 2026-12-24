"""Drives and mirrors: SMART-based write freeze and the [[mirror]] copies, from the manager phone.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import Depends, HTTPException, Request

import host_monitor
import jsonfile
from host_monitor import STORAGE_PATH, _load_storage_state, disks, rebuild_storage
from server_app import app, manager_auth


# --------------------------------------------------------------------------- storage (Pillar 5, via app)
# Set up the dual-drive mirror + failure guard from the Manager app, no config.toml editing or restart.
@app.get("/v1/manager/storage", dependencies=[Depends(manager_auth)])
async def storage_get() -> Any:  # noqa: ANN401
    try:
        plan = [[str(s), str(d)] for s, d in (await asyncio.to_thread(host_monitor.mirror.plan))[:100]]
    except Exception:  # noqa: BLE001
        plan = []
    return {
        "settings": _load_storage_state(),
        "frozen": sorted(host_monitor.drive_guard.frozen),
        "reasons": host_monitor.drive_guard.reasons,
        "drives": disks.drives,
        "mirror_pending": plan,
    }


@app.post("/v1/manager/storage", dependencies=[Depends(manager_auth)])
async def storage_set(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    st = _load_storage_state()
    if "mirror" in b:
        st["mirror"] = [{"src": str(m.get("src", "")), "dst": str(m.get("dst", ""))}
                        for m in (b.get("mirror") or []) if m.get("src") and m.get("dst")]
    if "drive_groups" in b:
        st["drive_groups"] = [[str(x) for x in g] for g in (b.get("drive_groups") or [])]
    for k in ("reallocated_limit", "wear_limit", "drive_temp_limit"):
        if k in b:
            try:
                st[k] = int(b[k])
            except (TypeError, ValueError):
                raise HTTPException(400, f"{k} must be a number") from None
    jsonfile.save(STORAGE_PATH, st, indent=2)
    rebuild_storage()
    return {"ok": True, "settings": st}


@app.post("/v1/manager/storage/mirror/run", dependencies=[Depends(manager_auth)])
async def storage_mirror_run(request: Request) -> Any:  # noqa: ANN401
    body = await request.body()
    b = json.loads(body) if body else {}
    try:
        return await asyncio.to_thread(host_monitor.mirror.run, verify=bool(b.get("verify", False)),
                                       delete_extra=bool(b.get("delete_extra", False)))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"mirror failed: {e}") from None


@app.post("/v1/manager/storage/thaw", dependencies=[Depends(manager_auth)])
async def storage_thaw(request: Request) -> Any:  # noqa: ANN401
    dev = str((await request.json()).get("dev", "")).strip() or None
    host_monitor.drive_guard.thaw(dev)
    return {"ok": True, "frozen": sorted(host_monitor.drive_guard.frozen)}
