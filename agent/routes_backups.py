"""Backup routes (F2), manager phones/watches only: plans, run now, snapshots, browse and restore a
file or folder into a cloud account. Passwords and storage keys never come back to the phone."""

from __future__ import annotations

import asyncio
import datetime as dt
import shutil
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import backup as backup_mod

from server_config import HERE
from server_app import app, backup_plans, backup_runner, cloud, manager_auth, profiles, security


def _restic(pid: str) -> backup_mod.Restic:
    try:
        return backup_runner.restic(pid)
    except KeyError:
        raise HTTPException(404, "no such backup plan") from None
    except backup_mod.BackupError as e:
        raise HTTPException(503, str(e)) from None


@app.get("/v1/manager/backups", dependencies=[Depends(manager_auth)])
async def backups_list() -> Any:  # noqa: ANN401
    return {"available": backup_mod.restic_path(HERE) is not None, "plans": backup_plans.public(),
            "running": backup_runner.running}


@app.get("/v1/manager/backups/overview", dependencies=[Depends(manager_auth)])
async def backups_overview() -> Any:  # noqa: ANN401
    """One status card: plan counts, due / failed / never-run, and whether restic is installed."""
    return {**backup_plans.overview(), "attention": backup_plans.needs_attention(), "failing": backup_plans.failing()}


@app.post("/v1/manager/backups", dependencies=[Depends(manager_auth)])
async def backups_save(request: Request) -> Any:  # noqa: ANN401
    """Create or change a plan (give "id" to change one; leave the password out to keep it)."""
    try:
        p = backup_plans.save_plan(dict(await request.json()))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    security.log("backup", f"plan '{p['name']}' saved", request.headers.get("x-device-id", ""))
    return {"ok": True, "id": p["id"], "plans": backup_plans.public()}


@app.delete("/v1/manager/backups/{pid}", dependencies=[Depends(manager_auth)])
async def backups_remove(pid: str, request: Request) -> Any:  # noqa: ANN401
    """Forget a plan. The backups already made stay where they are."""
    if not backup_plans.remove(pid):
        raise HTTPException(404, "no such plan (or it is set in config.toml)")
    security.log("backup", f"plan {pid} removed", request.headers.get("x-device-id", ""))
    return {"ok": True}


@app.post("/v1/manager/backups/{pid}/run", dependencies=[Depends(manager_auth)])
async def backups_run(pid: str) -> Any:  # noqa: ANN401
    _restic(pid)
    return {"started": backup_runner.start(pid)}


@app.get("/v1/manager/backups/{pid}/snapshots", dependencies=[Depends(manager_auth)])
async def backups_snapshots(pid: str) -> Any:  # noqa: ANN401
    try:
        return {"snapshots": await asyncio.to_thread(_restic(pid).snapshots)}
    except backup_mod.BackupError as e:
        raise HTTPException(502, str(e)) from None


@app.get("/v1/manager/backups/{pid}/snapshots/{snap}", dependencies=[Depends(manager_auth)])
async def backups_ls(pid: str, snap: str, path: str = "") -> Any:  # noqa: ANN401
    try:
        return {"entries": await asyncio.to_thread(_restic(pid).ls, snap, path)}
    except backup_mod.BackupError as e:
        raise HTTPException(400, str(e)) from None


@app.post("/v1/manager/backups/{pid}/restore", dependencies=[Depends(manager_auth)])
async def backups_restore(pid: str, request: Request) -> Any:  # noqa: ANN401
    """Bring back one file or folder of a snapshot into an account's cloud, under "Restored <date>/"
    (nothing on the PC is ever overwritten). Returns a job to follow."""
    b = await request.json()
    account = str(b.get("account", ""))
    if not profiles.exists(account):
        raise HTTPException(404, "no such account")
    snap, path = str(b.get("snapshot", "")), str(b.get("path", ""))
    root = cloud.profile_root(account)
    into = root / f"Restored {dt.date.today().isoformat()}"

    def done(dst: Path) -> str:
        cloud.forget_used(account)
        profiles.set_cloud_used(account, cloud.used_bytes(account))
        if not profiles.within_quota(account, 0):
            shutil.rmtree(dst, ignore_errors=True) if dst.is_dir() else dst.unlink(missing_ok=True)
            cloud.forget_used(account)
            profiles.set_cloud_used(account, cloud.used_bytes(account))
            raise backup_mod.BackupError("not enough space left in that account's cloud")
        return dst.relative_to(root).as_posix()

    _restic(pid)  # 404 / 503 before starting
    jid = backup_runner.restore(pid, snap, path, into, done)
    security.log("backup", f"restore of {path} into '{account}' started", request.headers.get("x-device-id", ""))
    return {"job": jid}


@app.get("/v1/manager/backups/jobs/{jid}", dependencies=[Depends(manager_auth)])
async def backups_job(jid: str) -> Any:  # noqa: ANN401
    job = backup_runner.jobs.get(jid)
    if job is None:
        raise HTTPException(404, "no such job")
    return job
