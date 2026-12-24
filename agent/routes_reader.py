"""The e-ink reader's API (a thin client): the book list with reading progress, one page of a book as a 16-grey
bitmap, and "I am on page n". Layout lives here (reader_pages.py), so the board's firmware stays small."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import Depends, HTTPException, Request, Response

import reader_pages
from routes_library import _check, _find, _state_change, _state_file, _state_load
from server_app import app, auth, library


def _look(w: int, h: int, size: int, margin: int, gap: int) -> reader_pages.Look:
    return reader_pages.Look(w=w, h=h, size=size, margin=margin, gap=gap).clamp()


def _state(request: Request) -> dict[str, Any]:
    try:
        return _state_load(_state_file(request))   # the shared in-memory copy (review C4)
    except (OSError, ValueError):
        return {}


@app.get("/v1/reader/books", dependencies=[Depends(auth)])
async def reader_books(request: Request) -> Any:  # noqa: ANN401
    """Books the reader can show (txt, epub, pdf), with how far the owner has read (shared with the phone and web readers)."""
    _check(request, "books")
    items = await asyncio.to_thread(library.scan, "books", False)
    pos = (_state(request).get("pos") or {})
    out = []
    for it in items:
        if it["ext"] not in reader_pages.READABLE:
            continue
        p = pos.get(it["id"]) or {}
        out.append({"id": it["id"], "title": it["title"], "ext": it["ext"], "size": it["size"],
                    "page": int(p.get("p", -1)), "frac": round(float(p.get("f", 0.0)), 4), "at": int(p.get("at", 0))})
    out.sort(key=lambda b: (-b["at"], b["title"].lower()))
    return {"books": out}


@app.get("/v1/reader/page", dependencies=[Depends(auth)])
async def reader_page(request: Request, id: str, n: int = 0, w: int = 1024, h: int = 758, size: int = 26,  # noqa: A002
                      margin: int = 56, gap: int = 10, y0: int = 0, rows: int = 0) -> Any:  # noqa: ANN401
    """Page n (0 based) of a book; the page count rides in the bitmap header. y0/rows = only those rows (a board with little RAM
    asks for a strip at a time)."""
    _check(request, "books")
    f = await _find("books", id)
    ext = f.suffix.lstrip(".").lower()
    if ext not in reader_pages.READABLE:
        raise HTTPException(415, f"the reader cannot show .{ext} yet (txt, epub, pdf)")
    try:
        blob = await asyncio.to_thread(reader_pages.render_page, f, ext, max(0, n), _look(w, h, size, margin, gap), y0, rows)
    except Exception as e:  # noqa: BLE001 - a broken file should not take the server down
        raise HTTPException(422, f"could not lay this book out: {type(e).__name__}") from e
    return Response(blob, media_type="application/x-eink-page")


@app.post("/v1/reader/pos", dependencies=[Depends(auth)])
async def reader_pos(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Remember the page: merged into the same reading-position file as the phone / web readers (they read the
    fraction `f`; this reader also keeps its own page number `p`)."""
    _check(request, "books")
    iid = str(body.get("id", ""))
    await _find("books", iid)
    page, pages = int(body.get("page", 0)), max(1, int(body.get("pages", 1)))

    def change(state: dict[str, Any]) -> None:
        for part in ("pos", "marks", "prefs"):
            state.setdefault(part, {})
        state["pos"][iid] = {"p": page, "pages": pages, "f": round(page / (pages - 1), 4) if pages > 1 else 0.0,
                             "at": int(time.time() * 1000)}
    await asyncio.to_thread(_state_change, _state_file(request), change)
    return {"ok": True}
