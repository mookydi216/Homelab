"""Older versions of files (2026-12-20, owner's pick 29).

Two ways in, one store: (1) the app and the web page: just before a file is replaced, the old one is kept; (2) every hour the cloud,
Documents and projects are looked through, and a document that changed by any other way gets a copy of how it is now, so the next change
can be undone. Same content is stored once. Films, music and big files are left out of (2).
Kept: everything for 2 days, then one a day for 30 days, one a week for half a year; at most MAX_GB."""

from __future__ import annotations

import gzip
import hashlib
import os
import shutil
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from server_config import CFG, CONFIG_PATH

BOX = CONFIG_PATH.parent / "versions"
MAX_GB = float((CFG.get("versions") or {}).get("max_gb", 10))
SCAN_MAX, HOOK_MAX = 20 << 20, 200 << 20
MIN_FREE = 5 << 30                          # nothing more is kept when the disk has less than this
KINDS = set((".txt .md .doc .docx .odt .rtf .xls .xlsx .ods .csv .ppt .pptx .odp .pdf .json .yml .yaml .toml .ini .conf .xml .html .css .js .ts .py .kt .kts .java .c .h .cpp "
             ".ino .rs .go .sh .bat .ps1 .tex .bib .svg .kicad_sch .kicad_pcb .kicad_pro .kicad_sym .kicad_mod .scad .stl .step .3mf .psd .xcf .ipynb .sql .srt .ics .vcf .drawio .excalidraw").split())
SKIP = {".git", "node_modules", "build", ".gradle", "__pycache__", ".trash", "venv", ".venv", ".idea", "dist", "fab", "target"}
_lock = threading.RLock()


def _db() -> sqlite3.Connection:
    BOX.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(BOX / "index.db", timeout=30)
    db.executescript("CREATE TABLE IF NOT EXISTS ver(id INTEGER PRIMARY KEY, path TEXT, sum TEXT, size INTEGER, mtime REAL, at REAL);"
                     "CREATE INDEX IF NOT EXISTS p ON ver(path, at); CREATE TABLE IF NOT EXISTS seen(path TEXT PRIMARY KEY, size INTEGER, mtime REAL);")
    return db


def _blob(s: str) -> Path:
    return BOX / s[:2] / (s + ".gz")


def keep(p: Path, most: int = HOOK_MAX, at: float | None = None, db: sqlite3.Connection | None = None) -> bool:
    """Store how `p` is right now. True when it was a new version. Never raises: keeping a copy must not stop a save."""
    own = db is None
    tmp: Path | None = None
    try:
        st = p.stat()
        tmpd = Path(tempfile.gettempdir())
        if tmpd in p.parents and tmpd not in BOX.parents:        # tests and other throw-away files
            return False
        if not p.is_file() or st.st_size > most or st.st_size == 0 or BOX in p.parents:
            return False
        with open(p, "rb") as f:
            s = hashlib.file_digest(f, "sha256").hexdigest()
        with _lock:
            db = db or _db()
            last = db.execute("SELECT sum FROM ver WHERE path=? ORDER BY at DESC LIMIT 1", (str(p),)).fetchone()
            b = _blob(s)
            same = bool(last and last[0] == s)
            if not same and not b.is_file() and shutil.disk_usage(BOX).free < MIN_FREE:
                return False                          # not marked as seen: it is tried again when there is room
            db.execute("INSERT OR REPLACE INTO seen VALUES(?,?,?)", (str(p), st.st_size, st.st_mtime))
            if same:
                db.commit()
                return False
            if not b.is_file():
                b.parent.mkdir(exist_ok=True)
                tmp = b.with_suffix(f".{threading.get_ident()}.tmp")
                h = hashlib.sha256()
                with open(p, "rb") as f, gzip.open(tmp, "wb", compresslevel=3) as g:
                    while piece := f.read(1 << 20):
                        h.update(piece)
                        g.write(piece)
                if h.hexdigest() != s:                # written to while it was read: next time
                    db.rollback()
                    return False
                tmp.replace(b)
            db.execute("INSERT INTO ver(path, sum, size, mtime, at) VALUES(?,?,?,?,?)", (str(p), s, st.st_size, st.st_mtime, at or time.time()))
            db.commit()
        return True
    except (OSError, sqlite3.Error):
        if db is not None:
            db.rollback()                             # else the next file's commit would mark this one as seen
        return False
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        if own and db is not None:
            db.close()


