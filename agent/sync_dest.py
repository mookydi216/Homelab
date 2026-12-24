"""Where an account's files - including its auto-synced photos - live on the PC: which drive and folder.

By default every account's cloud is `<cloud_root>/<account>`.  A manager can point one account at any folder on any drive; the cloud
store then uses that folder as the account's root, so the gallery, quota, trash, shares and albums all keep working unchanged.
Existing files are KEPT where they are unless the manager asks to move them (a background job with progress).

This module is plain logic + files (no FastAPI): drive listing, folder browsing, path validation, the saved choice, and the mover.
Safety rules (checked on every change): the path must be absolute, normalised, with no `..` and no UNC share; it must not be a drive
root, a system folder (Windows, Program Files, ProgramData; /, /etc, /usr ... on Linux) or inside / around the agent's own data;
it must exist or be creatable, be writable, and leave `min_free` bytes (plus what a move needs) on its drive."""

from __future__ import annotations

import filecmp
import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import jsonfile
import textfmt

# How new phone uploads are filed (the phone applies it; see SyncSources in the app).  Every layout keeps the phone's name in the path,
# so two phones with the same IMG_0001.jpg never overwrite each other.
LAYOUTS = {
    "device": "Phone/<device>/<folder as on the phone>/<file>      (the original layout)",
    "device-year": "Phone/<device>/<year>/<file>",
    "device-year-month": "Phone/<device>/<year>/<month>/<file>",
}
DEFAULT_LAYOUT = "device"
MIN_FREE = 5 * 2**30                       # never leave a drive with less than 5 GB free
MAX_BROWSE = 500
RESERVED_WIN = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
POSIX_SYSTEM = {"bin", "boot", "dev", "etc", "lib", "lib32", "lib64", "proc", "run", "sbin", "sys", "usr", "var", "snap", "root"}
POSIX_FS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs", "zfs", "ntfs", "ntfs3", "fuseblk", "exfat", "vfat", "nfs", "nfs4", "cifs", "smb3", "apfs", "hfs"}


class DestError(ValueError):
    pass


def _win() -> bool:
    return os.name == "nt"


