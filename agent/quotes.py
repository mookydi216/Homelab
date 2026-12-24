"""Quotes (2026-12-20, owner's pick 1): passages marked in books, all on one page, and as one text file."""

from __future__ import annotations

import re
import threading
import time
import uuid
from typing import Any

import jsonfile
from server_config import CONFIG_PATH

STATE = CONFIG_PATH.parent / "quotes.json"
_lock = threading.Lock()


def _rows() -> list[dict[str, Any]]:
    d = jsonfile.load(STATE, [])
    return d if isinstance(d, list) else []


def add(text: str, book: str = "", iid: str = "", block: int = -1, note: str = "", qid: str = "") -> dict[str, Any]:
    """`qid` comes from a phone that marked it offline: sending the same one twice keeps one copy."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()[:4000]
    if not text:
        raise ValueError("nothing was marked")
    qid = qid if re.fullmatch(r"[0-9a-f]{8,32}", qid or "") else uuid.uuid4().hex[:12]
    with _lock:
        rows = _rows()
        old = next((r for r in rows if r["id"] == qid or (r["text"] == text and r["iid"] == iid)), None)
        if old:
            return old
        row = {"id": qid, "text": text, "book": str(book or "")[:300], "iid": str(iid or "")[:64], "block": int(block), "note": str(note or "")[:2000], "at": int(time.time())}
        jsonfile.save(STATE, [*rows, row])
    return row


def note(qid: str, text: str) -> dict[str, Any]:
    with _lock:
        rows = _rows()
        r = next((r for r in rows if r["id"] == qid), None)
        if r is None:
            raise KeyError(qid)
        r["note"] = str(text or "").strip()[:2000]
        jsonfile.save(STATE, rows)
    return {"message": "Saved."}


def drop(qid: str) -> dict[str, Any]:
    with _lock:
        rows = _rows()
        left = [r for r in rows if r["id"] != qid]
        if len(left) == len(rows):
            raise KeyError(qid)
        jsonfile.save(STATE, left)
    return {"message": "Removed."}


def listing(q: str = "", iid: str = "") -> list[dict[str, Any]]:
    words = q.lower().split()
    out = []
    for r in reversed(_rows()):
        if iid and r["iid"] != iid:
            continue
        if words and not all(w in f"{r['text']} {r['book']} {r['note']}".lower() for w in words):
            continue
        day = time.strftime("%d %b %Y", time.localtime(r["at"]))
        out.append({**r, "line": " · ".join(x for x in (r["book"], day, r["note"]) if x)})
    return out


def export() -> str:
    books: dict[str, list[dict[str, Any]]] = {}
    for r in _rows():
        books.setdefault(r["book"] or "Other", []).append(r)
    parts = []
    for b in sorted(books, key=str.lower):
        parts.append(f"# {b}\n")
        for r in sorted(books[b], key=lambda r: (r["block"], r["at"])):
            parts.append(f"> {r['text']}\n" + (f"\n{r['note']}\n" if r["note"] else ""))
    return "\n".join(parts) + "\n"
