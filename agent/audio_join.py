"""Audiobooks that come as many files (one per chapter / CD track) shown as ONE book (owner, 2026-11-23: "make the
chapters appear as one single file, so I don't have to download and then switch from one to one").

`group()` is called by `media_library.Library.audiobooks` for each books folder. Files in the same folder whose names
differ only by a trailing part number ("Rendezvous With Rama 03-16", "Andy Weir - Project Hail Mary - 03") form a
group. Each group is joined once, in the background, into one file in `join_dir` with ffmpeg stream copy (no
re-encoding, minutes not hours) and a chapter mark at the start of every part. Once that file exists the group is
listed as one item and served like any other audiobook; until then the parts are listed as before.

The originals are never touched (torrents keep seeding them). A part changing (size/mtime) makes a fresh join.
Also: `broken()` - a cheap check for an .m4b/.m4a/.mp4 with no index ("moov") box, i.e. a cut-off download that no
player can open.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("homelab.audio_join")

# trailing part number: "01", "03-16", "3 of 16", "Part 3", "CD 2", "Track 07", "(03)"
_PART = re.compile(r"[\s._\-(\[]*(?:part|pt|chapter|chap|ch|cd|disc|disk|track)?[\s._\-]*(\d{1,3})"
                   r"(?:\s*(?:-|of|/)\s*\d{1,3})?[\s)\]]*$", re.IGNORECASE)
_DISC = re.compile(r"^\s*(?:cd|disc|disk|part|pt|vol|volume)[\s._\-]*(\d{1,3})\s*$", re.IGNORECASE)


_WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                     "fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
_WORDS.update({"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
               "prologue": 0, "preface": 0, "introduction": 0, "intro": 0, "foreword": 0,
               "epilogue": 9000, "afterword": 9001, "acknowledgments": 9002, "acknowledgements": 9002, "credits": 9003})


def _natural(s: str) -> str:
    """Sort key: numbers and number words ("Chapter Twelve", "Prologue", "Epilogue") in reading order."""
    t = re.sub(r"[a-z]+", lambda m: str(_WORDS[m.group()]) if m.group() in _WORDS else m.group(), s.casefold())
    t = re.sub(r"(\d+)[\s-]+(\d)(?!\d)", lambda m: str(int(m.group(1)) + int(m.group(2))) if int(m.group(1)) % 10 == 0 and int(m.group(1)) >= 20 else m.group(), t)
    return re.sub(r"\d+", lambda m: m.group().zfill(8), t)


def _order(name: str, prefix: str) -> int:
    """Reading position of a chapter file from the words after the book's name: its first (word) number, else
    the middle (5000) - so Prologue (0) comes first and Epilogue (9000) last."""
    rest = _natural(name.casefold()[len(prefix):])
    m = re.search(r"\d+", rest)
    return int(m.group()) if m else 5000


# leading part number: "01 - Chapter One", "Track 07", "CD1 03", "001" - grouped per folder, named after the folder
_LEAD = re.compile(r"^\s*(?:part|pt|chapter|chap|ch|cd|disc|disk|track)?[\s._\-]*(\d{1,3})(?!\d)", re.IGNORECASE)
# Owner 2026-11-26: "02-08-Chapter 4", "02-09-Vogon...", "03-01-If the planning" are disc-track names.
# The first number is the disc, the second the track - not two competing part numbers.
_DISC_TRACK = re.compile(r"^\s*(\d{1,3})[\s._\-]+(\d{1,3})(?!\d)(?:[\s._\-]+|$)")
_MP4 = {"m4b", "m4a", "mp4", "aac"}
MAX_PARTS = 400

_lock = threading.Lock()
_pending: set[str] = set()
_failed: dict[str, str] = {}          # gid -> signature that failed (not retried until a part changes)
_worker: threading.Thread | None = None
_queue: list[tuple[str, list[Path], str, Path, str, Callable[[], None]]] = []


def split_part(stem: str) -> tuple[str, int] | None:
    """("Andy Weir - Project Hail Mary", 3) for "Andy Weir - Project Hail Mary - 03"; None when no part number."""
    m = _PART.search(stem)
    if not m or m.start() == 0:
        return None
    base = stem[:m.start()].rstrip(" -_.([").strip()
    return (base, int(m.group(1))) if base else None


def _sig(parts: list[Path]) -> str:
    h = hashlib.sha256()
    for p in parts:
        st = p.stat()
        h.update(f"{p.name}\0{st.st_size}\0{int(st.st_mtime)}\n".encode())
    return h.hexdigest()[:24]


def _meta(join_dir: Path, gid: str) -> dict[str, Any]:
    try:
        return json.loads((join_dir / f"{gid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_meta(join_dir: Path, gid: str, meta: dict[str, Any]) -> None:
    tmp = join_dir / f"{gid}.json.tmp"
    tmp.write_text(json.dumps(meta), encoding="utf-8")
    os.replace(tmp, join_dir / f"{gid}.json")


def parts(join_dir: Path, gid: str) -> list[Path]:
    """The original files a joined audiobook was made from (for delete)."""
    return [Path(p) for p in _meta(join_dir, gid).get("parts", [])]


def only_copy(join_dir: Path, gid: str) -> str:
    """The title of a joined audiobook whose parts were cleaned up, "" when the parts are still the original."""
    meta = _meta(join_dir, gid)
    return str((meta.get("item") or {}).get("title") or meta.get("title") or gid) if meta.get("consolidated") else ""


def group(root: Path, found: list[dict[str, Any]], paths: dict[str, Path], join_dir: Path,
          make_id: Callable[[Path, str], str], on_ready: Callable[[], None]) -> list[dict[str, Any]]:
    """Replace each ready group of parts in `found` by one item (and point `paths` at the joined file); queue the
    joins that are not made yet. Never raises: a problem here leaves the plain list as it was."""
    try:
        return _group(root, found, paths, join_dir, make_id, on_ready)
    except Exception:  # noqa: BLE001
        log.exception("audiobook grouping failed")
        return found


def _group(root: Path, found: list[dict[str, Any]], paths: dict[str, Path], join_dir: Path,
           make_id: Callable[[Path, str], str], on_ready: Callable[[], None]) -> list[dict[str, Any]]:
    # (folder, key, family) -> [(sort key, item)]
    buckets: dict[tuple[str, str, str], list[tuple[tuple[int, int, str], dict[str, Any]]]] = {}
    loose: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for it in found:
        fam = "mp4" if it["ext"] in _MP4 else it["ext"]
        name = str(it.get("title", ""))
        folder = str(it.get("folder", ""))
        sp = split_part(name)
        if sp is not None:                       # A: "Title 03", "Title - 03", "Title 03-16" (any folder)
            buckets.setdefault((folder, sp[0].casefold(), fam), []).append(((0, sp[1], ""), it))
            continue
        if not folder:
            continue                             # never guess with files loose in the books root
        disc = _DISC.match(folder.rsplit("/", 1)[-1])
        if disc and "/" in folder:               # D: "Book/CD 2/07.mp3" -> one book "Book", ordered disc, track
            lead = _LEAD.match(name)
            buckets.setdefault((folder.rsplit("/", 1)[0], "\0lead", fam), []).append(
                ((int(disc.group(1)), int(lead.group(1)) if lead else 0, _natural(name)), it))
            continue
        loose.setdefault((folder, fam), []).append(it)
    for k in [k for k, v in buckets.items() if len(v) == 1 and k[0] and k[1] != "\0lead"]:
        it = buckets.pop(k)[0][1]                # a lone "... 3" among chapter-named files: judge it with its folder
        loose.setdefault((k[0], k[2]), []).append(it)
    for (folder, fam), rows in loose.items():
        dts = [_DISC_TRACK.match(str(r["title"])) for r in rows]
        if all(dts):                             # B2: "02-08-Chapter 4" = disc 2, track 8
            for m, r in zip(dts, rows):
                buckets.setdefault((folder, "\0lead", fam), []).append(
                    ((int(m.group(1)), int(m.group(2)), _natural(str(r["title"]))), r))
            continue
        leads = [_LEAD.match(str(r["title"])) for r in rows]
        if all(leads):                           # B: "01 - Arrival", "Track 02", "003" in a book's own folder
            for m, r in zip(leads, rows):
                buckets.setdefault((folder, "\0lead", fam), []).append(((0, int(m.group(1)), ""), r))
            continue
        # C: same name, chapter words after it ("Dune - Prologue", "Dune - Chapter One"...): only small mp3-like
        # parts, so a folder of whole .m4b books by one author is never glued together
        if fam != "mp4" and len(rows) >= 3 and max(int(r.get("size") or 0) for r in rows) < 250_000_000:
            pre = os.path.commonprefix([str(r["title"]).casefold() for r in rows]).rstrip(" -_.([")
            if len(pre) >= 4:
                for r in rows:
                    buckets.setdefault((folder, "\0lead", fam), []).append(
                        ((0, _order(str(r["title"]), pre), _natural(str(r["title"]))), r))
    drop: set[str] = set()
    add: list[dict[str, Any]] = []
    for (folder, _key, fam), rows in buckets.items():
        nums = [n for n, _ in rows]
        if len(rows) < 2 or len(rows) > MAX_PARTS or len(set(nums)) != len(nums):   # duplicate numbers: not one book
            continue
        rows.sort(key=lambda r: r[0])
        files = [paths[r[1]["id"]] for r in rows]
        if _key == "\0lead":
            title = folder.rsplit("/", 1)[-1]
            if len(rows) < 3:   # two numbered files alone in a folder are as likely two books as two halves
                continue
        else:
            title = split_part(str(rows[0][1]["title"]))[0]
        gid = make_id(root, (folder + "/" if folder else "") + title + ".joined")
        ext = "m4b" if fam == "mp4" else fam
        out = join_dir / f"{gid}.{ext}"
        meta = _meta(join_dir, gid)
        if meta.get("consolidated"):
            # Owner 2026-11-29: the parts of a consolidated book are being (or were) deleted; never re-join what is
            # left of them - consolidated() lists the joined file instead.
            drop.update(r[1]["id"] for r in rows)
            continue
        try:
            sig = _sig(files)
        except OSError:
            continue
        if meta.get("sig") == sig and out.is_file():
            st = out.stat()
            drop.update(r[1]["id"] for r in rows)
            paths[gid] = out
            owner = next((r[1] for r in rows if r[1].get("book")), None)   # 2026-11-26: keep a title-matched link
            add.append({"id": gid, "title": title, "ext": ext, "size": st.st_size, "mtime": int(st.st_mtime),
                        "folder": folder, "has_book": any(r[1].get("has_book") for r in rows), "parts": len(rows),
                        **({"book": owner["book"], "variant": owner.get("variant", "")} if owner else {})})
        elif _failed.get(gid) != sig:
            _enqueue(gid, files, title, out, sig, on_ready)
    if not drop:
        return found
    return [it for it in found if it["id"] not in drop] + add


def consolidated(join_dir: Path, root: Path) -> list[tuple[dict[str, Any], Path]]:
    """Joined books whose original parts were cleaned up (audiobook_cleanup): listed from the joined file alone,
    under the same id, so places, e-book links and watch copies keep working."""
    out: list[tuple[dict[str, Any], Path]] = []
    try:
        metas = sorted(join_dir.glob("*.json"))
    except OSError:
        return out
    for m in metas:
        try:
            data = json.loads(m.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        item = data.get("item") if isinstance(data, dict) else None
        if not data.get("consolidated") or data.get("root") != str(root) or not isinstance(item, dict):
            continue
        f = join_dir / f"{m.stem}.{item.get('ext', 'mp3')}"
        try:
            st = f.stat()
        except OSError:
            continue
        out.append(({**item, "id": m.stem, "size": st.st_size, "mtime": int(st.st_mtime)}, f))
    return out


def mark_consolidated(join_dir: Path, gid: str, root: Path, item: dict[str, Any]) -> None:
    """Record that this joined file is now the book (written BEFORE any part is deleted)."""
    meta = _meta(join_dir, gid)
    meta.update(consolidated=True, root=str(root),
                item={k: v for k, v in item.items() if k not in ("id", "size", "mtime", "broken")})
    _write_meta(join_dir, gid, meta)


def _enqueue(gid: str, files: list[Path], title: str, out: Path, sig: str, on_ready: Callable[[], None]) -> None:
    global _worker
    with _lock:
        if gid in _pending:
            return
        _pending.add(gid)
        _queue.append((gid, files, title, out, sig, on_ready))
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_run, name="audiobook-join", daemon=True)
            _worker.start()


def _run() -> None:
    global _worker
    while True:
        with _lock:
            if not _queue:
                _worker = None   # under the lock: a job queued from now on starts its own worker
                return
            job = _queue.pop(0)
        gid, files, title, out, sig, on_ready = job
        try:
            ok = join(files, title, out)   # None = another process is joining it: try again on a later scan
            if ok:
                _write_meta(out.parent, gid, {"sig": sig, "title": title, "parts": [str(f) for f in files]})
                log.info("joined %d parts of %s", len(files), title)
                on_ready()
            elif ok is False:
                _failed[gid] = sig
        except Exception:  # noqa: BLE001
            log.exception("audiobook join failed: %s", title)
            _failed[gid] = sig
        finally:
            with _lock:
                _pending.discard(gid)


def _duration(f: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)],
                       capture_output=True, text=True, timeout=120, check=False)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def join(files: list[Path], title: str, out: Path) -> bool | None:
    """One file from the parts, stream copy, a chapter per part. Written beside, then renamed into place."""
    if not shutil.which("ffmpeg"):
        return False
    out.parent.mkdir(parents=True, exist_ok=True)
    import fcntl
    with open(out.with_suffix(".lock"), "w") as lk:   # one join per book, even across processes (agent + CLI)
        try:
            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return None
        return _join(files, title, out)


def _join(files: list[Path], title: str, out: Path) -> bool:
    tmp = out.with_name(out.stem + ".part" + out.suffix)
    lst = out.with_suffix(".txt")
    meta = out.with_suffix(".ffmeta")

    def esc(s: str) -> str:
        return re.sub(r"([=;#\\\n])", r"\\\1", s)
    lines, at = [";FFMETADATA1", f"title={esc(title)}"], 0.0
    for i, f in enumerate(files, 1):
        d = _duration(f)
        if d <= 0:
            log.warning("cannot read the length of %s - not joining %s", f.name, title)
            return False
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(at * 1000)}", f"END={int((at + d) * 1000)}",
                  f"title=Part {i}"]
        at += d
    meta.write_text("\n".join(lines) + "\n", encoding="utf-8")
    lst.write_text("".join("file '" + str(f).replace("'", "'\\''") + "'\n" for f in files), encoding="utf-8")
    fmt = ["-f", "mp4", "-movflags", "+faststart"] if out.suffix == ".m4b" else ["-f", "mp3", "-write_xing", "1", "-id3v2_version", "3"]
    cmd = ["nice", "-n", "15", "ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
           "-i", str(meta), "-map", "0:a", "-map_metadata", "1", "-map_chapters", "1", "-c", "copy", *fmt, str(tmp)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=3 * 3600, check=False)
        if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size < sum(f.stat().st_size for f in files) // 2:
            log.warning("ffmpeg could not join %s: %s", title, (r.stderr or "")[-400:])
            return False
        os.replace(tmp, out)
        return True
    finally:
        tmp.unlink(missing_ok=True)
        lst.unlink(missing_ok=True)
        meta.unlink(missing_ok=True)


def broken(f: Path) -> bool:
    """True for an MP4-family audiobook with no "moov" box (a download that stopped early): nothing can play it."""
    if f.suffix.lower().lstrip(".") not in _MP4:
        return False
    try:
        st = f.stat()
    except OSError:
        return False
    return _no_index(f, st.st_size, st.st_mtime_ns)


@lru_cache(maxsize=2000)   # every scan asks about every file again
def _no_index(f: Path, size: int, mtime_ns: int) -> bool:  # noqa: ARG001 - a changed file is a new question
    """Reads only the box headers, so it is cheap even for a 1 GB file."""
    try:
        with open(f, "rb") as fh:
            pos = 0
            for _ in range(64):
                if pos + 8 > size:
                    return True
                fh.seek(pos)
                h = fh.read(16)
                n, kind = int.from_bytes(h[:4], "big"), h[4:8]
                if kind == b"moov":
                    return False
                if n == 1:
                    n = int.from_bytes(h[8:16], "big")
                elif n == 0:
                    return True          # "to the end of the file" and still no moov
                if n < 8:
                    return True
                pos += n
            return False                 # unusual layout: don't call it broken
    except OSError:
        return False
