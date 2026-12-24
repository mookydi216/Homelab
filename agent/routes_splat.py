"""2026-12-06 (owner): photos / video -> Gaussian splat on the gaming PC -> viewed in the app (splat_jobs.py).

  GET  /v1/splat/jobs                      every job, newest first
  POST /v1/splat/jobs        {name, quality}  a new job (state "uploading")
  POST /v1/splat/jobs/{id}/upload?name=&part=&last=   raw pieces of one photo/video (3 MB each)
  POST /v1/splat/jobs/{id}/start           frames -> gaming PC -> splat
  POST /v1/splat/jobs/{id}/cancel
  POST /v1/splat/jobs/{id}/delete          the job folder goes to ~/Splats/.trash
  GET  /v1/splat/jobs/{id}/view            {url}: a one-time viewer page (same-origin link to the .ply), for the app
  GET  /v1/splat/status                    is the gaming PC ready for splats (helper 1.4 + COLMAP + Brush)
"""
from __future__ import annotations

import asyncio
import html
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import pc_encoder
import routes_gamingpc
import splat_jobs
from server_app import CFG, app, manager_auth, media_tickets

_cfg = dict(CFG.get("splat") or {})
JOBS = splat_jobs.SplatJobs(Path(str(_cfg.get("dir") or Path.home() / "Splats")).expanduser())
STEPS = {"fast": 7000, "normal": 15000, "high": 30000}
_pc = pc_encoder.PcEncoder(routes_gamingpc.pc, media_tickets)   # reuse its address / wake helpers only


def _on_pc(jid: str) -> None:
    """Send frames.zip to the PC helper, wait for splat.ply to come back. Raises with a plain reason."""
    pc = routes_gamingpc.pc
    if not _pc.available(wake=True):
        raise RuntimeError("the gaming PC is off or busy with a game (it was asked to wake up; try again later)")
    hello = pc.helper("GET", "/hello", None, 5) or {}
    if not hello.get("splat"):
        raise RuntimeError("the gaming PC can't make splats yet: " + str(hello.get("splat_error") or "update the PC helper (1.4) and install COLMAP + Brush"))
    d = JOBS.root / jid
    zipf, ply = d / "frames.zip", d / "splat.ply"
    read_tok = media_tickets.issue(zipf, "application/zip", zipf.name)
    up_tok = media_tickets.issue(ply, "upload", ply.name, upload=True, max_bytes=4 << 30, from_ip=_pc._host())
    base = f"http://{_pc._lan_ip()}:{_pc.port}"
    job = JOBS.get(jid)
    r = pc.helper("POST", "/splat", {"input": f"{base}/ui/m/{read_tok}", "upload": f"{base}/ui/up/{up_tok}",
                                     "steps": STEPS.get(job.get("quality", "normal"), 15000)}, 20) or {}
    pjob = str(r.get("job") or "")
    if not pjob:
        raise RuntimeError(f"the gaming PC did not start ({r.get('error', 'no job')})")
    JOBS.update(jid, pc_job=pjob, step="the gaming PC is working out the camera positions")
    start, seen = time.time(), time.time()
    while True:
        time.sleep(15)
        if JOBS.get(jid).get("state") == "cancelled":
            try:
                pc.helper("POST", f"/splat/{pjob}/cancel", {}, 10)
            finally:
                raise RuntimeError("cancelled")
        if time.time() - start > 6 * 3600:
            pc.helper("POST", f"/splat/{pjob}/cancel", {}, 10)
            raise RuntimeError("the gaming PC took more than 6 hours")
        try:
            st = pc.helper("GET", f"/splat/{pjob}", None, 10) or {}
            seen = time.time()
            pc.mark_used()
        except Exception:  # noqa: BLE001 - asleep / network blip
            if time.time() - seen > 600:
                raise RuntimeError("lost contact with the gaming PC") from None
            continue
        state = str(st.get("state") or "")
        words = {"poses": "the gaming PC is working out the camera positions", "training": "the gaming PC is training the splat",
                 "uploading": "the splat is coming back to the server"}
        if state in words:
            JOBS.update(jid, step=words[state] + (f" ({st.get('progress')})" if st.get("progress") else ""))
        if state == "failed":
            raise RuntimeError("gaming PC: " + str(st.get("error") or "failed")[:250])
        if state == "done":
            info = media_tickets.get(up_tok) or {}
            if not info.get("received"):
                raise RuntimeError("the gaming PC finished but the splat did not arrive")
            return


