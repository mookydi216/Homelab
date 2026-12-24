"""Small, private quick notes kept on the server (owner request: a place for short reminders from the apps).

Notes are plain JSON files in one folder, so they survive a restart and can be backed up with everything else.
Titles and tags are free text; the file name is always an id, so no note can write outside the folder.
Deleted notes move to a `trash` subfolder and can be restored. Pure filesystem code - test with temp folders.

Run: python test_quick_notes.py
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import jsonfile


class NoteError(ValueError):
    pass


class NotFound(NoteError):
    pass


_ID = re.compile(r"^[0-9a-f]{12,32}$")


def _clean(value: Any, limit: int = 4000) -> str:
    return str(value or "").replace("\x00", "").strip()[:limit]


def _tags(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        raw = [str(x) for x in value]
    else:
        raw = str(value or "").replace(";", ",").split(",")
    out: list[str] = []
    for t in raw:
        t = re.sub(r"\s+", " ", _clean(t, 40)).lower().lstrip("#")
        if t and t not in out:
            out.append(t)
    return out[:12]


class Notes:
    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder).expanduser()
        self.trash = self.folder / "trash"

    def _ensure(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)

    def _file(self, note_id: str, *, trashed: bool = False) -> Path:
        if not _ID.fullmatch(str(note_id or "")):
            raise NoteError("bad note id")
        return (self.trash if trashed else self.folder) / f"{note_id}.json"

    def _read(self, path: Path) -> dict[str, Any]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise NotFound("that note is unreadable") from None
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _write(path: Path, note: dict[str, Any]) -> None:
        jsonfile.write(path, json.dumps(note, ensure_ascii=False, indent=2))

    def _all(self, folder: Path | None = None) -> list[dict[str, Any]]:
        """Every readable note: one broken file (or one deleted just now) never hides the others."""
        out = []
        for p in sorted((folder or self.folder).glob("*.json")):
            try:
                out.append(self._read(p))
            except NotFound:
                continue
        return out

    @staticmethod
    def _sorted(notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Pinned first, then the newest."""
        return sorted(notes, key=lambda n: (bool(n.get("pinned")), float(n.get("modified") or 0), str(n.get("id") or "")), reverse=True)

    @staticmethod
    def _holds(note: dict[str, Any], q: str) -> bool:
        return q in f"{note.get('title', '')} {note.get('body', '')} {' '.join(note.get('tags', []))}".lower()

    def add(self, title: str, body: str = "", tags: Any = "") -> dict[str, Any]:
        self._ensure()
        now = time.time()
        note = {"id": f"{int(now * 1000):012x}{int(time.time_ns() % 0xFFFFF):05x}",
                "title": _clean(title, 160) or "Untitled note", "body": _clean(body), "tags": _tags(tags),
                "pinned": False, "created": now, "modified": now}
        self._write(self._file(note["id"]), note)
        return note

    def get(self, note_id: str) -> dict[str, Any]:
        return self._read(self._file(note_id))

    def edit(self, note_id: str, *, title: Any = None, body: Any = None, tags: Any = None,
             pinned: Any = None) -> dict[str, Any]:
        p = self._file(note_id)
        note = self._read(p)
        if title is not None:
            note["title"] = _clean(title, 160) or "Untitled note"
        if body is not None:
            note["body"] = _clean(body)
        if tags is not None:
            note["tags"] = _tags(tags)
        if pinned is not None:
            note["pinned"] = bool(pinned)
        note["modified"] = time.time()
        self._write(p, note)
        return note

    def pin(self, note_id: str, on: bool = True) -> dict[str, Any]:
        """Pin (or unpin) a note so it stays at the top of every app's list."""
        return self.edit(note_id, pinned=on)

    def export(self, note_id: str) -> str:
        """One note as Markdown, ready to copy into a document or another app."""
        n = self.get(note_id)
        tags = " ".join("#" + t for t in n.get("tags", []))
        return f"# {n.get('title', 'Untitled')}\n\n{n.get('body', '')}\n\n{tags}\n".strip() + "\n"

    def export_all(self) -> str:
        """Every live note as one Markdown document, newest / pinned first."""
        return "\n---\n\n".join(self.export(n["id"]) for n in self._sorted(self._all()))

    def delete(self, note_id: str) -> dict[str, Any]:
        p = self._file(note_id)
        note = self._read(p)
        self.trash.mkdir(parents=True, exist_ok=True)
        p.replace(self._file(note_id, trashed=True))
        return {"deleted": note_id, "title": note.get("title", "")}

    def restore(self, note_id: str) -> dict[str, Any]:
        src = self._file(note_id, trashed=True)
        if not src.is_file():
            raise NotFound("nothing to restore")
        src.replace(self._file(note_id))
        return {"restored": note_id}

    def purge(self, note_id: str) -> dict[str, Any]:
        p = self._file(note_id, trashed=True)
        if not p.is_file():
            raise NotFound("nothing to purge")
        p.unlink()
        return {"purged": note_id}

    def duplicate(self, note_id: str) -> dict[str, Any]:
        """Copy a note, for a template or a list you want to start again from."""
        src = self.get(note_id)
        return self.add(src.get("title", "") + " (copy)", src.get("body", ""), src.get("tags", []))

    def list(self, query: str = "", tag: str = "", limit: int = 100) -> dict[str, Any]:
        q = _clean(query, 120).lower()
        t = _clean(tag, 40).lower().lstrip("#")
        found = self._sorted([n for n in self._all() if (not t or t in n.get("tags", [])) and self._holds(n, q)])
        rows = found[:max(1, min(int(limit), 500))]
        return {"notes": rows, "count": len(rows), "total": len(found), "query": q, "tag": t}

    def trashed(self) -> list[dict[str, Any]]:
        return self._all(self.trash)

    def tags(self) -> list[dict[str, Any]]:
        counts: dict[str, int] = {}
        for note in self._all():
            for t in note.get("tags", []):
                counts[t] = counts.get(t, 0) + 1
        return [{"tag": k, "count": v} for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]

    def stats(self) -> dict[str, Any]:
        """A small summary for a home screen / WebUI header: how many notes, pinned, tags and trash."""
        notes = self._all()
        return {"total": len(notes), "pinned": sum(1 for n in notes if n.get("pinned")),
                "tagged": sum(1 for n in notes if n.get("tags")), "tags": len(self.tags()),
                "trashed": len(self.trashed()),
                "newest": max((float(n.get("modified") or 0) for n in notes), default=0)}

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        """The most recently changed notes (for a 'continue where I left off' card)."""
        return self.list(limit=limit)["notes"]

    def pinned(self) -> list[dict[str, Any]]:
        """Pinned notes, newest first (for a home screen shortcut row)."""
        return [n for n in self._sorted(self._all()) if n.get("pinned")]

    def word_count(self, note_id: str) -> dict[str, Any]:
        """Words / characters / reading seconds of one note (for a status line in the editor)."""
        n = self.get(note_id)
        body = str(n.get("body") or "")
        words = len(body.split())
        return {"words": words, "chars": len(body), "read_s": max(1, round(words / 3.5))}

    def export_json(self) -> str:
        """Every live note plus the trash as one JSON backup (titles, bodies, tags, times)."""
        return json.dumps({"notes": self._sorted(self._all()), "trash": self.trashed()},
                          indent=1, sort_keys=True, ensure_ascii=False)

    def import_json(self, data: str, replace: bool = False) -> dict[str, Any]:
        """Restore notes saved by `export_json()` (add or replace), reusing ids so links stay intact."""
        try:
            blob = json.loads(data)
        except (TypeError, ValueError):
            raise NoteError("not a notes backup") from None
        if not isinstance(blob, dict) or not isinstance(blob.get("notes", []), list):
            raise NoteError("not a notes backup")
        try:
            rows = {str(n["id"]): {**n, "pinned": bool(n.get("pinned")), "created": float(n.get("created") or time.time()),
                                   "modified": float(n.get("modified") or time.time())}
                    for n in blob.get("notes", []) if isinstance(n, dict) and _ID.fullmatch(str(n.get("id", "")))}
        except (TypeError, ValueError):
            raise NoteError("not a notes backup") from None
        self._ensure()
        existing = {p.stem for p in self.folder.glob("*.json")}
        fresh = [i for i in rows if replace or i not in existing]
        for i in fresh:
            self._write(self._file(i), rows[i])
        if replace:   # the old ones go last: a failure half way loses nothing
            for i in existing - set(rows):
                (self.folder / f"{i}.json").unlink(missing_ok=True)
        return {"added": len(fresh), "total": len(list(self.folder.glob("*.json")))}

    def filter(self, tags: Any = "", query: str = "", mode: str = "all") -> dict[str, Any]:
        """Filter by several tags at once. mode 'all' = every tag (AND), 'any' = at least one (OR)."""
        wanted = [t.strip().lower().lstrip("#") for t in (tags if isinstance(tags, (list, tuple)) else str(tags or "").split(",")) if str(t).strip()]
        wanted = list(dict.fromkeys(wanted))
        q = _clean(query, 120).lower()
        match = any if mode == "any" else all
        rows = self._sorted([n for n in self._all()
                             if (not wanted or match(t in n.get("tags", []) for t in wanted)) and self._holds(n, q)])
        return {"notes": rows, "count": len(rows), "tags": wanted, "mode": mode}
