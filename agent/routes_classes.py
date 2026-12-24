"""H6 class recorder (server side): the phone records a lesson and sends it in small pieces; the server joins them, transcribes
them (the shared whisper queue, gaming PC GPU first when allowed) and writes a note under `Classes/` in the notes box, so Find anything,
the calendar scan (tests / deadlines said in class) and flashcards can use it.

  POST /v1/classes/{cid}/chunk?n=<int>     body = raw 16 kHz mono 16-bit PCM (up to 4 MB per piece, about 2 minutes)
  POST /v1/classes/{cid}/finish {title, subject}   join the pieces, queue the transcription
  GET  /v1/classes                         lessons and their state (recording | queued | done | failed) + note path
"""

from __future__ import annotations

import asyncio
import re
import shutil
import threading
import time
import wave
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import class_notes
import jsonfile
from server_app import CONFIG_PATH, app, manager_auth

ROOT = CONFIG_PATH.parent / "classes"
META = CONFIG_PATH.parent / "classes.json"
_CID = re.compile(r"^[a-z0-9]{8,32}$")
RATE = 16000
_lock = threading.Lock()


def _meta() -> list[dict[str, Any]]:
    m = jsonfile.load(META, []) or []
    return m if isinstance(m, list) else []


def _set(cid: str, **kw: Any) -> dict[str, Any]:
    with _lock:                       # pieces arrive while the transcription thread finishes another lesson
        rows = _meta()
        row = next((r for r in rows if r["id"] == cid), None)
        if row is None:
            row = {"id": cid, "state": "recording", "t": int(time.time())}
            rows.append(row)
        row.update(kw)
        jsonfile.save(META, rows[-200:])
    return row


@app.post("/v1/classes/{cid}/chunk", dependencies=[Depends(manager_auth)])
async def class_chunk(cid: str, request: Request, n: int = 0) -> Any:  # noqa: ANN401
    if not _CID.match(cid) or not 0 <= n < 5000:
        raise HTTPException(400, "bad lesson id or piece number")
    data = await request.body()
    if not 2 <= len(data) <= 4 * 1024 * 1024:
        raise HTTPException(413, "a piece is 2 bytes to 4 MB")
    d = ROOT / cid
    await asyncio.to_thread(lambda: (d.mkdir(parents=True, exist_ok=True), (d / f"{n:05d}.pcm").write_bytes(data[: len(data) // 2 * 2])))
    _set(cid)
    return {"ok": True, "n": n}


def _join(cid: str) -> Path:
    d = ROOT / cid
    pieces = sorted(d.glob("*.pcm"))
    if not pieces:
        raise ValueError("nothing was recorded")
    out = ROOT / f"{cid}.wav"
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        for p in pieces:
            w.writeframes(p.read_bytes())
    shutil.rmtree(d, ignore_errors=True)       # the joined WAV is the only copy now (the notes keep the text)
    return out


@app.post("/v1/classes/{cid}/finish", dependencies=[Depends(manager_auth)])
async def class_finish(cid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    import routes_whisper
    if not _CID.match(cid):
        raise HTTPException(400, "bad lesson id")
    title, subject = str((body or {}).get("title") or "")[:80], str((body or {}).get("subject") or "")[:60]
    try:
        wav = await asyncio.to_thread(_join, cid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    out = routes_whisper.TRANSCRIPTS / f"class-{cid}.jsonl"
    routes_whisper.queue.add("class", f"class-{cid}", str(wav), str(out), routes_whisper.MEMO_MODEL, cid=cid)
    return _set(cid, state="queued", title=title, subject=subject, day=time.strftime("%Y-%m-%d"), secs=round(wav.stat().st_size / (RATE * 2)))


def on_transcribed(job: dict[str, Any], tr: dict[str, Any]) -> None:
    """Called by routes_whisper when a class job ends: write the note, scan it for dates, forget the big WAV."""
    import server_app
    cid = str(job.get("cid") or "")
    row = next((r for r in _meta() if r["id"] == cid), {"title": "", "subject": "", "day": time.strftime("%Y-%m-%d")})
    md = class_notes.note_markdown(row.get("title", ""), row.get("subject", ""), row.get("day", ""), tr.get("language", ""), tr.get("segments") or [])
    name = re.sub(r"[^\w .,()&-]", "_", f"{row.get('day', '')} {row.get('subject') or row.get('title') or 'class'}").strip()[:80] + ".md"
    folder = Path(server_app.NOTES_DIR) / "Classes"
    folder.mkdir(parents=True, exist_ok=True)
    note = folder / name
    n = 2
    while note.exists():
        note = folder / f"{name[:-3]} ({n}).md"
        n += 1
    note.write_text(md, encoding="utf-8")
    try:
        import routes_life
        routes_life.scan_dates_in(md[:4000], "class")
    except Exception:  # noqa: BLE001
        pass
    _set(cid, state="done", note=str(note.relative_to(server_app.NOTES_DIR)), language=tr.get("language", ""))
    Path(job["audio"]).unlink(missing_ok=True)
    Path(job["out"]).unlink(missing_ok=True)


@app.get("/v1/classes", dependencies=[Depends(manager_auth)])
async def class_list() -> Any:  # noqa: ANN401
    import routes_whisper
    rows = list(reversed(_meta()))[:50]
    for r in rows:
        job = routes_whisper.queue.get(f"class-{r['id']}") if r.get("state") == "queued" else None
        if job and (job["state"] in ("failed", "stopped") or job.get("error")):     # the queue only calls back when it worked
            r["state"] = "failed"
    return {"items": rows}


@app.post("/v1/classes/{cid}/retry", dependencies=[Depends(manager_auth)])
async def class_retry(cid: str) -> Any:  # noqa: ANN401
    """Queue the transcription of an already joined lesson again (a failed or stopped job). The WAV is kept until the note is written."""
    import routes_whisper
    wav = ROOT / f"{cid}.wav"
    if not _CID.match(cid) or not wav.is_file():
        raise HTTPException(404, "no such lesson recording")
    out = routes_whisper.TRANSCRIPTS / f"class-{cid}.jsonl"
    out.unlink(missing_ok=True)
    routes_whisper.queue.add("class", f"class-{cid}", str(wav), str(out), routes_whisper.MEMO_MODEL, cid=cid)
    return _set(cid, state="queued")
