"""Background workers that route modules create at import (review START-04).

Route modules used to start their loops (download sorter, inbox, briefing, Gaming PC, ...) while the
agent was still importing, before it listened on its port: they competed for the slow disk with the
start-up itself. `start()` now only queues a worker; `server_app.lifespan` calls `start_all()` a few
seconds after the server answers. Tests that import a route module therefore start no threads.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

_pending: list[threading.Thread] = []
_started = False
_lock = threading.Lock()


def start(target: Callable[..., Any], name: str = "", args: tuple = ()) -> threading.Thread:
    t = threading.Thread(target=target, name=name or getattr(target, "__name__", "worker"), args=args, daemon=True)
    with _lock:
        if not _started:
            _pending.append(t)
            return t
    t.start()
    return t


def start_all() -> int:
    global _started
    with _lock:
        _started = True
        todo, _pending[:] = list(_pending), []
    for t in todo:
        t.start()
    return len(todo)


def pending() -> list[str]:
    with _lock:
        return [t.name for t in _pending]
