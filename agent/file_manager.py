"""The file manager behind the phone's Library > Files tab: named roots on this server and safe file work inside them.

Roots (`[files] roots = [{name = "...", path = "...", writable = true}]` in config.toml; without it the defaults):
  Cloud (one root per account, its own cloud folder), Books / Music / Movies (the [library] folders), Projects
  (~/projects), Retro (the retro library), Downloads (~/Downloads, torrents included) and the Paperless inbox.
  A configured root whose path is "@cloud" stands for the per-account cloud roots.

Every path a client sends is relative to a root and is resolved INSIDE it: "..", absolute paths and symlinks that lead
out are refused (PathUnsafe). Deletes are never final: an item moves to `<root>/.trash/<ms>_<name>/<rel>`, the cloud's
own trash layout, so an account's cloud trash and restore see what was deleted here. Pure filesystem work, so it is
fully testable with temp folders (test_file_manager.py).
"""

from __future__ import annotations

import hashlib
import heapq
import os
import re
import shutil
import stat
import time
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import Any, Callable, Iterator

import drives
import jsonfile

TRASH = ".trash"

_EXT: dict[str, str] = {}
for _kind, _exts in {
    "image": "jpg jpeg png gif webp heic heif avif bmp tif tiff svg ico raw dng cr2 cr3 nef arw orf rw2",
    "audio": "mp3 flac wav m4a m4b aac ogg oga opus wma aiff alac mid midi",
    "video": "mp4 m4v mov mkv avi webm wmv flv mpg mpeg ts m2ts 3gp ogv",
    "document": "pdf epub mobi azw azw3 fb2 djvu cbz cbr txt md rtf doc docx odt xls xlsx ods ppt pptx odp csv "
                "pages numbers key tex log srt vtt ass ssa sub",
    "archive": "zip 7z rar tar gz tgz bz2 xz zst lz4 iso img dmg torrent",
    "apk": "apk xapk aab",
    "code": "py kt kts java c h cpp hpp cc rs go js mjs ts tsx jsx html htm css scss json toml yaml yml xml sh bash "
            "ps1 bat cmd sql gradle cmake ini cfg conf rb php swift lua pl r m dart vue svelte kicad_pcb kicad_sch "
            "kicad_pro ino",
}.items():
    for _e in _exts.split():
        _EXT.setdefault("." + _e, _kind)
KINDS = ("image", "audio", "video", "document", "archive", "apk", "code", "other", "dir")


def kind_of(name: str, is_dir: bool = False) -> str:
    """image | audio | video | document | archive | apk | code | other | dir"""
    if is_dir:
        return "dir"
    return _EXT.get(os.path.splitext(name)[1].lower(), "other")


class FileError(Exception):
    status = 400

    def __init__(self, msg: str, **info: Any) -> None:
        super().__init__(msg)
        self.info = info  # extra fields for the client (e.g. how many bytes an upload already has)


class PathUnsafe(FileError):
    status = 400


class NotFound(FileError):
    status = 404


class Conflict(FileError):
    status = 409


class ReadOnly(FileError):
    status = 403


@dataclass
class Root:
    id: str
    name: str
    path: Path
    kind: str = "folder"  # cloud | books | music | movies | projects | retro | downloads | paperless | notes | folder
    writable: bool = True
    account: str = ""  # cloud roots: whose cloud it is (quota and usage)
    extra: dict[str, Any] = field(default_factory=dict)

    def public(self, home: str = "") -> dict[str, Any]:
        hint = str(self.path)
        if home and (hint == home or hint.startswith(home.rstrip("/") + "/")):
            hint = "~" + hint[len(home.rstrip("/")):]
        return {"id": self.id, "name": self.name, "path_hint": hint, "kind": self.kind, "writable": self.writable,
                "account": self.account}


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "root"