def roots() -> list[Path]:
    h = Path.home()
    out = [CONFIG_PATH.parent / "cloud", CONFIG_PATH.parent / "notes", h / "Documents", h / "projects"]
    for d in Path("/mnt/c/Users").glob("*/Documents") if Path("/mnt/c/Users").is_dir() else []:
        if (d.parent / "NTUSER.DAT").exists():
            out.append(d)
    return [d for d in out if d.is_dir()]


def scan(where: list[Path] | None = None, budget_s: float = 900) -> dict[str, Any]:
    end, new = time.time() + budget_s, 0
    db = _db()
    try:
        seen = {p: (s, m) for p, s, m in db.execute("SELECT path, size, mtime FROM seen")}
        for root in where if where is not None else roots():
            for d, subs, files in os.walk(root):
                subs[:] = [s for s in subs if s not in SKIP and not s.startswith(".") and not os.path.islink(os.path.join(d, s))]
                for n in files:
                    if os.path.splitext(n)[1].lower() not in KINDS or n.startswith((".", "~$")):
                        continue
                    p = Path(d) / n
                    try:
                        st = p.lstat()
                    except OSError:
                        continue
                    if not 0 < st.st_size <= SCAN_MAX or p.is_symlink() or seen.get(str(p)) == (st.st_size, st.st_mtime):
                        continue
                    new += keep(p, SCAN_MAX, db=db)
                if time.time() > end:
                    return {"line": f"{new} new copies, not finished yet"}
        return {"line": f"{new} new copies"}
    finally:
        db.close()


