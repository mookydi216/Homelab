"""SSD reading copies of manga chapters and books (owner, 2026-11-24: "move the manga and books to the fast drive,
moving them back to the 2 TB HDD when read, for long-term storage").

The hard drive keeps every file - it is the long-term store and where the libraries are scanned, so ids, reading
places, read marks and offline copies never change. What is about to be read gets a COPY on the SSD (`/fast`):
new manga chapters as they download, a chapter or book when it is opened, and the next few chapters of an open
series. Reading is served from that copy. When the owner has read it (marked read / reached the end) the copy is
dropped - that is the "back to long-term storage" step - and the oldest copies also go when the budget is full.

A copy is only used while the original still has the same size and date, so an edited or replaced file is never
shadowed by a stale copy. All copying happens in one low-priority background thread.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(os.environ.get("HOMELAB_HOT_DIR", "/fast/hot-library"))
BUDGET = int(float(os.environ.get("HOMELAB_HOT_GB", "0")) * 1024 ** 3)
KEEP_FREE = 10 * 1024 ** 3          # never fill the SSD below this
EXTS = {".cbz", ".zip", ".cbr", ".pdf", ".epub", ".mobi", ".azw3", ".fb2", ".djvu", ".txt", ".cb7"}

_lock = threading.Lock()
_stats_lock = threading.Lock()   # API-11: readers/background copier update counters concurrently
_index_lock = threading.Lock()   # API-11: the lazy LRU index is shared by readers and the copier
_queue: list[Path] = []
_queued: set[str] = set()
_worker: threading.Thread | None = None
_prefetch = False                    # the owner's "SSD fast lane" switch (assistant settings)
_stats = {"copied": 0, "dropped": 0, "hits": 0}
_index: dict[Path, tuple[float, int, Path]] = {}   # meta -> (used, size, copy)
_index_bytes = 0
_index_loaded = False


def _bump(name: str) -> None:
    with _stats_lock:
        _stats[name] += 1


def _load_index(force: bool = False) -> None:
    """Build the LRU index once, then keep it current on copy/drop/use (API-11).

    A full `_entries()` walk parses and stats every metadata file; doing that on every copy made a large hot
    library progressively slower. The index is validated by metadata count before use, so an external edit or a
    missing first load falls back to the authoritative directory scan.
    """
    global _index, _index_bytes, _index_loaded
    with _index_lock:
        if _index_loaded and not force:
            try:
                if sum(1 for _ in ROOT.glob("*.json")) == len(_index):
                    return
            except OSError:
                pass
        rows = _entries()
        _index = {meta: (used, size, copy) for used, size, copy, meta in rows}
        _index_bytes = sum(r[1] for r in rows)
        _index_loaded = True


def _remember(src: Path, used: float | None = None) -> None:
    _load_index()
    copy, meta = _copy_of(src), _meta_of(src)
    try:
        size = copy.stat().st_size
    except OSError:
        _forget(src)
        return
    global _index_bytes
    with _index_lock:
        old = _index.get(meta)
        _index_bytes -= old[1] if old else 0
        _index[meta] = (float(used if used is not None else time.time()), size, copy)
        _index_bytes += size


def _forget(src: Path) -> None:
    _load_index()
    global _index_bytes
    meta = _meta_of(src)
    with _index_lock:
        old = _index.pop(meta, None)
        if old:
            _index_bytes -= old[1]


def enabled() -> bool:
    # 2026-12-18 (owner: delete the second copy): off unless HOMELAB_HOT_GB is set. On the laptop /fast is on the same
    # disk as the library, so a copy only took space.
    return BUDGET > 0 and ROOT.parent.is_dir()


def set_prefetch(on: bool) -> None:
    """Off: no new copies are made. The ones that exist are still read from."""
    global _prefetch
    _prefetch = on


def _keep_free() -> int:
    """The fast drive never goes above 80 % full."""
    return max(KEEP_FREE, shutil.disk_usage(ROOT).total // 5)


def _key(src: Path) -> str:
    return hashlib.sha1(str(src).encode()).hexdigest()[:24]


def _copy_of(src: Path) -> Path:
    return ROOT / (_key(src) + src.suffix.lower())


def _meta_of(src: Path) -> Path:
    return ROOT / (_key(src) + ".json")


def get(src: Path) -> Path | None:
    """The SSD copy to read from, or None (read the original)."""
    if not enabled():
        return None
    copy, meta = _copy_of(src), _meta_of(src)
    try:
        m = json.loads(meta.read_text(encoding="utf-8"))
        st = src.stat()
        if m.get("size") != st.st_size or m.get("mtime") != int(st.st_mtime) or not copy.is_file():
            return None
        used_at = float(m.get("used", 0))
        if time.time() - used_at > 600:    # remember use for the LRU, at most every 10 min
            used_at = time.time()
            m["used"] = used_at
            meta.write_text(json.dumps(m), encoding="utf-8")
            _remember(src, used_at)
        _bump("hits")
        return copy
    except (OSError, ValueError):
        return None


def want(src: Path) -> None:
    """Make an SSD copy of this file soon (no-op when there already is one, or it is not a book/chapter)."""
    if not _prefetch or not enabled() or src.suffix.lower() not in EXTS:
        return
    global _worker
    with _lock:
        k = str(src)
        if k in _queued:
            return
        _queued.add(k)
        _queue.append(src)
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_run, name="hot-copy", daemon=True)
            _worker.start()


def drop(src: Path) -> bool:
    """Read: the SSD copy goes (the hard-drive original stays)."""
    copy, meta = _copy_of(src), _meta_of(src)
    gone = False
    for p in (copy, meta):
        try:
            p.unlink()
            gone = True
        except OSError:
            pass
    if gone:
        _forget(src)
        _bump("dropped")
    return gone


def _run() -> None:
    global _worker
    try:
        os.nice(10)
    except OSError:
        pass
    while True:
        with _lock:
            if not _queue:
                _worker = None   # under the lock: want() then starts a new one instead of trusting this one
                return
            src = _queue.pop(0)
            _queued.discard(str(src))
        try:
            _copy(src)
        except Exception:  # noqa: BLE001 - a copy that fails is simply not used
            pass


def _copy(src: Path) -> None:
    if get(src) is not None:
        return
    st = src.stat()
    ROOT.mkdir(parents=True, exist_ok=True)
    _trim(st.st_size)
    if shutil.disk_usage(ROOT).free - st.st_size < _keep_free():
        return
    copy, meta = _copy_of(src), _meta_of(src)
    tmp = copy.with_suffix(copy.suffix + ".part")
    shutil.copyfile(src, tmp)
    os.replace(tmp, copy)
    used_at = time.time()
    meta.write_text(json.dumps({"src": str(src), "size": st.st_size, "mtime": int(st.st_mtime),
                                "at": used_at, "used": used_at}), encoding="utf-8")
    _remember(src, used_at)
    _bump("copied")


def _entries() -> list[tuple[float, int, Path, Path]]:
    out = []
    for meta in ROOT.glob("*.json"):
        try:
            m = json.loads(meta.read_text(encoding="utf-8"))
            copy = ROOT / (meta.stem + Path(m["src"]).suffix.lower())
            out.append((float(m.get("used", 0)), copy.stat().st_size if copy.exists() else 0, copy, meta))
        except (OSError, ValueError, KeyError):
            continue
    return out


def _trim(adding: int = 0) -> None:
    """Oldest-used copies go until the new one fits the budget (API-11: no O(n log n) walk when under budget)."""
    global _index_bytes
    _load_index()
    with _index_lock:
        if _index_bytes + adding <= BUDGET:
            return
        rows = sorted((used, size, copy, meta) for meta, (used, size, copy) in _index.items())
        victims = []
        total = _index_bytes
        for row in rows:
            if total + adding <= BUDGET:
                break
            victims.append(row)
            total -= row[1]
        for used, size, copy, meta in victims:
            for p in (copy, meta):
                try:
                    p.unlink()
                except OSError:
                    pass
            _index.pop(meta, None)
            _index_bytes -= size
    for _ in victims:
        _bump("dropped")


def status() -> dict[str, Any]:
    if ROOT.is_dir():
        _load_index()
        with _index_lock:
            files, total = len(_index), _index_bytes
    else:
        files, total = 0, 0
    with _stats_lock:
        stats = dict(_stats)
    return {"dir": str(ROOT), "files": files, "bytes": total, "budget": BUDGET,
            "queued": len(_queue), **stats}
