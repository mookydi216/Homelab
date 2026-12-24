"""Speech to text on this server (whisper_jobs.py): voice memos are transcribed by themselves, audiobooks when the owner
starts it per book (then book_align.py lines the transcript up with the e-book: audiobook page-follow).

  GET  /v1/whisper                            {available, running, queued: [ids], jobs: [{id, kind, model, state, error, t, progress, ...}]}
  GET  /v1/memos/search?q=                    {memos: [{id, t, secs, text, note, state, ...}]}   (memos switch, like /v1/memos)
  GET  /v1/books/{id}/alignment               the alignment {version, duration, language, paragraphs, matched,
                                              points: [{p, t, lead, interp?}]} (p = paragraph number, t = seconds); 404 if none yet
  GET  /v1/books/{id}/alignment/status        {state: none|queued|running|done|failed|stopped, progress, error, audio, has_alignment,
                                              matched, paragraphs}
  POST /v1/books/{id}/alignment/start         queue it (manager devices; goes on where a stopped one ended) -> the status
  POST /v1/books/{id}/alignment/stop          -> the status
The alignment file is saved next to the book as "<book name>.alignment.json".
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import background
import book_align
import data_hub as dh
import jsonfile
import reader_pages
import whisper_jobs
from routes_library import _check
from routes_web_ui import notes_dir_for_name
from server_app import CFG, CONFIG_PATH, app, auth, library, manager_auth

_cfg = CFG.get("whisper") or {}
MEMO_MODEL = str(_cfg.get("memo_model", "small"))
BOOK_MODEL = str(_cfg.get("book_model", "base"))
TRANSCRIPTS = CONFIG_PATH.parent / "transcripts"


def _notes_for(who: str) -> Path:
    """Voice memos follow the same one-notes-box rule as the web UI and Find anything."""
    return notes_dir_for_name(who)


def alignment_path(book: Path) -> Path:
    return book.with_name(book.name + ".alignment.json")


@functools.lru_cache(maxsize=2)
def _parsed(path: str, _mtime_ns: int) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _alignment(book: Path) -> dict[str, Any] | None:
    """The saved alignment (do not change it, it is shared): a reader following the audio asks for its place again and again."""
    p = alignment_path(book)
    try:
        return _parsed(str(p), p.stat().st_mtime_ns)
    except FileNotFoundError:
        return None


def _paragraphs(book: Path) -> list[str]:
    ext = book.suffix.lower()
    blocks = reader_pages.blocks_from_epub(book) if ext == ".epub" else reader_pages.blocks_from_txt(book) if ext == ".txt" else []
    return [t for _, t in blocks]


def _done(job: dict[str, Any], tr: dict[str, Any]) -> None:
    if job["kind"] == "memo":
        text = " ".join(s["text"] for s in tr["segments"]).strip()
        memo = next((m for m in dh.memos.items if m["id"] == job["memo"]), None)
        if memo is not None:
            dh.memos.complete(memo["id"], text, _notes_for(memo["who"]), how=f"whisper {job['model']} ({tr['language']})")
        Path(job["out"]).unlink(missing_ok=True)
    elif job["kind"] == "class":      # H6: a recorded lesson -> a note under Classes/
        import routes_classes
        routes_classes.on_transcribed(job, tr)
    elif job["kind"] == "book":
        book = Path(job["book"])
        al = book_align.align(_paragraphs(book), tr["segments"], float(tr["duration"] or 0), tr["language"])
        al.update(book=book.name, audio=Path(job["audio"]).name, made=int(time.time()), model=job["model"])
        text = json.dumps(al, ensure_ascii=False)
        try:
            jsonfile.write(alignment_path(book), text, private=False)
        except OSError:
            pass
        (TRANSCRIPTS / f"{job['id']}.alignment.json").write_text(text, encoding="utf-8")


def _pc_whisper() -> str:
    """The gaming PC's whisper address while its GPU server answers ('' otherwise). Lazy import: routes_gamingpc
    loads after this module. Only used when the owner left 'Use this PC for heavy AI' on."""
    try:
        import routes_gamingpc
        pc = routes_gamingpc.pc
        return pc.whisper_url() if pc.cfg.get("route_ai", True) else ""
    except Exception:  # noqa: BLE001
        return ""


queue = whisper_jobs.Queue(CONFIG_PATH.parent / "whisper-queue.json", _done, threads=int(_cfg.get("threads", 2)),
                           pc_whisper=_pc_whisper)


def _sweep() -> None:
    """Queue every memo still without text (a recording that arrived while no other speech-to-text was reachable)."""
    if not whisper_jobs.available() or not _cfg.get("memos", True):
        return
    for m in dh.memos.waiting():
        jid = f"memo-{m['id']}"
        j = queue.get(jid)
        # "done" with an error: transcribed, but the note could not be written
        if j is None or (j["state"] == "failed" or j.get("error")) and time.time() - j.get("t", 0) > 6 * 3600:
            queue.add("memo", jid, str(dh.memos.wav(m["id"])), str(TRANSCRIPTS / f"{jid}.jsonl"), MEMO_MODEL, memo=m["id"])


def _loop() -> None:
    time.sleep(45)
    queue.start()
    while True:
        try:
            _sweep()
        except Exception as e:  # noqa: BLE001
            print(f"whisper: {e}", file=sys.stderr)
        time.sleep(60)


if os.environ.get("HOMELAB_FILES_INDEX", "1") != "0":  # (tests switch background work off)
    background.start(_loop, "whisper-sweep")  # review START-04: starts after the server listens


@app.get("/v1/whisper", dependencies=[Depends(manager_auth)])
async def whisper_status() -> Any:  # noqa: ANN401
    return queue.status()


@app.get("/v1/memos/search", dependencies=[Depends(auth)])
async def memos_search(request: Request, q: str = "") -> Any:  # noqa: ANN401
    from routes_data import _who
    who = _who(request, "memos")
    return {"memos": [{k: v for k, v in m.items() if k != "who"} for m in dh.memos.search(q, who)]}


def _book(iid: str) -> tuple[Path, Path | None]:
    f = library.find("books", iid)
    if f is None:
        raise HTTPException(404, "not in the library any more")
    return f, library.audio_for(f)


def _status(iid: str, book: Path, audio: Path | None) -> dict[str, Any]:
    j = queue.get(f"book-{iid}")
    out: dict[str, Any] = {"state": j["state"] if j else "none", "progress": j.get("progress", 0) if j else 0, "error": j.get("error", "") if j else "",
                           "audio": audio.name if audio else None, "has_alignment": alignment_path(book).is_file()}
    if out["has_alignment"]:
        try:
            al = _alignment(book) or {}
            out.update(matched=al.get("matched"), paragraphs=al.get("paragraphs"), made=al.get("made"))
        except (OSError, ValueError):
            pass
    return out


@app.get("/v1/books/{iid}/alignment", dependencies=[Depends(auth)])
async def alignment_get(iid: str, request: Request) -> Any:  # noqa: ANN401
    _check(request, "books")
    book, _ = await asyncio.to_thread(_book, iid)
    al = await asyncio.to_thread(_alignment, book)
    if al is None:
        raise HTTPException(404, "no alignment for this book yet (start one: POST /v1/books/{id}/alignment/start)")
    return al


@app.get("/v1/books/{iid}/alignment/position", dependencies=[Depends(auth)])
async def alignment_position(iid: str, request: Request, t: float = 0) -> Any:  # noqa: ANN401
    """Reader position at `t` seconds: paragraph, percent read, time left and quality of the alignment."""
    _check(request, "books")
    book, _ = await asyncio.to_thread(_book, iid)
    al = await asyncio.to_thread(_alignment, book)
    if al is None:
        raise HTTPException(404, "no alignment for this book yet")
    return {**book_align.position(al, t), "quality": book_align.quality(al)}


@app.get("/v1/books/{iid}/alignment/seconds", dependencies=[Depends(auth)])
async def alignment_seconds(iid: str, request: Request, p: int = 0) -> Any:  # noqa: ANN401
    """2026-12-02 (C3): the other direction of /alignment/position - the audiobook time where paragraph `p` is read,
    so the player can continue from the sentence the owner stopped at in the e-book."""
    import assistant_planners
    _check(request, "books")
    book, _ = await asyncio.to_thread(_book, iid)
    al = await asyncio.to_thread(_alignment, book)
    if al is None:
        raise HTTPException(404, "no alignment for this book yet")
    hit = assistant_planners.handoff_position(al.get("points") or [], paragraph=max(0, int(p)))
    if hit is None:
        raise HTTPException(404, "the alignment has no points")
    return {**hit, "quality": book_align.quality(al)}


@app.get("/v1/books/{iid}/alignment/status", dependencies=[Depends(auth)])
async def alignment_status(iid: str, request: Request) -> Any:  # noqa: ANN401
    _check(request, "books")
    book, audio = await asyncio.to_thread(_book, iid)
    return await asyncio.to_thread(_status, iid, book, audio)


@app.post("/v1/books/{iid}/alignment/start", dependencies=[Depends(auth)])
async def alignment_start(iid: str, request: Request) -> Any:  # noqa: ANN401
    # 2.88 (owner): any device that may read books can start it (the Books app is not a manager device);
    # it is one queued background job per book, so nothing more than the books permission is needed
    _check(request, "books")
    book, audio = await asyncio.to_thread(_book, iid)
    if audio is None:
        raise HTTPException(409, "this book has no audiobook next to it")
    if book.suffix.lower() not in (".epub", ".txt"):
        raise HTTPException(415, "page-follow works with EPUB and TXT books")
    if not whisper_jobs.available():
        raise HTTPException(503, "speech to text (faster-whisper) is not installed on the server")
    jid = f"book-{iid}"
    queue.add("book", jid, str(audio), str(TRANSCRIPTS / f"{jid}.jsonl"), BOOK_MODEL, book=str(book))
    queue.start()
    return await asyncio.to_thread(_status, iid, book, audio)


@app.post("/v1/books/{iid}/alignment/stop", dependencies=[Depends(auth)])
async def alignment_stop(iid: str, request: Request) -> Any:  # noqa: ANN401
    _check(request, "books")
    book, audio = await asyncio.to_thread(_book, iid)
    queue.stop(f"book-{iid}")
    return await asyncio.to_thread(_status, iid, book, audio)