# ------------------------------------------------------------------------------------------------------ volumes
def list_volumes() -> list[dict[str, Any]]:
    """Drives / mounted volumes with free space: [{id, label, kind, total, free}] (id = what to browse: `D:\\` or `/mnt/data`)."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    try:
        import psutil
        parts = psutil.disk_partitions(all=False)
    except Exception:  # noqa: BLE001
        parts = []
    if parts:
        for p in parts:
            opts = (p.opts or "").lower()
            if "cdrom" in opts or (p.fstype or "") == "" and _win():
                continue
            if not _win() and (p.fstype not in POSIX_FS or p.mountpoint.split("/")[1:2] and p.mountpoint.split("/")[1] in ("snap", "boot", "proc", "sys", "dev", "run")):
                continue
            try:
                u = shutil.disk_usage(p.mountpoint)
            except OSError:
                continue
            if p.mountpoint in seen:
                continue
            seen.add(p.mountpoint)
            kind = "removable" if "removable" in opts else "network" if (p.fstype or "").lower() in ("nfs", "nfs4", "cifs", "smb3") else "fixed"
            out.append({"id": p.mountpoint, "label": p.device if not _win() else p.mountpoint.rstrip("\\"), "kind": kind, "total": u.total, "free": u.free})
    elif _win():  # psutil missing: probe the drive letters
        for c in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            root = f"{c}:\\"
            if os.path.isdir(root):
                try:
                    u = shutil.disk_usage(root)
                except OSError:
                    continue
                out.append({"id": root, "label": f"{c}:", "kind": "fixed", "total": u.total, "free": u.free})
    else:
        u = shutil.disk_usage("/")
        out.append({"id": "/", "label": "/", "kind": "fixed", "total": u.total, "free": u.free})
    return sorted(out, key=lambda v: v["id"].lower())


def volume_of(path: Path, volumes: list[dict[str, Any]]) -> dict[str, Any] | None:
    best = None
    for v in volumes:
        if _under(path, Path(v["id"])) and (best is None or len(v["id"]) > len(best["id"])):
            best = v
    return best


# ------------------------------------------------------------------------------------------------------ paths
def _bad_name(name: str) -> str:
    if not name or name in (".", ".."):
        return "empty or relative folder name"
    if any(c in name for c in '<>:"/\\|?*') or any(ord(c) < 32 for c in name):
        return f"'{name}' has a character that is not allowed in folder names"
    if name != name.rstrip(" .") or name.split(".")[0].lower() in RESERVED_WIN:
        return f"'{name}' is not a usable folder name"
    return ""


def normalize(raw: str) -> Path:
    """An absolute, normalised path - or DestError.  Rejects `..`, NUL, relative paths, UNC shares and Windows device/stream tricks."""
    s = str(raw or "").strip()
    if not s or "\x00" in s:
        raise DestError("no folder given")
    if s.startswith(("\\\\", "//")):
        raise DestError("network shares must be mapped to a drive letter first")
    parts = s.replace("\\", "/").split("/")
    if ".." in parts:
        raise DestError("'..' is not allowed in a path")
    p = Path(s)
    if not p.is_absolute() or (_win() and not p.drive):
        raise DestError("the folder must be a full path, e.g. D:\\Photos or /mnt/data/photos")
    for comp in p.parts[1:] if p.parts else []:
        why = _bad_name(comp) if _win() else ("a folder name cannot contain NUL" if "\x00" in comp else "")
        if why:
            raise DestError(why)
    return Path(os.path.normpath(str(p)))


def _under(child: Path, parent: Path) -> bool:
    c, p = os.path.normcase(str(child)), os.path.normcase(str(parent)).rstrip("\\/")
    return c == p or c.startswith(p + os.sep)


def system_dirs() -> list[Path]:
    if _win():
        env = os.environ
        return [Path(v) for v in (env.get("SystemRoot"), env.get("ProgramFiles"), env.get("ProgramFiles(x86)"), env.get("ProgramData"),
                                  (env.get("SystemDrive", "C:") + "\\$Recycle.Bin"), (env.get("SystemDrive", "C:") + "\\System Volume Information")) if v]
    return [Path("/") / n for n in sorted(POSIX_SYSTEM)]


def is_system(p: Path) -> bool:
    if len(p.parts) <= 1:
        return True                                          # a drive root / "/"
    return any(_under(p, s) for s in system_dirs())


# ------------------------------------------------------------------------------------------------------ validation
def validate(raw: str, *, protected: list[Path] | None = None, min_free: int = MIN_FREE, need: int = 0,
             volumes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Everything the app shows before the manager confirms.  Never creates anything (a probe file is written and removed in an existing folder)."""
    res: dict[str, Any] = {"ok": False, "path": "", "errors": [], "warnings": [], "exists": False, "creatable": False, "writable": False, "free": 0, "total": 0, "volume": ""}
    try:
        p = normalize(raw)
    except DestError as e:
        res["errors"].append(str(e))
        return res
    res["path"] = str(p)
    if len(p.parts) <= 1:
        res["errors"].append("choose a folder on the drive, not the drive itself")
    elif is_system(p) or is_system(p.resolve()):   # a link can lead into one
        res["errors"].append("that is a system folder")
    for prot in protected or []:
        if any(_under(a, b) or _under(b, a) for a, b in ((p, prot), (p.resolve(), prot.resolve()))):
            res["errors"].append(f"that overlaps the agent's own data folder ({prot})")
    vols = volumes if volumes is not None else list_volumes()
    v = volume_of(p, vols)
    if v is None:
        res["errors"].append("that drive is not available")
    else:
        res["volume"] = v["id"]
    probe = p
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if p.exists():
        res["exists"] = True
        if not p.is_dir():
            res["errors"].append("that is a file, not a folder")
    elif probe.is_dir():
        res["creatable"] = True
    else:
        res["errors"].append("no existing parent folder to create it in")
    if not res["errors"]:
        try:
            tmp = probe / f".homelab-write-test-{uuid.uuid4().hex[:8]}"
            tmp.write_bytes(b"x")
            tmp.unlink()
            res["writable"] = True
        except OSError:
            res["errors"].append("the agent cannot write there (permissions or read-only drive)")
    if probe.is_dir():
        try:
            u = shutil.disk_usage(probe)
            res["free"], res["total"] = u.free, u.total
            if u.free - need < min_free:
                res["errors"].append(f"not enough free space: {u.free // 2**30} GB free, {need // 2**30} GB to move, {min_free // 2**30} GB must stay free")
            elif u.free < 3 * min_free:
                res["warnings"].append(f"only {u.free // 2**30} GB free on that drive")
        except OSError:
            res["errors"].append("cannot read the free space of that drive")
    if v is not None and v.get("kind") == "removable":
        res["warnings"].append("this is a removable drive: sync pauses while it is unplugged")
    if v is not None and v.get("kind") == "network":
        res["warnings"].append("this is a network drive: slower, and sync fails while the network is down")
    res["ok"] = not res["errors"]
    return res


