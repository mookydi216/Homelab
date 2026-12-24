"""Duplicate files across the file-manager roots, found from the search index (files-index.db) without walking the disks:

  1. files of the same size (at least `min_size`),
  2. of those, the same hash of their first and last 64 KB,
  3. of those, the same SHA-256 of the whole file  ->  an "exact" group;
  4. photos also by a perceptual hash (imagehash, when installed): pictures that look the same (resized, re-saved,
     another format) within a small distance  ->  a "similar" group.

Hashes are cached in duplicates.db per (root, path, size, mtime), so a scan that is stopped or interrupted goes on
where it left off, and the next scan only hashes new or changed files. Nothing under /run/media (the backup pen) or a
backup repository is ever looked at. NOTHING is deleted here: the routes move what the owner picks to the normal
trash, and never the last copy of an exact group.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

EDGE = 64 * 1024
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".bmp", ".tif", ".tiff", ".gif"}
SIMILAR_MAX = 4  # bits that may differ between two 64-bit perceptual hashes
SCHEMA = """
CREATE TABLE IF NOT EXISTS hashes (root TEXT, rel TEXT, size INTEGER, mtime INTEGER, part TEXT, full TEXT, phash TEXT,
  PRIMARY KEY (root, rel));
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""


def part_hash(p: Path, size: int) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        h.update(f.read(EDGE))
        if size > 2 * EDGE:
            f.seek(size - EDGE)
            h.update(f.read(EDGE))
    return h.hexdigest()[:32]


def full_hash(p: Path, stop: threading.Event | None = None) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
            if stop is not None and stop.is_set():
                raise InterruptedError
    return h.hexdigest()


def perceptual(p: Path) -> str:
    """64-bit pHash as 16 hex digits ('' when it cannot be read)."""
    try:
        import imagehash  # type: ignore
        from PIL import Image

        try:
            import pillow_heif  # type: ignore
            pillow_heif.register_heif_opener()
        except Exception:  # noqa: BLE001
            pass
        with Image.open(p) as im:
            im.draft("RGB", (256, 256))
            return str(imagehash.phash(im))
    except Exception:  # noqa: BLE001
        return ""