def build_roots(configured: list[dict[str, Any]] | None, *, library: dict[str, list[Path]], cloud: list[tuple[str, Path]],
                retro: Path | None, paperless: Path | None, home: Path, notes: Path | None = None) -> list[Root]:
    """The roots, in display order. `configured` = config.toml [files] roots (None/[] = the defaults)."""
    out: list[Root] = []
    seen: set[str] = set()

    def add(name: str, path: Path | str, kind: str, writable: bool = True, account: str = "", rid: str = "") -> None:
        rid = rid or _slug(name)
        base, n = rid, 2
        while rid in seen:
            rid, n = f"{base}-{n}", n + 1
        seen.add(rid)
        out.append(Root(rid, name, Path(os.path.expanduser(str(path))), kind, writable, account))

    def add_cloud() -> None:
        for acct, p in cloud:
            add(f"Cloud ({acct})" if len(cloud) > 1 else "Cloud", p, "cloud", account=acct, rid=f"cloud:{acct}")

    if configured:
        for r in configured:
            if not isinstance(r, dict) or not r.get("path"):
                continue
            if str(r["path"]) == "@cloud":
                add_cloud()
                continue
            name = str(r.get("name") or Path(str(r["path"])).name)
            add(name, r["path"], str(r.get("kind") or "folder"), bool(r.get("writable", True)))
        return out
    add_cloud()
    for kind, label in (("books", "Books"), ("music", "Music"), ("movies", "Movies")):
        dirs = library.get(kind) or []
        for i, d in enumerate(dirs):
            add(label if len(dirs) == 1 else f"{label} {i + 1}", d, kind)
    add("Projects", home / "projects", "projects")
    if retro is not None:
        add("Retro", retro, "retro")
    add("Downloads", home / "Downloads", "downloads")
    if (home / "SafeBox").is_dir():  # NVMe folder copied to the hard drive within seconds (homelab-safebox service)
        add("Safe box (2 drives)" if drives.two_disks(home / "SafeBox", home / ".SafeBox-copy") or not (home / ".SafeBox-copy").exists() else "Safe box", home / "SafeBox", "safebox", rid="safebox")
    if (home / "Vault").is_dir():  # offline knowledge vault (Kiwix ZIMs, maps, manuals, models)
        add("Vault", home / "Vault", "vault", rid="vault")
    if paperless is not None:
        add("Paperless inbox", paperless, "paperless", rid="paperless")
    if notes is not None:
        add("Notes", notes, "notes", rid="notes")  # notes and voice-memo transcripts
    import game_clips
    if (clips := game_clips.folder()) is not None:      # 2026-12-19: recordings from games (read only)
        add("Game clips", clips, "folder", writable=False, rid="clips")
    for name, path, rid in drive_roots(home):
        add(name, path, "drive", rid=rid)
    return out


def system_roots(home: Path, hdd: Path = Path("/hdd")) -> list["Root"]:
    """2026-12-08 (owner: "more access through the file manager to all the files - see the whole SSD and HDD file system"):
    the home folder, the whole hard disk and the whole system SSD, for managers only (/v1/files/roots is manager-only).
    Read-only except the home folder, and never put in the search index (kind "system")."""
    out = [Root("sys-home", "Home folder", home, "system", True)]
    if os.path.ismount(hdd):
        out.append(Root("sys-hdd", "Hard disk (whole, read-only)", hdd, "system", False))
    out.append(Root("sys-ssd", "Homelab disk (whole, read-only)" if drives.WSL else "System SSD (whole, read-only)", Path("/"), "system", False))
    for m in drives.windows_mounts():       # 2026-12-19: only there while the server runs on a Windows computer
        out.append(Root(f"sys-win-{m[-1]}", f"{drives.label(m)} (whole, read-only)", Path(m), "system", False))
    return out


def drive_roots(home: Path, fast: Path = Path("/fast"), media: tuple[Path, ...] | None = None) -> list[tuple[str, Path, str]]:
    """Extra drives as roots: the fast NVMe volume, and every USB drive mounted for this user right now
    (/run/media/<user>/*, /media/<user>/*) - looked up on each call, so a pen appears/disappears as it is
    plugged in. The system disk and the OS copy on the SSD are deliberately not offered."""
    out: list[tuple[str, Path, str]] = []
    if os.path.ismount(fast) and os.access(fast, os.R_OK | os.X_OK):
        out.append(("Fast SSD", fast, "drive:fast"))
    user = home.name
    for base in media if media is not None else (Path("/run/media") / user, Path("/media") / user):
        try:
            mounts = sorted(d for d in base.iterdir() if d.is_dir() and os.path.ismount(d))
        except OSError:
            continue
        for d in mounts:
            out.append((f"USB: {d.name}", d, f"usb:{_slug(d.name)}"))
    return out