def thin(now: float | None = None) -> dict[str, Any]:
    """Fewer copies as they get older; the newest of each file always stays. Nothing is thinned while the tamper alarm is open."""
    import canary
    if canary.open_alarms():
        return {"line": "not cleaned: the tamper alarm is open"}
    now = now or time.time()
    with _lock:
        db = _db()
        gone, last, seen = [], "", set()
        for i, p, at in db.execute("SELECT id, path, at FROM ver ORDER BY path, at DESC").fetchall():
            if p != last:
                last, seen = p, set()
                continue
            age = (now - at) / 86400
            slot = None if age < 2 else ("d", int(at // 86400)) if age < 32 else ("w", int(at // 604800)) if age < 183 else "old"
            if slot is not None and (slot == "old" or slot in seen):
                gone.append((i,))
            seen.add(slot)
        db.executemany("DELETE FROM ver WHERE id=?", gone)
        db.commit()                                   # before the copies themselves go: a list that names missing copies is worse
        used = _sweep(db)
        while used > MAX_GB * 1e9:
            ids = db.execute("SELECT id FROM ver v WHERE at < (SELECT MAX(at) FROM ver x WHERE x.path=v.path) ORDER BY at LIMIT 500").fetchall()
            if not ids:
                break
            db.executemany("DELETE FROM ver WHERE id=?", ids)
            db.commit()
            gone += ids
            used = _sweep(db)
        db.close()
    return {"line": f"{len(gone)} old copies removed, {used / 1e9:.1f} GB used"}


def _sweep(db: sqlite3.Connection) -> int:
    live = {r[0] for r in db.execute("SELECT DISTINCT sum FROM ver")}
    used = 0
    for b in BOX.glob("??/*.gz"):
        if b.name[:-3] in live:
            used += b.stat().st_size
        else:
            b.unlink()
    return used


def _when(t: float) -> str:
    return time.strftime("%a %d %b %Y %H:%M", time.localtime(t))


def _size(n: int) -> str:
    return f"{n / 1e6:.1f} MB" if n >= 1e6 else f"{max(1, round(n / 1000))} KB"


def search(q: str = "", limit: int = 60) -> list[dict[str, Any]]:
    db = _db()
    like = [f"%{w}%" for w in q.split()]
    cond = " AND ".join(["path LIKE ?"] * len(like)) or "1"
    rows = db.execute(f"SELECT MAX(id), path, COUNT(*), MAX(at) FROM ver WHERE {cond} GROUP BY path {'' if q else 'HAVING COUNT(*)>1'} ORDER BY MAX(at) DESC LIMIT ?", (*like, limit)).fetchall()
    db.close()
    return [{"id": i, "name": Path(p).name, "line": f"{n} version{'s' if n > 1 else ''} · {_when(at)} · {_short(p)}", "gone": not Path(p).exists()} for i, p, n, at in rows]


def _short(p: str) -> str:
    return str(Path(p).parent).replace(str(Path.home()), "~")


def versions(vid: int) -> dict[str, Any]:
    db = _db()
    r = db.execute("SELECT path FROM ver WHERE id=?", (vid,)).fetchone()
    rows = db.execute("SELECT id, size, mtime, at FROM ver WHERE path=? ORDER BY at DESC", (r[0],)).fetchall() if r else []
    db.close()
    if not r:
        raise KeyError(vid)
    return {"name": Path(r[0]).name, "folder": _short(r[0]), "now": "still there" if Path(r[0]).exists() else "deleted", "rows": [{"id": i, "title": _when(m), "line": f"{_size(s)} · kept {_when(at)}"} for i, s, m, at in rows]}


def content(vid: int) -> tuple[str, bytes]:
    db = _db()
    r = db.execute("SELECT path, sum FROM ver WHERE id=?", (vid,)).fetchone()
    db.close()
    if not r or not _blob(r[1]).is_file():
        raise KeyError(vid)
    with gzip.open(_blob(r[1])) as g:
        b = g.read()
    if hashlib.sha256(b).hexdigest() != r[1]:
        raise ValueError("this copy is damaged")
    return r[0], b


def restore(vid: int, beside: bool = False) -> dict[str, Any]:
    """Put a version back. How the file is now is kept first, so this can be undone the same way."""
    path, b = content(vid)
    p = Path(path)
    if beside:
        p = next(x for x in (p.with_name(f"{p.stem} (old{'' if i == 1 else ' ' + str(i)}){p.suffix}") for i in range(1, 1000)) if not x.exists())
    elif p.exists() and p.stat().st_size and not keep(p) and hashlib.sha256(p.read_bytes()).digest() != hashlib.sha256(_last(p)).digest():
        raise ValueError("the file as it is now could not be kept, so nothing was replaced")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.restoring")
    tmp.write_bytes(b)
    if p.exists():
        shutil.copymode(p, tmp)
    tmp.replace(p)
    return {"message": f"Put back as {p.name}."}


def _last(p: Path) -> bytes:
    db = _db()
    r = db.execute("SELECT id FROM ver WHERE path=? ORDER BY at DESC LIMIT 1", (str(p),)).fetchone()
    db.close()
    return content(r[0])[1] if r else b""


def page() -> dict[str, Any]:
    db = _db()
    files, vers = db.execute("SELECT COUNT(DISTINCT path), COUNT(*) FROM ver").fetchone()
    db.close()
    used = sum(b.stat().st_size for b in BOX.glob("??/*.gz"))
    return {"files": files, "versions": vers, "used": f"{used / 1e9:.2f} of {MAX_GB:g} GB", "state": "working" if shutil.disk_usage(BOX).free > MIN_FREE else "STOPPED: the disk is almost full", "where": ", ".join(str(r).replace(str(Path.home()), "~") for r in roots())}
