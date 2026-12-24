"""Retro handheld / PC game-console support (R36H, Retroid + other Armada/ROCKNIX-Linux handhelds,
Steam Deck, ...): a shared ROM library, pushed scripts/RetroArch configs that update like the
desktop app, and cross-device save sync that doesn't trust a device's own clock.

* **ROM library** - your own ROM dumps under `retro/roms/<system>/`, listed and served in chunks so a
  handheld can browse Homelab like a shelf and pull down only the game it's about to play.
* **Pushed files** - `retro/pushed/` (RetroArch configs, helper scripts, the client itself) updates
  file-by-file the same way `apps.DesktopBundle` does: hash the live folder, diff against what the
  device already has.
* **Save slots** - `retro/saves/<slot>/current.bin` + a small JSON record per slot. Newest-wins is
  decided by a server-assigned version counter that only ever increases, NOT by the device's wall
  clock - cheap handhelds like the R36H have no battery-backed RTC, so their clock is worthless for
  ordering and is kept only as a human-readable label. A losing push is never discarded: the caller
  (routes_retro.py) hands back the current version + bytes so a device can keep its own copy as a
  `.conflict` backup before overwriting. Each push also keeps the last few versions (`vN.bin`), so a
  bad overwrite is recoverable, not just conflict-flagged.
* **BIOS library** - `retro/bios/<system>/` - BIOS/firmware files a core needs, shared like the ROM
  library but hash-diffed like pushed files, so replacing one here updates every device automatically
  instead of each handheld needing its own correctly-named copy.
"""

from __future__ import annotations

import hashlib
import os
import stat
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import jsonfile

# One lock per (folder, file) being uploaded: a client that times out and retries while its first request is still
# writing would otherwise race it - the first renames `.part` and the second crashed on `.part` (HTTP 500).
_upload_locks: dict[str, threading.Lock] = {}
_upload_locks_guard = threading.Lock()


def _upload_lock(key: str) -> threading.Lock:
    with _upload_locks_guard:
        return _upload_locks.setdefault(key, threading.Lock())

PUSHED_EXT = {".py", ".sh", ".cfg", ".ini", ".json", ".txt", ".md", ".rmp", ".opt", ".glslp"}
CHUNK_MAX = 1024 * 1024
# ROM transfers are LAN/Tailscale-only (never the free tunnel - see secure.py _call_app), so there is
# no reason to keep them to the tunnel-sized 1 MB chunk: a bigger chunk cuts round trips a lot on a
# home network, where the actual limit is disk/wifi throughput, not the Cloudflare free tier.
ROM_CHUNK_MAX = 8 * 1024 * 1024
ROM_EXT = {
    ".zip", ".7z", ".chd", ".cue", ".bin", ".iso", ".gba", ".gb", ".gbc", ".nes", ".sfc", ".smc",
    ".n64", ".z64", ".nds", ".3ds", ".pce", ".sms", ".gg", ".md", ".32x", ".ws", ".wsc", ".a26", ".a78",
    # ".sh" isn't a rom format, but a Ports-style "game" at the top of its system folder IS that
    # launcher script (owner decision, 2026-11-08) - everything else unrecognised at that level
    # (.txt, .png, .xml, ...) still stays refused. It is stored as plain bytes only, never executed
    # here; `rom_delete`/`_rom_path` apply exactly the same traversal checks to it as any other rom.
    ".sh",
    # 2026-11-13 (phone app's Retro games screen): disk/tape/CD-sheet and handheld formats it didn't know, so they
    # can be uploaded and show up at the top of a system folder too.
    ".fds", ".lnx", ".a52", ".col", ".d64", ".t64", ".prg", ".crt", ".tap", ".pbp", ".m3u", ".rvz", ".gcm", ".wbfs",
    ".cso", ".vb", ".ngp", ".ngc", ".j64", ".lha", ".adf", ".p8", ".rom", ".dsk", ".mx1", ".mx2", ".sgx", ".gdi",
    ".cdi", ".wad", ".pk3", ".love", ".int", ".min", ".nsp", ".xci", ".vpk",
}
BIOS_EXT = {".bin", ".rom", ".img", ".pce", ".zip", ".bios"}
SAVE_KEEP_DAYS = 30  # every version this young is kept (owner idea 7, 2026-12-17)
SAVE_HISTORY_MAX = 200  # hard cap per slot
SAVE_HISTORY = 10  # 2026-12-17 (owner idea 5): at least the last 10 versions, however old


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


