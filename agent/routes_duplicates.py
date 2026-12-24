"""Duplicate files in the Files roots (duplicates.py). Manager devices only; nothing is deleted without the owner picking it.

  GET  /v1/duplicates?kind=exact|similar&min_size=&limit=&offset=
                         {state: {running, phase, done, todo, error}, last_scan, wasted, total,
                          groups: [{id, kind, size, count, wasted, files: [{root, path, size, mtime}]}]}
                         exact = byte-for-byte the same; similar = photos that look the same (perceptual hash)
  POST /v1/duplicates/scan {photos?: bool}    start a background scan (resumes where a stopped one ended) -> {started}
  POST /v1/duplicates/stop                     -> {stopping}
  POST /v1/duplicates/trash {files: [{root, path}, ...]}
                         move the picked files to their root's normal trash (restorable through /v1/files/trash);
                         refused (409) for a file in no group or when it would remove every copy of an exact group
                         -> {deleted: [{root, path, token}]}
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import Depends, HTTPException

import duplicates
import routes_files
from server_app import CONFIG_PATH, app, backup_plans, manager_auth


def _exclude() -> list[str]:
    """Local backup repositories (a restic repo on a disk) are never looked at."""
    out = []
    for p in backup_plans.public():
        repo = str(p.get("repo") or "")
        if repo.startswith("/"):
            out.append(repo)
    return out


finder = duplicates.Finder(CONFIG_PATH.parent / "duplicates.db", CONFIG_PATH.parent / "files-index.db",
                           lambda root, rel: routes_files.files.file(root, rel), _exclude)


@app.get("/v1/duplicates", dependencies=[Depends(manager_auth)])
async def dupes_list(kind: str = "", min_size: int = 0, limit: int = 100, offset: int = 0) -> Any:  # noqa: ANN401
    r = await asyncio.to_thread(finder.groups, kind if kind in ("exact", "similar") else "", max(0, min_size))
    g = r["groups"]
    return {"state": finder.state, "last_scan": r["last_scan"], "wasted": r["wasted"], "total": len(g),
            "groups": g[max(0, offset): max(0, offset) + max(1, min(limit, 500))]}


@app.get("/v1/duplicates/overview", dependencies=[Depends(manager_auth)])
async def dupes_overview() -> Any:  # noqa: ANN401
    """One status card: group counts, space to reclaim, scan age and state."""
    return await asyncio.to_thread(finder.overview)


@app.get("/v1/duplicates/top", dependencies=[Depends(manager_auth)])
async def dupes_top(n: int = 5) -> Any:  # noqa: ANN401
    """The groups wasting the most space, as compact rows."""
    return {"groups": await asyncio.to_thread(finder.top, n)}


@app.get("/v1/duplicates/group/{gid}", dependencies=[Depends(manager_auth)])
async def dupes_group(gid: str) -> Any:  # noqa: ANN401
    """One duplicate group by id, or 404."""
    g = await asyncio.to_thread(finder.group, gid)
    if g is None:
        raise HTTPException(404, "no such group")
    return {"group": g}


@app.get("/v1/duplicates/group/{gid}/keep-pick", dependencies=[Depends(manager_auth)])
async def dupes_keep_pick(gid: str) -> Any:  # noqa: ANN401
    """Which file of a group to keep (shortest path) and which to offer to trash."""
    pick = await asyncio.to_thread(finder.keep_pick, gid)
    if pick is None:
        raise HTTPException(404, "no such group")
    return pick


@app.post("/v1/duplicates/scan", dependencies=[Depends(manager_auth)])
async def dupes_scan(body: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
    return {"started": finder.start(bool((body or {}).get("photos", True))), "state": finder.state}


@app.post("/v1/duplicates/stop", dependencies=[Depends(manager_auth)])
async def dupes_stop() -> Any:  # noqa: ANN401
    finder.stop()
    return {"stopping": finder.state["running"]}


@app.post("/v1/duplicates/trash", dependencies=[Depends(manager_auth)])
async def dupes_trash(body: dict[str, Any]) -> Any:  # noqa: ANN401
    picks = list(dict.fromkeys((str(f.get("root", "")), str(f.get("path", ""))) for f in (body.get("files") or []) if isinstance(f, dict)))
    if not picks:
        raise HTTPException(400, "pick the files to move to the trash")
    problems = await asyncio.to_thread(finder.check_trash, picks)
    if problems:
        raise HTTPException(409, "; ".join(problems[:5]))
    deleted = []
    try:
        for root, path in picks:
            out = await routes_files._do(routes_files.files.delete, root, path)
            if not isinstance(out, dict):
                return out
            deleted.append(out)
    finally:  # also when one of them failed: the index must hear about those already gone
        routes_files._changed(*[(d["root"], d["path"]) for d in deleted])
    return {"deleted": deleted}
