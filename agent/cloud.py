"""Per-profile cloud storage (Pillar 3) — the Nextcloud-like core, server side.

Each profile gets its own directory tree under the cloud root. Files are quota-enforced on write,
paths are sandboxed to the profile's own folder (no traversal), deletes go to a per-profile trash so
a copy is KEPT and can be restored, and whole folders transfer **compressed** (a zip the client sends
or receives and expands). No external dependencies — stdlib `zipfile`/`shutil`/`pathlib`.

This module never deletes outside the trash on a normal delete, never follows paths out of the profile
root, and does only filesystem work — so it is fully unit-testable with temp dirs.
"""

from __future__ import annotations

import io
import os
import shutil
import stat
import time
import zipfile
from pathlib import Path
from typing import Any

import jsonfile
import textfmt

TRASH = ".trash"


class CloudError(Exception):
    pass


class QuotaExceeded(CloudError):
    pass


class PathUnsafe(CloudError):
    pass


def _tree_bytes(top: Path) -> int:
    """Bytes of all files below `top`. One pass over the folder entries: a stat per file, none per folder."""
    total, todo = 0, [os.fspath(top)]
    while todo:
        try:
            with os.scandir(todo.pop()) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            todo.append(e.path)
                        elif e.is_file():
                            total += e.stat().st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def _free_name(p: Path) -> Path:
    """`p`, or "name (2).ext" when something is already there."""
    out, n = p, 2
    while os.path.lexists(out):
        out, n = p.with_name(f"{p.stem} ({n}){p.suffix}"), n + 1
    return out


def _replace(f: Path, data: bytes) -> None:
    """Write `f`; what it held before goes to "Older versions"."""
    if f.is_file():
        import file_versions     # here, not on top: it reads config.toml when it loads
        file_versions.keep(f, file_versions.SCAN_MAX)
    jsonfile.write_bytes(f, data)


