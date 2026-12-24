"""A3: weekly restore drill - verify ONE restored backup set (rotating) instead of trusting it blindly.

`verify(restored_dir, manifest)` checks file count, sha256 of a sample, and that config files parse. `next_set(names, last)`
rotates through the backup sets. The caller restores into ~/homelab-restore-drill/<date>/ and deletes only that folder.
Tests: test_restore_drill.py.
"""

from __future__ import annotations

import hashlib
import json
import tomllib
from pathlib import Path
from typing import Any


def next_set(names: list[str], last: str = "") -> str:
    names = sorted(names)
    if not names:
        return ""
    return names[(names.index(last) + 1) % len(names)] if last in names else names[0]


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify(root: Path, manifest: dict[str, Any], sample: int = 20) -> dict[str, Any]:
    """manifest: {"files": {relpath: sha256}}; returns {ok, files, expected, checked, bad[], parse_errors[]}."""
    files = manifest.get("files") or {}
    present = {str(p.relative_to(root)): p for p in root.rglob("*") if p.is_file()}
    bad = [r for r in sorted(files) if r not in present]
    keys = [r for r in sorted(files) if r in present][:: max(1, len(files) // max(1, sample))][:sample]
    for r in keys:
        if _sha(present[r]) != files[r]:
            bad.append(r)
    perr = []
    for r, p in present.items():
        try:
            if r.endswith(".toml"):
                tomllib.loads(p.read_text(encoding="utf-8"))
            elif r.endswith(".json") and p.stat().st_size < 5_000_000:
                json.loads(p.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            perr.append(r)
    return {"ok": not bad and not perr and len(present) >= len(files), "files": len(present), "expected": len(files),
            "checked": len(keys), "bad": bad[:20], "parse_errors": perr[:20]}
