"""Tests for the read-only ZIP archive plan and its non-destructive apply helper."""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import archive_plan

MB = 1024 * 1024


def _home(tmp_path: Path) -> Path:
    for name in ("Books", "Movies", "TV", "Anime", "fast"):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    return tmp_path


def _loose(folder: Path, *, count: int = 10, size: int = 6 * MB, suffix: str = ".txt") -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for i in range(count):
        path = folder / f"part{i:02d}{suffix}"
        with path.open("wb") as fh:
            left = size
            while left:
                chunk = b"\0" * min(MB, left)
                fh.write(chunk)
                left -= len(chunk)
        files.append(path)
    return files


def _plan_args(home: Path) -> dict[str, object]:
    return {"root": home, "fast_dir": home / "fast"}


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_plan_measures_real_savings_from_trial_zip(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _loose(home / "Books" / "Long Novel")

    rows = archive_plan.plan(**_plan_args(home))  # type: ignore[arg-type]
    row = next(r for r in rows if r["path"].endswith("Long Novel"))

    assert row["kind"] == "books"
    assert row["file_count"] == 10
    assert row["raw_bytes"] == 60 * MB
    assert row["estimated_zip_bytes"] < row["raw_bytes"] // 2
    assert row["savings_bytes"] > 50 * MB
    assert row["savings_pct"] > 10.0
    assert row["skip_reason"] is None
    assert row["safe"] is True
    assert row["proposed_archive_path"].endswith("Long storage/books/Long Novel.zip")
    assert not list((home / "fast").iterdir())  # the trial file was removed


def test_plan_skips_compressed_tiny_excluded_and_symlinked_folders(tmp_path: Path) -> None:
    home = _home(tmp_path)
    compressed = _loose(home / "Books" / "Comic", count=9, suffix=".txt")
    (compressed[0].with_suffix(".cbz")).write_bytes(compressed[0].read_bytes())
    compressed[0].unlink()
    _loose(home / "TV" / "Short", count=2, size=MB)
    _loose(home / "Books" / ".trash" / "Hidden", count=9)
    outside = _loose(tmp_path / "outside" / "Elsewhere", count=9)
    (home / "Books" / "Link").symlink_to(outside[0].parent, target_is_directory=True)

    rows = archive_plan.plan(**_plan_args(home))  # type: ignore[arg-type]
    by_path = {r["path"]: r for r in rows}

    assert by_path[str(home / "Books" / "Comic")]["skip_reason"] == "already compressed format"
    assert by_path[str(home / "TV" / "Short")]["skip_reason"] == "too small"
    assert by_path[str(home / "Books" / ".trash")]["skip_reason"] == "excluded folder"
    assert by_path[str(home / "Books" / "Link")]["skip_reason"] == "symlink"
    assert not any(str(tmp_path / "outside") in r["path"] for r in rows)
    assert not any(r["safe"] for r in rows)


def test_plan_kinds_filter_keeps_anime_under_tv(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _loose(home / "TV" / "Anime" / "Show")
    _loose(home / "Movies" / "Film")

    rows = archive_plan.plan(kinds=("anime",), **_plan_args(home))  # type: ignore[arg-type]
    safe = [r for r in rows if r["safe"]]

    assert [r["kind"] for r in safe] == ["anime"]
    assert safe[0]["path"].endswith("TV/Anime/Show")


def test_apply_requires_explicit_approval(tmp_path: Path) -> None:
    home = _home(tmp_path)
    folder = home / "Books" / "Novel"
    _loose(folder)

    results = archive_plan.apply([folder], **_plan_args(home))  # type: ignore[arg-type]

    assert results[0]["reason"] == "approval required"
    assert results[0]["originals"] == "unchanged"
    assert not (home / "Long storage").exists()


def test_apply_creates_verified_zip_and_leaves_originals(tmp_path: Path) -> None:
    home = _home(tmp_path)
    folder = home / "Books" / "Novel"
    # A compressible tree that clears the 50 MB savings gate.
    files = _loose(folder, count=10, size=6 * MB)
    before = {p.name: _digest(p) for p in files}

    rows = archive_plan.plan(**_plan_args(home))  # type: ignore[arg-type]
    row = next(r for r in rows if r["path"] == str(folder))
    results = archive_plan.apply([folder], approve=True, **_plan_args(home))  # type: ignore[arg-type]

    assert row["safe"] is True
    assert results[0]["ok"] is True
    archive = Path(results[0]["archive"])
    assert archive == Path(row["proposed_archive_path"])
    assert archive.exists()
    with zipfile.ZipFile(archive) as zf:
        assert zf.testzip() is None
        assert sorted(zf.namelist()) == sorted(before)
    assert {p.name: _digest(p) for p in files} == before
    assert not list((home / "fast").iterdir())

    again = archive_plan.apply([folder], approve=True, **_plan_args(home))  # type: ignore[arg-type]
    assert again[0]["ok"] is False
    assert again[0]["reason"] == "archive already exists"
    assert len(list((home / "Long storage" / "books").glob("*.zip"))) == 1


def test_apply_skips_paths_not_safe_in_a_fresh_plan(tmp_path: Path) -> None:
    home = _home(tmp_path)
    folder = home / "Books" / "Comic"
    files = _loose(folder, count=9, suffix=".txt")
    (files[0].with_suffix(".cbz")).write_bytes(files[0].read_bytes())
    files[0].unlink()

    results = archive_plan.apply([folder, home / "Movies" / "Missing"],
                                 approve=True, **_plan_args(home))  # type: ignore[arg-type]

    assert [r["reason"] for r in results] == ["already compressed format", "not in a fresh plan"]
    assert all(not r["ok"] for r in results)
    assert not (home / "Long storage").exists()


def test_a_cut_off_copy_never_looks_finished(tmp_path: Path, monkeypatch) -> None:
    src = tmp_path / "Novel"
    src.mkdir()
    (src / "a.txt").write_text("hello")
    fast = tmp_path / "fast"
    fast.mkdir()

    def broken(a, b):
        Path(b).write_bytes(b"PK")
        raise OSError("disk full")
    monkeypatch.setattr(archive_plan.shutil, "copyfile", broken)
    final = tmp_path / "shelf" / "Novel.zip"
    r = archive_plan._write_archive(src, [(src / "a.txt", 5)], final, fast)
    assert not r["ok"] and list(final.parent.iterdir()) == [] and list(fast.iterdir()) == []
