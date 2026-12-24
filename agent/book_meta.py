"""Book metadata editor (F80): a tiny JSON store keyed by the library item id.

The store is deliberately NOT derived from the file name: editing a title/author/series here never renames
or moves the book, so its id (sha1 of library root + relative path) stays stable and the phone's reading
positions, marks and covers keep pointing at the same book. Folders are only used by `derived()` as a
best-effort fallback for books that have no saved metadata yet; that guess is never written to disk.

Shape: {"<iid>": {"title": ..., "author": ..., "series": ..., "number": int | float | ""}}
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import jsonfile
from server_config import CONFIG_PATH

FILENAME = CONFIG_PATH.parent / "book-meta.json"
FIELDS = ("title", "author", "series", "number")
MAX_LEN = 160

_BRACKET_NUM = re.compile(r"\s*[\[(]\s*(?:#\s*)?(\d{1,4})\s*[\])]\s*$")
_MARKED_NUM = re.compile(r"\s*(?:#|no\.?|book|vol(?:ume)?\.?|part)\s*(\d{1,4})\s*$", re.I)
_PLAIN_NUM = re.compile(r"\s+(\d{1,4})\s*$")
_SERIES_FOLDER = re.compile(r"series|vol(?:ume)?|book|part|#|\b\d{1,4}\b", re.I)
_FOLDER_JUNK = frozenset({"books", "book", "library", "ebooks", "downloads", "audiobooks", "new", "root"})
_CACHE: dict[str, dict[str, Any]] | None = None


def _text(value: Any) -> str:
    """One line of printable text, at most MAX_LEN characters."""
    if value is None:
        return ""
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value))
    return re.sub(r"\s+", " ", text).strip()[:MAX_LEN]


def _number(value: Any) -> int | float | str:
    """A series number 0..9999, or "" for 'not set'.

    Whole numbers stay ints (the old sidecar format); decimals such as 3.5 / 7.6 are kept as
    floats so novellas and in-between entries sort between their numbered neighbours.
    """
    if value is None or isinstance(value, bool):
        return ""
    try:
        n = float(str(value).strip())
    except (TypeError, ValueError):
        return ""
    if not 0 <= n <= 9999:
        return ""
    return int(n) if n.is_integer() else round(n, 2)


def _blank() -> dict[str, Any]:
    return {"title": "", "author": "", "series": "", "number": ""}


def _load() -> dict[str, dict[str, Any]]:
    global _CACHE
    if _CACHE is None:
        data = jsonfile.load(FILENAME, {})
        _CACHE = ({str(k): {"title": _text(v.get("title")), "author": _text(v.get("author")),
                            "series": _text(v.get("series")), "number": _number(v.get("number"))}
                   for k, v in data.items() if isinstance(k, str) and isinstance(v, dict)}
                  if isinstance(data, dict) else {})
    return _CACHE


def _flush() -> None:
    try:
        jsonfile.save(FILENAME, _load())
    except OSError:
        # A full/read-only disk must not break reading the book: the in-memory copy still works.
        pass


def all() -> dict[str, dict[str, Any]]:  # noqa: A001 - simple, obvious API for the route
    """Every saved record (a shallow copy so callers cannot mutate the cache)."""
    return {iid: dict(row) for iid, row in _load().items()}


def get(iid: str) -> dict[str, Any]:
    """One record, with all four fields present (empty when nothing is saved yet)."""
    row = _load().get(str(iid))
    return {**_blank(), **(row or {})}


def save(iid: str, patch: dict[str, Any] | None) -> dict[str, Any]:
    """Merge and sanitize a patch, persist it, and return the saved record. Unknown keys are dropped."""
    key = str(iid)[:64]
    if not key:
        raise ValueError("no item id")
    row = get(key)
    patch = patch if isinstance(patch, dict) else {}
    for field in ("title", "author", "series"):
        if field in patch:
            row[field] = _text(patch[field])
    if "number" in patch:
        row["number"] = _number(patch["number"])
    _load()[key] = row
    _flush()
    return dict(row)


def _split_number(title: str) -> tuple[str, int | str]:
    """Pull a trailing series number off a guessed title. Conservative: years and single words stay."""
    for pattern in (_BRACKET_NUM, _MARKED_NUM):
        m = pattern.search(title)
        if m:
            return title[:m.start()].strip(" -–—(),[]") or title, _number(m.group(1))
    m = _PLAIN_NUM.search(title)
    if m:
        n = _number(m.group(1))
        if isinstance(n, int) and 0 < n < 1900 and len(title[:m.start()].split()) >= 2:
            return title[:m.start()].strip(" -–—"), n
    return title, ""


def derived(path: Path, item: dict[str, Any] | None) -> dict[str, Any]:
    """Guess title/author/series from an `Author/Title` (or `Author/Series/Title`) folder.

    A fallback for display only - the caller merges these under saved values and never persists them. A
    guess is often wrong (a genre folder is not an author), hence the conservative rules below.
    """
    item = item or {}

    def folder_parts(values: list[str]) -> list[str]:
        # Drop Windows drive anchors / UNC roots from an absolute path - they are not authors.
        return [_text(p) for p in values if p and p not in (".", "..")
                and not re.fullmatch(r"[A-Za-z]:\\?", p) and not p.startswith("\\\\")]

    # A scanned item always has a `folder` ("" at the root): an empty one means "no author/title folder",
    # so do not mistake the library root's own name for a title. Only fall back to the path when the
    # caller did not supply a folder at all.
    parts = folder_parts(str(item.get("folder") or "").replace("\\", "/").split("/"))
    if not parts and "folder" not in item and isinstance(path, Path):
        parts = folder_parts(list(path.parent.parts[-2:]))
    author, series, raw = "", "", ""

    if len(parts) == 1:
        if parts[0].lower() not in _FOLDER_JUNK:
            author = parts[0]  # Author/<file>: only the author is in the folder
    elif len(parts) >= 2:
        if len(parts) == 2 and _SERIES_FOLDER.search(parts[-1]) and parts[0].lower() not in _FOLDER_JUNK:
            author, series = parts[0], parts[-1]  # Author/Series/<file>
        else:
            if parts[-1].lower() not in _FOLDER_JUNK:
                raw = parts[-1]
            if parts[-2].lower() not in _FOLDER_JUNK:
                author = parts[-2]
            if len(parts) >= 3 and _SERIES_FOLDER.search(parts[-2]) and parts[-3].lower() not in _FOLDER_JUNK:
                author, series = parts[-3], parts[-2]

    if not raw:
        raw = _text(item.get("title") or (path.stem if isinstance(path, Path) else ""))
    title, number = _split_number(raw)
    out = {"title": _text(title), "author": _text(author), "series": _text(series), "number": number}
    if not out["title"]:
        out["title"] = _text(item.get("name") or (path.name if isinstance(path, Path) else ""))[:MAX_LEN]
    return out
