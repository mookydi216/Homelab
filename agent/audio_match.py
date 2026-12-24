"""Pair downloaded audiobooks with their e-books (owner request 2026-11-26:
"connect all the downloaded audio books to their books" and do it automatically).

A bought audiobook grabbed from the book's long-press search lands in the books folders under a
release name ("Andy Weir - Project Hail Mary.m4b"), not under the e-book's name
("Project Hail Mary -- Andy Weir -- 2017 -- <hash>.azw3"). Exact stem matching in `media_library`
therefore leaves it unconnected. This module does the conservative title pairing once per books
scan, and holds short-lived hints from "grab this audiobook for this book" so even a messy release
name attaches to the right e-book when the download finishes.

Nothing here moves or renames a file: a wrong guess only affects which "Play audiobook" button is
shown, and an exact same-name file always wins (see `media_library.Library.audio_for`).
"""
from __future__ import annotations

import re
import time
from collections import Counter
from pathlib import Path
from typing import Any

import jsonfile
from server_config import CONFIG_PATH

HINT_FILE = CONFIG_PATH.parent / "audio-wanted.json"
HINT_TTL = 30 * 24 * 3600          # a hint older than a month is just noise
MAX_LEN = 200

_ARTICLES = ("the", "a", "an")
# Words that say "this is audio", not what the book is. "book"/"part" are kept as separators only
# when trailing (see _TRAILING), so "Rama Series, Book 2" still has a distinct key.
_JUNK = frozenset({"audiobook", "audio", "unabridged", "abridged", "mp3", "m4b", "m4a", "flac",
                   "wav", "ogg", "edition", "ed", "vol", "volume", "repack", "retail", "full",
                   "complete", "narrated", "narration", "download", "archive", "library"})
_TRAILING = re.compile(r"[\s,._–—-]*(?:part|disc|cd|track|chapter|ch|book|vol(?:ume)?|no\.?)\s*#?\s*\d{1,3}\s*$", re.I)
_SEG = re.compile(r"\s*(?:--+|–|—|\s-\s)\s*")
_NON = re.compile(r"[^a-z0-9]+")
_VARIANT = re.compile(r"^(?:ai\s+)?(?:narration|narrated\s+by\s+.+|unabridged|abridged|version\s*\d+)$", re.I)
# The volume an audio release name says it is ("..., Book 8", "DungeonCrawlerCarlBook4_ep7", "Vol. 2").
# Used only to stop one series' volumes from borrowing each other's audio through a loose hint:
# a "Dungeon Crawler Carl" hint for Book 1 must not attach "Dungeon Crawler Carl, Book 8".
_SERIES_NUM = re.compile(
    r"(?i)(?<![a-z])(?:book|vol(?:ume)?)\s*\.?\s*#?\s*(\d{1,3})(?!\d)"   # ", Book 8", "Vol. 12"
    r"|(?:book|vol(?:ume)?)(\d{1,3})(?!\d)")                              # "…CarlBook4_ep7"


def _label_key(text: str) -> str:
    """Like compact(), but keeps 'narration' - it is a useful variant label, not a title word."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", str(text or "").casefold())).strip()


def series_number(text: str) -> int | None:
    """The series volume an audio name claims ("..., Book 8" -> 8), or None when it says nothing.

    Only "book"/"vol"/"volume" markers count, so a year or a chapter number in the name is not
    mistaken for a volume. A name with no marker is never filtered by this rule.
    """
    m = _SERIES_NUM.search(str(text or "")[:MAX_LEN])
    if not m:
        return None
    try:
        return int(m.group(1) or m.group(2))
    except (TypeError, ValueError):
        return None


def _unprefix(text: str) -> str:
    """Remove a leading "[Series 2 - Series 2]" tag BEFORE splitting on ' - ', which appears inside
    those tags in this library and used to make the series name look like the book's title."""
    raw = str(text or "")[:MAX_LEN].strip()
    while raw[:1] in ("[", "("):
        close = "]" if raw[0] == "[" else ")"
        end = raw.find(close)
        raw = (raw[end + 1:] if end >= 0 else raw[1:]).strip()
    return raw


def compact(text: str) -> str:
    """One release-name fragment -> a comparable key ("The Cyberiad" and "cyberiad" agree)."""
    raw = _unprefix(text).split("[", 1)[0].split("(", 1)[0].split("{", 1)[0]   # trailing tag info is clutter
    raw = _TRAILING.sub(" ", raw)
    words = [w for w in _NON.sub(" ", raw.casefold()).split() if w and w not in _JUNK]
    if words and words[0] in _ARTICLES:
        words = words[1:]
    return "".join(words)


def candidates(name: str) -> set[str]:
    """Every plausible title key in a file name. Author-first and title-first releases both work:
    the audio's *author* fragment can never match an e-book's title key, only its title fragment can."""
    raw = _unprefix(name)
    out: set[str] = set()
    for part in _SEG.split(raw):
        key = compact(part)
        if len(key) >= 6:
            out.add(key)
    return out


def title_keys(row: dict[str, Any], saved_title: str = "", authors: frozenset[str] = frozenset()) -> set[str]:
    """All title fragments of an e-book. A name that is used as an author elsewhere in the
    catalogue ("Ann Leckie -- ...") is never treated as a title here ("Ann Leckie - Translation
    State"), so two books by the same author cannot borrow each other's audiobook."""
    out: set[str] = set()
    for part in _SEG.split(_unprefix(row.get("title") or "")):
        out |= candidates(part)
    if saved_title:
        out |= candidates(saved_title)
    return out - authors


