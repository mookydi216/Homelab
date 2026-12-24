"""File & photo concierge (assistant plan 9.4, owner 2026-11-30: "asking for a file and it gives that file to me").

Plain words ("send me the invoice from the dentist", "the photo of the cat on the sofa") -> search words + which kinds
to search -> Find anything (routes_find / find_anything) -> one clear winner goes to the AI outbox (the phone shows it
under "Files from the AI" with a Download button); otherwise the best few are returned to pick from.
Only the pure parts live here; the route (`POST /v1/find/fetch`) does the searching and sending.
"""

from __future__ import annotations

import re
from typing import Any

FILLER = {
    "send", "me", "give", "get", "find", "show", "fetch", "bring", "open", "please", "pls", "can", "could", "you",
    "would", "i", "want", "need", "the", "a", "an", "that", "this", "those", "these", "my", "of", "for", "to", "from",
    "with", "on", "in", "at", "about", "file", "files", "copy", "one", "some", "it", "and", "is", "was", "where",
    "what", "which", "had", "have", "last", "again",
}
# words that say what kind of thing is wanted (kept out of the search words, they pick the kinds)
KIND_WORDS = {
    "photo": "photo", "photos": "photo", "picture": "photo", "pictures": "photo", "pic": "photo", "image": "photo",
    "screenshot": "file,photo", "video": "file", "clip": "file",
    "document": "doc,file", "documents": "doc,file", "pdf": "doc,file", "invoice": "doc,file", "receipt": "doc,file",
    "letter": "doc,file", "manual": "doc,file", "contract": "doc,file", "bill": "doc,file",
    "book": "book", "ebook": "book", "epub": "book", "audiobook": "book",
    "note": "note", "notes": "note", "memo": "note",
    "apk": "file", "zip": "file",
}
KEEP_ALSO = {"invoice", "receipt", "manual", "contract", "bill", "screenshot", "apk", "pdf"}  # also good search words


def parse(text: str) -> tuple[str, str]:
    """-> (search words, kinds for /v1/find; "" = everything)."""
    words = re.findall(r"[\w'.-]+", str(text or "").lower())
    kinds: list[str] = []
    keep: list[str] = []
    for w in words:
        w = w.strip("'.-")
        if not w:
            continue
        if w in KIND_WORDS:
            for k in KIND_WORDS[w].split(","):
                if k not in kinds:
                    kinds.append(k)
            if w in KEEP_ALSO:
                keep.append(w)
            continue
        if w in FILLER:
            continue
        keep.append(w)
    q = " ".join(keep) or " ".join(words)
    return q[:200], ",".join(kinds)


SENDABLE = ("file", "book", "doc")


def ranked(groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = [r for g in groups or [] for r in (g.get("results") or [])
            if str((r.get("open") or {}).get("screen") or "") in SENDABLE and not (r.get("open") or {}).get("dir")]
    rows.sort(key=lambda r: -float(r.get("score") or 0))
    return rows


def winner(rows: list[dict[str, Any]], margin: float = 1.25) -> dict[str, Any] | None:
    """The one clear hit: the only result, or clearly ahead of the next one."""
    if not rows:
        return None
    if len(rows) == 1:
        return rows[0]
    a, b = float(rows[0].get("score") or 0), float(rows[1].get("score") or 0)
    return rows[0] if a > 0 and (b <= 0 or a >= b * margin) else None
