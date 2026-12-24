"""Disk journal for OpenCode chat jobs.

OpenCode itself runs in its own systemd service and keeps computing when this agent restarts. The
job records used to live only in memory, so a restart made the phone's poll return 404 and dropped
the answer that was already streaming. This module writes small snapshots next to the state files.

On startup the agent restores them: finished answers are readable again, and an unfinished OpenCode
job is reattached to its still-running OpenCode session (its poller restarts). A plain Ollama stream
cannot be reattached - its socket is gone - so it is closed with an honest message.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

PATH = Path.home() / "homelab" / "agent" / "chat-jobs.json"
_LOCK = threading.Lock()
# Review JOB-01: an agent chat may run 60 min, so keep a job for 75 min after its LAST update (was 30 min
# after it started, which dropped long answers on a restart). Writes are coalesced to one fsync per
# 2 s (was a full rewrite + fsync every 1-3 s per job) and long step lists are capped.
TTL = 75 * 60
FLUSH_EVERY = 2.0
MAX_LIST = 200
_SKIP = {"stop", "_thread", "_live_stop", "_resp"}
_MEM: dict[str, dict[str, Any]] | None = None
_LAST_WRITE = 0.0
_TIMER: threading.Timer | None = None


def _read() -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    now = time.time()
    out: dict[str, dict[str, Any]] = {}
    for key, val in raw.items():
        if not isinstance(key, str) or not isinstance(val, dict):
            continue
        started = val.get("_tj") or val.get("_t0") or val.get("started") or 0
        try:
            fresh = now - float(started) < TTL
        except (TypeError, ValueError):
            fresh = False
        if fresh:
            out[key] = val
    return out


def _write(data: dict[str, dict[str, Any]]) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="chat-jobs-", suffix=".json", dir=str(PATH.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, PATH)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def snapshot(job: dict[str, Any]) -> dict[str, Any]:
    """Only JSON-safe fields; threading.Event and friends cannot be persisted."""
    out: dict[str, Any] = {}
    for key, val in list(job.items()):
        if key in _SKIP:
            continue
        try:
            text = json.dumps(val)
        except (TypeError, ValueError, RuntimeError):
            continue
        # a copy: the job's own lists and dicts keep changing while the timer writes this down
        out[key] = json.loads(text) if isinstance(val, (dict, list)) else val
    return out


def _data() -> dict[str, dict[str, Any]]:
    global _MEM
    if _MEM is None:
        _MEM = _read()
    return _MEM


def _prune(data: dict[str, dict[str, Any]]) -> None:
    now = time.time()
    for key in [k for k, v in data.items()
                if now - float(v.get("_tj") or v.get("_t0") or v.get("started") or 0) >= TTL]:
        del data[key]


def _flush_locked() -> None:
    global _LAST_WRITE, _TIMER
    _TIMER = None
    data = _data()
    _prune(data)
    _write(data)
    _LAST_WRITE = time.time()


def _flush_later() -> None:
    with _LOCK:
        try:
            _flush_locked()
        except OSError:
            pass


def _schedule_locked() -> None:
    global _TIMER
    if _TIMER is None:
        _TIMER = threading.Timer(FLUSH_EVERY, _flush_later)
        _TIMER.daemon = True
        _TIMER.start()


def save(namespace: str, jid: str, job: dict[str, Any]) -> None:
    key = f"{namespace}:{jid}"
    snap = snapshot(job)
    for name, val in list(snap.items()):
        if isinstance(val, list) and len(val) > MAX_LIST:
            snap[name] = val[-MAX_LIST:]
    snap["_tj"] = time.time()
    with _LOCK:
        _data()[key] = snap
        # A finished job is written at once; a streaming one at most every FLUSH_EVERY seconds.
        if job.get("done") or time.time() - _LAST_WRITE >= FLUSH_EVERY:
            _flush_locked()
        else:
            _schedule_locked()


def flush() -> None:
    """Write any pending snapshot now (agent shutdown)."""
    with _LOCK:
        _flush_locked()


def drop(namespace: str, jid: str) -> None:
    key = f"{namespace}:{jid}"
    with _LOCK:
        data = _data()
        if key in data:
            del data[key]
            _flush_locked()


def load(namespace: str) -> dict[str, dict[str, Any]]:
    prefix = namespace + ":"
    with _LOCK:
        data = _data()
        _prune(data)
        # Copies: callers attach threading.Event etc. to restored jobs, which must never leak into the cache
        # (2026-11-29: that made every later write fail with "Object of type Event is not JSON serializable").
        return {k[len(prefix):]: json.loads(json.dumps(v)) for k, v in data.items() if k.startswith(prefix)}