def similar_groups(items: list[tuple[str, Any]], max_bits: int = SIMILAR_MAX) -> list[list[Any]]:
    """Group (hex phash, item) pairs whose hashes differ in at most `max_bits` bits. Pairs within 3 bits always share one
    of four 16-bit bands (pigeonhole), so only items sharing a band are compared; a union-find joins chains."""
    vals = [(int(h, 16), it) for h, it in items if h]
    parent = list(range(len(vals)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    bands = max(4, max_bits + 1)
    width = 64 // bands
    buckets: dict[tuple[int, int], list[int]] = {}
    for i, (v, _) in enumerate(vals):
        for b in range(bands):
            buckets.setdefault((b, (v >> (b * width)) & ((1 << width) - 1)), []).append(i)
    for idx in buckets.values():
        if len(idx) < 2 or len(idx) > 500:  # a huge bucket = a flat image (black frames): not useful, too slow
            continue
        for a in range(len(idx)):
            for b in range(a + 1, len(idx)):
                i, j = idx[a], idx[b]
                if (vals[i][0] ^ vals[j][0]).bit_count() <= max_bits:
                    parent[find(i)] = find(j)
    groups: dict[int, list[Any]] = {}
    for i, (_, it) in enumerate(vals):
        groups.setdefault(find(i), []).append(it)
    return [g for g in groups.values() if len(g) > 1]


def waste_text(n: int | float) -> str:
    """Human size for reclaimed space: '840 KB', '1.3 GB' (for a status card)."""
    v = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if v < 1024 or unit == "TB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024
    return f"{v} B"


class Finder:
    def __init__(self, db: str | os.PathLike[str], index_db: str | os.PathLike[str], resolve: Callable[[str, str], Path],
                 exclude: Callable[[], list[str]], min_size: int = 64 * 1024) -> None:
        self.db, self.index_db, self.resolve, self.exclude, self.min_size = str(db), str(index_db), resolve, exclude, min_size
        self.stop_flag = threading.Event()
        self._thread: threading.Thread | None = None
        self.state: dict[str, Any] = {"running": False, "phase": "", "done": 0, "todo": 0, "error": ""}
        with self._con() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _con(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.db, timeout=30, uri=True)   # uri: groups() attaches the index read-only
        try:
            yield c
            c.commit()
        finally:
            c.close()

    @staticmethod
    def _excluded(p: Path, away: list[str]) -> bool:
        s = str(p)
        return s.startswith(("/run/media/", "/media/")) or any(x and (s == x or s.startswith(x.rstrip("/") + "/")) for x in away)

    def _same_size(self) -> list[tuple[str, str, int, int, str]]:
        """(root, rel, size, mtime, kind) of indexed files that share their size with another one."""
        idx = sqlite3.connect(f"file:{self.index_db}?mode=ro", uri=True, timeout=30)
        try:
            return idx.execute("SELECT root, rel, size, mtime, kind FROM files WHERE dir = 0 AND size >= ? AND size IN "
                               "(SELECT size FROM files WHERE dir = 0 AND size >= ? GROUP BY size HAVING count(*) > 1) ORDER BY size DESC",
                               (self.min_size, self.min_size)).fetchall()
        finally:
            idx.close()

    def _images(self) -> list[tuple[str, str, int, int, str]]:
        idx = sqlite3.connect(f"file:{self.index_db}?mode=ro", uri=True, timeout=30)
        try:
            return idx.execute("SELECT root, rel, size, mtime, kind FROM files WHERE dir = 0 AND kind = 'image' AND size >= 8192").fetchall()
        finally:
            idx.close()

    def _cached(self, c: sqlite3.Connection, root: str, rel: str, size: int, mtime: int) -> tuple[str, str, str] | None:
        r = c.execute("SELECT part, full, phash FROM hashes WHERE root = ? AND rel = ? AND size = ? AND mtime = ?", (root, rel, size, mtime)).fetchone()
        return (r[0] or "", r[1] or "", r[2] or "") if r else None

    def _store(self, c: sqlite3.Connection, root: str, rel: str, size: int, mtime: int, **kw: str) -> None:
        old = self._cached(c, root, rel, size, mtime) or ("", "", "")
        part, full, ph = kw.get("part", old[0]), kw.get("full", old[1]), kw.get("phash", old[2])
        c.execute("INSERT OR REPLACE INTO hashes VALUES (?,?,?,?,?,?,?)", (root, rel, size, mtime, part, full, ph))

    # ------------------------------------------------------------------ the scan
    def scan(self, photos: bool = True) -> dict[str, Any]:
        self.stop_flag.clear()
        self.state.update(running=True, error="", started=int(time.time()))
        try:
            away = self.exclude()
            with self._con() as c:
                rows = self._same_size()
                self.state.update(phase="quick hashes", done=0, todo=len(rows))
                by_size: dict[int, list[tuple[str, str, int, int]]] = {}
                for root, rel, size, mtime, _ in rows:
                    by_size.setdefault(size, []).append((root, rel, size, mtime))
                part_groups: dict[tuple[int, str], list[tuple[str, str, int, int]]] = {}
                for group in by_size.values():
                    for root, rel, size, mtime in group:
                        if self.stop_flag.is_set():
                            raise InterruptedError
                        self.state["done"] += 1
                        hit = self._cached(c, root, rel, size, mtime)
                        part = hit[0] if hit and hit[0] else ""
                        if not part:
                            try:
                                p = self.resolve(root, rel)
                                if self._excluded(p.resolve(), away):
                                    continue
                                part = part_hash(p, size)
                            except Exception:  # noqa: BLE001 - gone or unreadable
                                continue
                            self._store(c, root, rel, size, mtime, part=part)
                            if self.state["done"] % 200 == 0:
                                c.commit()
                        part_groups.setdefault((size, part), []).append((root, rel, size, mtime))
                todo = [m for g in part_groups.values() if len(g) > 1 for m in g]
                self.state.update(phase="full hashes", done=0, todo=len(todo))
                for root, rel, size, mtime in todo:
                    if self.stop_flag.is_set():
                        raise InterruptedError
                    self.state["done"] += 1
                    hit = self._cached(c, root, rel, size, mtime)
                    if hit and hit[1]:
                        continue
                    try:
                        full = full_hash(self.resolve(root, rel), self.stop_flag)
                    except InterruptedError:
                        raise
                    except Exception:  # noqa: BLE001
                        continue
                    self._store(c, root, rel, size, mtime, full=full)
                    c.commit()
                if photos:
                    try:
                        import imagehash  # type: ignore  # noqa: F401
                        have_ih = True
                    except ImportError:
                        have_ih = False
                    imgs = self._images() if have_ih else []
                    self.state.update(phase="photo look-alikes", done=0, todo=len(imgs))
                    for root, rel, size, mtime, _ in imgs:
                        if self.stop_flag.is_set():
                            raise InterruptedError
                        self.state["done"] += 1
                        hit = self._cached(c, root, rel, size, mtime)
                        if hit and hit[2]:
                            continue
                        try:
                            p = self.resolve(root, rel)
                            if self._excluded(p.resolve(), away):
                                continue
                        except Exception:  # noqa: BLE001
                            continue
                        self._store(c, root, rel, size, mtime, phash=perceptual(p) or "-")
                        if self.state["done"] % 50 == 0:
                            c.commit()
                c.execute("INSERT OR REPLACE INTO meta VALUES ('last_scan', ?)", (str(int(time.time())),))
            self.state.update(phase="done")
        except InterruptedError:
            self.state.update(phase="stopped (it goes on from here next time)")
        except Exception as e:  # noqa: BLE001
            self.state.update(phase="failed", error=str(e)[:200])
        finally:
            self.state["running"] = False
        return dict(self.state)

    def start(self, photos: bool = True) -> bool:
        if self.state["running"]:
            return False
        self._thread = threading.Thread(target=self.scan, kwargs={"photos": photos}, name="duplicates", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self.stop_flag.set()

    # ------------------------------------------------------------------ results
    def groups(self, kind: str = "", min_size: int = 0) -> dict[str, Any]:
        """{groups: [{id, kind: exact|similar, size, count, wasted, files: [{root, path, size, mtime}]}], wasted, last_scan}"""
        # only what the index says exists right now: a hash of a file since deleted or changed is not shown
        live = ("JOIN idx.files f ON f.root = h.root AND f.rel = h.rel AND f.size = h.size AND f.mtime = h.mtime AND f.dir = 0 ")
        out: list[dict[str, Any]] = []
        with self._con() as c:
            c.execute("ATTACH DATABASE ? AS idx", (f"file:{self.index_db}?mode=ro",))
            if kind in ("", "exact"):
                rows = c.execute(f"SELECT h.full, h.root, h.rel, h.size, h.mtime FROM hashes h {live}WHERE h.full != '' AND h.full IN "
                                 "(SELECT full FROM hashes WHERE full != '' GROUP BY full HAVING count(*) > 1) ORDER BY h.size DESC").fetchall()
                by: dict[str, list[dict[str, Any]]] = {}
                for full, root, rel, size, mtime in rows:
                    by.setdefault(full, []).append({"root": root, "path": rel, "size": size, "mtime": mtime})
                for full, files in by.items():
                    if len(files) > 1 and files[0]["size"] >= min_size:
                        out.append({"id": "x" + full[:15], "kind": "exact", "size": files[0]["size"], "count": len(files),
                                    "wasted": files[0]["size"] * (len(files) - 1), "files": files})
            if kind in ("", "similar"):
                rows = c.execute(f"SELECT h.phash, h.root, h.rel, h.size, h.mtime FROM hashes h {live}WHERE h.phash NOT IN ('', '-')").fetchall()
                exact_sets = {frozenset((f["root"], f["path"]) for f in g["files"]) for g in out}
                items = [(ph, {"root": root, "path": rel, "size": size, "mtime": mtime}) for ph, root, rel, size, mtime in rows]
                for g in similar_groups(items):
                    key = frozenset((f["root"], f["path"]) for f in g)
                    if key in exact_sets:
                        continue  # the same files are already an exact group
                    g.sort(key=lambda f: -f["size"])
                    h = hashlib.sha1("|".join(sorted(f"{f['root']}/{f['path']}" for f in g)).encode()).hexdigest()  # noqa: S324
                    out.append({"id": "s" + h[:15], "kind": "similar", "size": g[0]["size"], "count": len(g),
                                "wasted": sum(f["size"] for f in g[1:]), "files": g})
            last = c.execute("SELECT v FROM meta WHERE k = 'last_scan'").fetchone()
        out.sort(key=lambda g: -g["wasted"])
        return {"groups": out, "wasted": sum(g["wasted"] for g in out if g["kind"] == "exact"), "last_scan": int(last[0]) if last else 0}

    def _real(self, f: dict[str, Any]) -> str:
        """Where a file of a group really is, or "" when it is gone or has changed since the index saw it."""
        try:
            p = self.resolve(f["root"], f["path"]).resolve()
            return str(p) if p.stat().st_size == f["size"] else ""
        except Exception:  # noqa: BLE001 - the resolver has its own errors for a missing file
            return ""

    def overview(self) -> dict[str, Any]:
        """One status card for the duplicates screen: group counts, space to reclaim and scan age."""
        data = self.groups()
        gs = data["groups"]
        last = data["last_scan"]
        return {"groups": len(gs), "exact": sum(1 for g in gs if g["kind"] == "exact"),
                "similar": sum(1 for g in gs if g["kind"] == "similar"),
                "files": sum(g["count"] for g in gs), "wasted": data["wasted"],
                "wasted_text": waste_text(data["wasted"]), "last_scan": last,
                "scan_age": int(time.time() - last) if last else -1, "running": self.state["running"]}

    def top(self, n: int = 5) -> list[dict[str, Any]]:
        """The `n` groups wasting the most space as compact rows, for a 'biggest wins' card."""
        return [{"id": g["id"], "kind": g["kind"], "name": g["files"][0]["path"].rsplit("/", 1)[-1],
                 "count": g["count"], "wasted": g["wasted"], "wasted_text": waste_text(g["wasted"])}
                for g in self.groups()["groups"][: max(1, min(int(n), 100))]]

    def group(self, gid: str) -> dict[str, Any] | None:
        """One group by its id (for a detail screen), or None."""
        return next((g for g in self.groups()["groups"] if g["id"] == gid), None)

    def keep_pick(self, gid: str) -> dict[str, Any] | None:
        """Which file of a group to keep (shortest path wins) and which to offer to trash."""
        g = self.group(gid)
        if not g:
            return None
        keep = min(g["files"], key=lambda f: (len(f["root"] + "/" + f["path"]), f["path"]))
        return {"keep": keep, "remove": [f for f in g["files"] if f is not keep],
                "wasted": g["wasted"], "wasted_text": waste_text(g["wasted"])}

    def check_trash(self, picks: list[tuple[str, str]]) -> list[str]:
        """Reasons the picked files may not go to the trash: not in a group, or the last copy of an exact group."""
        groups = self.groups()["groups"]
        member: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for g in groups:
            for f in g["files"]:
                member.setdefault((f["root"], f["path"]), []).append(g)
        problems, chosen = [], set(picks)
        for pk in picks:
            if pk not in member:
                problems.append(f"{pk[0]}/{pk[1]} is not in a duplicate group")
        for g in groups:
            if g["kind"] != "exact" or not any((f["root"], f["path"]) in chosen for f in g["files"]):
                continue
            # look at the disk too: the index can be minutes old, and one file can show up under two roots
            going = {self._real(f) for f in g["files"] if (f["root"], f["path"]) in chosen}
            if not {self._real(f) for f in g["files"] if (f["root"], f["path"]) not in chosen} - going - {""}:
                problems.append(f"that would remove every copy of {g['files'][0]['path']} - keep one")
        return problems
