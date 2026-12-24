"""A SQLite index of every file-manager root: fast name search, newest files and counts per kind (the Files tab's
search box, "Recent" and the Images / Audio / Videos / Documents chips) without walking the disks on each request.

A background thread rescans every `every` seconds (10 min). A pass only re-reads a folder whose modification time
changed (a new, removed or renamed entry changes it), so a quiet tree of ~100k files costs one stat per folder; every
`full_every`-th pass reads everything again (catches files that grew in place). The file manager's own changes are
put in at once with `refresh_dir`. Hidden entries (".name"), .trash and build clutter (node_modules, __pycache__, and
build / dist / target / out beside a project file) are not indexed; symlinks are not followed.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterable, Iterator

from file_manager import Root, kind_of

SKIP_DIRS = frozenset({"node_modules", "__pycache__", "$RECYCLE.BIN", "System Volume Information", "lost+found"})
# build output next to a project file (Gradle/CMake/Cargo/npm/Python): thousands of generated files nobody searches for
BUILD_DIRS = frozenset({"build", "dist", "target", "out"})
BUILD_MARKERS = ("build.gradle", "build.gradle.kts", "settings.gradle.kts", "CMakeLists.txt", "Cargo.toml", "package.json", "pyproject.toml", "setup.py")
SCHEMA = """
CREATE TABLE IF NOT EXISTS files (root TEXT NOT NULL, rel TEXT NOT NULL, parent TEXT, name TEXT NOT NULL, lname TEXT NOT NULL,
  dir INTEGER NOT NULL, size INTEGER NOT NULL, mtime INTEGER NOT NULL, kind TEXT NOT NULL, stamp INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (root, rel));
