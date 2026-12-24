"""Search inside manga (2026-12-20, owner's pick 5): reads the words on every page and finds the page of a line you remember.

About 2 s a page, so it works at night (01:00-07:00), on mains power, and stops while a game, film or reader is open. Series being read go
first; one can be put in front by hand. The recognition runs in its own program (manga_text_worker.py, own Python folder), so a crash
or its memory never touches the server."""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import jsonfile
from manga_text_pages import pages_of
from server_config import CONFIG_PATH, HERE

STATE = CONFIG_PATH.parent / "manga-text.json"
DB = CONFIG_PATH.parent / "manga-text.db"
PY = Path.home() / ".venvs" / "homelab-ocr" / "bin" / "python"
NIGHT = (1, 7)
_lock = threading.RLock()
_now: dict[str, Any] = {"busy": False, "line": ""}
_stop = threading.Event()


def state() -> dict[str, Any]:
    return {"night": True, "first": [], **(jsonfile.load(STATE, {}) or {})}


def _db() -> sqlite3.Connection:
    db = sqlite3.connect(DB, timeout=20)
    db.executescript("CREATE TABLE IF NOT EXISTS file(path TEXT PRIMARY KEY, stamp TEXT, pages INTEGER, at INTEGER);"
                     "CREATE VIRTUAL TABLE IF NOT EXISTS page USING fts5(words, path UNINDEXED, n UNINDEXED, tokenize='unicode61 remove_diacritics 2');")
    return db


def tidy(lines: list[str]) -> str:
    """One text per page; a word cut at the end of a line ("ERACY" after "DIGITAL LIT-") is joined again when the next line follows."""
    return re.sub(r"(\w{2,})- (\w{2,})", r"\1\2 \1-\2", " ".join(x.strip() for x in lines if x.strip()))


def stamp(p: Path) -> str:
    st = p.stat()
    return f"{st.st_size}:{int(st.st_mtime)}"


def todo(root: Path, order: list[str], limit: int = 100000) -> list[Path]:
    """Chapters not read yet, the series in `order` first."""
    db = _db()
    done = dict(db.execute("SELECT path, stamp FROM file").fetchall())
    db.close()
    rank = {n: i for i, n in enumerate(order)}
    folders = sorted((d for d in root.iterdir() if d.is_dir()), key=lambda d: (rank.get(d.name, len(rank)), d.name.lower()))
    out: list[Path] = []
    for d in folders:
        for f in sorted(d.glob("*.cbz")):
            try:
                if done.get(f.relative_to(root).as_posix()) == stamp(f):
                    continue
            except OSError:           # removed meanwhile
                continue
            out.append(f)
            if len(out) >= limit:
                return out
    return out


def keep(root: Path, f: Path, pages: list[list[str]], mark: str) -> None:
    rel = f.relative_to(root).as_posix()
    db = _db()
    with db:
        db.execute("DELETE FROM page WHERE path=?", (rel,))
        db.executemany("INSERT INTO page(words, path, n) VALUES(?,?,?)", [(tidy(p), rel, i) for i, p in enumerate(pages) if p])
        db.execute("INSERT OR REPLACE INTO file VALUES(?,?,?,?)", (rel, mark, len(pages), int(time.time())))
    db.close()


def search(q: str, limit: int = 40) -> list[dict[str, Any]]:
    """Every word must be on the page. Nothing found: pages with most of the words (recognition misreads a letter now and then)."""
    words = re.findall(r"\w+", q.lower())[:12]
    if not words:
        return []
    db = _db()
    try:
        quoted = [f'"{w}"' for w in words]
        rows = db.execute("SELECT path, n, snippet(page, 0, '', '', '…', 14) FROM page WHERE page MATCH ? ORDER BY rank LIMIT ?", (" AND ".join(quoted), limit)).fetchall()
        if not rows and len(words) > 2:
            rows = db.execute("SELECT path, n, snippet(page, 0, '', '', '…', 14) FROM page WHERE page MATCH ? ORDER BY rank LIMIT ?", (" OR ".join(quoted), 10)).fetchall()
    finally:
        db.close()
    return [{"path": p, "series": p.split("/")[0], "chapter": Path(p).stem, "page": int(n) + 1, "text": s} for p, n, s in rows]


