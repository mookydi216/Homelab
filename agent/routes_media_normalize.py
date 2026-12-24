"""Post-import media quality API (media_normalize.py does the work, manager devices only).

  GET  /v1/media-normalize/status?peek=0    {enabled, busy, current, roots, target, processed, last, runs, candidates}
  POST /v1/media-normalize/run              {path?, limit?} -> starts one bounded pass in the background;
                                            {started, limit, status}. `path` must be inside a configured media root.
  GET  /v1/media-normalize/reclaim          {enabled, last, history}: torrent copies deleted after import
  POST /v1/media-normalize/reclaim          {dry?=true} -> plan (dry) or delete imported torrent copies now
  GET  /v1/media-normalize/audiobooks       {last}: joined audiobooks whose chapter files were cleaned up
  POST /v1/media-normalize/audiobooks       {dry?=true} -> plan or run the audiobook cleanup now

The normalizer never touches qBittorrent's download copy: only Sonarr's library copy in ~/TV is
re-encoded, verified, and replaced. It is low-priority (ionice/nice, 1-4 encoder threads) and one
pass holds a non-blocking lock, so a slow encode never delays the phone or the agent's own loop.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import server_app
from server_app import app, manager_auth, media_normalizer as normalizer, torrent_reclaimer as reclaimer

_TASKS: set[asyncio.Task] = set()


def _consume(task: asyncio.Task) -> None:
    _TASKS.discard(task)
    if not task.cancelled():
        try:
            task.exception()
        except Exception:  # noqa: BLE001
            pass


async def _body(request: Request) -> dict[str, Any]:
    try:
        b = await request.json()
    except ValueError:            # an empty POST body is fine
        return {}
    return b if isinstance(b, dict) else {}


@app.get("/v1/media-normalize/status", dependencies=[Depends(manager_auth)])
async def media_normalize_status(peek: int = 0) -> Any:  # noqa: ANN401
    return await asyncio.to_thread(normalizer.status, max(0, min(peek, 50)))


@app.post("/v1/media-normalize/run", dependencies=[Depends(manager_auth)])
async def media_normalize_run(request: Request) -> Any:  # noqa: ANN401
    b = await _body(request)
    try:
        limit = max(1, min(10, int(b.get("limit", 1))))
    except (TypeError, ValueError):
        limit = 1
    path = str(b.get("path") or "")
    if path:
        p = Path(path).expanduser().resolve()
        if not p.is_file() or not any(_inside(p, root) for root in normalizer.roots):
            raise HTTPException(400, "pick a file inside a configured media root")
    task = asyncio.create_task(asyncio.to_thread(normalizer.tick, limit, path))
    _TASKS.add(task)
    task.add_done_callback(_consume)
    return {"started": True, "limit": limit, "path": path, "status": normalizer.status()}


def _inside(p: Path, root: Path) -> bool:
    try:
        p.relative_to(root.resolve())
        return True
    except ValueError:
        return False


@app.get("/v1/media-normalize/reclaim", dependencies=[Depends(manager_auth)])
async def media_reclaim_status() -> Any:  # noqa: ANN401
    hist = await asyncio.to_thread(reclaimer.history, 50)
    return {"enabled": reclaimer.enabled, "last": reclaimer.last, "history": hist,
            "freed_bytes": sum(int(h.get("bytes") or 0) for h in hist)}


@app.post("/v1/media-normalize/reclaim", dependencies=[Depends(manager_auth)])
async def media_reclaim_run(request: Request) -> Any:  # noqa: ANN401
    dry = bool((await _body(request)).get("dry", True))
    try:
        out = await asyncio.wait_for(asyncio.to_thread(reclaimer.run, dry), timeout=600)
    except asyncio.TimeoutError:
        raise HTTPException(504, "still checking - try again in a few minutes") from None
    except RuntimeError as e:
        raise HTTPException(503, str(e)) from None
    return out


@app.post("/v1/media-normalize/audiobooks", dependencies=[Depends(manager_auth)])
async def media_audiobook_cleanup(request: Request) -> Any:  # noqa: ANN401
    dry = bool((await _body(request)).get("dry", True))
    try:
        return await asyncio.wait_for(asyncio.to_thread(server_app._audiobook_cleaner().run, dry), timeout=900)
    except asyncio.TimeoutError:
        raise HTTPException(504, "still working - check again in a few minutes") from None
    except RuntimeError as e:
        raise HTTPException(503, str(e)) from None


@app.get("/v1/media-normalize/audiobooks", dependencies=[Depends(manager_auth)])
async def media_audiobook_cleanup_status() -> Any:  # noqa: ANN401
    return {"last": server_app._audiobook_cleaner().last}


@app.get("/v1/media-normalize/music", dependencies=[Depends(manager_auth)])
async def media_music_cap_status() -> Any:  # noqa: ANN401
    """Hi-res FLAC cap: totals so far (music_cap.py)."""
    st = server_app._music_cap()._state()
    return {k: st.get(k) for k in ("last_run", "converted", "saved_bytes")} | {"failed": len(st.get("failed") or {})}


@app.post("/v1/media-normalize/music", dependencies=[Depends(manager_auth)])
async def media_music_cap_run(request: Request) -> Any:  # noqa: ANN401
    """{dry?=true}: list (or convert) FLAC above 24-bit / 44.1 kHz now instead of waiting for the daily run."""
    dry = bool((await _body(request)).get("dry", True))
    try:
        return await asyncio.wait_for(asyncio.to_thread(server_app._music_cap().run, dry), timeout=1800)
    except asyncio.TimeoutError:
        raise HTTPException(504, "still working - check again in a few minutes") from None


# 2026-12-18: audiobooks -> 64 kbps mono (audiobook_cap.py)
@app.get("/v1/media-normalize/audiobook-size", dependencies=[Depends(manager_auth)])
async def audiobook_size_status() -> Any:  # noqa: ANN401
    return server_app._audiobook_cap().status()


@app.post("/v1/media-normalize/audiobook-size", dependencies=[Depends(manager_auth)])
async def audiobook_size_run(request: Request) -> Any:  # noqa: ANN401
    dry = bool((await _body(request)).get("dry", False))
    cap = server_app._audiobook_cap()
    if dry:
        return await asyncio.to_thread(cap.run, True)
    server_app._spawn_audiobook_cap()
    return {"started": True, "status": cap.status()}


# 2026-12-18 (F1/F10): memory guard status - which low-value containers are parked because memory ran low
@app.get("/v1/memory-guard", dependencies=[Depends(manager_auth)])
async def memory_guard_status() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(server_app.memory_guard().status)
