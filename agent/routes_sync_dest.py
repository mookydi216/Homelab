"""Choose where an account's files - including its auto-synced photos - live on the PC (drive + folder), from the app.

Managers only (the same gate as the other settings that change what the server does): browsing the PC's folders and moving data are
not for ordinary accounts.  An account's own phone can ask only how new uploads are filed (`/v1/sync/dest`)."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import sync_dest as sd
from routes_cloud import profile_session
from server_app import CLOUD_ROOT, app, auth, cloud, manager_auth, profiles, sync_dest
from server_config import CONFIG_PATH, HERE

move_jobs = sd.Jobs(CONFIG_PATH.parent / "sync-dest-jobs.json")


def _protected(profile: str) -> list[Path]:
    """Folders a chosen destination must not overlap: the agent's data + program folders, the default cloud root, other accounts' chosen folders."""
    others = [p for k, p in sync_dest.all_roots().items() if k != profile]
    return [CONFIG_PATH.parent, HERE, CLOUD_ROOT, *others]


def _account(name: str) -> str:
    if not name or not profiles.exists(name):
        raise HTTPException(404, "no such account")
    return name


def _not_moving(name: str) -> None:
    """The end of a running move sets the folder: a change made meanwhile would be undone by it."""
    if move_jobs.running(name):
        raise HTTPException(409, "a move is already running for this account")


def _view(name: str) -> dict[str, Any]:
    cur = sync_dest.get(name)
    root = cloud.profile_root(name)
    free = total = 0
    probe = root
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        u = shutil.disk_usage(probe)
        free, total = u.free, u.total
    except OSError:
        pass
    files, size = sd.tree_size(root)
    return {"profile": name, "path": str(root), "custom": cur["custom"], "layout": cur["layout"], "layouts": sd.LAYOUTS,
            "default_path": str(sync_dest.default_root / name), "free": free, "total": total, "files": files, "bytes": size,
            "exists": root.exists(), "min_free": sd.MIN_FREE}


@app.get("/v1/manager/storage/volumes", dependencies=[Depends(manager_auth)])
async def storage_volumes() -> Any:  # noqa: ANN401
    return {"volumes": await asyncio.to_thread(sd.list_volumes)}


@app.get("/v1/manager/storage/browse", dependencies=[Depends(manager_auth)])
async def storage_browse(path: str) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(sd.browse, path)
    except sd.DestError as e:
        raise HTTPException(400, str(e)) from None


@app.post("/v1/manager/storage/mkdir", dependencies=[Depends(manager_auth)])
async def storage_mkdir(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    try:
        return {"path": await asyncio.to_thread(sd.make_folder, str(b.get("parent", "")), str(b.get("name", "")))}
    except sd.DestError as e:
        raise HTTPException(400, str(e)) from None


@app.get("/v1/manager/sync-dest", dependencies=[Depends(manager_auth)])
async def dest_get(profile: str) -> Any:  # noqa: ANN401
    return await asyncio.to_thread(_view, _account(profile))


@app.post("/v1/manager/sync-dest/check", dependencies=[Depends(manager_auth)])
async def dest_check(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    name = _account(str(b.get("profile", "")))
    need = (await asyncio.to_thread(sd.tree_size, cloud.profile_root(name)))[1] if b.get("existing") == "move" else 0
    return await asyncio.to_thread(lambda: sd.validate(str(b.get("path", "")), protected=_protected(name), need=need))


@app.post("/v1/manager/sync-dest", dependencies=[Depends(manager_auth)])
async def dest_apply(request: Request) -> Any:  # noqa: ANN401
    """Body: {profile, path?, layout?, existing: "keep"|"move"}.  Existing files STAY where they are unless existing == "move"."""
    b = await request.json()
    name = _account(str(b.get("profile", "")))
    existing = str(b.get("existing", "keep"))
    if existing not in ("keep", "move"):
        raise HTTPException(400, "existing must be keep or move")
    layout = b.get("layout")
    if layout is not None and layout not in sd.LAYOUTS:
        raise HTTPException(400, "unknown layout")
    path = b.get("path")
    if path is None:                                         # only the filing layout changes
        sync_dest.set(name, layout=layout)
        return {"ok": True, **(await asyncio.to_thread(_view, name))}
    _not_moving(name)
    old = cloud.profile_root(name)
    need = (await asyncio.to_thread(sd.tree_size, old))[1] if existing == "move" else 0
    v = await asyncio.to_thread(lambda: sd.validate(str(path), protected=_protected(name), need=need))
    if not v["ok"]:
        raise HTTPException(400, "; ".join(v["errors"]))
    new = Path(v["path"])
    if str(new).lower() == str(old).lower():
        sync_dest.set(name, layout=layout)
        return {"ok": True, "unchanged": True, **(await asyncio.to_thread(_view, name))}
    await asyncio.to_thread(new.mkdir, 0o755, True, True)

    def flip() -> None:
        sync_dest.set(name, root=str(new), layout=layout)

    files, size = await asyncio.to_thread(sd.tree_size, old)
    if existing == "move" and files:
        try:
            jid = await asyncio.to_thread(move_jobs.start, name, old, new, flip)
        except sd.DestError as e:
            raise HTTPException(409, str(e)) from None
        return {"ok": True, "job": jid, "moving": {"files": files, "bytes": size}}
    flip()
    out: dict[str, Any] = {"ok": True, **(await asyncio.to_thread(_view, name))}
    if files:
        out["left_behind"] = {"path": str(old), "files": files, "bytes": size,
                              "note": "existing files stay there (not shown in the app); apply again with existing=move from the new folder to bring them over"}
    return out


@app.delete("/v1/manager/sync-dest", dependencies=[Depends(manager_auth)])
async def dest_reset(profile: str, existing: str = "keep") -> Any:  # noqa: ANN401
    """Back to the default folder under the cloud root."""
    name = _account(profile)
    _not_moving(name)
    old, default = cloud.profile_root(name), sync_dest.default_root / name
    if not sync_dest.get(name)["custom"]:
        return {"ok": True, "unchanged": True, **(await asyncio.to_thread(_view, name))}
    files, size = await asyncio.to_thread(sd.tree_size, old)
    if existing == "move" and files:
        v = await asyncio.to_thread(lambda: sd.validate(str(default), protected=[CONFIG_PATH.parent, HERE], need=size, volumes=None))
        if not v["ok"]:
            raise HTTPException(400, "; ".join(v["errors"]))
        await asyncio.to_thread(default.mkdir, 0o755, True, True)
        try:
            jid = await asyncio.to_thread(move_jobs.start, name, old, default, lambda: sync_dest.set(name, root=""))
        except sd.DestError as e:
            raise HTTPException(409, str(e)) from None
        return {"ok": True, "job": jid, "moving": {"files": files, "bytes": size}}
    sync_dest.set(name, root="")
    out: dict[str, Any] = {"ok": True, **(await asyncio.to_thread(_view, name))}
    if files:
        out["left_behind"] = {"path": str(old), "files": files, "bytes": size}
    return out


@app.get("/v1/manager/sync-dest/jobs/{jid}", dependencies=[Depends(manager_auth)])
async def dest_job(jid: str) -> Any:  # noqa: ANN401
    j = move_jobs.get(jid)
    if j is None:
        raise HTTPException(404, "no such job")
    return j


@app.post("/v1/manager/sync-dest/jobs/{jid}/cancel", dependencies=[Depends(manager_auth)])
async def dest_job_cancel(jid: str) -> Any:  # noqa: ANN401
    if not move_jobs.cancel(jid):
        raise HTTPException(404, "no running job")
    return {"ok": True}


@app.get("/v1/sync/dest", dependencies=[Depends(auth)])
async def sync_layout(request: Request) -> Any:  # noqa: ANN401
    """What an account's phone needs: how to file new uploads.  (The folder itself stays private to managers.)"""
    name = profile_session(request)
    return {"layout": sync_dest.get(name)["layout"], "custom": sync_dest.get(name)["custom"]}