def _entry(p: Path, st: os.stat_result, is_dir: bool) -> dict[str, Any]:
    return {"name": p.name, "dir": is_dir, "size": 0 if is_dir else st.st_size, "mtime": int(st.st_mtime),
            "kind": kind_of(p.name, is_dir)}


def clean_rel(rel: str) -> str:
    """'a\\b//c/' -> 'a/b/c'; refuses '..' and NUL outright (before any resolving)."""
    rel = str(rel or "").replace("\\", "/")
    if "\x00" in rel:
        raise PathUnsafe("bad path")
    parts = [x for x in rel.split("/") if x not in ("", ".")]
    if any(x == ".." for x in parts):
        raise PathUnsafe("'..' is not allowed in a path")
    return "/".join(parts)


GPC_PREFIX = "gpc:"   # gaming_pc_files.PREFIX (not imported: that module imports this one)


def _keep(p: Path) -> None:
    """The file as it is now goes to "Older versions" before it is replaced."""
    if p.is_file():
        import file_versions
        file_versions.keep(p)


def _walk_files(top: Path) -> Iterator[tuple[str, os.stat_result]]:
    """(path, stat) of every plain file below `top`; links are neither listed nor followed."""
    for dirpath, dirnames, filenames in os.walk(top):
        dirnames.sort()
        for name in filenames:
            path = os.path.join(dirpath, name)
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                yield path, st


def _digest(p: str | Path, algo: str = "sha256") -> str:
    with open(p, "rb") as f:
        return hashlib.file_digest(f, algo).hexdigest()


