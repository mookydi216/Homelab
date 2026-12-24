"""Small daily clean-ups (owner pick F9, 2026-12-18).

stale_parts: half-finished copies (`*.part`, `*.homelab-small.*`, `*.homelab-cap.flac`) left by a transfer or an encode
that never finished. Only files untouched for 7+ days are removed - a resumable copy that is still going (R6 game copy,
handheld downloads, `.part` resume) touches its file all the time, so it is never at risk. qBittorrent's own download
folder is skipped (it manages its files itself).
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

MAX_AGE_S = 7 * 86400
PATTERNS = (".part",)
INFIXES = (".homelab-small.", ".homelab-cap.")
SKIP_DIRS = {"torrents", ".Trash", ".trash", "node_modules", ".git"}


def stale_parts(roots: list[Path], dry: bool = False, now: float | None = None) -> dict[str, Any]:
    now = now or time.time()
    gone: list[str] = []
    freed = 0
    for root in roots:
        if not root.is_dir():
            continue
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if d not in SKIP_DIRS]
            for fn in fns:
                if not (fn.endswith(PATTERNS) or any(i in fn for i in INFIXES)):
                    continue
                p = Path(dp) / fn
                try:
                    st = p.lstat()
                    if not p.is_file() or now - st.st_mtime < MAX_AGE_S:
                        continue
                    if not dry:
                        p.unlink()
                    gone.append(str(p))
                    freed += st.st_size
                except OSError:
                    continue
    return {"dry": dry, "removed": len(gone), "freed_bytes": freed, "examples": gone[:20]}
