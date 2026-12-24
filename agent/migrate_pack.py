"""Moves a Homelab server's own data to a new install (owner request, 2026-11-10: "add a way to later
transfer over everything from the windows app to new linux server through the external drive").

Two things a move needs, handled differently on purpose:
1. **Fleet identity** (config, device keys, security state, profiles, tokens) - already solved by
   `fleet_export.py`, reused here as-is, not duplicated.
2. **This server's own local data** (the owner's cloud/photos, notes, the T1000-E mesh database,
   cached AI reading plans, the retro ROM/save library) - genuinely bulk content `fleet_export`
   deliberately excludes. This module copies *that*, plain files onto an external drive and back,
   incrementally (a file already there with the same size and no older is skipped, so a part-way-copied drive can resume,
   and re-running after adding more data only copies what's new).

**Deliberately NOT handled here**: the movies/music/books library folders you point `config.toml`'s
`[library]` at. Those commonly already live on their own separate drive, often bigger than this
server's own data many times over - the right move for those is to physically move or remount that
same drive on the new machine and repoint `[library]` at wherever it lands there, not copy everything
through this tool too. See MIGRATION.md.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Callable

import jsonfile

MANIFEST_NAME = "migration-manifest.json"
FORMAT_VERSION = 1


def _same_file(src: Path, dst: Path) -> bool:
    """Same size and not older than the source. The size alone is not enough: an edited database keeps its size.
    Two seconds of slack: a FAT/exFAT drive only stores even seconds."""
    try:
        s, d = src.stat(), dst.stat()
        return dst.is_file() and d.st_size == s.st_size and d.st_mtime >= s.st_mtime - 2
    except OSError:
        return False


def copy_tree_incremental(src: Path, dst: Path, log: Callable[[str], None] | None = None) -> tuple[int, int]:
    """Copies every file under `src` into `dst`, keeping the same relative layout. A file already at
    the destination with the same size and no older is left alone (resumable: re-running only copies what's new or
    changed). Returns (files copied, files already there)."""
    copied = 0
    skipped = 0
    if not src.is_dir():
        return 0, 0
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        rel_root = Path(root).relative_to(src)
        for name in files:
            s = Path(root) / name
            d = dst / rel_root / name
            if _same_file(s, d):
                skipped += 1
                continue
            d.parent.mkdir(parents=True, exist_ok=True)
            tmp = d.with_name(d.name + ".migrating")
            shutil.copy2(s, tmp)
            os.replace(tmp, d)
            copied += 1
            if log:
                log(f"{rel_root / name}")
    return copied, skipped


def data_roots(server_app: Any) -> dict[str, Path]:  # noqa: ANN401 - the live server_app module, not re-imported here to avoid a second config load
    """The server's own local data folders - never the external library/retro-ROM drives, see this
    module's own docstring for why those are excluded on purpose... except retro, which (unlike
    library) usually *is* small enough and self-contained enough to be worth moving whole; the owner
    can still skip it with `--skip retro` if their own ROM collection is large."""
    return {
        "cloud": server_app.CLOUD_ROOT,
        "notes": server_app.NOTES_DIR,
        "retro": server_app.retro_library.root,
        "reading_plans": server_app.reading_plans.cache_dir,
    }


def export_data(roots: dict[str, Path], dest: Path, skip: set[str] | None = None, log: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Copies each named root into `dest/data/<name>/` and writes `dest/migration-manifest.json`."""
    skip = skip or set()
    manifest: dict[str, Any] = {"version": FORMAT_VERSION, "categories": {}}
    for name, root in roots.items():
        if name in skip:
            continue
        copied, skipped = copy_tree_incremental(root, dest / "data" / name, log)
        manifest["categories"][name] = {"source": str(root), "copied": copied, "already_there": skipped}
    jsonfile.save(dest / MANIFEST_NAME, manifest, indent=1, private=False)
    return manifest


def import_data(roots: dict[str, Path], src: Path, log: Callable[[str], None] | None = None) -> dict[str, Any]:
    """The reverse of [export_data]: copies `src/data/<name>/` into wherever THIS server (the one
    running this call, already installed and configured) currently keeps that category - so the new
    server's own chosen paths win, not whatever the old one happened to use."""
    manifest = jsonfile.load(src / MANIFEST_NAME, {}) if (src / MANIFEST_NAME).is_file() else {}
    present = {p.name for p in (src / "data").iterdir()} if (src / "data").is_dir() else set()
    result: dict[str, Any] = {"categories": {}}
    for name, dest_root in roots.items():
        cat_dir = src / "data" / name
        if name not in present:
            continue
        copied, skipped = copy_tree_incremental(cat_dir, dest_root, log)
        result["categories"][name] = {"dest": str(dest_root), "copied": copied, "already_there": skipped}
    result["unknown_on_this_server"] = sorted(present - set(roots))
    result["manifest_version"] = manifest.get("version")
    return result