class FileManager:
    """`roots_fn()` gives the current roots (accounts come and go, so it is asked again every `ttl` seconds)."""

    def __init__(self, roots_fn: Callable[[], list[Root]], ttl: float = 30.0, home: str = "") -> None:
        self.roots_fn, self.ttl, self.home = roots_fn, ttl, home or os.path.expanduser("~")
        self._roots: list[Root] = []
        self._at = 0.0
        self._view: dict[str, Any] | None = None
        self._view_at = 0.0
        self._du: dict[int, tuple[float, Any]] = {}      # device -> (when, disk_usage)

    # ------------------------------------------------------------------ roots
    def roots(self) -> list[Root]:
        if not self._roots or time.time() - self._at > self.ttl:
            self._roots, self._at = list(self.roots_fn()), time.time()
        return self._roots

    def refresh(self) -> None:
        self._at = 0.0
        self._view_at = 0.0

    def root(self, rid: str) -> Root:
        r = next((r for r in self.roots() if r.id == rid), None)
        if r is None:
            self.refresh()
            r = next((r for r in self.roots() if r.id == rid), None)
        if r is None:
            raise NotFound("no such root")
        return r

    VIEW_TTL = 20.0     # review C5: the list of roots and drive sizes, kept briefly
    DU_TTL = 120.0      # free space per drive changes slowly

    def roots_view(self, fresh: bool = False) -> dict[str, Any]:
        """Every root with the size of the drive it lives on, plus each drive once (so a big disk shows)."""
        now = time.time()
        if self._view is not None and not fresh and now - self._view_at < self.VIEW_TTL:
            return self._view
        disks: dict[int, dict[str, Any]] = {}
        out = []
        for r in self.roots():
            if r.id.startswith(GPC_PREFIX):   # the gaming PC's folders: sizes come from its helper, no local stat
                out.append({**r.public(self.home), "total": None, "free": None, "used": None, "exists": True, "disk": None})
                continue
            row = {**r.public(self.home), "total": None, "free": None, "used": None, "exists": r.path.is_dir(), "disk": None}
            try:
                st = os.stat(r.path)
                hit = self._du.get(st.st_dev)
                if hit is None or fresh or now - hit[0] > self.DU_TTL:
                    hit = self._du[st.st_dev] = (now, shutil.disk_usage(r.path))
                du = hit[1]
                row.update(total=du.total, free=du.free)
                d = disks.setdefault(st.st_dev, {"id": f"disk{len(disks) + 1}", "mount": _mount_of(r.path), "total": du.total,
                                                 "free": du.free, "used": du.total - du.free, "roots": []})
                d["roots"].append(r.id)
                row["disk"] = d["id"]
            except OSError:
                pass
            out.append(row)
        self._view, self._view_at = {"roots": out, "disks": list(disks.values())}, now
        return self._view

    # ------------------------------------------------------------------ paths
    def resolve(self, rid: str, rel: str, *, must_exist: bool = False, allow_trash: bool = False) -> tuple[Root, Path, str]:
        """(root, absolute path, clean relative path). The path must stay inside the root after symlinks are followed."""
        root = self.root(rid)
        rel = clean_rel(rel)
        base = root.path.resolve()
        target = (base / rel).resolve() if rel else base
        if target != base and base not in target.parents:
            raise PathUnsafe("the path leads out of this folder")
        if not allow_trash and rel and rel.split("/")[0] == TRASH:
            raise PathUnsafe("the trash is managed automatically")
        if must_exist and not os.path.lexists(target):
            raise NotFound("no such file or folder")
        return root, target, rel

    @staticmethod
    def _itself(root: Root, rel: str, target: Path) -> Path:
        """What to delete, rename or move: for a link the link, not the file it points to (`target`, from resolve())."""
        base = root.path.resolve()
        named = base / rel
        parent = named.parent.resolve()
        if named.is_symlink() and (parent == base or base in parent.parents):
            return parent / named.name
        return target

    def _writable(self, root: Root) -> None:
        if not root.writable:
            raise ReadOnly("this folder is read-only")

    # ------------------------------------------------------------------ read
    def list(self, rid: str, rel: str = "", sort: str = "name", desc: bool = False, hidden: bool = False,
             kind: str = "") -> dict[str, Any]:
        root, d, rel = self.resolve(rid, rel, must_exist=True)
        if not d.is_dir():
            raise FileError("not a folder")
        base = root.path.resolve()
        entries = []
        with os.scandir(d) as it:
            for e in it:
                if e.name == TRASH and d == base:
                    continue
                if not hidden and e.name.startswith("."):
                    continue
                p = Path(e.path)
                try:
                    if e.is_symlink():
                        real = p.resolve()
                        if real != base and base not in real.parents:
                            continue  # a link that leads out of the root is not shown (and could not be opened)
                    st = p.stat()
                except OSError:
                    continue
                row = _entry(p, st, e.is_dir())
                if kind and kind not in (row["kind"], "all"):
                    continue
                entries.append(row)
        key = {"size": lambda x: (x["size"], x["name"].lower()), "mtime": lambda x: (x["mtime"], x["name"].lower())}.get(
            sort, lambda x: x["name"].lower())
        entries.sort(key=key, reverse=desc)
        entries.sort(key=lambda x: not x["dir"])  # folders first (stable, keeps the chosen order inside each group)
        return {"root": root.id, "path": rel, "entries": entries}

    def stat(self, rid: str, rel: str) -> dict[str, Any]:
        _, p, rel = self.resolve(rid, rel, must_exist=True)
        st = p.stat()
        return {**_entry(p, st, p.is_dir()), "path": rel}

    def folder_info(self, rid: str, rel: str) -> dict[str, Any]:
        """One folder's aggregate: how big it is (recursive), how many files / sub-folders it holds, and the
        date of the last change anything inside it was made (the deepest mtime inside - NOT the folder's own,
        which only moves when a direct child is added / renamed / removed)."""
        root, p, rel_clean = self.resolve(rid, rel, must_exist=True)
        if not p.is_dir():
            raise FileError("not a folder")
        total = files = dirs = 0
        mtime = p.stat().st_mtime
        for dirpath, dirnames, filenames in os.walk(p):
            for name in dirnames + filenames:
                try:
                    st = os.lstat(os.path.join(dirpath, name))
                except OSError:
                    continue
                if stat.S_ISDIR(st.st_mode):
                    dirs += 1
                elif stat.S_ISREG(st.st_mode):
                    files += 1
                    total += st.st_size
                else:
                    continue
                mtime = max(mtime, st.st_mtime)
        return {"root": root.id, "path": rel_clean, "name": p.name, "dir": True, "size": total, "files": files,
                "dirs": dirs, "mtime": int(mtime)}

    def file(self, rid: str, rel: str) -> Path:
        """A readable file inside the root (for downloads and thumbnails)."""
        _, p, _ = self.resolve(rid, rel, must_exist=True)
        if not p.is_file():
            raise NotFound("not a file")
        return p

    def file_hash(self, rid: str, rel: str, algo: str = "sha256") -> dict[str, Any]:
        """Hash a file inside a root without ever following a path outside it. Used to check copies and to
        find duplicates; the answer is just a digest, never a path from outside the root."""
        if algo not in ("sha256", "md5", "sha1"):
            raise FileError("unsupported hash")
        p = self.file(rid, rel)
        return {"root": rid, "path": clean_rel(rel), "algo": algo, "hash": _digest(p, algo), "size": p.stat().st_size}

    def read_text(self, rid: str, rel: str, max_bytes: int = 2 * 1024 * 1024, encoding: str = "utf-8") -> dict[str, Any]:
        """A small text file (notes, config, logs) through the same path safety as every other file route."""
        p = self.file(rid, rel)
        if p.stat().st_size > max_bytes:
            raise FileError("that file is too big to read as text")
        try:
            text = p.read_text(encoding=encoding, errors="replace")
        except OSError as e:
            raise FileError(f"could not read it: {e}") from None
        return {"root": rid, "path": clean_rel(rel), "text": text, "encoding": encoding}

    def write_text(self, rid: str, rel: str, text: str, max_bytes: int = 2 * 1024 * 1024,
                   encoding: str = "utf-8") -> dict[str, Any]:
        """Write a small text file (a note, a playlist, a script) safely inside a root."""
        root, p, rel = self.resolve(rid, rel)
        self._writable(root)
        if not rel:
            raise FileError("name the file")
        if p.is_dir():
            raise Conflict("a folder has that name")
        data = str(text).encode(encoding, errors="replace")
        if len(data) > max_bytes:
            raise FileError("that is too much text for one file")
        p.parent.mkdir(parents=True, exist_ok=True)
        _keep(p)
        jsonfile.write_bytes(p, data)
        return {"root": root.id, "path": rel, "size": len(data)}

    def compare(self, a_root: str, a_rel: str, b_root: str, b_rel: str) -> dict[str, Any]:
        """Byte-for-byte comparison of two files, with the offset of the first difference."""
        a, b = self.file(a_root, a_rel), self.file(b_root, b_rel)
        sa, sb = a.stat().st_size, b.stat().st_size
        if sa != sb:
            return {"equal": False, "reason": "different size", "first_diff": min(sa, sb), "a_size": sa, "b_size": sb}
        with a.open("rb") as fa, b.open("rb") as fb:
            at = 0
            while chunk_a := fa.read(1024 * 1024):
                chunk_b = fb.read(len(chunk_a))
                if chunk_a != chunk_b:
                    for i, (x, y) in enumerate(zip(chunk_a, chunk_b)):
                        if x != y:
                            return {"equal": False, "reason": "different bytes", "first_diff": at + i,
                                    "a_size": sa, "b_size": sb}
                at += len(chunk_a)
        return {"equal": True, "reason": "", "first_diff": -1, "a_size": sa, "b_size": sb}

    def duplicates(self, rid: str, rel: str = "", *, limit: int = 5000) -> dict[str, Any]:
        """Files in a folder tree that are byte-for-byte the same (same size AND digest). Groups of 2+ only."""
        root, base, rel_clean = self.resolve(rid, rel, must_exist=True)
        if not base.is_dir():
            raise FileError("not a folder")
        real = root.path.resolve()
        by_size: dict[int, list[Path]] = {}
        scanned = 0
        for path, st in islice(_walk_files(base), max(0, int(limit))):
            by_size.setdefault(st.st_size, []).append(Path(path))
            scanned += 1
        groups: list[dict[str, Any]] = []
        for size, files in by_size.items():
            if len(files) < 2:
                continue
            by_hash: dict[str, list[Path]] = {}
            for f in files:
                try:
                    by_hash.setdefault(_digest(f), []).append(f)
                except OSError:
                    continue
            for digest, same in by_hash.items():
                if len(same) > 1:
                    groups.append({"hash": digest, "size": size, "wasted": size * (len(same) - 1),
                                   "files": [{"path": f.relative_to(real).as_posix(), "name": f.name} for f in sorted(same)]})
        groups.sort(key=lambda g: g["wasted"], reverse=True)
        return {"root": root.id, "path": rel_clean, "scanned": scanned, "groups": groups,
                "wasted": sum(g["wasted"] for g in groups)}

    def largest(self, rid: str, rel: str = "", *, limit: int = 50) -> dict[str, Any]:
        """The biggest files in a folder tree, biggest first (for a 'free up space' view)."""
        root, base, rel_clean = self.resolve(rid, rel, must_exist=True)
        if not base.is_dir():
            raise FileError("not a folder")
        real = root.path.resolve()
        top = heapq.nlargest(max(1, min(int(limit), 500)), _walk_files(base), key=lambda f: f[1].st_size)
        rows = [{"path": Path(p).relative_to(real).as_posix(), "size": st.st_size, "mtime": int(st.st_mtime)} for p, st in top]
        return {"root": root.id, "path": rel_clean, "files": rows, "count": len(rows), "bytes": sum(r["size"] for r in rows)}

    def search(self, rid: str, query: str, rel: str = "", *, limit: int = 200) -> dict[str, Any]:
        """Find files and folders by name inside a root (case-insensitive, no paths outside it)."""
        root, base, rel_clean = self.resolve(rid, rel, must_exist=True)
        if not base.is_dir():
            raise FileError("not a folder")
        q = str(query or "").strip().lower()
        if not q:
            raise FileError("type something to search for")
        real = root.path.resolve()
        out: list[dict[str, Any]] = []
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if not (Path(dirpath) / d).is_symlink())
            for name in sorted(dirnames + filenames):
                if q not in name.lower():
                    continue
                f = Path(dirpath) / name
                try:
                    st = f.stat()
                except OSError:
                    continue
                out.append({**_entry(f, st, f.is_dir()), "path": f.relative_to(real).as_posix()})
                if len(out) >= limit:
                    return {"root": root.id, "path": rel_clean, "query": q, "hits": out, "truncated": True}
        return {"root": root.id, "path": rel_clean, "query": q, "hits": out, "truncated": False}

    # ------------------------------------------------------------------ write
    def write(self, rid: str, rel: str, offset: int, data: bytes, mtime: float | None = None,
              room: Callable[[Root, int], None] | None = None) -> dict[str, Any]:
        """One piece of an upload. offset 0 starts (or replaces) the file; every next piece must start where the file
        ends now, else Conflict tells the client how much is there (so it resumes from that point)."""
        root, p, rel = self.resolve(rid, rel)
        self._writable(root)
        if not rel:
            raise FileError("name the file")
        if p.is_dir():
            raise Conflict("a folder has that name")
        have = p.stat().st_size if p.is_file() else 0
        if offset < 0:
            raise FileError("bad offset")
        if offset and offset != have:
            raise Conflict(f"the file has {have} bytes: send the piece that starts there", size=have)
        if room is not None:
            room(root, len(data) - (have if offset == 0 else 0))
        p.parent.mkdir(parents=True, exist_ok=True)
        if offset == 0:
            _keep(p)
        with open(p, "r+b" if offset and p.exists() else "wb") as f:
            f.seek(offset)
            f.write(data)
        if mtime:
            os.utime(p, (mtime, mtime))
        return {"root": root.id, "path": rel, "size": p.stat().st_size}

    def mkdir(self, rid: str, rel: str) -> dict[str, Any]:
        root, p, rel = self.resolve(rid, rel)
        self._writable(root)
        if not rel:
            raise FileError("name the folder")
        if p.exists() and not p.is_dir():
            raise Conflict("a file has that name")
        p.mkdir(parents=True, exist_ok=True)
        return {"root": root.id, "path": rel}

    def rename(self, rid: str, rel: str, new_name: str) -> dict[str, Any]:
        new_name = str(new_name or "").strip()
        if not new_name or "/" in new_name or "\\" in new_name or new_name in (".", "..", TRASH) or "\x00" in new_name:
            raise FileError("not a valid name")
        root, p, rel = self.resolve(rid, rel, must_exist=True)
        self._writable(root)
        if not rel:
            raise FileError("a root cannot be renamed")
        p = self._itself(root, rel, p)
        parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
        _, dst, dst_rel = self.resolve(rid, f"{parent}/{new_name}" if parent else new_name)
        if os.path.lexists(dst) and dst != p:
            raise Conflict("something with that name is already there")
        os.rename(p, dst)
        return {"root": root.id, "path": dst_rel}

    def _target(self, to_rid: str, to: str, name: str) -> tuple[Root, Path, str]:
        root, dst, rel = self.resolve(to_rid, to)
        if not rel or dst.is_dir():  # into a folder (the root itself, or an existing folder), keeping the name
            root, dst, rel = self.resolve(to_rid, f"{rel}/{name}" if rel else name)
        if os.path.lexists(dst):
            raise Conflict("something with that name is already there")
        return root, dst, rel

    def move(self, rid: str, rel: str, to_rid: str, to: str, *, copy: bool = False,
             room: Callable[[Root, int], None] | None = None) -> dict[str, Any]:
        """Move (or copy) a file or folder. `to` is its new path; an existing folder (or "") = into that folder."""
        root, src, rel = self.resolve(rid, rel, must_exist=True)
        if not rel:
            raise FileError("a root cannot be moved")
        if not copy:
            self._writable(root)
            src = self._itself(root, rel, src)
        droot, dst, drel = self._target(to_rid or rid, to, src.name)
        self._writable(droot)
        if src.is_dir() and not src.is_symlink() and (dst == src or src in dst.parents):
            raise FileError("a folder cannot go inside itself")
        if room is not None and (copy or droot.id != root.id):
            room(droot, tree_bytes(src))
        dst.parent.mkdir(parents=True, exist_ok=True)
        if copy:
            if src.is_dir():
                shutil.copytree(src, dst, symlinks=True)
            else:
                shutil.copy2(src, dst)
        else:
            shutil.move(str(src), str(dst))
        return {"root": droot.id, "path": drel}

    # ------------------------------------------------------------------ trash
    def delete(self, rid: str, rel: str) -> dict[str, Any]:
        """Into the root's trash (restorable); returns the trash token."""
        root, src, rel = self.resolve(rid, rel, must_exist=True)
        self._writable(root)
        if not rel:
            raise FileError("a root cannot be deleted")
        src = self._itself(root, rel, src)
        # the cloud's layout (<ms>_<name>/<rel>); the name part also carries the whole path ("/" as %2F), so a restore
        # knows exactly where it came from even when folders repeat a name
        name = rel.replace("%", "%25").replace("/", "%2F")
        if len(name.encode()) > 230:      # a folder name holds 255 bytes: the end of the path alone, as the cloud does
            name = src.name.encode()[:200].decode(errors="ignore")
        token = f"{int(time.time() * 1000)}_{name}"
        dst = root.path.resolve() / TRASH / token / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return {"root": root.id, "path": rel, "token": token}

    def delete_permanent(self, rid: str, rel: str) -> dict[str, Any]:
        """Delete for good (no trash/restore). Manager-only at the route; this is the explicit
        'delete now' choice, never the default Delete button. The root itself and its trash are refused."""
        root, src, rel = self.resolve(rid, rel, must_exist=True)
        self._writable(root)
        if not rel or rel.split("/")[0] == TRASH:
            raise FileError("a root or its trash cannot be deleted this way")
        src = self._itself(root, rel, src)
        freed = tree_bytes(src)
        if src.is_symlink() or src.is_file():
            src.unlink()
        elif src.is_dir():
            shutil.rmtree(src)
        else:
            raise FileError("only a file, folder or link can be deleted")
        return {"root": root.id, "path": rel, "bytes": freed, "permanent": True}

    def trash(self, rid: str) -> dict[str, Any]:
        root = self.root(rid)
        t = root.path / TRASH
        items = []
        if t.is_dir():
            for e in sorted(t.iterdir(), key=lambda x: x.name, reverse=True):
                if not e.is_dir():
                    continue
                ts = e.name.split("_", 1)[0]
                items.append({"token": e.name, "when": int(ts) // 1000 if ts.isdigit() else 0,
                              "path": _trashed_rel(e) or "", "size": tree_bytes(e)})
        return {"root": root.id, "items": items, "bytes": sum(i["size"] for i in items)}

    def restore(self, rid: str, token: str) -> dict[str, Any]:
        root = self.root(rid)
        self._writable(root)
        if not token or "/" in token or "\\" in token or token in (".", ".."):
            raise PathUnsafe("bad token")
        tdir = root.path / TRASH / token
        rel = _trashed_rel(tdir) if tdir.is_dir() else None
        if not rel:
            raise NotFound("nothing to restore")
        _, dst, rel = self.resolve(rid, rel)
        if os.path.lexists(dst):
            raise Conflict("something with that name is back in its place - move it away first")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tdir / rel), str(dst))
        shutil.rmtree(tdir, ignore_errors=True)
        return {"root": root.id, "path": rel}

    def empty_trash(self, rid: str) -> dict[str, Any]:
        root = self.root(rid)
        self._writable(root)
        t = root.path / TRASH
        freed = tree_bytes(t) if t.exists() else 0
        shutil.rmtree(t, ignore_errors=True)
        return {"root": root.id, "freed": freed}


