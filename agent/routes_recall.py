"""Screen recall (assistant plan 9.1): screenshots of the server's and the gaming PC's screens you can go back to.
The engine is screen_recall.py; pictures live in ~/homelab-recall (the big disk). Manager devices only.

  GET  /v1/recall/status                           shots, size, settings, paused
  POST /v1/recall/settings {enabled?, targets?, interval?, keep_days?, max_gb?, captions?}
  POST /v1/recall/pause {minutes}                  0 = resume now
  GET  /v1/recall/timeline?day=YYYY-MM-DD&target=  [{id, ts, target, caption, has_image}]
  GET  /v1/recall/search?q=                        shots whose caption has every word
  GET  /v1/recall/shot/{id}                        the picture (WebP)
  POST /v1/recall/forget {hours}                   delete the last N hours (pictures and captions)
  POST /v1/recall/upload?ts=&app=  (raw image)     a screenshot the phone took (its accessibility service, 2026-12-01)
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse

import background
import screen_recall
from server_app import CFG, app, manager_auth

_cfg = CFG.get("recall") or {}


def _grab(target: str, since: int) -> tuple[int, bytes] | None:
    import routes_screen
    s = routes_screen._session(target)
    if since == s.version:
        return None
    return s.version, s.jpeg(1600, 75)


def _alive(target: str) -> bool:
    import routes_screen
    import screen as screen_mod
    t = routes_screen._targets().get(target)
    return bool(t) and screen_mod.port_open(t[1], t[0])


def _used(target: str) -> bool:
    """Is someone using that screen right now? The gaming PC: keyboard/mouse input in the last 5 minutes, a game, or a
    Moonlight stream (its helper reports these). The server's virtual desktop has no input sensor, so it relies on Recall's
    rule that only a real picture change (not a ticking clock) is kept."""
    try:
        if target == "gaming":
            import routes_gamingpc
            # 2026-12-08 (owner: "make it not take photos of the PC when not in active use"): the last status was only
            # refreshed when something else asked, so an hours-old "in use" kept the camera on. Ask again when stale.
            if time.time() - float(routes_gamingpc.pc.live.get("checked") or 0) > 60:
                routes_gamingpc.pc.poll()
            if not routes_gamingpc.pc.live.get("online"):
                return False
            st = routes_gamingpc.pc.live.get("helper") or {}
            idle = st.get("idle_s")
            return bool(st.get("games") or st.get("streaming") or (idle is not None and float(idle) < 300))
        return True      # the server desktop has no input sensor: only real picture changes are kept
    except Exception:  # noqa: BLE001 - when unsure about the gaming PC, don't photograph it
        return target != "gaming"


recall = screen_recall.Recall(Path(str(_cfg.get("folder") or Path.home() / "homelab-recall")), _grab, _alive,
                              screen_recall.ollama_caption(model=str(_cfg.get("caption_model") or "moondream")),
                              log=lambda m: print(m, flush=True), used=_used)
if _cfg.get("enabled", True):
    background.start(recall.run_forever, name="screen-recall")


@app.get("/v1/recall/status", dependencies=[Depends(manager_auth)])
async def recall_status() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(recall.status)


@app.post("/v1/recall/settings", dependencies=[Depends(manager_auth)])
async def recall_settings(body: dict[str, Any]) -> Any:  # noqa: ANN401
    return await asyncio.to_thread(recall.save_settings, body or {})


@app.post("/v1/recall/pause", dependencies=[Depends(manager_auth)])
async def recall_pause(body: dict[str, Any]) -> Any:  # noqa: ANN401
    return await asyncio.to_thread(recall.pause, float((body or {}).get("minutes") or 0))


@app.get("/v1/recall/timeline", dependencies=[Depends(manager_auth)])
async def recall_timeline(day: str = "", target: str = "") -> Any:  # noqa: ANN401
    try:
        return {"items": await asyncio.to_thread(recall.timeline, day, target)}
    except ValueError:
        raise HTTPException(400, "day: YYYY-MM-DD") from None


@app.get("/v1/recall/search", dependencies=[Depends(manager_auth)])
async def recall_search(q: str = "") -> Any:  # noqa: ANN401
    return {"items": await asyncio.to_thread(recall.search, q)}


@app.get("/v1/recall/shot/{sid}", dependencies=[Depends(manager_auth)])
async def recall_shot(sid: int) -> Any:  # noqa: ANN401
    p = await asyncio.to_thread(recall.image, sid)
    if p is None:
        raise HTTPException(404, "that picture is gone (older than the keep time, or forgotten)")
    return FileResponse(p, media_type="image/webp", headers={"cache-control": "private, max-age=86400"})


@app.post("/v1/recall/forget", dependencies=[Depends(manager_auth)])
async def recall_forget(body: dict[str, Any]) -> Any:  # noqa: ANN401
    hours = float((body or {}).get("hours") or 0)
    if hours <= 0:
        raise HTTPException(400, "hours > 0")
    return {"deleted": await asyncio.to_thread(recall.forget, hours)}


@app.post("/v1/recall/upload", dependencies=[Depends(manager_auth)])
async def recall_upload(request: Request, ts: float = 0, app: str = "") -> Any:  # noqa: ANN401
    """The owner's phone sends its own screenshots here (only on home Wi-Fi / Tailscale; the phone decides)."""
    data = await request.body()
    try:
        sid = await asyncio.to_thread(recall.add_external, "phone", ts, data, app)
    except (ValueError, OSError) as e:
        raise HTTPException(400, f"not a picture: {e}") from None
    return {"ok": True, "id": sid}
