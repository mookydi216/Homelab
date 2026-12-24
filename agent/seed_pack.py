"""A whole server in a folder, to bring up a new machine with nothing typed (owner request,
2026-11-11: "add all the needed stuff like the steam id the cloudflare tunnel and token ... passwords
and accounts ... into the installer pack so I dont have to set them manually on a computer ... where
I cant copy paste").

`export-migration` already carries the identity (sealed) and the server's own data; this adds what
that leaves behind - every other small state file beside config.toml (alert rules, albums, share
links, sync keys, schedules, the mesh database, reading places, DNS filter, pages ...) - and a key
file, so the new machine can open it all by itself:

    <pack>/seed/fleet.hlfe     identity: config.toml (tunnel token, Steam id/key, VNC password ...),
                               device keys, accounts, web sign-in, security state, per-app tokens
    <pack>/seed/extras.hlfe    the other state files and small state folders (sealed the same way)
    <pack>/seed/data/...       cloud, notes, retro, reading plans (plain files, as export-migration)
    <pack>/seed/KEY.txt        the password for the two sealed files

**KEY.txt next to the sealed files means the drive alone can rebuild the server** - that is the
whole point, and also the risk: whoever holds the drive holds the server. `install-everything.sh`
removes KEY.txt after a successful install; without it the sealed files are useless to a finder.
"""

from __future__ import annotations

import secrets
import tempfile
from pathlib import Path
from typing import Callable

import fleet_export

KEY_NAME = "KEY.txt"
# Beside config.toml, not in fleet_export's identity set, worth carrying. Not carried on purpose:
# caches and indexes that rebuild themselves (thumbs, tiles, books-cache, photos.db), this machine's
# own history (metrics.db, sentinel.db, smart-history.json, seen.json is kept: device names), logs,
# the quick-tunnel address, and an open peer offer.
EXTRA_FILES = (
    "access.json", "ssh_keys.json", "sync-keys.json", "sync-dest.json", "seen.json", "share-links.json",
    "albums.json", "alerts.json", "push-devices.json", "backup-plans.json", "locator.json", "schedules.json",
    "book_sites.json", "modules.json", "network.json", "mesh.db", "peer-token.txt", "drops-pending.json",
)
EXTRA_DIRS = ("books-state", "dns", "pages", "files", "memos")
MAX_EXTRA_FILE = 64 * 1024 * 1024


def extra_paths(base: Path) -> dict[str, Path]:
    """{name inside the bundle: file} for everything in EXTRA_FILES / EXTRA_DIRS that exists."""
    out: dict[str, Path] = {}
    for name in EXTRA_FILES:
        if (base / name).is_file():
            out[name] = base / name
    for d in EXTRA_DIRS:
        root = base / d
        if not root.is_dir():
            continue
        for f in sorted(root.rglob("*")):
            try:
                if f.is_file() and not f.name.startswith(".") and f.stat().st_size <= MAX_EXTRA_FILE:
                    out[f.relative_to(base).as_posix()] = f
            except OSError:
                continue
    return out


def write_seed(base: Path, fleet_paths: dict[str, Path], dest: Path, key: str | None = None) -> dict[str, object]:
    """Writes fleet.hlfe + extras.hlfe + KEY.txt into `dest` (the data/ part is `migrate_pack.export_data`,
    called by the command). Returns what went in."""
    dest.mkdir(parents=True, exist_ok=True)
    key = key or secrets.token_urlsafe(24)
    identity = fleet_export.export_bundle(fleet_paths, dest / "fleet.hlfe", key)
    extras = fleet_export.export_bundle(extra_paths(base), dest / "extras.hlfe", key)
    (dest / KEY_NAME).write_text(key + "\n", encoding="ascii")
    return {"identity": identity, "extras": extras}


def read_key(seed: Path, key_file: Path | None = None) -> str:
    f = key_file or seed / KEY_NAME
    try:
        key = f.read_text(encoding="ascii", errors="ignore").strip()
    except OSError:
        key = ""
    if not key:
        raise ValueError(f"{f} is missing or empty - without the key the sealed files cannot be opened")
    return key


def safe_target(base: Path, name: str) -> Path | None:
    """`base/name` for a name from extras.hlfe, or None for anything not on the list above."""
    name = name.replace("\\", "/")
    parts = name.split("/")
    if any(p in ("", ".", "..") or ":" in p for p in parts):
        return None
    if len(parts) == 1:
        return base / name if name in EXTRA_FILES else None
    return base.joinpath(*parts) if parts[0] in EXTRA_DIRS else None


def restore_extras(seed: Path, base: Path, key: str, keep: Callable[[Path], None] | None = None) -> list[str]:
    """Puts extras.hlfe's files beside config.toml. `keep(path)` is called before a file that is
    already there gets replaced (the caller keeps a copy)."""
    bundle = seed / "extras.hlfe"
    if not bundle.is_file():
        return []
    written: list[str] = []
    for name, data in fleet_export.import_bundle(bundle, key).items():
        target = safe_target(base, name)
        if target is None:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file():
            if target.read_bytes() == data:
                continue
            if keep:
                keep(target)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            tmp.write(data)
        Path(tmp.name).replace(target)
        written.append(name)
    return written