# ------------------------------------------------------------------------------------------------------ browsing
def browse(raw: str, volumes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Sub-folders of `raw` (a volume id or any folder inside a volume).  Folder names only - no files, no system folders, no hidden ones."""
    vols = volumes if volumes is not None else list_volumes()
    p = normalize(raw)
    v = volume_of(p, vols)
    if v is None:
        raise DestError("that drive is not available")
    if len(p.parts) > 1 and is_system(p):
        raise DestError("system folders are not listed")
    if not p.is_dir():
        raise DestError("not a folder")
    dirs = []
    try:
        for e in os.scandir(p):
            if len(dirs) >= MAX_BROWSE:
                break
            name = e.name
            if name.startswith(".") or name.startswith("$") or name.lower() in ("system volume information", "recycler", "lost+found"):
                continue
            try:
                if not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if is_system(Path(os.path.normpath(os.path.join(str(p), name)))):
                continue
            dirs.append(name)
    except PermissionError:
        raise DestError("no permission to list that folder") from None
    parent = "" if len(p.parts) <= 1 else str(p.parent)
    u = shutil.disk_usage(p)
    return {"path": str(p), "parent": parent, "volume": v["id"], "dirs": sorted(dirs, key=str.lower), "free": u.free, "total": u.total,
            "truncated": len(dirs) >= MAX_BROWSE}


def make_folder(parent: str, name: str, volumes: list[dict[str, Any]] | None = None) -> str:
    why = _bad_name(name.strip())
    if why:
        raise DestError(why)
    p = normalize(parent)
    if volume_of(p, volumes if volumes is not None else list_volumes()) is None:
        raise DestError("that drive is not available")
    if len(p.parts) > 1 and is_system(p):
        raise DestError("not inside a system folder")
    if not p.is_dir():
        raise DestError("the parent folder does not exist")
    new = p / name.strip()
    try:
        new.mkdir(exist_ok=True)
    except OSError as e:
        raise DestError(f"cannot create the folder: {e.strerror or e}") from None
    return str(new)


# ------------------------------------------------------------------------------------------------------ the saved choice
class DestStore:
    """`sync-dest.json`: {"profiles": {account: {"root": "<abs path>", "layout": "device", "since": epoch}}, "layouts": {account: layout}}"""

    def __init__(self, path: str | os.PathLike[str], default_root: str | os.PathLike[str]) -> None:
        self.path, self.default_root = Path(path), Path(default_root)
        self.data: dict[str, Any] = jsonfile.load(self.path, {"profiles": {}})
        self.data.setdefault("profiles", {})
        self._lock = threading.Lock()

    def _save(self) -> None:
        jsonfile.save(self.path, self.data, indent=1)

    def get(self, profile: str) -> dict[str, Any]:
        c = self.data["profiles"].get(profile) or {}
        return {"root": c.get("root", ""), "layout": c.get("layout", DEFAULT_LAYOUT), "custom": bool(c.get("root")), "since": c.get("since", 0)}

    def root_for(self, profile: str) -> Path | None:
        r = (self.data["profiles"].get(profile) or {}).get("root")
        return Path(r) if r else None

    def effective_root(self, profile: str) -> Path:
        return self.root_for(profile) or self.default_root / profile

    def set(self, profile: str, root: str | None = None, layout: str | None = None) -> dict[str, Any]:
        if layout is not None and layout not in LAYOUTS:
            raise DestError("unknown layout")
        with self._lock:
            c = dict(self.data["profiles"].get(profile) or {})
            if root is not None:
                if root:
                    c["root"] = root
                else:
                    c.pop("root", None)
                c["since"] = int(time.time())
            if layout is not None:
                c["layout"] = layout
            if c.get("root") or c.get("layout", DEFAULT_LAYOUT) != DEFAULT_LAYOUT:
                self.data["profiles"][profile] = c
            else:
                self.data["profiles"].pop(profile, None)
            self._save()
        return self.get(profile)

    def forget(self, profile: str) -> None:
        with self._lock:
            if self.data["profiles"].pop(profile, None) is not None:
                self._save()

    def all_roots(self) -> dict[str, Path]:
        return {k: Path(v["root"]) for k, v in self.data["profiles"].items() if v.get("root")}


# ------------------------------------------------------------------------------------------------------ status helpers
def _size_text(n: int | float) -> str:
    """Drive sizes use the one shared formatter (textfmt.bytes_text)."""
    return textfmt.bytes_text(n)


def layout_label(key: str) -> str:
    """A short friendly name for a photo-filing layout choice."""
    return {"device": "By device", "device-year": "By device, then year",
            "device-year-month": "By device, then year and month"}.get(str(key), str(key or "unknown"))


def layout_choices() -> list[dict[str, str]]:
    """The layout options for a settings picker, in a stable order."""
    return [{"id": k, "text": LAYOUTS[k].split("(")[0].strip()} for k in ("device", "device-year", "device-year-month")]


def volume_line(v: dict[str, Any]) -> str:
    """One line for a drive in the destination picker: label, kind and free space."""
    return f"{v.get('label') or v.get('id', '?')} ({v.get('kind', 'fixed')}) - {_size_text(v.get('free', 0))} free of {_size_text(v.get('total', 0))}"


def dest_line(dest: dict[str, Any] | None) -> str:
    """One line for an account's saved sync destination, for a settings row."""
    d = dest or {}
    root = d.get("root") or "default folder"
    return f"{root} ({layout_label(d.get('layout', DEFAULT_LAYOUT))})" + ("" if d.get("custom") else " - default")


def move_line(result: dict[str, int] | None) -> str:
    """One-line result of move_tree() for a progress notification."""
    r = result or {}
    bits = [f"{r.get('moved', 0)} moved", f"{r.get('skipped', 0)} already there"]
    if r.get("failed"):
        bits.append(f"{r['failed']} failed")
    return " · ".join(bits)


# ------------------------------------------------------------------------------------------------------ moving existing files
def tree_size(root: Path) -> tuple[int, int]:
    files = size = 0
    if root.is_dir():
        for dp, _dn, fn in os.walk(root):
            for f in fn:
                try:
                    size += os.stat(os.path.join(dp, f)).st_size
                    files += 1
                except OSError:
                    pass
    return files, size


def move_tree(src: Path, dst: Path, progress: Callable[[int, int, str], None] | None = None, cancelled: Callable[[], bool] = lambda: False) -> dict[str, int]:
    """Move every file from `src` to `dst` (copy -> verify size -> delete the original).  The same file already at the target
    counts as moved; a different one is kept under a new name.  Safe to repeat and to stop: nothing is deleted before its copy is verified."""
    if _under(dst, src) or _under(src, dst):
        raise DestError("the old and new folders overlap")
    total_files, total_bytes = tree_size(src)
    done_files = done_bytes = skipped = renamed = 0
    for dp, dn, fn in os.walk(src):
        for d in dn:
            if not os.path.islink(os.path.join(dp, d)):   # empty folders come along too
                try:
                    (dst / Path(dp, d).relative_to(src)).mkdir(parents=True, exist_ok=True)
                except OSError:
                    pass
        for name in fn:
            if cancelled():
                return {"moved": done_files, "bytes": done_bytes, "renamed": renamed, "skipped": skipped, "cancelled": 1}
            f = Path(dp) / name
            rel = f.relative_to(src)
            target = dst / rel
            try:
                size = f.stat().st_size
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() and target.stat().st_size == size and filecmp.cmp(f, target, shallow=False):
                    f.unlink()
                else:
                    if target.exists():
                        stem, suf, n = target.stem, target.suffix, 1
                        while target.exists():
                            target = target.with_name(f"{stem} ({n}){suf}")
                            n += 1
                        renamed += 1
                    part = target.with_name(target.name + ".part")
                    shutil.copy2(f, part)
                    if part.stat().st_size != size:
                        part.unlink(missing_ok=True)
                        raise OSError("size mismatch after copy")
                    with open(part, "rb+") as fh:   # the original goes next: the copy must be on the disk, not in memory
                        os.fsync(fh.fileno())
                    os.replace(part, target)
                    f.unlink()
                done_files += 1
                done_bytes += size
            except OSError:
                skipped += 1
            if progress:
                progress(done_files, total_files, str(rel))
    for dp, _dn, _fn in os.walk(src, topdown=False):         # tidy up folders that are now empty (never the root itself)
        if Path(dp) != src:
            try:
                os.rmdir(dp)
            except OSError:
                pass
    return {"moved": done_files, "bytes": done_bytes, "renamed": renamed, "skipped": skipped, "cancelled": 0}


class Jobs:
    """Background moves with progress.  One job per account at a time."""

    MAX_FINISHED = 20

    def __init__(self, path: Path | None = None) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}
        self._flags: dict[str, bool] = {}
        self._lock = threading.Lock()
        # Review API-BUG-01: jobs are kept on disk, so after an agent restart the phone gets the real end state
        # ("done", or "interrupted" for a move the restart cut short) instead of a 404.
        self.path = path
        if path is not None:
            try:
                raw = json.loads(path.read_text())
            except (OSError, ValueError):
                raw = {}
            for jid, j in (raw.items() if isinstance(raw, dict) else []):
                if isinstance(j, dict):
                    if j.get("state") == "running":
                        j["state"], j["error"] = "interrupted", "the agent restarted during the move; start it again to finish"
                    self.jobs[str(jid)] = j

    def _save(self) -> None:
        with self._lock:
            done = sorted((j for j in self.jobs.values() if j["state"] != "running"), key=lambda j: j.get("t", 0))
            for old in done[:-self.MAX_FINISHED]:
                self.jobs.pop(old["id"], None)
                self._flags.pop(old["id"], None)
            snap = json.dumps(self.jobs)
        if self.path is None:
            return
        try:
            jsonfile.write(self.path, snap)
        except OSError:
            pass

    def start(self, profile: str, src: Path, dst: Path, on_done: Callable[[], None]) -> str:
        with self._lock:
            if any(j["profile"] == profile and j["state"] == "running" for j in self.jobs.values()):
                raise DestError("a move is already running for this account")
            jid = uuid.uuid4().hex[:10]
            files, size = tree_size(src)
            self.jobs[jid] = {"id": jid, "profile": profile, "state": "running", "files": files, "bytes": size, "done": 0, "current": "", "result": None, "error": "", "t": time.time()}
            self._flags[jid] = False

        def work() -> None:
            job = self.jobs[jid]
            try:
                def prog(done: int, total: int, cur: str) -> None:
                    job["done"], job["current"] = done, cur
                res = move_tree(src, dst, prog, lambda: self._flags.get(jid, False))
                if not res["cancelled"] and tree_size(src)[0]:   # one sweep for files that arrived meanwhile
                    more = move_tree(src, dst, prog, lambda: self._flags.get(jid, False))
                    for k in ("moved", "bytes", "renamed", "skipped"):
                        res[k] = res.get(k, 0) + more.get(k, 0)
                    res["cancelled"] = more["cancelled"]
                if res["cancelled"]:
                    job["state"], job["result"] = "cancelled", res
                else:
                    on_done()
                    job["state"], job["result"] = "done", res
            except Exception as e:  # noqa: BLE001
                job["state"], job["error"] = "failed", str(e)[:200]
            finally:
                self._save()

        self._save()
        threading.Thread(target=work, daemon=True, name=f"sync-dest-move-{jid}").start()
        return jid

    def running(self, profile: str) -> bool:
        return any(j["profile"] == profile and j["state"] == "running" for j in list(self.jobs.values()))

    def get(self, jid: str) -> dict[str, Any] | None:
        return self.jobs.get(jid)

    def cancel(self, jid: str) -> bool:
        if jid in self.jobs and self.jobs[jid]["state"] == "running":
            self._flags[jid] = True
            return True
        return False


def layout_path(layout: str, device: str, folder_and_name: str, name: str, year: int, month: int, where: str = "") -> str:
    """The remote path of one phone media file for a layout - the reference the Android app mirrors (SyncSources.remotePath)."""
    shot = "Screenshots/" if "screenshot" in folder_and_name.lower() else ""   # the phone's folder is dropped by these layouts: keep that it was a screenshot
    if layout == "device-year":
        return f"Phone/{device}/{where}{shot}{year:04d}/{name}"
    if layout == "device-year-month":
        return f"Phone/{device}/{where}{shot}{year:04d}/{month:02d}/{name}"
    return f"Phone/{device}/{where}{folder_and_name}"