def picture(root: Path, rel: str, n: int, width: int = 900) -> bytes:
    import io
    import zipfile
    from PIL import Image
    f = (root / rel).resolve()
    if root.resolve() not in f.parents or f.suffix != ".cbz" or not f.is_file():
        raise KeyError(rel)
    with zipfile.ZipFile(f) as z:
        names = pages_of(z.namelist())
        if not 0 <= n < len(names):
            raise KeyError(n)
        im = Image.open(io.BytesIO(z.read(names[n]))).convert("RGB")
    im.thumbnail((width, 4 * width))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=80)
    return b.getvalue()


def _held_back(by_hand: bool) -> str:
    """Why not now ("" = go on)."""
    import game_mode_state
    import media_normalize
    if game_mode_state.playing():
        return "waiting: a game is running"
    if media_normalize.READ_AT and time.monotonic() - media_normalize.READ_AT < 180:
        return "waiting: somebody is reading"
    import power_state
    if power_state.on_battery():
        return "waiting: the laptop is on battery"
    if not by_hand and not NIGHT[0] <= time.localtime().tm_hour < NIGHT[1]:
        return "works at night, 01:00 to 07:00"
    return ""


def run(root: Path, order: list[str], by_hand: int = 0, held: Any = None) -> dict[str, Any]:  # noqa: ANN401
    """by_hand = do this many chapters now, at any hour."""
    held = held or _held_back
    with _lock:
        if _now["busy"]:
            return {"line": "already working"}
        _now["busy"] = True
    _stop.clear()
    done = 0
    proc = None
    try:
        if not PY.is_file():
            return {"line": "the text recognition is not installed"}
        why = held(bool(by_hand))
        if why:
            return {"line": why}
        files = todo(root, order, by_hand or 100000)
        died: list[tuple[Path, str]] = []      # chapters the program ended on, not noted yet
        works = False
        for f in files:
            why = held(bool(by_hand))
            if why or _stop.is_set():
                return {"line": why or "stopped", "done": done}
            if proc is None or proc.poll() is not None:
                proc = subprocess.Popen(["nice", "-n", "19", str(PY), str(HERE / "manga_text_worker.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            _now["line"] = f"{f.parent.name}: {f.stem}"
            try:
                mark = stamp(f)
            except OSError:                    # removed since the list was made
                continue
            try:
                proc.stdin.write(json.dumps(str(f)) + "\n")      # type: ignore[union-attr]
                proc.stdin.flush()                               # type: ignore[union-attr]
                r = json.loads(proc.stdout.readline() or "{}")   # type: ignore[union-attr]
            except (OSError, ValueError):
                r = {}
            if not r:                          # no answer: the program ended on this file. Skip the file, start a new one
                proc.kill()
                proc.wait()
                proc = None
                died.append((f, mark))
                if len(died) >= 3 and not works:      # it does not start at all: don't note the library as read
                    return {"line": "the text recognition does not start", "done": 0}
                continue
            works = True
            keep(root, f, r.get("pages") or [], mark)
            done += 1
        for f, mark in died:                   # these chapters are the trouble, not the program: skip them from now on
            keep(root, f, [], mark)
            done += 1
        return {"line": f"{done} chapters read", "done": done}
    finally:
        if proc is not None:
            proc.kill()
            proc.wait()
        _now.update(busy=False, line="")


def stop() -> dict[str, Any]:
    _stop.set()
    return {"message": "It stops after this chapter."}


def numbers(root: Path) -> dict[str, Any]:
    db = _db()
    files, pages = db.execute("SELECT COUNT(*), COALESCE(SUM(pages),0) FROM file").fetchone()
    per = dict(db.execute("SELECT substr(path, 1, instr(path, '/') - 1), COUNT(*) FROM file GROUP BY 1").fetchall())
    db.close()
    total = {d.name: len(list(d.glob("*.cbz"))) for d in root.iterdir() if d.is_dir()} if root.is_dir() else {}
    return {"chapters": f"{files} of {sum(total.values())}", "pages": pages, "now": _now["line"] or _held_back(False) or "nothing left to read", "night": "on" if state()["night"] else "off",
            "ready": "yes" if PY.is_file() else "the text recognition is not installed",
            "series": [{"name": n, "line": f"{per.get(n, 0)} of {c} chapters can be searched"} for n, c in sorted(total.items(), key=lambda x: (-per.get(x[0], 0), x[0].lower()))]}
