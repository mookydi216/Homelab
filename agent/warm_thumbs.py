"""Pre-make gallery/Files thumbnails so the phone never waits for one (speed fix, 2026-11-13).

The thumbnail routes (/v1/media/thumb, /v1/files/thumb, /v1/photos/{id}/thumb) build a JPEG on first
request from the full-size photo/video on the (slow) hard drive - 0.1-3 s each, and a gallery screen
asks for dozens at once. This walks every profile's cloud folder plus the media library folders and
fills the same on-disk cache (`thumbs/`, keyed by path+mtime+size) ahead of time: 320 px for every
image and video, then 1024 px (the photo viewer's size) for images. Newest files first, so recent
photos are ready soonest. Run by the user service `homelab-thumbs` (nice 19, idle I/O) in a loop.

    python warm_thumbs.py [--once] [--sizes 320,1024]
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import library as library_mod  # noqa: E402

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def roots() -> list[Path]:
    out = [p for p in (HERE / "cloud").iterdir() if p.is_dir()] if (HERE / "cloud").is_dir() else []
    return out


def files_of(root: Path) -> list[tuple[float, Path, str]]:
    """Images and videos below `root`, newest first. Review C14 (2026-11-24): os.walk's directory entries say what is
    a file without a stat; only pictures and videos are stat()ed (for the cache key)."""
    found: list[tuple[float, Path, str]] = []
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if not d.startswith(".")]   # also skips .trash
        for name in fn:
            if name.startswith("."):
                continue
            kind = library_mod.kind_of(name)
            if kind in ("image", "video"):
                p = Path(dp) / name
                try:
                    found.append((p.stat().st_mtime, p, kind))
                except OSError:
                    pass
    found.sort(key=lambda t: t[0], reverse=True)
    return found


def fingerprint(rts: list[Path]) -> str:
    """Every folder and its date: a new, removed or renamed file changes its folder's date, so an equal fingerprint
    means nothing to do (no file is touched to find out)."""
    h = hashlib.sha1()
    for r in rts:
        for dp, dn, _fn in os.walk(r):
            dn[:] = sorted(d for d in dn if not d.startswith("."))
            try:
                h.update(f"{dp}\0{os.stat(dp).st_mtime_ns}\n".encode())
            except OSError:
                pass
    return h.hexdigest()


def warm(sizes: list[int]) -> tuple[int, int, int]:
    lib = library_mod.Library(HERE / "thumbs")
    lib.thumbs.mkdir(parents=True, exist_ok=True)
    bad_file, cur_file = lib.thumbs / ".warm-failed", lib.thumbs / ".warm-current"
    bad = set(bad_file.read_text().splitlines()) if bad_file.exists() else set()
    if cur_file.exists():  # the last run died (OOM) on this file: never try it again
        bad.add(cur_file.read_text())
        bad_file.write_text("\n".join(sorted(bad)))
        cur_file.unlink()
    made = skipped = failed = 0
    have = {e.name for e in os.scandir(lib.thumbs)}   # one listing instead of an exists() per picture
    items = [f for r in roots() for f in files_of(r)]
    items.sort(key=lambda t: t[2] == "video")  # all photos first (newest first), then videos
    for size in sizes:
        for _, path, kind in items:
            if kind == "video" and size > 320:
                continue
            if str(path) in bad:
                failed += 1
                continue
            try:
                st = path.stat()
                name = library_mod._sha(f"{path}|{st.st_mtime}|{st.st_size}|{max(64, min(size, 1024))}")[:32] + ".jpg"
                if name in have:
                    skipped += 1
                    continue
                cur_file.write_text(str(path))
                lib.thumbnail(path, size, FFMPEG, FFPROBE)
                cur_file.unlink(missing_ok=True)
                made += 1
            except Exception:  # noqa: BLE001 - unreadable/odd file: the route will say 415 too
                cur_file.unlink(missing_ok=True)
                bad.add(str(path))
                bad_file.write_text("\n".join(sorted(bad)))
                failed += 1
    return made, skipped, failed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--sizes", default="320,1024")
    ap.add_argument("--every", type=int, default=600, help="seconds between passes")
    a = ap.parse_args()
    sizes = [int(s) for s in a.sizes.split(",") if s.strip()]
    last = ""
    while True:
        t = time.time()
        fp = fingerprint(roots())
        if fp == last and not a.once:
            print(f"thumbs: no folder changed - skipped ({time.time() - t:.0f}s)", flush=True)
        else:
            made, skipped, failed = warm(sizes)
            last = fp
            print(f"thumbs: made {made}, already {skipped}, failed {failed} in {time.time() - t:.0f}s", flush=True)
        if a.once:
            return 0
        time.sleep(a.every)


if __name__ == "__main__":
    raise SystemExit(main())
