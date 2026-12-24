"""Keep logs on the big drive, compact only the old ones (task A2, owner: "keep logs in the big drive and try to not
delete as much as possible; compaction of logs with a lot of age, like a year; make the age changeable in the app").

* Logs found on the SSD (`/fast/build-*.log|out`, `/fast/compile-check-*`, `/fast/*.log`) older than 7 days are MOVED to
  `~/homelab-logs/<source>/<YYYY-MM>/` on the HDD. Nothing is deleted.
* A month folder whose newest file is older than `compact_after_days` (default 365) becomes ONE `<YYYY-MM>.log.gz`
  with every file as a `=== name ===` section; consecutive identical lines fold into "line  (x1234)". The bundle is
  read back and checked (every unique line present) before the originals are removed. `keep_forever` = never compact.
Tests: test_log_keeper.py.
"""

from __future__ import annotations

import gzip
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

import jsonfile

SSD_KEEP_DAYS = 7
DEFAULTS: dict[str, Any] = {"compact_after_days": 365, "keep_forever": False}
SOURCES = (("builds", "build-*.log"), ("builds", "build-*.out"), ("builds", "compile-check-*.log"),
           ("builds", "compile-check-*.out"), ("builds", "build-lite-*.log"))
_FOLDED = re.compile(r"  \(x\d+\)$")


def clean_settings(raw: Any) -> dict[str, Any]:  # noqa: ANN401
    out = dict(DEFAULTS)
    if isinstance(raw, dict):
        if "compact_after_days" in raw:
            d = int(raw["compact_after_days"])
            if not 30 <= d <= 3650:
                raise ValueError("compact_after_days must be 30..3650")
            out["compact_after_days"] = d
        if "keep_forever" in raw:
            out["keep_forever"] = bool(raw["keep_forever"])
    return out


def load_settings(path: Path) -> dict[str, Any]:
    try:
        return clean_settings(jsonfile.load(path, {}))
    except (ValueError, TypeError):
        return dict(DEFAULTS)


def fold(text: str) -> str:
    """Consecutive identical lines -> one line + '  (x N)'. Every distinct line survives."""
    out: list[str] = []
    prev, n = None, 0
    for line in text.splitlines():
        if line == prev:
            n += 1
            continue
        if prev is not None:
            out.append(prev + (f"  (x{n})" if n > 1 else ""))
        prev, n = line, 1
    if prev is not None:
        out.append(prev + (f"  (x{n})" if n > 1 else ""))
    return "\n".join(out) + "\n"


def move_old(src_dir: Path, dest_root: Path, now: float | None = None, keep_days: int = SSD_KEEP_DAYS) -> list[str]:
    now = time.time() if now is None else now
    moved: list[str] = []
    for source, pattern in SOURCES:
        for f in sorted(src_dir.glob(pattern)):
            try:
                st = f.stat()
            except OSError:
                continue
            if not f.is_file() or now - st.st_mtime < keep_days * 86400:
                continue
            d = dest_root / source / time.strftime("%Y-%m", time.localtime(st.st_mtime))
            d.mkdir(parents=True, exist_ok=True)
            target = d / f.name
            if target.exists():
                target = d / f"{f.stem}.{int(st.st_mtime)}{f.suffix}"
            shutil.move(str(f), str(target))
            moved.append(str(target))
    return moved


def compact(dest_root: Path, after_days: int, now: float | None = None) -> list[str]:
    now = time.time() if now is None else now
    made: list[str] = []
    for month in sorted(p for p in dest_root.glob("*/*") if p.is_dir()):
        files = [f for f in month.iterdir() if f.is_file() and not f.name.endswith((".gz", ".gz.tmp"))]
        if not files or now - max(f.stat().st_mtime for f in files) < after_days * 86400:
            continue
        bundle = month / f"{month.name}.log.gz"
        parts, uniq = [], set()
        for f in sorted(files):
            raw = f.read_text(encoding="utf-8", errors="replace")
            uniq.update(raw.splitlines())
            parts.append(f"=== {f.name} ===\n{fold(raw)}")
        # written and checked beside the old bundle, so a failed pass leaves nothing added to it (gzip files can be joined)
        tmp = month / f"{month.name}.log.gz.tmp"
        tmp.unlink(missing_ok=True)
        if bundle.exists():
            shutil.copyfile(bundle, tmp)
        with gzip.open(tmp, "ab") as g:
            g.write("".join(parts).encode("utf-8"))
        with gzip.open(tmp, "rb") as g:
            back = g.read().decode("utf-8", "replace").splitlines()
        # a line may itself end in "  (x3)": it counts as it is and as a folded one
        if not uniq <= {*back, *(_FOLDED.sub("", ln) for ln in back)}:
            tmp.unlink()
            raise RuntimeError(f"bundle check failed for {month}: kept the originals")
        os.replace(tmp, bundle)
        for f in files:
            f.unlink()
        made.append(str(bundle))
    return made


def run(src_dir: Path, dest_root: Path, settings: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    moved = move_old(src_dir, dest_root, now)
    made = [] if settings.get("keep_forever") else compact(dest_root, int(settings["compact_after_days"]), now)
    return {"moved": len(moved), "bundles": made}