JOBS.worker = _on_pc


def _bad(e: Exception) -> HTTPException:
    return HTTPException(404 if isinstance(e, KeyError) else 400, str(e) if not isinstance(e, KeyError) else "no such splat")


@app.get("/v1/splat/status", dependencies=[Depends(manager_auth)])
async def splat_status() -> Any:  # noqa: ANN401
    pc = routes_gamingpc.pc
    hello: dict[str, Any] = {}
    try:
        hello = await asyncio.to_thread(pc.helper, "GET", "/hello", None, 4) or {}
    except Exception:  # noqa: BLE001
        pass
    return {"pc_paired": bool((getattr(pc, "cfg", {}) or {}).get("token")), "pc_online": bool(hello),
            "ready": bool(hello.get("splat")), "why": str(hello.get("splat_error") or ""), "helper": str(hello.get("version") or "")}


@app.get("/v1/splat/jobs", dependencies=[Depends(manager_auth)])
async def splat_list() -> Any:  # noqa: ANN401
    return {"items": await asyncio.to_thread(JOBS.list)}


@app.post("/v1/splat/jobs", dependencies=[Depends(manager_auth)])
async def splat_new(body: dict[str, Any]) -> Any:  # noqa: ANN401
    return await asyncio.to_thread(JOBS.create, str(body.get("name") or ""), str(body.get("quality") or "normal"))


@app.post("/v1/splat/jobs/{jid}/upload", dependencies=[Depends(manager_auth)])
async def splat_upload(request: Request, jid: str, name: str, part: int = 0, last: int = 0) -> Any:  # noqa: ANN401
    data = await request.body()
    try:
        return await asyncio.to_thread(JOBS.add_piece, jid, name, int(part), data, bool(last))
    except (KeyError, ValueError) as e:
        raise _bad(e) from None


@app.post("/v1/splat/jobs/{jid}/start", dependencies=[Depends(manager_auth)])
async def splat_start(jid: str) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(JOBS.start, jid)
    except (KeyError, ValueError) as e:
        raise _bad(e) from None


@app.post("/v1/splat/jobs/{jid}/cancel", dependencies=[Depends(manager_auth)])
async def splat_cancel(jid: str) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(JOBS.cancel, jid)
    except KeyError as e:
        raise _bad(e) from None


@app.post("/v1/splat/jobs/{jid}/delete", dependencies=[Depends(manager_auth)])
async def splat_delete(jid: str) -> Any:  # noqa: ANN401
    try:
        await asyncio.to_thread(JOBS.remove, jid)
    except KeyError as e:
        raise _bad(e) from None
    return {"ok": True}


@app.get("/v1/splat/jobs/{jid}/view", dependencies=[Depends(manager_auth)])
async def splat_view(jid: str) -> Any:  # noqa: ANN401
    """A viewer page and the .ply on one-time links of the same address, so the page may load the file."""
    try:
        job = JOBS.get(jid)
    except KeyError as e:
        raise _bad(e) from None
    ply = JOBS.root / jid / "splat.ply"
    if job.get("state") != "done" or not ply.is_file():
        raise HTTPException(409, "this splat is not ready yet")
    ply_tok = media_tickets.issue(ply, "application/octet-stream", ply.name)
    page = JOBS.root / jid / "viewer.html"
    page.write_text(splat_jobs.VIEWER.format(name=html.escape(job.get("name") or "Splat"), src=f"/ui/m/{ply_tok}"))
    page_tok = media_tickets.issue(page, "text/html; charset=utf-8", page.name)
    return {"path": f"/ui/m/{page_tok}", "ply": f"/ui/m/{ply_tok}", "name": job.get("name"), "size": ply.stat().st_size}