class CloudStore:
    def __init__(self, root: str, root_for: Any = None) -> None:  # noqa: ANN401
        self.root = Path(root)
        self.root_for = root_for  # optional: account -> its own folder (a chosen drive/folder, see sync_dest.py) or None for the default

    # ------------------------------------------------------------------ paths
    def profile_root(self, profile: str) -> Path:
        if not profile or "/" in profile or "\\" in profile or profile in (".", ".."):
            raise PathUnsafe("bad profile name")
        custom = self.root_for(profile) if self.root_for else None
        return Path(custom) if custom else self.root / profile

    def _resolve(self, profile: str, rel: str, *, allow_trash: bool = False) -> Path:
        base = self.profile_root(profile).resolve()
        target = (base / rel.lstrip("/\\")).resolve()
        # Must stay inside the profile root, and never touch the trash via a normal path.
        if target != base and base not in target.parents:
            raise PathUnsafe("path escapes the profile folder")
        if not allow_trash and (target == base / TRASH or (base / TRASH) in target.parents):
            raise PathUnsafe("the trash is managed automatically")
        return target

    def abspath(self, profile: str, rel: str) -> str:
        """The on-disk path of a profile-relative path (sandbox-checked). For scanners etc."""
        return str(self._resolve(profile, rel))

    # ------------------------------------------------------------------ usage / quota
    USED_TTL = 60.0   # review C12 (2026-11-24): the full walk is remembered a minute; this class's writes clear it

    def used_bytes(self, profile: str) -> int:
        cache: dict[str, tuple[float, int]] = self.__dict__.setdefault("_used", {})
        hit = cache.get(profile)
        if hit is not None and time.time() - hit[0] < self.USED_TTL:
            return hit[1]
        total = _tree_bytes(self.profile_root(profile))   # the trash counts too: it holds real data
        cache[profile] = (time.time(), total)
        return total

    def forget_used(self, profile: str) -> None:
        """Something wrote into this profile's cloud folder: count it again next time."""
        self.__dict__.setdefault("_used", {}).pop(profile, None)

    def _check_quota(self, profile: str, adding: int, quota: int, replacing: int = 0) -> None:
        if quota and quota > 0 and self.used_bytes(profile) - replacing + adding > quota:
            raise QuotaExceeded("over the cloud quota for this profile")

    # ------------------------------------------------------------------ listing / read
    def list(self, profile: str, rel: str = "") -> list[dict[str, Any]]:
        d = self._resolve(profile, rel)
        if not d.exists():
            return []
        if not d.is_dir():
            raise CloudError("not a folder")
        at_top = d == self.profile_root(profile).resolve()
        out = []
        with os.scandir(d) as it:
            for e in it:
                if at_top and e.name == TRASH:
                    continue
                try:
                    st = e.stat()
                except OSError:      # a link to nowhere, or deleted this very moment
                    continue
                folder = stat.S_ISDIR(st.st_mode)
                out.append({"name": e.name, "dir": folder, "size": 0 if folder else st.st_size, "mtime": int(st.st_mtime)})
        return sorted(out, key=lambda r: (not r["dir"], r["name"].lower()))

    def read(self, profile: str, rel: str) -> bytes:
        f = self._resolve(profile, rel)
        if not f.is_file():
            raise CloudError("no such file")
        return f.read_bytes()

    # ------------------------------------------------------------------ write / mkdir / move
    def write(self, profile: str, rel: str, data: bytes, quota: int = 0) -> dict[str, Any]:
        f = self._resolve(profile, rel)
        if f.is_dir():
            raise CloudError("a folder has that name")
        replacing = f.stat().st_size if f.is_file() else 0
        self._check_quota(profile, len(data), quota, replacing)
        f.parent.mkdir(parents=True, exist_ok=True)
        _replace(f, data)
        return {"name": f.name, "size": len(data)}

    def mkdir(self, profile: str, rel: str) -> None:
        self._resolve(profile, rel).mkdir(parents=True, exist_ok=True)

    def move(self, profile: str, src: str, dst: str) -> None:
        s = self._resolve(profile, src)
        d = self._resolve(profile, dst)
        if not s.exists():
            raise CloudError("no such file")
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(s), str(d))

    # ------------------------------------------------------------------ delete (keep a copy) / restore
    def delete(self, profile: str, rel: str) -> str:
        """Move to the profile's trash and return a trash token for restore (keeps the data)."""
        src = self._resolve(profile, rel)
        if not src.exists():
            raise CloudError("no such file")
        base = self.profile_root(profile).resolve()
        if src == base:
            raise CloudError("pick a file or folder")
        name = src.name.encode()[:200].decode(errors="ignore")     # the token is a folder name too: at most 255 bytes
        token = f"{int(time.time() * 1000)}_{name}"
        dst = base / TRASH / token / src.relative_to(base)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return token

    def trash(self, profile: str) -> list[dict[str, Any]]:
        t = self.profile_root(profile) / TRASH
        if not t.exists():
            return []
        out = []
        for entry in sorted(t.iterdir()):
            ts = entry.name.split("_", 1)[0]
            out.append({"token": entry.name, "when": int(ts) // 1000 if ts.isdigit() else 0})
        return out

    def restore(self, profile: str, token: str) -> str:
        """Move a trashed item back to its original path. A newer file there stays; the restored one goes beside it."""
        if "/" in token or "\\" in token or token in (".", ".."):
            raise PathUnsafe("bad token")
        tdir = self.profile_root(profile) / TRASH / token
        if not tdir.is_dir():
            raise CloudError("nothing to restore")
        first = ""
        for p in list(tdir.rglob("*")):
            rel = str(p.relative_to(tdir))
            dst = self._resolve(profile, rel)
            if p.is_dir() and not p.is_symlink():
                dst.mkdir(parents=True, exist_ok=True)      # also the empty ones
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(_free_name(dst)))
            first = first or rel
        shutil.rmtree(tdir, ignore_errors=True)
        return first

    def trash_bytes(self, profile: str) -> int:
        """What the trash holds (it counts against the account's storage limit)."""
        return _tree_bytes(self.profile_root(profile) / TRASH)

    def empty_trash(self, profile: str) -> int:
        """Delete everything in the trash for good; returns the bytes freed."""
        freed = self.trash_bytes(profile)
        shutil.rmtree(self.profile_root(profile) / TRASH, ignore_errors=True)
        return freed

    def remove_profile(self, profile: str) -> None:
        """Delete a profile's whole cloud folder (its account is being deleted with its files).  A folder a manager CHOSEN (another
        drive/folder, sync_dest.py) is never deleted: it may hold other things, so only the default folder under the cloud root goes."""
        if self.root_for and self.root_for(profile):
            return
        shutil.rmtree(self.profile_root(profile), ignore_errors=True)

    # ------------------------------------------------------------------ compressed folder transfer
    def zip_folder(self, profile: str, rel: str = "") -> bytes:
        """Zip a folder (for download) so a whole tree transfers as one compressed blob."""
        d = self._resolve(profile, rel)
        if not d.is_dir():
            raise CloudError("no such folder")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for p in d.rglob("*"):
                if p.is_file() and TRASH not in p.relative_to(d).parts:
                    z.write(p, p.relative_to(d).as_posix())
        return buf.getvalue()

    def unzip_into(self, profile: str, rel: str, zip_bytes: bytes, quota: int = 0) -> dict[str, Any]:
        """Expand a client-sent zip into a folder (the receiving end of a compressed folder send)."""
        dest = self._resolve(profile, rel)
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
            incoming = sum(i.file_size for i in z.infolist() if not i.is_dir())
            self._check_quota(profile, incoming, quota)
            dest.mkdir(parents=True, exist_ok=True)
            trash = self.profile_root(profile).resolve() / TRASH
            todo = []
            for info in z.infolist():       # all names are checked before the first file is written
                if info.is_dir():
                    continue
                out = (dest / info.filename).resolve()
                if dest not in out.parents or trash in (out, *out.parents):
                    raise PathUnsafe(f"unsafe path in archive: {info.filename}")
                todo.append((info, out))
            for info, out in todo:
                out.parent.mkdir(parents=True, exist_ok=True)
                _replace(out, z.read(info))
        return {"files": len(todo), "bytes": incoming}


# --------------------------------------------------------------------------- status helpers
def _size_text(n: int | float) -> str:
    """Cloud sizes use the one shared formatter (textfmt.bytes_text)."""
    return textfmt.bytes_text(n)


def entry_line(entry: dict[str, Any]) -> str:
    """One line for a cloud file / folder row: icon-ish marker, name and size."""
    e = entry or {}
    name = str(e.get("name") or "?")
    if e.get("dir"):
        return f"[folder] {name}/"
    return f"[file]   {name} ({_size_text(e.get('size', 0))})"


def entries_summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts files / folders and total byte size for a cloud folder card."""
    rows = entries or []
    files = [e for e in rows if not e.get("dir")]
    return {"total": len(rows), "files": len(files),
            "folders": sum(1 for e in rows if e.get("dir")),
            "bytes": sum(int(e.get("size") or 0) for e in files),
            "text": f"{len(files)} file{'s' if len(files) != 1 else ''}, {sum(1 for e in rows if e.get('dir'))} folder{'s' if sum(1 for e in rows if e.get('dir')) != 1 else ''}"}


def trash_line(entry: dict[str, Any], now: float | None = None) -> str:
    """One line for a trashed item: the original name and how long ago it was deleted."""
    e = entry or {}
    token = str(e.get("token") or "")
    name = token.split("_", 1)[1] if "_" in token else token
    when = float(e.get("when") or 0)
    if when and now is not None:
        days = max(0, int((now - when) / 86400))
        age = "today" if days == 0 else f"{days} day{'s' if days != 1 else ''} ago"
    else:
        age = "unknown age"
    return f"{name or '?'} - deleted {age}"


def quota_text(used: int, quota: int) -> str:
    """A plain storage-quota line: '2.3 GB of 10 GB (23%)', or just the used size when unlimited."""
    u = int(used or 0)
    q = int(quota or 0)
    if q <= 0:
        return f"{_size_text(u)} used (no limit)"
    pct = round(100 * u / q) if q else 0
    return f"{_size_text(u)} of {_size_text(q)} ({pct}%)"


def folder_first(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Folders before files, each alphabetical, for a cloud list view."""
    rows = entries or []
    return sorted(rows, key=lambda e: (not e.get("dir"), str(e.get("name") or "").lower()))


def _clears_used(name: str) -> None:
    """Wrap a CloudStore method that changes what a profile stores so the cached total is dropped when it returns."""
    orig = getattr(CloudStore, name)

    def wrapped(self: CloudStore, profile: str, *a: Any, **k: Any) -> Any:  # noqa: ANN401
        try:
            return orig(self, profile, *a, **k)
        finally:
            self.forget_used(profile)
    wrapped.__name__, wrapped.__doc__ = orig.__name__, orig.__doc__
    setattr(CloudStore, name, wrapped)


for _name in ("write", "unzip_into", "delete", "restore", "empty_trash", "remove_profile"):
    _clears_used(_name)