def tree_bytes(p: Path) -> int:
    if p.is_symlink() or p.is_file():
        return p.lstat().st_size
    total = 0
    for dirpath, _, files in os.walk(p):
        for n in files:
            try:
                total += os.lstat(os.path.join(dirpath, n)).st_size
            except OSError:
                pass
    return total


def _trashed_rel(tdir: Path) -> str | None:
    """Where a trashed item came from. Tokens made here carry the path; the cloud's own tokens only the name, so the
    item is found by walking down the folders made just to hold it (each holds one thing) to the deepest of that name,
    or, when the token had to shorten the name, to where the single file is or the folders split."""
    name = tdir.name.split("_", 1)[-1]
    if "%2F" in name or os.path.lexists(tdir / name.replace("%25", "%")):
        rel = name.replace("%2F", "/").replace("%25", "%")
        if os.path.lexists(tdir / rel):
            return clean_rel(rel)
    cur, parts, found = tdir, [], None
    while cur.is_dir() and not cur.is_symlink():
        kids = list(cur.iterdir())
        if len(kids) != 1:
            break
        cur = kids[0]
        parts.append(cur.name)
        if cur.name == name:
            found = "/".join(parts)
    return found or "/".join(parts) or None


def _mount_of(p: Path) -> str:
    p = p.resolve()
    while not os.path.ismount(p) and p.parent != p:
        p = p.parent
    return str(p)


def parse_range(header: str, size: int) -> tuple[int, int] | None:
    """'bytes=a-b' / 'bytes=a-' / 'bytes=-n' -> (start, end inclusive); None = not a usable single range."""
    m = re.fullmatch(r"\s*bytes\s*=\s*(\d*)\s*-\s*(\d*)\s*", header or "")
    if not m or (not m.group(1) and not m.group(2)) or size <= 0:
        return None
    if not m.group(1):
        n = int(m.group(2))
        return (max(0, size - n), size - 1) if n else None
    start = int(m.group(1))
    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
    return (start, end) if start <= end and start < size else None
