"""Voice memos from the watch: the recording is kept for a while, transcribed (when the speech-to-text feature is on), and
written as a markdown note in the notes folder. A memo that could not be transcribed yet stays in the list and can be
retried later."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Callable

import jsonfile

KEEP_DAYS = 30
MAX_BYTES = 25 * 1024 * 1024


def note_text(title: str, text: str, created: float, secs: float, source: str) -> str:
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(created))
    return f"# {title}\n\n{text.strip()}\n\n---\n*Voice memo, {when}" + (f", {secs:.0f} s" if secs else "") + (f", from {source}" if source else "") + "*\n"


def make_title(text: str, created: float) -> str:
    first = re.split(r"(?<=[.!?])\s", text.strip(), maxsplit=1)[0] if text.strip() else ""
    words = " ".join(first.split()[:8]).rstrip(".!?,;:")
    return words or "Voice memo " + time.strftime("%Y-%m-%d %H:%M", time.localtime(created))


class Memos:
    def __init__(self, folder: str | os.PathLike[str]) -> None:
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.index = self.dir / "index.json"
        self.items: list[dict[str, Any]] = jsonfile.load(self.index, [])

    def _save(self) -> None:
        jsonfile.save(self.index, self.items, indent=None, private=False)

    def add(self, who: str, wav: bytes, source: str, transcribe: Callable[[bytes], dict[str, str]], notes_dir: Path, secs: float = 0,
            now: float | None = None) -> dict[str, Any]:
        if len(wav) < 1000:
            raise ValueError("that recording is empty")
        if len(wav) > MAX_BYTES:
            raise ValueError("that recording is too long")
        now = now or time.time()
        mid = f"{int(now)}-{os.urandom(2).hex()}"
        (self.dir / f"{mid}.wav").write_bytes(wav)
        memo = {"id": mid, "who": who, "src": source[:30], "t": now, "secs": secs, "note": "", "text": "", "state": "pending", "error": ""}
        self.items.insert(0, memo)
        self._save()   # listed before the slow part: a restart while it is being written out must not lose it
        self._finish(memo, transcribe, notes_dir)
        self.prune(now)
        self._save()
        return memo

    def _finish(self, memo: dict[str, Any], transcribe: Callable[[bytes], dict[str, str]], notes_dir: Path) -> None:
        try:
            text = transcribe((self.dir / f"{memo['id']}.wav").read_bytes())["text"]
        except Exception as e:  # noqa: BLE001 - kept for a retry
            memo.update(state="pending", error=str(e)[:200])
            return
        if not text.strip():
            memo.update(state="empty", error="no speech was heard")
            return
        title = make_title(text, memo["t"])
        notes_dir.mkdir(parents=True, exist_ok=True)
        stem = "memo-" + time.strftime("%Y%m%d-%H%M%S", time.localtime(memo["t"]))
        name, n = stem, 2
        while (notes_dir / f"{name}.md").exists():
            name, n = f"{stem}-{n}", n + 1
        (notes_dir / f"{name}.md").write_text(note_text(title, text, memo["t"], memo["secs"], memo["src"]), encoding="utf-8")
        memo.update(state="done", error="", text=text, note=name)

    def retry(self, mid: str, transcribe: Callable[[bytes], dict[str, str]], notes_dir: Path) -> dict[str, Any]:
        memo = next((m for m in self.items if m["id"] == mid), None)
        if memo is None or not (self.dir / f"{mid}.wav").exists():
            raise KeyError(mid)
        if memo["state"] != "done":
            self._finish(memo, transcribe, notes_dir)
            self._save()
        return memo

    def complete(self, mid: str, text: str, notes_dir: Path, how: str = "") -> dict[str, Any]:
        """Text that came from somewhere else (the server's own whisper queue) finishes a waiting memo."""
        memo = next((m for m in self.items if m["id"] == mid), None)
        if memo is None:
            raise KeyError(mid)
        if memo["state"] != "done":
            self._finish(memo, lambda _wav: {"text": text}, notes_dir)
            if how:
                memo["how"] = how
            self._save()
        return memo

    def waiting(self) -> list[dict[str, Any]]:
        """Memos still without text whose recording is kept (what the server's own speech-to-text picks up)."""
        return [m for m in self.items if m["state"] == "pending" and (self.dir / f"{m['id']}.wav").exists()]

    def wav(self, mid: str) -> Path:
        return self.dir / f"{mid}.wav"

    def search(self, q: str, who: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """Memos whose text (or summary, 2026-12-21) holds every word of `q` (any case), newest first."""
        words = [w for w in q.lower().split() if w]
        if not words:
            return []

        def hay(m: dict[str, Any]) -> str:
            return (m.get("text", "") + " " + m.get("summary", "") + " " + " ".join(m.get("actions") or [])).lower()
        out = [m for m in self.items if (who is None or m["who"] == who) and m.get("text") and all(w in hay(m) for w in words)]
        return out[:limit]

    def summarize(self, mid: str, chat: Callable[[list[dict[str, str]]], dict[str, Any]], notes_dir: Path) -> dict[str, Any] | None:
        """2026-12-21 (audioDB pick 23): a summary and action points for a long memo, added to the memo and its note.
        Short memos are left alone; an AI that is off or away leaves the memo as it was (no error shown)."""
        import recorders
        memo = next((m for m in self.items if m["id"] == mid), None)
        if memo is None or memo.get("state") != "done" or len(memo.get("text", "").split()) < recorders.SUMMARY_MIN_WORDS:
            return memo
        try:
            got = recorders.parse_summary(str((chat(recorders.summary_messages(memo["text"])) or {}).get("text") or ""))
        except Exception as e:  # noqa: BLE001 - optional
            memo["summary_error"] = str(e)[:160]
            self._save()
            return memo
        memo.update(summary=got["summary"], actions=got["actions"], summary_error="")
        note = notes_dir / f"{memo.get('note')}.md"
        if memo.get("note") and note.is_file():
            extra = "\n## Summary\n\n" + got["summary"] + "\n"
            if got["actions"]:
                extra += "\n## Action points\n\n" + "".join(f"- [ ] {a}\n" for a in got["actions"])
            note.write_text(note.read_text(encoding="utf-8") + extra, encoding="utf-8")
        self._save()
        return memo

    def list(self, who: str | None = None) -> list[dict[str, Any]]:
        return [m for m in self.items if who is None or m["who"] == who]

    def delete(self, mid: str) -> bool:
        n = len(self.items)
        self.items = [m for m in self.items if m["id"] != mid]
        (self.dir / f"{mid}.wav").unlink(missing_ok=True)
        if len(self.items) != n:
            self._save()
        return len(self.items) != n

    def summary(self, who: str | None = None) -> dict[str, Any]:
        """A status card: how many memos are done / waiting / empty, total speaking time and the newest one."""
        rows = self.list(who)
        states: dict[str, int] = {}
        for m in rows:
            k = str(m.get("state", "pending"))
            states[k] = states.get(k, 0) + 1
        return {"total": len(rows), "states": states, "waiting": len(self.waiting()),
                "seconds": round(sum(float(m.get("secs") or 0) for m in rows), 1),
                "newest": max((float(m.get("t") or 0) for m in rows), default=0)}

    def by_state(self, state: str, who: str | None = None) -> list[dict[str, Any]]:
        """Memos in one state ('done', 'pending', 'empty') - for a filtered list screen."""
        return [m for m in self.list(who) if m.get("state") == state]

    def transcript(self, mid: str) -> str:
        """The transcribed text of one memo, or "" when it has none yet."""
        m = next((m for m in self.items if m["id"] == mid), None)
        return str(m.get("text", "")) if m else ""

    def prune(self, now: float | None = None) -> None:
        now = now or time.time()
        for m in self.items:
            if now - m["t"] > KEEP_DAYS * 86400:
                (self.dir / f"{m['id']}.wav").unlink(missing_ok=True)
