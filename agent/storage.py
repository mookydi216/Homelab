"""Storage resilience (Pillar 5): a two-drive file mirror and a SMART-failure write-guard.

Goal: selected files/folders live on BOTH drives (the 2 TB and the 750 GB), so if one dies the other
still has a copy; and if a drive starts failing, we **stop writing to it and warn** immediately. We do
not auto power-off the physical disk (unsafe and OS-specific) — freezing writes + alerting is the real,
safe protection. No external dependencies: a plain, verifiable size+mtime(+optional sha256) mirror.

This module is pure logic (filesystem + dicts), so it is fully unit-testable and has no effect on the
running agent until it is wired in and enabled in config.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Optional


def _sha256(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def needs_copy(src: Path, dst: Path) -> bool:
    """Copy when the destination is missing, a different size, or older than the source."""
    if not dst.exists():
        return True
    try:
        ss, ds = src.stat(), dst.stat()
    except OSError:
        return True
    if ss.st_size != ds.st_size:
        return True
    return ss.st_mtime > ds.st_mtime + 1  # 1s slack for filesystems with coarse mtime


def _has_files(folder: Path) -> bool:
    try:
        return next(folder.iterdir(), None) is not None
    except OSError:
        return False


class Mirror:
    """One-way mirror from a source tree to a backup tree on the second drive."""

    def __init__(self, pairs: Iterable[tuple[str, str]]) -> None:
        # pairs: (source_root, mirror_root)
        self.pairs = [(Path(a), Path(b)) for a, b in pairs]

    def plan(self) -> list[tuple[Path, Path]]:
        """Files that need copying (source → mirror), without writing anything."""
        todo: list[tuple[Path, Path]] = []
        for src_root, dst_root in self.pairs:
            if not src_root.exists():
                continue
            for src in src_root.rglob("*"):
                if src.is_file():
                    dst = dst_root / src.relative_to(src_root)
                    if needs_copy(src, dst):
                        todo.append((src, dst))
        return todo

    def run(self, verify: bool = False, delete_extra: bool = False) -> dict[str, Any]:
        """Copy everything that needs copying. `verify` sha256-checks each copy; `delete_extra`
        removes mirror files whose source is gone (off by default — safer to keep)."""
        copied, copied_bytes, errors = 0, 0, []
        for src, dst in self.plan():
            # beside the old copy first: a source drive that dies halfway must not take the good mirror copy with it
            tmp = dst.with_name(f".mirror-{os.getpid()}-{threading.get_ident()}.tmp")
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, tmp)
                if verify and _sha256(src) != _sha256(tmp):
                    errors.append(f"checksum mismatch after copying {src}")
                    continue
                os.replace(tmp, dst)
                copied += 1
                copied_bytes += dst.stat().st_size
            except OSError as e:
                errors.append(f"{src}: {e}")
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
        removed = 0
        if delete_extra:
            for src_root, dst_root in self.pairs:
                if not dst_root.exists():
                    continue
                if not _has_files(src_root):  # an unplugged or dead drive looks empty: this is when the mirror is needed
                    errors.append(f"{src_root} is missing or empty: nothing was removed from its mirror")
                    continue
                for dst in list(dst_root.rglob("*")):
                    if dst.is_file() and not (src_root / dst.relative_to(dst_root)).exists():
                        try:
                            dst.unlink()
                            removed += 1
                        except OSError as e:
                            errors.append(f"{dst}: {e}")
        return {"copied": copied, "bytes": copied_bytes, "removed": removed, "errors": errors}


class DriveGuard:
    """Decides when a drive is failing and freezes writes to it (and its mirror partners).

    Feed it the agent's SMART snapshot (list of {dev, m, ok, rs, wear, t}). A drive is 'failing' when
    SMART says it failed, it has reallocated sectors over the limit, it is worn past the limit, or it is
    too hot. When any member of a protected group fails, the WHOLE group is frozen (the user asked to
    stop 'both or more drives' at once to save the data), and a warning is surfaced.
    """

    def __init__(self, reallocated_limit: int = 1, wear_limit: int = 90, temp_limit: int = 60,
                 groups: Optional[list[list[str]]] = None) -> None:
        self.reallocated_limit = reallocated_limit
        self.wear_limit = wear_limit
        self.temp_limit = temp_limit
        # groups of device names that must freeze together (e.g. a mirror pair). Empty = each alone.
        self.groups = groups or []
        self.frozen: set[str] = set()
        self.reasons: dict[str, str] = {}
        self.since: dict[str, int] = {}

    def _why(self, d: dict[str, Any]) -> Optional[str]:
        if d.get("ok") == 0:
            return "failed its SMART self-assessment"
        rs = d.get("rs") or 0
        if isinstance(rs, int) and rs >= self.reallocated_limit:
            return f"{rs} reallocated sectors"
        wear = d.get("wear")
        if isinstance(wear, int) and wear >= self.wear_limit:
            return f"{wear}% worn"
        t = d.get("t")
        if isinstance(t, int) and t >= self.temp_limit:
            return f"{t} °C — too hot"
        return None

    def _partners(self, dev: str) -> set[str]:
        out = {dev}
        for g in self.groups:
            if dev in g:
                out.update(g)
        return out

    def evaluate(self, drives: list[dict[str, Any]]) -> list[dict[str, str]]:
        """Update the frozen set from a SMART snapshot. Returns the list of warnings to raise."""
        warnings: list[dict[str, str]] = []
        newly_failing: set[str] = set()
        for d in drives:
            why = self._why(d)
            if why:
                for dev in self._partners(d["dev"]):
                    if dev not in self.frozen:
                        newly_failing.add(dev)
                    self.reasons.setdefault(dev, why if dev == d["dev"]
                                            else f"mirror partner {d.get('m', d['dev'])} is failing ({why})")
        for dev in newly_failing:
            self.frozen.add(dev)
            self.since[dev] = int(time.time())
            warnings.append({"dev": dev, "reason": self.reasons.get(dev, "failing")})
        return warnings

    def is_frozen(self, dev: str) -> bool:
        return dev in self.frozen

    def frozen_mount(self, path: str | os.PathLike[str], mounts: dict[str, str]) -> bool:
        """True if `path` lives on a frozen drive. `mounts` maps a device name to its mount/root path."""
        p = str(Path(path).resolve())
        for dev in self.frozen:
            root = mounts.get(dev)
            if root and Path(p).is_relative_to(Path(root).resolve()):
                return True
        return False

    def thaw(self, dev: Optional[str] = None) -> None:
        """Clear the freeze (operator action after the drive is replaced/checked)."""
        if dev is None:
            self.frozen.clear(); self.reasons.clear(); self.since.clear()
        else:
            self.frozen.discard(dev); self.reasons.pop(dev, None); self.since.pop(dev, None)


# --------------------------------------------------------------------------- status helpers

def size_label(n: Any) -> str:
    """A byte count as a short size ('840 B', '2.4 MB', '1.3 GB') for a storage card."""
    v = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if v < 1024 or unit == "TB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024
    return f"{v:.1f} TB"


def mirror_summary(plan: Any) -> dict[str, Any]:
    """Summarise a mirror plan (list of (src, dst) pairs) without copying anything."""
    rows = list(plan or [])
    byts = 0
    for src, _dst in rows:
        try:
            byts += Path(src).stat().st_size
        except OSError:
            pass
    return {"files": len(rows), "bytes": byts,
            "text": f"{len(rows)} file{'s' if len(rows) != 1 else ''} to copy ({size_label(byts)})"}


def drive_issue(drive: dict[str, Any], guard: DriveGuard) -> str:
    """The plain-language reason a drive is failing, or '' when it looks healthy."""
    return str(guard._why(drive) or "")  # same rationale DriveGuard.evaluate uses


def guard_summary(guard: DriveGuard) -> dict[str, Any]:
    """A status card for a DriveGuard: frozen devices, their reasons and a one-liner."""
    devs = sorted(guard.frozen)
    return {"frozen": devs, "count": len(devs),
            "lines": [f"{dev}: {guard.reasons.get(dev, 'failing')}" for dev in devs],
            "text": f"{len(devs)} drive{'s' if len(devs) != 1 else ''} frozen" if devs else "no drives frozen"}


def mirror_run_line(result: dict[str, Any] | None) -> str:
    """One-line result of Mirror.run() for a notification: copied, bytes, removed and errors."""
    r = result or {}
    bits = [f"{r.get('copied', 0)} copied", size_label(r.get("bytes", 0))]
    if r.get("removed"):
        bits.append(f"{r['removed']} removed")
    if r.get("errors"):
        bits.append(f"{len(r['errors'])} error{'s' if len(r['errors']) != 1 else ''}")
    return " · ".join(bits)