UPLOAD_CHUNK_MAX = 4 * 1024 * 1024


def _safe_rel(base: Path, rel: str) -> Path:
    """`rel` resolved under `base`, refusing anything that would escape it - does not require the
    target to exist, for uploads writing a brand new file. Rejects ".." / "." / empty segments,
    a bare drive letter (a folder-based game's nested file may contain almost any character, but
    never a literal "C:" - that would make `base / rel` jump to a different root entirely instead
    of staying under `base`, on the Windows deployment this agent actually runs on), and any
    result that `resolve()` doesn't keep inside `base`."""
    parts = rel.replace("\\", "/").split("/") if rel else []
    if not parts or any(part in ("", ".", "..") or ":" in part for part in parts):
        raise ValueError(rel)
    p = (base / rel).resolve()
    if base.resolve() not in p.parents:
        raise ValueError(rel)
    return p


class RetroLibrary:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.roms = self.root / "roms"
        self.pushed = self.root / "pushed"
        self.saves = self.root / "saves"
        self.bios = self.root / "bios"
        self.activity_path = self.root / "activity.json"
        for d in (self.roms, self.pushed, self.saves, self.bios):
            try:
                d.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass

    # ----------------------------------------------------------------------------- ROM library

    def list_roms(self) -> list[dict[str, Any]]:
        """[{system, name, size}] - no hashing every file on every list call (ROM libraries get
        large); the hash is only computed for the one file being downloaded.

        `name` may itself contain "/": a folder-based game (ports, ScummVM, ...) is a whole tree of
        files under its system folder, not one archive, so every file in it is listed by its path
        relative to that system folder - a direct child of system/ still has to look like a real
        ROM (ROM_EXT), which keeps stray junk (readmes, scraper metadata) out of the top level, but
        once you are inside a subfolder you are inside a game's own tree and every file in it counts,
        whatever its extension."""
        # 2026-12-18: the library is on C: (drvfs) where walking ~3k files takes 12+ s and the handhelds' 20 s
        # request timeout ran out. The list is kept for 2 min; an older one is answered at once and refreshed in the
        # background (adds/deletes through the agent drop it right away via `forget_rom_list`).
        import threading
        cache = getattr(self, "_rom_cache", None)
        now = time.time()
        if cache and now - cache[0] < 120:
            return cache[1]
        if cache:
            if not getattr(self, "_rom_refreshing", False):
                self._rom_refreshing = True

                def bg() -> None:
                    try:
                        self._rom_cache = (time.time(), self._list_roms_now())
                    finally:
                        self._rom_refreshing = False
                threading.Thread(target=bg, daemon=True).start()
            return cache[1]
        out = self._list_roms_now()
        self._rom_cache = (time.time(), out)
        return out

    def forget_rom_list(self) -> None:
        self._rom_cache = None

    def _list_roms_now(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.roms.is_dir():
            return out
        for dp, dns, fns in os.walk(self.roms):
            dns.sort()
            base = Path(dp)
            for fn in sorted(fns):
                f = base / fn
                rel = f.relative_to(self.roms).as_posix()
                if "/" not in rel or fn.endswith(".part"):
                    continue
                system, name = rel.split("/", 1)
                if "/" not in name and f.suffix.lower() not in ROM_EXT:
                    continue
                if any(part.startswith(".") and part != ".hidden" for part in name.split("/")[:-1]):
                    continue
                try:
                    st = f.lstat()
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                out.append({"system": system, "name": name, "size": st.st_size})
        return out

    def _rom_path(self, system: str, name: str, must_exist: bool = True) -> Path:
        try:
            p = _safe_rel(self.roms, f"{system}/{name}")
        except ValueError:
            raise FileNotFoundError(name) from None
        if must_exist and not p.is_file():
            raise FileNotFoundError(name)
        return p

    def rom_chunk(self, system: str, name: str, offset: int, length: int) -> bytes:
        p = self._rom_path(system, name)
        length = max(1, min(int(length), ROM_CHUNK_MAX))
        with p.open("rb") as fh:
            fh.seek(max(0, int(offset)))
            return fh.read(length)

    def free_bytes(self) -> int:
        """Free space on the drive the ROM library lives on, so a client can tell before a long LAN
        transfer whether the whole set (or a `--exclude psx`-style subset) actually fits."""
        import shutil
        return shutil.disk_usage(self.roms if self.roms.exists() else self.root).free

    def rom_sha256(self, system: str, name: str) -> str:
        p = self._rom_path(system, name)
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(block)
        return h.hexdigest()

    def rom_upload_chunk(self, system: str, name: str, offset: int, total: int, data: bytes) -> int:
        """One piece of a rom (or one file inside a folder-based game - a ports/ScummVM tree, see
        `list_roms`) a client is uploading, resumable: a dropped connection just continues from
        `have` on retry (a caller should get that `have` from `rom_upload_status`, never guess it -
        a wrong guess for the WRONG file of the same declared size would silently splice two
        different files together). Returns bytes received so far."""
        self._rom_cache = None   # the cached list (list_roms) is out of date now
        if "/" not in name and Path(name).suffix.lower() not in ROM_EXT:
            raise ValueError("not a recognised rom extension")
        part = _safe_rel(self.roms, f"{system}/{name}.part")
        final = part.with_suffix("")
        with _upload_lock(str(part)):
            if not part.exists() and final.is_file() and final.stat().st_size == int(total) \
                    and int(offset) + len(data) <= int(total):
                return int(total)  # a retried piece of a file that already finished - nothing to do
            part.parent.mkdir(parents=True, exist_ok=True)
            with part.open("r+b" if part.exists() else "wb") as fh:
                fh.seek(max(0, int(offset)))
                fh.write(data)
            have = part.stat().st_size
            if have >= int(total):
                part.replace(final)
            return have

    def rom_upload_status(self, system: str, name: str) -> int:
        """Size of this (system, name)'s in-progress `.part` file, 0 if there is none - what a
        client resumes an upload from. Never derived from the completed-files listing: two
        different files can share a size there, and resuming file B from file A's size would
        silently splice the two together instead of just wasting a re-upload."""
        try:
            part = _safe_rel(self.roms, f"{system}/{name}.part")
        except ValueError:
            return 0
        return part.stat().st_size if part.is_file() else 0

    def rom_delete(self, system: str, name: str) -> None:
        self._rom_cache = None   # the cached list (list_roms) is out of date now
        self._rom_path(system, name).unlink()

    # ----------------------------------------------------------------------------- pushed files

    def pushed_manifest(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        if not self.pushed.is_dir():
            return out
        for f in sorted(self.pushed.rglob("*")):
            rel = f.relative_to(self.pushed).as_posix()
            # the quick panel (a program with fonts and plugins) travels as one archive
            if f.is_symlink() or not f.is_file() or (
                    f.suffix.lower() not in PUSHED_EXT and rel != "quickpanel.tgz") or any(
                    part.startswith(".") or part == "__pycache__" for part in rel.split("/")):
                continue
            data = f.read_bytes()
            out[rel] = {"sha256": _sha(data), "size": len(data)}
        return out

    def pushed_read(self, rel: str) -> bytes:
        if rel not in self.pushed_manifest():
            raise FileNotFoundError(rel)
        return (self.pushed / rel).read_bytes()

    # ----------------------------------------------------------------------------- BIOS library

    def bios_manifest(self) -> dict[str, dict[str, Any]]:
        """{"system/file": {sha256, size}} - hash-diffed like pushed files (replace a BIOS here and
        every device picks up the change), served in chunks like ROMs (some run several MB)."""
        out: dict[str, dict[str, Any]] = {}
        if not self.bios.is_dir():
            return out
        for f in sorted(self.bios.rglob("*")):
            rel = f.relative_to(self.bios).as_posix()
            if f.is_symlink() or not f.is_file() or f.suffix.lower() not in BIOS_EXT or "/" not in rel:
                continue
            data = f.read_bytes()
            out[rel] = {"sha256": _sha(data), "size": len(data)}
        return out

    def bios_chunk(self, rel: str, offset: int, length: int) -> bytes:
        if rel not in self.bios_manifest():
            raise FileNotFoundError(rel)
        length = max(1, min(int(length), CHUNK_MAX))
        with (self.bios / rel).open("rb") as fh:
            fh.seek(max(0, int(offset)))
            return fh.read(length)

    def bios_upload_chunk(self, rel: str, offset: int, total: int, data: bytes) -> int:
        if Path(rel).suffix.lower() not in BIOS_EXT or "/" not in rel:
            raise ValueError("bad bios path (expected system/filename)")
        part = _safe_rel(self.bios, rel + ".part")
        final = part.with_suffix("")
        with _upload_lock(str(part)):
            if not part.exists() and final.is_file() and final.stat().st_size == int(total) \
                    and int(offset) + len(data) <= int(total):
                return int(total)  # retried piece of a finished file
            part.parent.mkdir(parents=True, exist_ok=True)
            with part.open("r+b" if part.exists() else "wb") as fh:
                fh.seek(max(0, int(offset)))
                fh.write(data)
            have = part.stat().st_size
            if have >= int(total):
                part.replace(final)
            return have

    def bios_delete(self, rel: str) -> None:
        if rel not in self.bios_manifest():
            raise FileNotFoundError(rel)
        (self.bios / rel).unlink()

    # ----------------------------------------------------------------------------- save slots

    def _slot_dir(self, slot: str) -> Path:
        """A slot id may nest one level (e.g. "snes/chrono_trigger") for readability; ".." or an
        escape out of saves/ is rejected."""
        if not slot or any(part in ("", "..") for part in slot.split("/")):
            raise FileNotFoundError(slot)
        d = (self.saves / slot).resolve()
        if self.saves.resolve() not in d.parents:
            raise FileNotFoundError(slot)
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _slot_meta(self, slot: str) -> dict[str, Any]:
        return jsonfile.load(self._slot_dir(slot) / "meta.json", {}) or {}

    def save_manifest(self) -> dict[str, dict[str, Any]]:
        """Every slot's {version, updated_ts, updated_by, size, sha256} - a device diffs this
        against what it last pulled to find out what changed, without downloading every save."""
        out: dict[str, dict[str, Any]] = {}
        if not self.saves.is_dir():
            return out
        for f in sorted(self.saves.rglob("meta.json")):
            slot = f.parent.relative_to(self.saves).as_posix()
            meta = jsonfile.load(f, None)
            if meta:
                out[slot] = meta
        return out

    def save_latest(self) -> dict[str, Any]:
        """The single most recently-updated save slot, for a "last played" tile - a cheap proxy for
        what's being played right now: whichever device last synced a save is, almost always, the
        one someone was just holding."""
        manifest = self.save_manifest()
        if not manifest:
            return {}
        slot, meta = max(manifest.items(), key=lambda kv: kv[1].get("updated_ts", 0))
        return {"slot": slot, **meta}

    def save_get(self, slot: str) -> tuple[bytes, dict[str, Any]]:
        d = self._slot_dir(slot)
        blob_path = d / "current.bin"
        if not blob_path.is_file():
            raise FileNotFoundError(slot)
        return blob_path.read_bytes(), self._slot_meta(slot)

    def save_put(self, slot: str, data: bytes, device_id: str, device_label: str = "") -> dict[str, Any]:
        """Always accepted - the version counter only ever goes up. The caller is responsible for
        telling the pushing device the resulting version so it can detect it raced another device
        (its own next pull will see a version it didn't expect and can offer a conflict backup).
        The outgoing `current.bin` is kept as `v<N>.bin` (last SAVE_HISTORY versions), so a bad
        overwrite can be restored even when it was never flagged as a conflict."""
        d = self._slot_dir(slot)
        meta = self._slot_meta(slot)
        old_version = int(meta.get("version", 0))
        current = d / "current.bin"
        if old_version and current.is_file():
            current.replace(d / f"v{old_version}.bin")
            # 2026-12-17 (owner idea 7 "save safety net"): keep every version from the last SAVE_KEEP_DAYS days, never
            # fewer than SAVE_HISTORY, never more than SAVE_HISTORY_MAX (a game autosaving every minute stays bounded)
            olds = sorted((int(f.stem[1:]) for f in d.glob("v*.bin") if f.stem[1:].isdigit()), reverse=True)
            cutoff = time.time() - SAVE_KEEP_DAYS * 86400
            for i, v in enumerate(olds):
                f = d / f"v{v}.bin"
                if i >= SAVE_HISTORY_MAX or (i >= SAVE_HISTORY and f.stat().st_mtime < cutoff):
                    f.unlink(missing_ok=True)
        version = old_version + 1
        meta = {"version": version, "updated_ts": int(time.time()), "updated_by": device_id,
                "updated_by_label": device_label[:60], "size": len(data), "sha256": _sha(data)}
        current.write_bytes(data)
        jsonfile.save(d / "meta.json", meta, indent=1, private=False)
        if slot.startswith("shots/"):
            self._shot_to_photos(slot, data, device_label or device_id)
        self._record_activity()
        return meta

    # 2026-12-18 (owner pick N10: "handheld screenshots into Immich automatically, and to the safe folder if it
    # exists"): ~/SafeBox is copied to a second drive within seconds, and Immich reads its photo folder as an
    # external library - so a screenshot written under it is both kept safe and shows up in Immich (scanned below).
    SHOTS_DIR = next(iter(sorted((Path.home() / "SafeBox").glob("*Phone"))), Path.home() / "SafeBox" / "Phone") / "Handheld screenshots"

    def _shot_to_photos(self, slot: str, data: bytes, device: str) -> None:
        try:
            if not self.SHOTS_DIR.parent.is_dir() or not data.startswith((b"\x89PNG", b"\xff\xd8\xff")):
                return
            name = slot.rsplit("/", 1)[-1]
            safe_dev = "".join(ch for ch in device if ch.isalnum() or ch in " -_")[:40].strip() or "handheld"
            dest = self.SHOTS_DIR / safe_dev / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists() and dest.stat().st_size == len(data):
                return
            tmp = dest.with_name(dest.name + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(dest)
            self._immich_scan_soon()
        except OSError:
            pass

    def _immich_scan_soon(self) -> None:
        """Ask Immich to rescan its external libraries (at most once every 10 minutes)."""
        if time.time() - getattr(self, "_last_immich_scan", 0) < 600:
            return
        self._last_immich_scan = time.time()

        def run() -> None:
            import json as _json
            import urllib.request
            try:
                from smart import integrations
                c = integrations.get("immich") or {}
                if not c.get("url") or not c.get("api_key"):
                    return
                base, h = c["url"].rstrip("/"), {"x-api-key": c["api_key"], "Accept": "application/json"}
                with urllib.request.urlopen(urllib.request.Request(base + "/api/libraries", headers=h), timeout=20) as r:
                    libs = _json.loads(r.read() or b"[]")
                for lib in libs:
                    if any("SafeBox" in str(p) for p in lib.get("importPaths") or []):
                        urllib.request.urlopen(urllib.request.Request(base + f"/api/libraries/{lib['id']}/scan",
                                                                      data=b"{}", method="POST",
                                                                      headers={**h, "Content-Type": "application/json"}),
                                               timeout=20).close()
            except Exception:  # noqa: BLE001 - Immich down: the screenshot is saved anyway, the next scan finds it
                pass
        threading.Thread(target=run, daemon=True).start()

    def _record_activity(self) -> None:
        """One tally per UTC calendar day a save was pushed - the data behind the play-day heatmap
        (D) and the weekly digest (M). A save push is the cheapest reliable "a game was played"
        signal already flowing through this module; it needs no new client behaviour."""
        day = datetime.now(timezone.utc).date().isoformat()
        activity = jsonfile.load(self.activity_path, {}) or {}
        activity[day] = int(activity.get(day, 0)) + 1
        jsonfile.save(self.activity_path, activity, indent=None, private=False)

    def activity(self, days: int = 371) -> dict[str, int]:
        """{"YYYY-MM-DD": count} for the last `days` days (371 ≈ 53 weeks, enough for a full
        GitHub-style year grid starting on a Sunday)."""
        activity = jsonfile.load(self.activity_path, {}) or {}
        cutoff = (datetime.now(timezone.utc).date() - timedelta(days=days)).isoformat()
        return {day: n for day, n in activity.items() if day >= cutoff}

    def save_history(self, slot: str) -> list[int]:
        """Version numbers still recoverable for this slot (current not included), newest first."""
        d = self._slot_dir(slot)
        return sorted((int(f.stem[1:]) for f in d.glob("v*.bin") if f.stem[1:].isdigit()), reverse=True)

    def save_get_version(self, slot: str, version: int) -> bytes:
        f = self._slot_dir(slot) / f"v{int(version)}.bin"
        if not f.is_file():
            raise FileNotFoundError(f"{slot} v{version}")
        return f.read_bytes()
