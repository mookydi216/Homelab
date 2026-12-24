"""Looking after the saved manga (2026-12-19, owner's picks): find damaged chapters and download them again, shrink pages and
cut their empty margins, and say why a chapter is missing.

The heavy work runs in a separate low-priority program (`python manga_care.py pack <file>...`), a few chapters at a time, and
waits while someone reads, watches or plays. Rules for a changed chapter: every page must decode, the new file is read back
and compared with the old pages, only then does it take the old one's place. Page count, page order and the file name stay,
so reading places, marks and phone copies keep working. A finished chapter is marked inside the file (zip comment)."""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

QUALITY = 80                      # owner 2026-12-19: "You can use the smaller size" (44 % in the side-by-side)
MARK = b"homelab-care:1"
IMG = (".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif", ".bmp")
MAX_SIDE = 16383                  # WebP cannot hold a longer side (very tall strips stay as they are)
MAX_DIFF = 6.0                    # average difference of a page (0-255) after shrinking; text pages measure 1-3
BATCH = 4


# ------------------------------------------------------------------ the pages themselves (runs in the separate program)
def margins(im: Any) -> tuple[int, int, int, int] | None:  # noqa: ANN401
    """The box without empty margins, or None when there is nothing worth cutting. Only a margin of one even colour goes,
    a little of it stays, and tall strips keep their top and bottom (the next page continues there)."""
    import numpy as np
    w, h = im.size
    if w < 300 or h < 300:
        return None
    a = np.asarray(im.convert("L"), dtype=np.int16)
    corner = [int(a[0, 0]), int(a[0, -1]), int(a[-1, 0]), int(a[-1, -1])]
    if max(corner) - min(corner) > 12 or not (min(corner) >= 235 or max(corner) <= 20):
        return None
    ink = np.abs(a - int(np.median(corner))) > 24
    cols, rows = ink.sum(axis=0), ink.sum(axis=1)
    # a few stray specks from scanning are not a drawing
    xs, ys = np.flatnonzero(cols > max(2, h // 1000)), np.flatnonzero(rows > max(2, w // 1000))
    if not len(xs) or not len(ys):
        return None                # an empty page
    pad = max(8, w // 100)
    x0, x1, y0, y1 = max(0, int(xs[0]) - pad), min(w, int(xs[-1]) + 1 + pad), max(0, int(ys[0]) - pad), min(h, int(ys[-1]) + 1 + pad)
    if h > 2.2 * w:
        y0, y1 = 0, h
    if (x1 - x0) < w * .6 or (y1 - y0) < h * .6:
        return None                # mostly empty on purpose (a title page, one small panel): leave it
    return (x0, y0, x1, y1) if (w - (x1 - x0)) > w * .03 or (h - (y1 - y0)) > h * .03 else None


def _load(body: bytes) -> Any:  # noqa: ANN401
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = 300_000_000
    im = Image.open(io.BytesIO(body))
    im.load()
    return im


def _page(body: bytes) -> tuple[bytes, str | None]:
    """(new bytes, new ending) or (the same bytes, None). Raises when the picture is damaged."""
    from PIL import Image, ImageChops, ImageStat
    im = _load(body)
    if getattr(im, "is_animated", False):
        return body, None
    fmt = im.format
    flat = im
    if im.mode in ("P", "LA", "RGBA", "PA") or "transparency" in im.info:
        rgba = im.convert("RGBA")
        flat = Image.new("RGB", im.size, "white")
        flat.paste(rgba, mask=rgba.getchannel("A"))
    elif im.mode not in ("RGB", "L"):
        flat = im.convert("RGB")
    box = margins(flat)
    if fmt in ("WEBP", "AVIF") and box is None:
        return body, None          # already a small format: saving it again would only lose quality
    if box:
        flat = flat.crop(box)
    if max(flat.size) > MAX_SIDE:
        return body, None
    out = io.BytesIO()
    flat.convert("RGB").save(out, "WEBP", quality=QUALITY, method=4)
    new = out.getvalue()
    if len(new) > len(body) * (.98 if box else .9):
        return body, None
    back = _load(new)
    if back.size != flat.size or sum(ImageStat.Stat(ImageChops.difference(back.convert("L"), flat.convert("L"))).mean) > MAX_DIFF:
        return body, None
    return new, ".webp"


def pack(path: Path, write: bool = True) -> dict[str, Any]:
    """Check one chapter and (write) shrink it. {state: ok | done | small | bad, old, new, bad: [page names]}"""
    out: dict[str, Any] = {"path": str(path), "old": 0, "new": 0, "bad": []}
    tmp = path.with_name(path.name + ".care.part")
    try:
        st = path.stat()
        out["old"] = out["new"] = st.st_size
        with zipfile.ZipFile(path) as z:
            if z.comment == MARK:
                return {**out, "state": "done"}
            items = [i for i in z.infolist() if not i.is_dir()]
            pages = [i for i in items if i.filename.lower().endswith(IMG)]
            if not pages:
                return {**out, "state": "bad", "bad": ["no pages"]}
            names = {i.filename for i in items}
            pictures = {id(i) for i in pages}
            done: list[tuple[str, bytes]] = []
            for i in items:
                try:
                    body = z.read(i)
                    if id(i) not in pictures:
                        done.append((i.filename, body))
                    elif not write:
                        _load(body)                    # only looking for damage
                    else:
                        new, ext = _page(body)
                        name = os.path.splitext(i.filename)[0] + ext if ext else i.filename
                        if name != i.filename and name in names:      # 1.jpg and 1.png must not both become 1.webp
                            name, new = i.filename, body
                        names.add(name)
                        done.append((name, new))
                except Exception as e:  # noqa: BLE001 - any unreadable page makes the chapter "damaged"
                    out["bad"].append(f"{i.filename}: {type(e).__name__}")
        if out["bad"]:
            return {**out, "state": "bad"}
        if not write:
            return {**out, "state": "ok"}
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:
            for name, body in done:
                z.writestr(name, body)
            z.comment = MARK
        with zipfile.ZipFile(tmp) as z:       # read back: same number of pages, same order, all whole
            if z.testzip() is not None or len(z.namelist()) != len(items):
                return {**out, "state": "ok", "note": "the new file did not match; kept the old one"}
        size = tmp.stat().st_size
        if path.stat().st_mtime_ns != st.st_mtime_ns:
            return {**out, "state": "ok", "note": "changed meanwhile"}
        with open(tmp, "rb") as fh:
            os.fsync(fh.fileno())
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))     # "newest chapters" lists go by this date
        os.replace(tmp, path)
        return {**out, "new": size, "state": "small"}
    except (zipfile.BadZipFile, EOFError, ValueError) as e:
        return {**out, "state": "bad", "bad": [f"file: {type(e).__name__}"]}
    except OSError as e:
        return {**out, "state": "ok", "note": str(e)[:120]}
    finally:
        tmp.unlink(missing_ok=True)


# ------------------------------------------------------------------ the job in the server
def _state_file() -> Path:
    from server_config import CONFIG_PATH
    return CONFIG_PATH.parent / "manga-care.json"


_lock = threading.Lock()
_st: dict[str, Any] | None = None
_run: dict[str, Any] = {"thread": None, "stop": False, "now": ""}


def _state() -> dict[str, Any]:
    global _st
    if _st is None:
        import jsonfile
        _st = jsonfile.load(_state_file(), {}) or {}
        for k, v in (("on", True), ("seen", {}), ("bad", {}), ("old", 0), ("new", 0), ("fixed", 0)):
            _st.setdefault(k, v)
    return _st


def _save() -> None:
    import jsonfile
    with _lock:
        jsonfile.save(_state_file(), _state(), indent=None)


def _files() -> list[Path]:
    import manga
    root = manga.directory()
    return sorted(p for p in root.glob("*/*.cbz") if not p.parent.name.startswith("."))


def _sig(p: Path) -> str:
    s = p.stat()
    return f"{s.st_size}:{s.st_mtime_ns}"


def _watching() -> bool:
    """Reading, watching, gaming: the owner comes first."""
    import media_normalize
    for c in vars(media_normalize).values():
        f = getattr(c, "someone_watching", None)
        if callable(f):
            return bool(f())
    return False


def _pack_many(files: list[Path]) -> list[dict[str, Any]]:
    cmd = ["nice", "-n", "19", "ionice", "-c3", sys.executable, "-B", str(Path(__file__).resolve()), "pack", *map(str, files)]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    except subprocess.TimeoutExpired:      # one endless chapter must not end the whole job; it is looked at again next time
        return []
    return [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]


def _find(path: Path) -> tuple[str, str, str]:
    """(series id, chapter id, chapter number) of a saved file; ids are "" when no follow knows it."""
    import manga
    m = re.match(r"Ch ([\d.]+)", path.name)
    num = m[1] if m else ""
    for mid, e in list(manga._st["following"].items()):
        if manga._safe(e.get("title") or "Manga") == path.parent.name:
            cid = next((c for c, f in (e.get("files") or {}).items() if (f or {}).get("name") == path.name), "")
            return mid, cid, num
    return "", "", num


def repair(path: Path) -> str:
    """Download a damaged chapter again. The damaged file is only moved to .trash once a whole one took its place, or when it
    cannot be opened at all (then the normal search looks on every site). Returns what happened."""
    import tempfile

    import manga
    mid, cid, num = _find(path)
    if not mid:
        return "not followed: no site is known for it"
    if cid and not cid.startswith("file:"):
        try:
            with tempfile.TemporaryDirectory(dir=path.parent, prefix=".care-") as d:
                title = path.stem.split(" - ", 1)[1] if " - " in path.stem else ""
                name = manga._make_cbz(path.parent.name, {"chapter": num, "title": title}, manga._pages_in_order(mid, {"chapter": num}, cid), Path(d))
                got = Path(d, name)
                if pack(got, write=False)["state"] == "ok":
                    manga._trash_chapter({"path": f"{path.parent.name}/{path.name}", "series": path.parent.name})
                    os.replace(got, path)
                    manga._rescan_added()
                    return "downloaded again"
        except Exception as e:  # noqa: BLE001 - the other sites are next
            print(f"manga care: {path.name}: {str(e)[:120]}", file=sys.stderr)
    if zipfile.is_zipfile(path):
        return "this site's copy is damaged too; kept the readable pages"
    manga._trash_chapter({"path": f"{path.parent.name}/{path.name}", "series": path.parent.name})
    manga._forget_chapter({"mid": mid, "cid": cid, "chapter": num})
    manga._rescan_added()
    manga.start_download_all(mid, "damaged chapter")
    return "removed; searching every site for it"


def _work() -> None:
    import manga
    st = _state()
    try:
        files = _files()
        gone = set(st["seen"]) - {f"{p.parent.name}/{p.name}" for p in files}
        for k in gone:
            st["seen"].pop(k, None)
            st["bad"].pop(k, None)
        todo = []
        for p in files:
            try:
                if st["seen"].get(f"{p.parent.name}/{p.name}") != _sig(p):
                    todo.append(p)
            except OSError:
                continue
        _run.update(total=len(files), left=len(todo))
        while todo and not _run["stop"] and st["on"]:
            if _watching() or manga._low_disk(2 << 30):
                _run["now"] = "waiting: someone is reading, watching or playing"
                time.sleep(30)
                continue
            part, todo = todo[:BATCH], todo[BATCH:]
            _run["now"] = f"{part[0].parent.name} / {part[0].stem}"
            for r in _pack_many(part):
                p = Path(r["path"])
                key = f"{p.parent.name}/{p.name}"
                if r["state"] == "bad":
                    tries = int((st["bad"].get(key) or {}).get("tries", 0)) + 1
                    what = repair(p) if tries <= 2 else "still damaged after 2 downloads"
                    st["bad"][key] = {"pages": r["bad"][:5], "tries": tries, "what": what, "at": int(time.time())}
                    if what == "downloaded again":
                        st["fixed"] += 1
                        continue          # looked at again in the next round
                elif r["state"] == "small":
                    st["old"] += r["old"]
                    st["new"] += r["new"]
                    st["bad"].pop(key, None)
                if p.exists():
                    st["seen"][key] = _sig(p)
            _run["left"] = len(todo)
            if _run["left"] % 40 < BATCH:
                _save()
            time.sleep(.2)
    finally:
        st["last"] = int(time.time())
        _run["now"] = ""
        _save()


def start() -> dict[str, Any]:
    t = _run["thread"]
    if not (t and t.is_alive()):
        _run["stop"] = False
        _run["thread"] = threading.Thread(target=_work, name="manga-care", daemon=True)
        _run["thread"].start()
    return status()


def switch(on: bool) -> dict[str, Any]:
    _state()["on"] = on
    _run["stop"] = not on
    _save()
    return start() if on else status()


def _gb(n: float) -> str:
    return f"{n / 1e9:.1f} GB"


def status() -> dict[str, Any]:
    st = _state()
    t = _run["thread"]
    alive = bool(t and t.is_alive())
    total, left = _run.get("total", 0), _run.get("left", 0)
    return {"on": st["on"], "running": alive, "line": (_run["now"] or "starting") if alive else ("off" if not st["on"] else "up to date"),
            "progress": f"{total - left} of {total} chapters" if total else f"{len(st['seen'])} chapters", "saved": _gb(st["old"] - st["new"]),
            "from_to": f"{_gb(st['old'])} to {_gb(st['new'])}" if st["old"] else "nothing yet", "fixed": st["fixed"],
            "damaged": [{"chapter": k, **v} for k, v in sorted(st["bad"].items())]}


# ------------------------------------------------------------------ why a chapter is missing
_misses_lock = threading.Lock()
_misses: dict[str, dict[str, Any]] | None = None


def _misses_file() -> Path:
    return _state_file().with_name("manga-misses.json")


def _miss() -> dict[str, dict[str, Any]]:
    global _misses
    if _misses is None:
        import jsonfile
        _misses = jsonfile.load(_misses_file(), {}) or {}
    return _misses


def note(mid: str, chapter: Any, error: str) -> None:  # noqa: ANN401
    """Called by manga.download after each try: error "" = saved."""
    import jsonfile
    num = str(chapter or "?")
    with _misses_lock:
        m = _miss()
        row = m.setdefault(str(mid), {})
        if error:
            row[num] = {"why": error[:200], "at": int(time.time()), "tries": int((row.get(num) or {}).get("tries", 0)) + 1}
        elif num not in row:
            return
        else:
            row.pop(num)
        jsonfile.save(_misses_file(), m, indent=None)


def plain(error: str) -> str:
    """A download error in words the owner can use."""
    e = error.lower()
    for words, text in ((("404", "not found", "deleted", "no longer"), "The site removed this chapter."),
                        (("no pages", "has no", "external"), "The site lists it but has no pages (often: only on the publisher's own site)."),
                        (("placeholder", "web page instead"), "The site only showed a stand-in picture; it is not ready there yet."),
                        (("english", "language"), "It is not in English there."),
                        (("free space",), "Not enough free space on the computer."),
                        (("429", "too many", "rate"), "The site asked to slow down; it is tried again later."),
                        (("timed out", "timeout", "unreachable", "connection", "resolve", "502", "503", "504", "ssl"), "The site did not answer; it is tried again later."),
                        (("failed to download", "403"), "Some pages could not be downloaded; it is tried again later.")):
        if any(w in e for w in words):
            return text
    return "The download failed: " + error[:120]


def _num(x: Any) -> float:  # noqa: ANN401
    try:
        return float(x)
    except (TypeError, ValueError):
        return -1.0


def missing(mid: str, rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Every missing chapter of one series with its reason: {title, have, missing: [{chapter, why}], note}."""
    import manga
    entry = manga._st["following"].get(mid) or {}
    title = str(entry.get("title_en") or entry.get("title") or mid)
    out: list[dict[str, Any]] = []
    say = ""
    try:
        rows = manga.chapters(mid) if rows is None else rows
    except Exception as e:  # noqa: BLE001
        rows, say = [], plain(str(e))
    have = {manga._chapter_key(d.get("chapter")) for d in manga.disk_chapters(entry.get("title") or "") if d.get("chapter")} \
        | {manga._chapter_key(r.get("chapter")) for r in rows if r.get("have")} | {manga._chapter_key(n) for n in manga.phone_nums(entry)}
    known = _miss().get(mid) or {}
    down = manga.source_down(manga.source_of(mid))
    listed: set[str] = set()
    for r in rows:
        key = manga._chapter_key(r.get("chapter"))
        if r.get("have") or key in have or key in listed:
            continue
        listed.add(key)
        k = known.get(str(r.get("chapter") or "?"))
        out.append({"chapter": str(r.get("chapter") or "?"), "why": plain(k["why"]) if k else
                    "Its site is down right now." if down else "Not downloaded yet; the search has not reached it."})
    # whole numbers between the first and last known chapter that no site lists
    nums = {int(n) for n in (_num(x) for x in have | listed) if n >= 1 and n == int(n)}
    if nums and max(nums) < 3000:
        out += [{"chapter": str(n), "why": "No site lists this chapter in English."} for n in range(min(nums), max(nums)) if n not in nums]
    if not rows and not have:
        say = say or manga.chapter_note(mid) or "No site has an English version that can be downloaded."
    return {"id": mid, "title": title, "have": len(have), "missing": sorted(out, key=lambda x: _num(x["chapter"])), "note": say}


def ranges(nums: list[str]) -> str:
    """["1","2","3","7.5"] -> "1-3, 7.5" """
    out: list[list[float]] = []
    for n in sorted({_num(x) for x in nums}):
        if out and n == int(n) and out[-1][1] == n - 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ", ".join(f"{a:g}" if a == b else f"{a:g}-{b:g}" for a, b in out)


_report: dict[str, Any] = {"at": 0.0, "rows": [], "busy": False}


def report(wait: bool = False) -> dict[str, Any]:
    """All series with something missing, one line per reason (made in the background, kept for an hour)."""
    def make() -> None:
        import manga
        try:
            rows = []
            for mid in list(manga._st["following"]):
                try:
                    m = missing(mid)
                except Exception as e:  # noqa: BLE001
                    m = {"id": mid, "title": mid, "have": 0, "missing": [], "note": str(e)[:100]}
                why: dict[str, list[str]] = {}
                for x in m["missing"]:
                    why.setdefault(x["why"], []).append(x["chapter"])
                lines = [f"{ranges(v)[:120]}: {k}" for k, v in why.items()] + ([m["note"]] if m["note"] else [])
                if lines:
                    rows.append({"id": mid, "title": m["title"], "have": m["have"], "count": len(m["missing"]), "text": "\n".join(lines)})
            _report.update(at=time.time(), rows=sorted(rows, key=lambda r: (r["have"] > 0, -r["count"])))
        finally:
            _report["busy"] = False
    if not _report["busy"] and time.time() - _report["at"] > 3600:
        _report["busy"] = True
        t = threading.Thread(target=make, name="manga-missing", daemon=True)
        t.start()
        if wait:
            t.join()
    return {"rows": _report["rows"], "busy": _report["busy"],
            "line": "Looking through every series…" if _report["busy"] and not _report["rows"] else f"{len(_report['rows'])} series with something missing"}


if __name__ == "__main__" and sys.argv[1:2] == ["pack"]:
    for a in sys.argv[2:]:
        print(json.dumps(pack(Path(a))), flush=True)