def author_keys(books: list[dict[str, Any]], saved: dict[str, dict[str, Any]] | None = None) -> frozenset[str]:
    """Author-like names learned from the catalogue: the slot after a "Title -- Author --" name,
    saved metadata authors, and any name that is also used as a title by author-first files."""
    first: Counter[str] = Counter()
    other: Counter[str] = Counter()
    out: set[str] = set()
    for row in books:
        parts = _SEG.split(_unprefix(row.get("title") or ""))
        if parts:
            for key in candidates(parts[0]):
                first[key] += 1
        for part in parts[1:]:
            for key in candidates(part):
                other[key] += 1
        if saved:
            out |= candidates(str(saved.get(str(row.get("id") or ""), {}).get("author") or ""))
    # A name seen as "author" in one file and as a whole title in another is definitely an author.
    out |= {key for key, n in other.items() if n >= 2 or first.get(key)}
    return frozenset(out)


def _load_hints() -> dict[str, dict[str, Any]]:
    data = jsonfile.load(HINT_FILE, {})
    if not isinstance(data, dict):
        return {}
    now = time.time()
    out = {str(k): v for k, v in data.items()
           if isinstance(v, dict) and now - float(v.get("at") or 0) < HINT_TTL
           and str(v.get("title") or "") and str(v.get("book") or k)}
    if len(out) != len(data):
        jsonfile.save(HINT_FILE, out)
    return out


def remember(book_id: str, title: str, now: float | None = None) -> None:
    """Remember that a grabbed audiobook belongs to this e-book, even if its release name differs."""
    book_id = str(book_id or "")[:64]
    title = str(title or "")[:MAX_LEN]
    if not book_id or not title:
        return
    hints = _load_hints()
    hints[book_id] = {"book": book_id, "title": title, "at": now if now is not None else time.time()}
    jsonfile.save(HINT_FILE, hints)


def pair(books: list[dict[str, Any]], audio_index: dict[str, list[tuple[Path, str, int]]],
         saved: dict[str, dict[str, Any]] | None = None,
         wanted: dict[str, dict[str, Any]] | None = None
         ) -> dict[str, list[tuple[str, Path, str, int]]]:
    """Audio file -> visit card for the book it belongs to: {book id: [(label, path, ext, size)]}.

    `audio_index` is the one `media_library.Library._index_audio` already builds; `saved` is
    `book_meta.all()` (may be None), `wanted` is `audio-wanted.json` (may be None). Only keys shared
    by an audio title fragment and an e-book *title* are accepted - a 6-character minimum keeps
    "Chapter 1" and "01-01-Introduction" from attaching to anything.
    """
    authors = author_keys(books, saved)
    # 2026-12-01: the saved volume number, so a hint for one volume cannot attach a different
    # volume of the same series ("Dungeon Crawler Carl" Book 1 vs ", Book 8").
    book_num: dict[str, int] = {}
    for sid, rec in (saved or {}).items():
        try:
            n = int(str(rec.get("number") or "").strip())
        except (TypeError, ValueError):
            continue
        if n > 0:
            book_num[str(sid)] = n
    by_key: dict[str, list[str]] = {}
    for row in books:
        bid = str(row.get("id") or "")
        if not bid:
            continue
        for key in title_keys(row, (saved or {}).get(bid, {}).get("title", ""), authors):
            by_key.setdefault(key, []).append(bid)

    # Hints are deliberately looser than normal matches: a torrent name can have a retailer prefix
    # ("MHZ.978…Mickey7.Unabridged") that no exact key survives. A distinctive (>=6 char) word from
    # the search term inside the audio key is enough, and the hint names one specific e-book only.
    hints: list[tuple[str, set[str]]] = []
    for hint_bid, hint in (wanted or {}).items():
        bid = str(hint_bid or hint.get("book") or "")
        terms = candidates(str(hint.get("title") or ""))
        for word in re.findall(r"[a-z0-9]{6,}", str(hint.get("title") or "").casefold()):
            if word not in _JUNK:
                terms.add(word)
        if bid and terms:
            hints.append((bid, terms))

    out: dict[str, list[tuple[str, Path, str, int]]] = {}
    for entries in audio_index.values():
        for path, ext, size in entries:
            keys = candidates(path.stem)
            anum = series_number(path.stem)
            if anum is None:
                anum = series_number(path.parent.name)
            hits: list[str] = []
            for key in keys:
                for bid in by_key.get(key, []):
                    if bid not in hits:
                        hits.append(bid)
                for bid, terms in hints:
                    if bid not in hits and any(t in key or key in t for t in terms):
                        hits.append(bid)
            # 2026-11-26: a joined chapter set ("And Another Thing Disc 1/01-04-Maybe Trillian
            # didn't.mp3") carries the book's title in its folder, not in any chapter name. Accept
            # only exact folder-title keys here - loose hint matching on generic folder words would
            # attach a whole series to the wrong book.
            folder_keys = {k for k in candidates(path.parent.name) if k not in _JUNK}
            for key in folder_keys:
                for bid in by_key.get(key, []):
                    if bid not in hits:
                        hits.append(bid)
            if anum is not None and hits:
                # A release that names its volume only belongs to that volume (or to a book that
                # saves no number at all); Book 1 must not inherit ", Book 8" through a shared word.
                hits = [b for b in hits if book_num.get(b) in (None, anum)]
            if not hits:
                continue
            matched = {k for k in keys if k in by_key} | {k for k in folder_keys if k in by_key}
            for bid in hits:
                label = ""
                for part in _SEG.split(_unprefix(path.stem)):
                    k = compact(part)
                    if k and k not in matched and _VARIANT.match(_label_key(part)):
                        label = part.strip()[:80]
                        break
                rows = out.setdefault(bid, [])
                if any(r[1] == path for r in rows):
                    continue
                if not label and rows:
                    label = f"Version {len(rows) + 1}"
                rows.append((label, path, ext, size))
    return out
