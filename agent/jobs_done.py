"""Long job finished -> one phone/watch notification (owner pick Q3, 2026-12-18).

Anything can report a finished long job by appending one JSON line {"key", "text"} to jobs-done.jsonl next to the
agent's config (scripts: the R6 game copy, the phone build) or by calling done() (the agent itself: big torrent
downloads). Each shows for 2 hours as an alert with id "done:<key>": the phone notifies it, but its Home screen keeps
"done:" items out of the warnings list (owner 2026-11-23: a finished download is news, not a warning).
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

SHOW_S = 2 * 3600
_lock = threading.Lock()
_path: Path | None = None


def setup(config_dir: Path) -> None:
    global _path
    _path = config_dir / "jobs-done.jsonl"


def done(key: str, text: str) -> None:
    if _path is None:
        return
    with _lock, _path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"key": key[:80], "text": text[:200], "at": int(time.time())}) + "\n")


def alerts() -> list[dict[str, Any]]:
    if _path is None or not _path.exists():
        return []
    now = time.time()
    keep, out = [], {}
    with _lock:
        old = _path.read_text(encoding="utf-8", errors="replace").splitlines()
        for ln in old:
            try:
                d = json.loads(ln)
                at = float(d.get("at") or 0)
            except (ValueError, TypeError, AttributeError):
                continue
            if not at:   # a script may leave the time out: it counts from now, else the alert would stay for good
                at = now
                ln = json.dumps({**d, "at": int(now)})
            if now - at < SHOW_S:
                keep.append(ln)
                out[str(d.get("key") or at)] = str(d.get("text") or "A long job finished")
        if keep != old:
            _path.write_text("".join(k + "\n" for k in keep), encoding="utf-8")
    return [{"id": f"done:{k}", "x": v} for k, v in out.items()]
