"""Safe ZIP consolidation plan for loose book, manga, anime, film and TV folders (owner request 2026-11-29).

Nothing here deletes, moves or rewrites a source folder. `plan()` only reads and, for folders that
pass the size gates, compresses a small sample into a throwaway ZIP on the fast disk to measure real
savings. `apply()` writes a new ZIP in a `.partial` temp file, checks it, and moves that new file into
`~/Long storage/<kind>/` (the shelf longstore.py already uses). Originals are never touched, and an
archive that already exists is never replaced or duplicated.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

KINDS = ("books", "manga", "anime", "movies", "tv")
COMPRESSED_EXT = frozenset({
    ".cbz", ".cbr", ".epub", ".pdf", ".mobi", ".azw3", ".fb2", ".zip", ".7z", ".rar",
    ".mp4", ".mkv", ".avi", ".mov", ".m4b", ".mp3", ".flac",
})
SKIP_DIRS = frozenset({".trash", "cache", ".cache", "temp", "tmp", "node_modules"})
DEFAULT_MIN_BYTES = 25 * 1024 * 1024
DEFAULT_MIN_FILES = 8
DEFAULT_MIN_SAVINGS_BYTES = 50 * 1024 * 1024
DEFAULT_MIN_SAVINGS_PCT = 10.0
DEFAULT_LIMIT = 50
SAMPLE_MAX_BYTES = 8 * 1024 * 1024
SAMPLE_MAX_FILES = 8
FAST_DIR = Path("/fast/opencode")


@dataclass
class _Folder:
    path: Path
    kind: str
    files: list[tuple[Path, int]] = field(default_factory=list)
    raw_bytes: int = 0
    compressed: bool = False
    symlink: bool = False
    child_files: bool = False


def _fast_dir(fast_dir: Path | str | None) -> Path:
    given = Path(fast_dir).expanduser() if fast_dir else FAST_DIR
    if given.is_dir():
        return given
    given.mkdir(parents=True, exist_ok=True)
    return given


def _archive_root(base: Path, archive_root: Path | str | None) -> Path:
    if archive_root:
        return Path(archive_root).expanduser()
    return Path.home() / "Long storage" if base == Path.home() else base / "Long storage"


def _kinds(kinds: Iterable[str] | str | None) -> tuple[str, ...]:
    if kinds is None:
        return KINDS
    picked = (kinds,) if isinstance(kinds, str) else tuple(kinds)
    if not picked or any(str(k) not in KINDS for k in picked):
        raise ValueError("kinds: books, manga, anime, movies, tv")
    return tuple(str(k) for k in picked)


def _kind_of(root_name: str, relative: Path) -> str:
    parts = {p.casefold() for p in relative.parts}
    if root_name.casefold() == "anime" or "anime" in parts:
        return "anime"
    if "manga" in parts:
        return "manga"
    if root_name.casefold() == "books":
        return "books"
    if root_name.casefold() == "movies":
        return "movies"
    return "tv"


def _excluded(name: str) -> bool:
    return name.casefold() in SKIP_DIRS


def _compressed(name: str) -> bool:
    return Path(name).suffix.casefold() in COMPRESSED_EXT


def _row(path: Path, kind: str, *, raw_bytes: int = 0, file_count: int = 0,
         skip_reason: str | None = None, proposed: str | None = None) -> dict[str, Any]:
    return {
        "path": str(path), "kind": kind,
        "raw_bytes": int(raw_bytes), "file_count": int(file_count),
        "estimated_zip_bytes": 0, "savings_bytes": 0, "savings_pct": 0.0,
        "skip_reason": skip_reason, "proposed_archive_path": proposed, "safe": False,
    }


def _proposed_archive(src: Path, kind: str, archive_root: Path) -> str:
    """One canonical name per folder: if it exists we skip, so apply never makes a second copy."""
    return str(archive_root / kind / f"{src.name}.zip")


def _leaf_files(path: Path) -> tuple[list[tuple[Path, int]], int]:
    """Re-read a single leaf folder for apply; refuses anything that was not planned as a plain folder."""
    if path.is_symlink() or not path.is_dir():
        raise ValueError("not a folder in the plan")
    files: list[tuple[Path, int]] = []
    total = 0
    for entry in sorted(os.scandir(path), key=lambda e: e.name):
        if entry.is_symlink():
            raise ValueError("contains symlinks")
        if entry.is_dir(follow_symlinks=False):
            raise ValueError("contains subdirectories")
        if not entry.is_file(follow_symlinks=False):
            continue
        if _compressed(entry.name):
            raise ValueError("already compressed format")
        try:
            size = entry.stat(follow_symlinks=False).st_size
        except OSError as exc:
            raise ValueError("cannot read folder") from exc
        files.append((Path(entry.path), size))
        total += size
    if not files:
        raise ValueError("empty folder")
    return files, total


def _walk(folder: Path, root: Path, kind: str, allowed: set[str], min_bytes: int, min_files: int,
          archive_root: Path, candidates: list[_Folder], rows: list[dict[str, Any]]) -> bool:
    """Collect plain leaf folders; emit a skip row for anything unsafe. Returns True if files were found."""
    relative = folder.relative_to(root)
    if _excluded(folder.name):
        rows.append(_row(folder, kind, skip_reason="excluded folder"))
        return False
    if folder.is_symlink():
        rows.append(_row(folder, kind, skip_reason="symlink folder"))
        return False
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name)
    except OSError:
        rows.append(_row(folder, kind, skip_reason="cannot read folder"))
        return False

    found = _Folder(path=folder, kind=kind)
    subdirs: list[os.DirEntry[str]] = []
    for entry in entries:
        if entry.is_symlink():
            found.symlink = True
            rows.append(_row(Path(entry.path), _kind_of(root.name, Path(entry.path).relative_to(root)),
                             skip_reason="symlink"))
            continue
        if entry.is_dir(follow_symlinks=False):
            if _excluded(entry.name):
                child = Path(entry.path)
                rows.append(_row(child, _kind_of(root.name, child.relative_to(root)),
                                 skip_reason="excluded folder"))
            else:
                subdirs.append(entry)
        elif entry.is_file(follow_symlinks=False):
            if _compressed(entry.name):
                found.compressed = True
            try:
                size = entry.stat(follow_symlinks=False).st_size
            except OSError:
                found.symlink = True
                continue
            found.files.append((Path(entry.path), size))
            found.raw_bytes += size

    for entry in subdirs:
        child = Path(entry.path)
        child_kind = _kind_of(root.name, child.relative_to(root))
        if _walk(child, root, child_kind, allowed, min_bytes, min_files, archive_root,
                 candidates, rows):
            found.child_files = True

    if not entries:
        return False
    reason = None
    if found.symlink:
        reason = "contains symlinks"
    elif found.compressed:
        reason = "already compressed format"
    elif found.child_files:
        reason = "contains subdirectories"
    elif not found.files:
        return False
    elif folder == root:
        reason = "library root"
    elif found.raw_bytes < min_bytes or len(found.files) < min_files:
        reason = "too small"
    if reason:
        rows.append(_row(folder, kind, raw_bytes=found.raw_bytes, file_count=len(found.files),
                         skip_reason=reason, proposed=_proposed_archive(folder, kind, archive_root)))
        return bool(found.files)
    if kind not in allowed:
        return bool(found.files)
    candidates.append(found)
    return True


def _sample(files: Sequence[tuple[Path, int]]) -> list[Path]:
    """A few spread-out files, read at most SAMPLE_MAX_BYTES in total."""
    if len(files) <= SAMPLE_MAX_FILES:
        return [p for p, _ in files]
    last = len(files) - 1
    indices = sorted({round(i * last / (SAMPLE_MAX_FILES - 1)) for i in range(SAMPLE_MAX_FILES)})
    return [files[i][0] for i in indices]


def _estimate(folder: _Folder, fast_dir: Path) -> tuple[int, str | None]:
    """Compress real bytes into a throwaway ZIP on SSD, then scale the measured ratio to the folder."""
    temp_fd, temp_name = tempfile.mkstemp(dir=str(fast_dir), prefix="archive-trial-", suffix=".partial")
    os.close(temp_fd)
    temp = Path(temp_name)
    try:
        sample_raw = 0
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            remaining = SAMPLE_MAX_BYTES
            for number, path in enumerate(_sample(folder.files)):
                if remaining <= 0:
                    break
                with path.open("rb") as fh:
                    data = fh.read(remaining)
                if not data:
                    continue
                zf.writestr(f"{number:04d}-{path.name}", data,
                            compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
                sample_raw += len(data)
                remaining -= len(data)
        if not sample_raw:
            return 0, "no data to compress"
        ratio = temp.stat().st_size / sample_raw
        estimate = min(folder.raw_bytes, int(folder.raw_bytes * ratio) + 96 * len(folder.files))
        savings = folder.raw_bytes - estimate
        if ratio >= 0.9 or savings <= DEFAULT_MIN_SAVINGS_BYTES or \
                100.0 * savings / folder.raw_bytes <= DEFAULT_MIN_SAVINGS_PCT:
            return estimate, "little or no real savings"
        return estimate, None
    except (OSError, ValueError, zipfile.BadZipFile):
        return 0, "trial compression failed"
    finally:
        temp.unlink(missing_ok=True)


def plan(root: Path | str | None = None, *, kinds: Iterable[str] | str | None = None,
         min_bytes: int = DEFAULT_MIN_BYTES, min_files: int = DEFAULT_MIN_FILES,
         limit: int = DEFAULT_LIMIT, fast_dir: Path | str | None = None,
         archive_root: Path | str | None = None) -> list[dict[str, Any]]:
    """Read-only plan. `root` is the home-like folder holding Books/Movies/TV/Anime (default ~).

    Returns JSON-ready rows, safest and largest first. A row is `safe` only when a real trial zip
    shows worthwhile savings and nothing was skipped. No original is changed; only a temp trial on
    the fast disk is created and removed.
    """
    allowed = set(_kinds(kinds))
    base = Path(root).expanduser() if root else Path.home()
    if not base.is_dir() or base.is_symlink():
        raise ValueError("library root not found")
    if int(min_bytes) < 1 or int(min_files) < 1 or int(limit) < 1:
        raise ValueError("min_bytes, min_files and limit must be positive")
    min_bytes, min_files, limit = int(min_bytes), int(min_files), int(limit)
    fast = _fast_dir(fast_dir)
    shelf = _archive_root(base, archive_root)

    specs: list[tuple[str, str]] = []
    if allowed & {"books", "manga", "anime"}:
        specs.append(("Books", "books"))
    if "movies" in allowed:
        specs.append(("Movies", "movies"))
    if allowed & {"tv", "anime"}:
        specs.append(("TV", "tv"))
    if "anime" in allowed:
        specs.append(("Anime", "anime"))

    candidates: list[_Folder] = []
    rows: list[dict[str, Any]] = []
    for name, default_kind in specs:
        library = base / name
        if library.is_symlink() or not library.is_dir():
            continue
        _walk(library, library, default_kind, allowed, min_bytes, min_files, shelf, candidates, rows)

    candidates.sort(key=lambda f: -f.raw_bytes)
    for folder in candidates[:limit]:
        proposed = _proposed_archive(folder.path, folder.kind, shelf)
        row = _row(folder.path, folder.kind, raw_bytes=folder.raw_bytes,
                   file_count=len(folder.files), proposed=proposed)
        if os.path.lexists(proposed):
            row["skip_reason"] = "archive already exists"
        else:
            estimate, reason = _estimate(folder, fast)
            row["estimated_zip_bytes"] = estimate
            row["savings_bytes"] = max(0, folder.raw_bytes - estimate)
            row["savings_pct"] = round(100.0 * row["savings_bytes"] / folder.raw_bytes, 1)
            row["skip_reason"] = reason
            row["safe"] = reason is None
        rows.append(row)
    for folder in candidates[limit:]:
        rows.append(_row(folder.path, folder.kind, raw_bytes=folder.raw_bytes,
                         file_count=len(folder.files), skip_reason="plan limit reached",
                         proposed=_proposed_archive(folder.path, folder.kind, shelf)))

    rows.sort(key=lambda r: (not r["safe"], -r["savings_bytes"], -r["raw_bytes"]))
    return rows[:limit]


def _write_archive(src: Path, files: Sequence[tuple[Path, int]], final: Path,
                   fast_dir: Path) -> dict[str, Any]:
    """Build one new ZIP on SSD, check it, then move it to its shelf. Never touches `src`."""
    temp_fd, temp_name = tempfile.mkstemp(dir=str(fast_dir), prefix="archive-", suffix=".partial")
    os.close(temp_fd)
    temp = Path(temp_name)
    try:
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for path, _ in files:
                zf.write(path, arcname=path.name)
            bad = zf.testzip()
        if bad:
            raise ValueError(f"zip integrity failed: {bad}")
        final.parent.mkdir(parents=True, exist_ok=True)
        if os.path.lexists(final):
            raise FileExistsError("archive already exists")
        # the shelf is another disk: copy under a temporary name, a cut-off copy must never look like a finished archive
        part = final.with_name(final.name + ".partial")
        try:
            shutil.copyfile(temp, part)
            if part.stat().st_size != temp.stat().st_size:
                raise OSError("the copy on the shelf is not complete")
            os.replace(part, final)
        finally:
            part.unlink(missing_ok=True)
        return {"path": str(src), "ok": True, "archive": str(final),
                "zip_bytes": final.stat().st_size, "originals": "unchanged", "reason": None}
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        return {"path": str(src), "ok": False, "archive": None,
                "zip_bytes": 0, "originals": "unchanged", "reason": str(exc)[:200]}
    finally:
        temp.unlink(missing_ok=True)


def apply(paths: Sequence[Path | str], *, approve: bool = False,
          root: Path | str | None = None, kinds: Iterable[str] | str | None = None,
          min_bytes: int = DEFAULT_MIN_BYTES, min_files: int = DEFAULT_MIN_FILES,
          limit: int = DEFAULT_LIMIT, fast_dir: Path | str | None = None,
          archive_root: Path | str | None = None) -> list[dict[str, Any]]:
    """Archive only folders present and safe in a FRESH plan. No deletes, no replacements."""
    results: list[dict[str, Any]] = []
    if not approve:
        return [{"path": str(p), "ok": False, "archive": None, "zip_bytes": 0,
                 "originals": "unchanged", "reason": "approval required"} for p in paths]
    try:
        rows = plan(root=root, kinds=kinds, min_bytes=min_bytes, min_files=min_files,
                    limit=limit, fast_dir=fast_dir, archive_root=archive_root)
    except (OSError, ValueError) as exc:
        return [{"path": str(p), "ok": False, "archive": None, "zip_bytes": 0,
                 "originals": "unchanged", "reason": f"plan failed: {exc}"} for p in paths]
    by_path = {row["path"]: row for row in rows}
    fast = _fast_dir(fast_dir)
    seen: set[str] = set()
    for raw in paths:
        path = str(Path(raw).expanduser().resolve(strict=False))
        if path in seen:
            results.append({"path": path, "ok": False, "archive": None, "zip_bytes": 0,
                            "originals": "unchanged", "reason": "duplicate path"})
            continue
        seen.add(path)
        row = by_path.get(path)
        if row is None:
            reason = "not in a fresh plan"
        elif row["skip_reason"]:
            reason = row["skip_reason"]
        elif not row["safe"]:
            reason = "not safe to archive"
        else:
            try:
                files, raw_bytes = _leaf_files(Path(path))
            except ValueError as exc:
                reason = str(exc)
            else:
                if len(files) != row["file_count"] or raw_bytes != row["raw_bytes"]:
                    reason = "folder changed since plan"
                else:
                    results.append(_write_archive(Path(path), files,
                                                  Path(row["proposed_archive_path"]), fast))
                    continue
        results.append({"path": path, "ok": False, "archive": None, "zip_bytes": 0,
                        "originals": "unchanged", "reason": reason})
    return results