CREATE INDEX IF NOT EXISTS files_parent ON files (root, parent);
CREATE INDEX IF NOT EXISTS files_mtime ON files (dir, mtime);
CREATE INDEX IF NOT EXISTS files_kind ON files (kind, root);
"""


def _like(word: str) -> str:
    return "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


COLUMNS = "root, rel, name, dir, size, mtime, kind"


def _row(r: tuple[Any, ...]) -> dict[str, Any]:
    root, rel, name, d, size, mtime, kind = r
    return {"root": root, "path": rel, "name": name, "dir": bool(d), "size": size, "mtime": mtime, "kind": kind}


class FileIndex:
    def __init__(self, db: str | os.PathLike[str], roots_fn: Callable[[], list[Root]], every: float = 600.0, full_every: int = 6) -> None:
        self.db, self.roots_fn, self.every, self.full_every = str(db), roots_fn, every, max(1, full_every)
        self._lock = threading.Lock()  # one writer at a time
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self.passes = 0
        self.state: dict[str, Any] = {"scanning": False, "last_scan": 0, "last_seconds": 0.0, "error": ""}
        with self._con() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _con(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.db, timeout=30)
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            yield c
            c.commit()
        finally:
            c.close()

    # ------------------------------------------------------------------ scanning
    def scan(self, full: bool = False) -> dict[str, Any]:
        """One pass over every root (roots that are gone are dropped from the index)."""
        t0 = time.time()
        with self._lock:
            self.state["scanning"] = True
            try:
                roots = list(self.roots_fn())
                with self._con() as c:
                    ids = [r.id for r in roots]
                    c.execute(f"DELETE FROM files WHERE root NOT IN ({','.join('?' * len(ids))})", ids)
                    for r in roots:
                        self._scan_tree(c, r, "", full)
                self.state.update(error="")
            except Exception as e:  # noqa: BLE001 - keep the thread alive; the next pass tries again
                self.state["error"] = str(e)[:200]
            finally:
                self.state.update(scanning=False, last_scan=int(time.time()), last_seconds=round(time.time() - t0, 2))
        return dict(self.state)

    def refresh_dir(self, root: Root, rel: str) -> None:
        """Put one folder's change in now (after an upload, rename, move or delete through the file manager)."""
        with self._lock, self._con() as c:
            self._scan_tree(c, root, rel, False, force_first=True)

    def _scan_tree(self, c: sqlite3.Connection, root: Root, start: str, full: bool, force_first: bool = False) -> None:
        base = root.path
        try:
            base_real = base.resolve()
        except OSError:
            return
        if not base_real.is_dir():
            c.execute("DELETE FROM files WHERE root = ?", (root.id,))
            return
        stack, first = [start], True
        while stack:
            rel = stack.pop()
            p = base_real / rel if rel else base_real
            try:
                st = os.lstat(p)
            except OSError:
                self._forget(c, root.id, rel)
                continue
            if not os.path.isdir(p) or os.path.islink(p):
                self._forget(c, root.id, rel)
                continue
            known = c.execute("SELECT stamp FROM files WHERE root = ? AND rel = ? AND dir = 1", (root.id, rel)).fetchone()
            if known and known[0] == st.st_mtime_ns and not full and not (first and force_first):
                stack.extend(x for (x,) in c.execute("SELECT rel FROM files WHERE root = ? AND parent = ? AND +dir = 1", (root.id, rel)))  # +dir: use the parent index
                first = False
                continue
            first = False
            try:
                with os.scandir(p) as entries:
                    it = list(entries)
            except OSError:
                continue      # a drive that stumbled for a moment: keep what is known and read it again next pass
            self._put(c, root.id, rel, p.name if rel else "", True, 0, int(st.st_mtime), st.st_mtime_ns)
            old = {x: (d, s, m) for x, d, s, m in c.execute("SELECT rel, dir, size, mtime FROM files WHERE root = ? AND parent = ?", (root.id, rel))}
            now: set[str] = set()
            project = any(e.name in BUILD_MARKERS for e in it)
            for e in it:
                if e.name.startswith(".") or e.name in SKIP_DIRS or (project and e.name in BUILD_DIRS):
                    continue
                try:
                    if e.is_symlink():
                        continue
                    is_dir = e.is_dir(follow_symlinks=False)
                    est = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                crel = f"{rel}/{e.name}" if rel else e.name
                now.add(crel)
                if is_dir:
                    if crel not in old or not old[crel][0]:
                        if crel in old:
                            self._forget(c, root.id, crel)
                        self._put(c, root.id, crel, e.name, True, 0, int(est.st_mtime), 0)  # stamp 0: read it below
                    stack.append(crel)
                elif old.get(crel) != (0, est.st_size, int(est.st_mtime)):
                    if crel in old and old[crel][0]:
                        self._forget(c, root.id, crel)
                    self._put(c, root.id, crel, e.name, False, est.st_size, int(est.st_mtime), 0)
            for gone in set(old) - now:
                self._forget(c, root.id, gone)
            c.commit()

    @staticmethod
    def _put(c: sqlite3.Connection, rid: str, rel: str, name: str, is_dir: bool, size: int, mtime: int, stamp: int) -> None:
        parent = None if not rel else (rel.rsplit("/", 1)[0] if "/" in rel else "")
        c.execute("INSERT OR REPLACE INTO files (root, rel, parent, name, lname, dir, size, mtime, kind, stamp) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (rid, rel, parent, name, name.lower(), int(is_dir), size, mtime, kind_of(name, is_dir), stamp))

    @staticmethod
    def _forget(c: sqlite3.Connection, rid: str, rel: str) -> None:
        """Drop an entry and, for a folder, everything below it."""
        if not rel:
            c.execute("DELETE FROM files WHERE root = ?", (rid,))
            return
        c.execute("DELETE FROM files WHERE root = ? AND rel = ?", (rid, rel))
        c.execute("DELETE FROM files WHERE root = ? AND rel > ? AND rel < ?", (rid, rel + "/", rel + "0"))   # "0" follows "/": the key's index finds them

    # ------------------------------------------------------------------ the background thread
    def start(self, delay: float = 20.0) -> None:
        if self._thread is not None:
            return

        def loop() -> None:
            # review C13 (2026-11-24): with an index already on disk, the first pass after a restart is the quick
            # incremental one (unchanged folders skipped) and waits 3 minutes - a full walk 30 s after every restart
            # flooded the USB disk exactly when the owner started using the app. A new install still scans fully.
            try:
                c = sqlite3.connect(self.db, timeout=30)
                try:
                    has_rows = c.execute("SELECT 1 FROM files LIMIT 1").fetchone() is not None
                finally:
                    c.close()
            except Exception:  # noqa: BLE001 - no table yet / unreadable: behave like a new install
                has_rows = False
            if has_rows:
                self.passes = max(self.passes, 1)
            time.sleep(max(delay, 180.0) if has_rows else delay)
            while True:
                self.scan(full=self.passes % self.full_every == 0)
                self.passes += 1
                self._wake.wait(self.every)
                self._wake.clear()

        self._thread = threading.Thread(target=loop, name="file-index", daemon=True)
        self._thread.start()

    def rescan_soon(self) -> None:
        self._wake.set()

    # ------------------------------------------------------------------ queries
    def _where(self, roots: Iterable[str] | None, kinds: Iterable[str] | None, min_size: int | None, max_size: int | None) -> tuple[str, list[Any]]:
        sql, args = ["rel != ''"], []
        roots, kinds = [r for r in (roots or []) if r], [k for k in (kinds or []) if k]
        if roots:
            sql.append(f"root IN ({','.join('?' * len(roots))})")
            args += roots
        if kinds:
            sql.append(f"kind IN ({','.join('?' * len(kinds))})")
            args += kinds
        if min_size is not None:
            sql.append("size >= ?")
            args.append(int(min_size))
        if max_size is not None:
            sql.append("size <= ?")
            args.append(int(max_size))
        return " AND ".join(sql), args

    def search(self, q: str, roots: Iterable[str] | None = None, kinds: Iterable[str] | None = None, min_size: int | None = None,
               max_size: int | None = None, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        """Every word of `q` in the name (any case). Names that start with the query come first, then newest."""
        words = [w for w in q.lower().split() if w]
        where, args = self._where(roots, kinds, min_size, max_size)
        for w in words:
            where += " AND lname LIKE ? ESCAPE '\\'"
            args.append(_like(w))
        limit, offset = max(1, min(int(limit), 500)), max(0, int(offset))
        with self._con() as c:
            total = c.execute(f"SELECT count(*) FROM files WHERE {where}", args).fetchone()[0]
            rows = c.execute(f"SELECT {COLUMNS} FROM files WHERE {where} "
                             "ORDER BY (lname LIKE ? ESCAPE '\\') DESC, dir DESC, mtime DESC LIMIT ? OFFSET ?",
                             args + [_like(q.lower().strip())[1:], limit, offset]).fetchall()
        return {"q": q, "total": total, "offset": offset, "results": [_row(r) for r in rows], "indexed_at": self.state["last_scan"]}

    def _files(self, order: str, limit: int, roots: Iterable[str] | None, kinds: Iterable[str] | None = None, extra: str = "",
               extra_args: tuple[Any, ...] = (), offset: int = 0) -> list[dict[str, Any]]:
        """Files (no folders) in `order`; `extra` is one more condition."""
        where, args = self._where(roots, kinds, None, None)
        if extra:
            where, args = f"{where} AND {extra}", [*args, *extra_args]
        with self._con() as c:
            rows = c.execute(f"SELECT {COLUMNS} FROM files WHERE {where} AND dir = 0 ORDER BY {order} LIMIT ? OFFSET ?",
                             [*args, max(1, min(int(limit), 500)), max(0, int(offset))]).fetchall()
        return [_row(r) for r in rows]

    def recent(self, limit: int = 50, roots: Iterable[str] | None = None, kinds: Iterable[str] | None = None, offset: int = 0) -> dict[str, Any]:
        return {"results": self._files("mtime DESC", limit, roots, kinds, offset=offset), "indexed_at": self.state["last_scan"]}

    def stats(self, roots: Iterable[str] | None = None) -> dict[str, Any]:
        where, args = self._where(roots, None, None, None)
        with self._con() as c:
            rows = c.execute(f"SELECT kind, count(*), coalesce(sum(size), 0) FROM files WHERE {where} GROUP BY kind", args).fetchall()
            per_root = c.execute("SELECT root, count(*), coalesce(sum(size), 0) FROM files WHERE dir = 0 GROUP BY root").fetchall()
        kinds = {k: {"count": n, "bytes": b} for k, n, b in rows}
        files = [v for k, v in kinds.items() if k != "dir"]
        return {"kinds": kinds, "files": sum(v["count"] for v in files), "bytes": sum(v["bytes"] for v in files),
                "dirs": kinds.get("dir", {}).get("count", 0),
                "roots": {r: {"files": n, "bytes": b} for r, n, b in per_root}, "indexed_at": self.state["last_scan"],
                "scanning": self.state["scanning"]}

    def by_name(self, names: Iterable[str]) -> dict[str, list[dict[str, Any]]]:
        """Indexed files with exactly these names (any case): lower-case name -> rows."""
        names = sorted({n.lower() for n in names if n})
        if not names:
            return {}
        out: dict[str, list[dict[str, Any]]] = {}
        with self._con() as c:
            for r in c.execute(f"SELECT {COLUMNS} FROM files WHERE dir = 0 AND lname IN ({','.join('?' * len(names))})", names):
                out.setdefault(r[2].lower(), []).append(_row(r))
        return out

    def root_bytes(self) -> dict[str, int]:
        with self._con() as c:
            return {r: b for r, b in c.execute("SELECT root, coalesce(sum(size), 0) FROM files WHERE dir = 0 GROUP BY root")}

    def status(self) -> dict[str, Any]:
        with self._con() as c:
            n = c.execute("SELECT count(*) FROM files WHERE rel != ''").fetchone()[0]
        return {**self.state, "entries": n, "every": self.every, "passes": self.passes}

    # ------------------------------------------------------------------ overview helpers

    def largest(self, limit: int = 20, roots: Iterable[str] | None = None, kinds: Iterable[str] | None = None) -> list[dict[str, Any]]:
        """The biggest files first, for a 'space hogs' list."""
        return self._files("size DESC", limit, roots, kinds)

    def by_ext(self, ext: str, roots: Iterable[str] | None = None, limit: int = 100) -> list[dict[str, Any]]:
        """Files whose name ends in `.ext` (case-insensitive), newest first."""
        suffix = "." + str(ext or "").lstrip(".").lower()
        return self._files("mtime DESC", limit, roots, extra="substr(lname, -length(?)) = ?", extra_args=(suffix, suffix))

    def older_than(self, days: float = 90, roots: Iterable[str] | None = None, limit: int = 100) -> list[dict[str, Any]]:
        """Files not touched in `days`, oldest first (for a tidy-up list)."""
        before = time.time() - max(0, float(days)) * 86400
        return self._files("mtime ASC", limit, roots, extra="mtime < ?", extra_args=(before,))

    def empty_files(self, roots: Iterable[str] | None = None, limit: int = 100) -> list[dict[str, Any]]:
        """Zero-byte files that can usually be removed."""
        return self._files("mtime DESC", limit, roots, extra="size = 0")

    def changed_since(self, seconds: float = 3600, roots: Iterable[str] | None = None) -> int:
        """How many files changed in the last `seconds` (for a 'new since last time' badge)."""
        since = time.time() - max(0, float(seconds))
        where, args = self._where(roots, None, None, None)
        with self._con() as c:
            return int(c.execute(f"SELECT count(*) FROM files WHERE {where} AND dir = 0 AND mtime >= ?", args + [since]).fetchone()[0])

    def name_counts(self, limit: int = 20) -> list[dict[str, Any]]:
        """The most repeated file names and their counts (a 'many copies' hint)."""
        with self._con() as c:
            rows = c.execute("SELECT name, count(*) n FROM files WHERE dir = 0 GROUP BY lname ORDER BY n DESC, name ASC LIMIT ?",
                             (max(1, min(int(limit), 100)),)).fetchall()
        return [{"name": n, "count": c} for n, c in rows]

    def largest_dirs(self, limit: int = 10, root: str | None = None) -> list[dict[str, Any]]:
        """Folders using the most space, by summing the files directly inside them."""
        sql = "SELECT root, parent, count(*) n, coalesce(sum(size),0) b FROM files WHERE dir = 0"
        args: list[Any] = []
        if root:
            sql += " AND root = ?"
            args.append(root)
        sql += " GROUP BY root, parent ORDER BY b DESC LIMIT ?"
        args.append(max(1, min(int(limit), 100)))
        with self._con() as c:
            rows = c.execute(sql, args).fetchall()
        return [{"root": r, "path": p or "/", "files": n, "bytes": b} for r, p, n, b in rows]

    def kind_summary(self, roots: Iterable[str] | None = None) -> list[dict[str, Any]]:
        """Counts per kind with a friendly label, for the category chips."""
        labels = {"image": "Pictures", "audio": "Audio", "video": "Videos", "document": "Documents",
                  "book": "Books", "archive": "Archives", "code": "Code", "dir": "Folders"}
        where, args = self._where(roots, None, None, None)
        with self._con() as c:
            rows = c.execute(f"SELECT kind, count(*) n, coalesce(sum(size),0) b FROM files WHERE {where} GROUP BY kind ORDER BY n DESC", args).fetchall()
        return [{"kind": k, "label": labels.get(k, (k or "other").title()), "count": n, "bytes": b} for k, n, b in rows]

    def summary_line(self) -> str:
        """One-line status for a watch glance / notification: '12,345 files · 4.2 GB · 3 roots'."""
        s = self.stats()
        return f"{s['files']:,} files · {_bytes_text(s['bytes'])} · {len(s['roots'])} roots"


def _bytes_text(n: int | float) -> str:
    v = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if v < 1024 or unit == "TB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024
    return f"{v} B"
