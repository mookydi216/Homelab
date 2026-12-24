"""File converter (2026-11-13, owner: "transform all kinds of files to others, like mp3 to mp4 or m4b, Word to PDF or TXT,
PNG to JPEG"). One job at a time, in a background thread; every tool runs as a child process with a low CPU priority
(nice 15), idle I/O class, a memory cap (RLIMIT_AS) and a timeout, in its own temp folder that is removed afterwards.

Back-ends (each optional: `formats()` only offers what is installed):
  ffmpeg        audio mp3/m4a/aac/ogg/opus/flac/wav/m4b, video mp4/mkv/webm/mov/gif, audio out of a video, audio + picture
                -> mp4, several audio files -> one m4b audiobook with a chapter per file
  Pillow        png/jpg/webp/heic/avif/gif/bmp/tiff (+ resize and quality), pictures -> one PDF   (run as a child process too)
  soffice       LibreOffice headless: doc/docx/odt/rtf/txt/html <-> pdf/docx/odt/rtf/txt/html, xls/xlsx/ods/csv, ppt/pptx/odp
  pandoc        markdown and epub in and out (md -> html/docx/odt/epub/txt; epub -> txt/html/docx; pdf via docx + soffice)
  poppler       pdf -> png/jpg pages (pdftoppm), pdf -> txt (pdftotext)
  ghostscript   smaller pdf     qpdf   merge pdfs, one pdf per page

The routes are in routes_convert.py, the public converter page of a share link in convert_link.py.
Jobs live in memory (a restart forgets them; their temp folders are swept at the next start).
"""

from __future__ import annotations

import json
import os
import queue
import re
try:
    import resource          # Unix only (memory cap on the converter child process)
except ImportError:          # Windows: no rlimits - the timeout still applies
    resource = None
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

# Portable ffmpeg is bundled inside TestMode (tools/ffmpeg/.../bin), so video -> audio and the other ffmpeg
# conversions work on this machine without a system-wide install. Prepend it once: both tool detection
# (shutil.which) and the subprocess calls below use the bare command name.
_LOCAL_FFMPEG = Path(__file__).resolve().parent.parent / "tools" / "ffmpeg"
if _LOCAL_FFMPEG.is_dir():
    for _bin in sorted(_LOCAL_FFMPEG.glob("*/bin")):
        if (_bin / "ffmpeg.exe").is_file() or (_bin / "ffmpeg").is_file():
            os.environ["PATH"] = str(_bin) + os.pathsep + os.environ.get("PATH", "")
            break

AUDIO = ("mp3", "m4a", "m4b", "aac", "ogg", "opus", "flac", "wav", "wma", "aiff", "alac")
AUDIO_OUT = ("mp3", "m4a", "m4b", "aac", "ogg", "opus", "flac", "wav", "aiff", "alac")
VIDEO = ("mp4", "m4v", "mkv", "webm", "mov", "avi", "wmv", "flv", "mpg", "mpeg", "ts", "3gp")
VIDEO_OUT = ("mp4", "mkv", "webm", "mov", "gif")
IMAGE = ("jpg", "jpeg", "png", "webp", "heic", "heif", "avif", "gif", "bmp", "tif", "tiff")
DOC = ("doc", "docx", "odt", "rtf", "txt", "html", "htm")
DOC_OUT = ("pdf", "docx", "odt", "rtf", "txt", "html")
SHEET = ("xls", "xlsx", "ods", "csv")
SLIDE = ("ppt", "pptx", "odp")
MD = ("md", "markdown")
EBOOK = ("epub",)

LABELS = {
    "mp3": "MP3 audio", "m4a": "M4A (AAC) audio", "m4b": "M4B audiobook", "aac": "AAC audio", "ogg": "OGG Vorbis", "opus": "Opus audio",
    "flac": "FLAC (lossless)", "wav": "WAV (uncompressed)", "aiff": "AIFF (uncompressed)", "alac": "ALAC (Apple lossless)", "mp4": "MP4 video", "mkv": "MKV video", "webm": "WebM video",
    "mov": "MOV video", "gif": "GIF", "jpg": "JPEG picture", "png": "PNG picture", "webp": "WebP picture", "heic": "HEIC picture",
    "avif": "AVIF picture", "bmp": "BMP picture", "tiff": "TIFF picture", "pdf": "PDF", "docx": "Word (docx)", "odt": "OpenDocument text",
    "rtf": "Rich text (rtf)", "txt": "Plain text", "html": "Web page (html)", "epub": "EPUB e-book", "xlsx": "Excel (xlsx)",
    "ods": "OpenDocument sheet", "csv": "CSV", "pptx": "PowerPoint (pptx)", "odp": "OpenDocument slides", "zip": "ZIP",
}
SAME = {"jpeg": "jpg", "tif": "tiff", "heif": "heic", "htm": "html", "markdown": "md"}

MAX_SOURCES = 300
TIMEOUTS = {"video": 4 * 3600, "audio": 2 * 3600, "audiobook": 4 * 3600, "image": 600, "doc": 900, "pdf": 1200}


class ConvertError(ValueError):
    pass


def ext_of(name: str) -> str:
    e = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return SAME.get(e, e)


def category(ext: str) -> str:
    ext = SAME.get(ext, ext)
    for cat, exts in (("audio", AUDIO), ("video", VIDEO), ("image", IMAGE + ("tiff", "heic")), ("pdf", ("pdf",)), ("doc", DOC + ("html",)),
                      ("sheet", SHEET), ("slide", SLIDE), ("md", MD + ("md",)), ("ebook", EBOOK)):
        if ext in exts:
            return cat
    return ""


def _have_pillow_mod(mod: str) -> bool:
    try:
        __import__(mod)
        return True
    except Exception:  # noqa: BLE001
        return False


def tools() -> dict[str, bool]:
    w = shutil.which
    pil = _have_pillow_mod("PIL")
    avif = False
    if pil:
        try:
            from PIL import features
            avif = bool(features.check("avif"))
        except Exception:  # noqa: BLE001
            pass
    return {"ffmpeg": bool(w("ffmpeg")), "ffprobe": bool(w("ffprobe")), "pillow": pil, "heic": pil and _have_pillow_mod("pillow_heif"),
            "avif": avif, "soffice": bool(w("soffice") or w("libreoffice")), "pandoc": bool(w("pandoc")),
            "pdftoppm": bool(w("pdftoppm")), "pdftotext": bool(w("pdftotext")), "gs": bool(w("gs")), "qpdf": bool(w("qpdf"))}


def _t(to: str, label: str = "", op: str = "", note: str = "") -> dict[str, Any]:
    out = {"to": to, "label": label or LABELS.get(to, to.upper())}
    if op:
        out["op"] = op
    if note:
        out["note"] = note
    return out


def targets(ext: str, have: dict[str, bool] | None = None) -> list[dict[str, Any]]:
    """What ONE file of this type can become (each entry: to, label, op?)."""
    h = have or tools()
    ext = SAME.get(ext, ext)
    cat = category(ext)
    out: list[dict[str, Any]] = []
    if cat == "audio" and h["ffmpeg"]:
        out += [_t(x) for x in AUDIO_OUT if x != ext]
        out.append(_t(ext, "Even out the volume (loudnorm)", "normalize", "same file, quiet parts raised to a steady level"))
        out.append(_t(ext, "Trim a piece (start / seconds)", "trim", "keep just part of the audio"))
        out.append(_t(ext, "Fade in / out", "fade", "gentle start and end (fade_in / fade_out seconds)"))
        out.append(_t(ext, "Change the speed", "speed", "play faster or slower (speed: 0.5 - 4.0)"))
        out.append(_t("mp4", "MP4 video with a picture", "cover", "uses the file's own cover, or the picture you add"))
    elif cat == "video" and h["ffmpeg"]:
        out += [_t(x, "GIF (a short clip)" if x == "gif" else "") for x in VIDEO_OUT if x != ext]
        out +=[_t(x, f"Audio only ({LABELS[x].split(' ')[0]})") for x in ("mp3", "m4a", "flac", "wav", "opus")]
        out.append(_t(ext, "Rotate the picture", "rotate", "90, 180 or 270 degrees (or a start time with trim)"))
    elif cat == "image" and h["pillow"]:
        outs = ["jpg", "png", "webp", "gif", "bmp", "tiff"] + (["heic"] if h["heic"] else []) + (["avif"] if h["avif"] else [])
        if ext in ("heic", "avif") and not h[ext]:
            return []
        out += [_t(x) for x in outs if x != ext]
        out.append(_t(ext, "Same type, smaller", "resize"))
        out.append(_t("pdf", "PDF"))
        if ext == "gif" and h["ffmpeg"]:
            out.append(_t("mp4", "MP4 video"))
    elif cat == "pdf":
        if h["pdftoppm"]:
            out += [_t("png", "Pages as PNG pictures"), _t("jpg", "Pages as JPEG pictures")]
        if h["pdftotext"]:
            out.append(_t("txt", "Plain text"))
        if h["gs"]:
            out.append(_t("pdf", "Smaller PDF", "compress"))
        if h["qpdf"]:
            out.append(_t("zip", "One PDF per page (zip)", "split"))
    elif cat == "doc":
        if h["soffice"]:
            out += [_t(x) for x in DOC_OUT if x != ext]
        if h["pandoc"] and (ext in ("docx", "odt", "html", "txt") or h["soffice"]):
            out.append(_t("epub"))
    elif cat == "md" and h["pandoc"]:
        out += [_t(x) for x in ("html", "docx", "odt", "epub", "txt")]
        if h["soffice"]:
            out.insert(0, _t("pdf"))
    elif cat == "ebook" and h["pandoc"]:
        out += [_t(x) for x in ("txt", "html", "docx", "odt")]
        if h["soffice"]:
            out.insert(0, _t("pdf"))
    elif cat == "sheet" and h["soffice"]:
        out += [_t(x) for x in ("pdf", "xlsx", "ods", "csv") if x != ext]
    elif cat == "slide" and h["soffice"]:
        out += [_t(x) for x in ("pdf", "pptx", "odp") if x != ext]
    return out


MULTI = (
    {"op": "merge", "to": "pdf", "label": "Merge into one PDF", "from": ["pdf"], "needs": "qpdf"},
    {"op": "images_pdf", "to": "pdf", "label": "Pictures into one PDF", "from": list(IMAGE), "needs": "pillow"},
    {"op": "audiobook", "to": "m4b", "label": "One audiobook (M4B, a chapter per file)", "from": list(AUDIO), "needs": "ffmpeg"},
    {"op": "audiobook", "to": "mp3", "label": "One MP3 (all files joined, a chapter per file)", "from": list(AUDIO), "needs": "ffmpeg"},
    {"op": "cover", "to": "mp4", "label": "MP4 video: the audio with the picture", "from": list(AUDIO) + list(IMAGE), "needs": "ffmpeg",
     "rule": "one audio file + one picture"},
)


def formats() -> dict[str, Any]:
    h = tools()
    table = {}
    for ext in sorted(set(AUDIO + VIDEO + IMAGE + DOC + SHEET + SLIDE + MD + EBOOK + ("pdf",))):
        t = targets(ext, h)
        if t:
            table[ext] = t
    return {"from": table, "multi": [{k: v for k, v in m.items() if k != "needs"} for m in MULTI if h.get(m["needs"])],
            "tools": h, "same": SAME,
            "options": {"image": ["max (longest side, px)", "quality (1-100)"],
                        "audio": ["bitrate (e.g. 128k)", "normalize: optional (level -16 LUFS)",
                                  "trim: start (seconds) and seconds (length)"],
                        "video": ["height (e.g. 720)", "start / seconds (gif)", "rotate: 90 / 180 / 270"],
                        "pdf": ["dpi (pages as pictures)"],
                        "audiobook": ["title", "author", "bitrate", "sort (false = keep the order sent)",
                                      "order (file names in the wanted order)", "chapter_titles (one per file)"]}}


def multi_ops(exts: list[str]) -> list[dict[str, Any]]:
    """Which "many files -> one" operations fit this selection."""
    h = tools()
    exts = [SAME.get(e, e) for e in exts]
    out = []
    if len(exts) < 2:
        return out
    if all(e == "pdf" for e in exts) and h["qpdf"]:
        out.append(next(m for m in MULTI if m["op"] == "merge"))
    if all(category(e) == "image" for e in exts) and h["pillow"]:
        out.append(next(m for m in MULTI if m["op"] == "images_pdf"))
    if all(category(e) == "audio" for e in exts) and h["ffmpeg"]:
        out.extend(m for m in MULTI if m["op"] == "audiobook")   # M4B with chapters, or one joined MP3
    if len(exts) == 2 and sorted(category(e) for e in exts) == ["audio", "image"] and h["ffmpeg"]:
        out.append(next(m for m in MULTI if m["op"] == "cover"))
    return [{k: v for k, v in m.items() if k != "needs"} for m in out]


# --------------------------------------------------------------------------- jobs

@dataclass
class Source:
    path: Path
    name: str
    place: dict[str, Any] = field(default_factory=dict)  # how the caller named it ({root, path} | {cloud} | {upload})


@dataclass
class Job:
    id: str
    sources: list[Source]
    to: str
    op: str
    options: dict[str, Any]
    owner: str                    # "device:<id>" | "link:<token>"
    dest: Path | None             # the folder to save the result in (next to the original), None = keep it here only
    place_of: Callable[[Path], dict[str, Any] | None] | None = None
    status: str = "queued"        # queued | running | done | failed | cancelled
    progress: float = -1.0        # 0..1, -1 = unknown
    stage: str = "waiting"
    created: float = field(default_factory=time.time)
    started: float = 0.0
    finished: float = 0.0
    result: Path | None = None
    saved: dict[str, Any] | None = None
    error: str = ""
    proc: subprocess.Popen | None = None
    cancel: bool = False

    def view(self) -> dict[str, Any]:
        res = None
        if self.result is not None and self.result.exists():
            res = {"name": self.result.name, "size": self.result.stat().st_size, "saved": self.saved,
                   "download": f"/v1/convert/jobs/{self.id}/result"}
        return {"id": self.id, "status": self.status, "progress": round(self.progress, 3), "stage": self.stage, "to": self.to, "op": self.op,
                "sources": [{"name": s.name, **s.place} for s in self.sources[:20]], "count": len(self.sources),
                "options": self.options, "created": int(self.created), "started": int(self.started), "finished": int(self.finished),
                "result": res, "error": self.error, "where": "server"}


def _limits(mem_mb: int) -> Callable[[], None]:
    def pre() -> None:
        if hasattr(os, "setsid"):
            os.setsid()
        if hasattr(os, "nice"):
            try:
                os.nice(15)
            except OSError:
                pass
        if resource is not None and mem_mb > 0:
            lim = mem_mb * 1024 * 1024
            try:
                resource.setrlimit(resource.RLIMIT_AS, (lim, lim))
            except (ValueError, OSError):
                pass
    return pre


def unique(folder: Path, name: str) -> Path:
    """`name` in `folder`, never over an existing file: "x.pdf", "x (converted).pdf", "x (converted 2).pdf"..."""
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    ext = f".{ext}" if ext else ""
    p = folder / f"{stem}{ext}"
    n = 1
    while p.exists() or p.is_symlink():
        p = folder / (f"{stem} (converted){ext}" if n == 1 else f"{stem} (converted {n}){ext}")
        n += 1
    return p


class Converter:
    def __init__(self, work: str | os.PathLike[str], *, mem_mb: int = 3072, keep_hours: float = 24, log: Callable[[str], None] = lambda m: None,
                 start: bool = True) -> None:
        self.work = Path(work)
        self.work.mkdir(parents=True, exist_ok=True)
        (self.work / "uploads").mkdir(exist_ok=True)
        self.mem_mb = mem_mb
        self.keep = keep_hours * 3600
        self.log = log
        self.jobs: dict[str, Job] = {}
        self.q: queue.Queue[str] = queue.Queue()
        self._lock = threading.Lock()
        self.uploads: dict[str, dict[str, Any]] = {}  # id -> {path, owner, size, total, done, t}
        self._sweep(everything=True)
        if start:
            threading.Thread(target=self._worker, name="converter", daemon=True).start()

    # ------------------------------------------------------------------ uploads (files from the phone / the web page)
    def upload_piece(self, owner: str, uid: str, name: str, offset: int, data: bytes, total: int = 0, final: bool = False,
                     max_bytes: int = 4 << 30) -> dict[str, Any]:
        name = os.path.basename(str(name).replace("\\", "/")).strip()[:160]
        if not name or name.startswith(".") or "\0" in name:
            raise ConvertError("bad file name")
        with self._lock:
            if not uid:
                if offset != 0:
                    raise ConvertError("start an upload at offset 0")
                self._sweep()
                uid = secrets.token_urlsafe(12)
                d = self.work / "uploads" / uid
                d.mkdir(parents=True)
                self.uploads[uid] = {"path": d / name, "owner": owner, "size": 0, "total": int(total or 0), "done": False, "t": time.time()}
            u = self.uploads.get(uid)
            if u is None or u["owner"] != owner:
                raise ConvertError("no such upload")
            if u["done"]:
                raise ConvertError("that upload is complete")
            if offset != u["size"]:
                raise ConvertError(f"expected offset {u['size']}")
            if u["size"] + len(data) > max_bytes:
                raise ConvertError(f"too big: at most {max_bytes >> 20} MB")
            free = shutil.disk_usage(self.work).free
            if free < len(data) + (1 << 30):
                raise ConvertError("the server's disk is nearly full")
            with open(u["path"], "ab") as f:
                f.write(data)
            u["size"] += len(data)
            u["t"] = time.time()
            if final or (u["total"] and u["size"] >= u["total"]):
                u["done"] = True
            return {"id": uid, "name": u["path"].name, "size": u["size"], "complete": u["done"]}

    def upload_source(self, owner: str, uid: str) -> Source:
        u = self.uploads.get(str(uid))
        if u is None or u["owner"] != owner or not u["path"].exists():
            raise ConvertError("no such upload (it may have expired)")
        if not u["done"]:
            raise ConvertError("that upload isn't complete yet")
        return Source(u["path"], u["path"].name, {"upload": uid})

    # ------------------------------------------------------------------ jobs
    def check(self, exts: list[str], to: str, op: str) -> str:
        """The op the job will run, or ConvertError if the pair is not offered."""
        to = SAME.get(to.lower(), to.lower())
        if len(exts) > 1 and op in ("merge", "images_pdf", "audiobook", "cover"):
            if not any(m["op"] == op for m in multi_ops(exts)):
                raise ConvertError(f"can't {op} these files")
            return op
        if len(exts) != 1:
            raise ConvertError("one file per job (or a merge / audiobook / pictures-to-PDF job)")
        offered = [t for t in targets(exts[0]) if t["to"] == to]
        for t in offered:
            if t.get("op", "") == op:
                return op
        if not op and offered and offered[0].get("op") == "cover":
            return "cover"
        raise ConvertError(f"can't turn .{exts[0]} into .{to} here")

    def submit(self, sources: list[Source], to: str, op: str = "", options: dict[str, Any] | None = None, *, owner: str,
               dest: Path | None = None, place_of: Callable[[Path], dict[str, Any] | None] | None = None, max_queued: int = 0) -> Job:
        if not sources:
            raise ConvertError("nothing to convert")
        if len(sources) > MAX_SOURCES:
            raise ConvertError(f"at most {MAX_SOURCES} files in one job")
        for s in sources:
            if not s.path.is_file():
                raise ConvertError(f"{s.name} is not a file")
        to = SAME.get(str(to).lower().lstrip("."), str(to).lower().lstrip("."))
        op = self.check([ext_of(s.name) for s in sources], to, str(op or ""))
        with self._lock:
            if max_queued and sum(1 for j in self.jobs.values() if j.owner == owner and j.status in ("queued", "running")) >= max_queued:
                raise ConvertError("wait for the conversions already running")
            self._sweep()
            j = Job(secrets.token_urlsafe(9), list(sources), to, op, dict(options or {}), owner, dest, place_of)
            self.jobs[j.id] = j
        self.q.put(j.id)
        return j

    def get(self, jid: str, owner: str | None = None) -> Job | None:
        j = self.jobs.get(jid)
        return j if j is not None and (owner is None or j.owner == owner) else None

    def list(self, owner: str | None = None, prefix: str = "") -> list[Job]:
        return sorted((j for j in self.jobs.values() if (owner is None or j.owner == owner) and j.owner.startswith(prefix)),
                      key=lambda j: -j.created)

    def cancel(self, jid: str) -> bool:
        j = self.jobs.get(jid)
        if j is None or j.status not in ("queued", "running"):
            return False
        j.cancel = True
        if j.status == "queued":
            j.status, j.stage, j.finished = "cancelled", "cancelled", time.time()
        elif j.proc is not None:
            _kill(j.proc)
        return True

    def remove(self, jid: str) -> bool:
        j = self.jobs.get(jid)
        if j is None:
            return False
        self.cancel(jid)
        with self._lock:
            self.jobs.pop(jid, None)
        shutil.rmtree(self.work / jid, ignore_errors=True)
        return True

    def _sweep(self, everything: bool = False) -> None:
        """Old jobs' temp folders and stale uploads go (and, at start, everything a previous run left)."""
        now = time.time()
        for jid, j in list(self.jobs.items()):
            if j.status not in ("queued", "running") and now - (j.finished or j.created) > self.keep:
                self.jobs.pop(jid, None)
                shutil.rmtree(self.work / jid, ignore_errors=True)
        for uid, u in list(self.uploads.items()):
            if now - u["t"] > 6 * 3600 and not any(s.place.get("upload") == uid for j in self.jobs.values()
                                                   if j.status in ("queued", "running") for s in j.sources):
                self.uploads.pop(uid, None)
                shutil.rmtree(self.work / "uploads" / uid, ignore_errors=True)
        try:
            for d in self.work.iterdir():
                if d.name == "lo-profile":
                    continue
                if d.name == "uploads":
                    for u in d.iterdir():
                        if u.name not in self.uploads and (everything or now - u.stat().st_mtime > 6 * 3600):
                            shutil.rmtree(u, ignore_errors=True)
                elif d.name not in self.jobs and (everything or now - d.stat().st_mtime > self.keep):
                    shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass

    def _worker(self) -> None:
        last_sweep = time.time()
        while True:
            try:
                jid = self.q.get(timeout=600)
            except queue.Empty:
                jid = ""
            if time.time() - last_sweep > 3600:
                last_sweep = time.time()
                with self._lock:
                    self._sweep()
            j = self.jobs.get(jid)
            if j is None or j.status != "queued":
                continue
            self.run(j)

    def run(self, j: Job) -> None:
        """Runs one job here and now (the worker thread calls it; tests call it directly)."""
        tmp = self.work / j.id
        j.status, j.started, j.stage = "running", time.time(), "starting"
        try:
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True)                # inside the try: a full disk must fail this job, not end the worker
            out = self._do(j, tmp)
            if j.cancel:
                raise ConvertError("cancelled")
            if out is None or not out.exists() or out.stat().st_size == 0:
                raise ConvertError("the converter made no file")
            final = tmp / "result"
            final.mkdir(exist_ok=True)
            res = final / out.name
            out.replace(res)
            j.result = res
            if j.dest is not None:
                try:
                    target = unique(j.dest, out.name)
                    try:
                        shutil.copy2(res, target)
                    except OSError:
                        target.unlink(missing_ok=True)       # no half file next to the original
                        raise
                    j.saved = (j.place_of(target) if j.place_of else None) or {"name": target.name}
                except OSError as e:
                    j.saved = None
                    j.error = f"done, but it could not be saved next to the original ({e.strerror or e}); download it instead"
            j.status, j.progress, j.stage = "done", 1.0, "done"
            self.log(f"converted {j.sources[0].name}{' +%d' % (len(j.sources) - 1) if len(j.sources) > 1 else ''} -> {out.name}")
        except Exception as e:  # noqa: BLE001
            j.status = "cancelled" if j.cancel else "failed"
            j.error = "cancelled" if j.cancel else (str(e) or e.__class__.__name__)[:400]
            j.stage = j.status
        finally:
            j.proc = None
            j.finished = time.time()
            for p in tmp.iterdir() if tmp.exists() else []:
                if p.name != "result":
                    shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
            for s in j.sources:  # an uploaded file is used once
                uid = s.place.get("upload")
                if uid and uid in self.uploads and j.owner.startswith("link:"):
                    self.uploads.pop(uid, None)
                    shutil.rmtree(self.work / "uploads" / uid, ignore_errors=True)

    # ------------------------------------------------------------------ the tools
    def _exec(self, j: Job, cmd: list[str], timeout: float, cwd: Path, duration: float = 0.0, env: dict[str, str] | None = None) -> str:
        if j.cancel:
            raise ConvertError("cancelled")
        if shutil.which("ionice"):
            cmd = ["ionice", "-c3"] + cmd
        with open(cwd / ".log", "w+b") as log:
            kw: dict[str, Any] = {"cwd": str(cwd), "stdout": subprocess.PIPE if duration else log, "stderr": log,
                                  "stdin": subprocess.DEVNULL, "env": {**os.environ, **(env or {})}}
            if os.name == "posix":
                kw["preexec_fn"] = _limits(self.mem_mb)          # nice + memory cap (Unix only)
            elif hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
                kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            p = subprocess.Popen(cmd, **kw)
            j.proc = p
            end = time.time() + timeout
            killer = threading.Timer(timeout, lambda: _kill(p))
            killer.daemon = True
            killer.start()
            try:
                if duration and p.stdout is not None:
                    for line in p.stdout:
                        m = re.match(rb"out_time_(?:us|ms)=(\d+)", line)
                        if m:
                            j.progress = max(0.0, min(0.99, int(m.group(1)) / 1e6 / duration))
                p.wait()
            finally:
                killer.cancel()
                if p.stdout is not None:
                    p.stdout.close()
            log.seek(0)
            err = log.read()[-4000:].decode("utf-8", "replace")
        if time.time() > end:
            raise ConvertError("took too long and was stopped")
        if j.cancel:
            raise ConvertError("cancelled")
        if p.returncode != 0:
            last = [ln for ln in err.strip().splitlines() if ln.strip()][-3:]
            raise ConvertError(f"{Path(cmd[2] if cmd[0] == 'ionice' else cmd[0]).name} failed: " + (" | ".join(last) or f"exit {p.returncode}"))
        return err

    def _probe(self, p: Path) -> dict[str, Any]:
        try:
            r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,codec_name,width,height",
                                "-of", "json", str(p)], capture_output=True, timeout=60, check=False)
            d = json.loads(r.stdout or b"{}")
            return {"duration": float((d.get("format") or {}).get("duration") or 0), "streams": d.get("streams") or []}
        except (OSError, ValueError, subprocess.SubprocessError):
            return {"duration": 0.0, "streams": []}

    def _do(self, j: Job, tmp: Path) -> Path | None:
        src = j.sources
        stem = _file_stem(src[0].path.stem if src[0].path.suffix else src[0].name) or "file"
        cat = category(ext_of(src[0].name))
        o = j.options
        if j.op == "merge":
            return self._pdf_merge(j, tmp, f"{stem} merged.pdf")
        if j.op == "images_pdf":
            return self._pillow(j, tmp, "images_pdf", [s.path for s in src], tmp / f"{stem}.pdf")
        if j.op == "audiobook":
            return self._audiobook(j, tmp, f"{_file_stem(o.get('title') or '') or stem}.{j.to if j.to in AUDIO_OUT else 'm4b'}")
        if j.op == "cover" or (cat == "audio" and j.to == "mp4"):
            return self._cover_video(j, tmp, f"{stem}.mp4")
        if cat == "audio" or (cat == "video" and j.to in AUDIO_OUT):
            return self._ffmpeg_audio(j, tmp, src[0].path, tmp / f"{stem}.{j.to}", from_video=cat == "video")
        if cat == "video" or (cat == "image" and j.to == "mp4"):
            return self._ffmpeg_video(j, tmp, src[0].path, tmp / f"{stem}.{j.to}")
        if cat == "image":
            name = f"{stem}.{j.to}" if j.op != "resize" else f"{stem} small.{j.to}"
            return self._pillow(j, tmp, "image", [src[0].path], tmp / name)
        if cat == "pdf":
            return self._pdf(j, tmp, src[0].path, stem)
        if cat in ("doc", "sheet", "slide", "md", "ebook"):
            return self._document(j, tmp, src[0].path, ext_of(src[0].name), stem)
        raise ConvertError("nothing knows how to convert this")

    # --- audio / video
    @staticmethod
    def _audio_codec(to: str, o: dict[str, Any]) -> list[str]:
        br = str(o.get("bitrate") or "")
        if br and not re.fullmatch(r"\d{2,3}k", br):
            br = ""
        return {
            "mp3": ["-c:a", "libmp3lame"] + (["-b:a", br] if br else ["-q:a", "2"]),
            "m4a": ["-c:a", "aac", "-b:a", br or "160k"],
            "m4b": ["-c:a", "aac", "-b:a", br or "96k", "-f", "mp4"],
            "aac": ["-c:a", "aac", "-b:a", br or "160k", "-f", "adts"],
            "ogg": ["-c:a", "libvorbis", "-q:a", "5"] if not br else ["-c:a", "libvorbis", "-b:a", br],
            "opus": ["-c:a", "libopus", "-b:a", br or "128k"],
            "flac": ["-c:a", "flac"],
            "wav": ["-c:a", "pcm_s16le"],
            "aiff": ["-c:a", "pcm_s16be"],
            "alac": ["-c:a", "alac"],
        }[to]

    def _ffmpeg_audio(self, j: Job, tmp: Path, src: Path, out: Path, from_video: bool = False) -> Path:
        info = self._probe(src)
        has_pic = any(s.get("codec_type") == "video" for s in info["streams"]) and not from_video
        keep_pic = has_pic and j.to in ("mp3", "m4a", "m4b", "flac")
        j.stage = f"making {j.to}"

        def cmd(pic: bool) -> list[str]:
            maps = ["-map", "0:a:0"] + (["-map", "0:v:0", "-c:v", "copy", "-disposition:v:0", "attached_pic"] if pic else ["-vn"])
            before: list[str] = []
            filters: list[str] = []
            if j.op == "normalize":
                filters.append("loudnorm=I=-16:TP=-1.5:LRA=11")
            if j.op == "speed" or j.options.get("speed"):
                # atempo accepts 0.5 - 2.0; chain filters for anything beyond that range
                sp = min(max(float(j.options.get("speed") or 1), 0.25), 4.0)
                parts: list[str] = []
                while sp > 2.0:
                    parts.append("atempo=2.0"); sp /= 2.0
                while sp < 0.5:
                    parts.append("atempo=0.5"); sp /= 0.5
                parts.append(f"atempo={sp:.3f}")
                filters.append(",".join(parts))
            if j.op == "fade":
                fi = min(max(float(j.options.get("fade_in") or 2), 0), 120)
                fo = min(max(float(j.options.get("fade_out") or 2), 0), 120)
                if fi:
                    filters.append(f"afade=t=in:st=0:d={fi}")
                if fo:
                    filters.append(f"afade=t=out:st={max(0, (info['duration'] or 0) - fo)}:d={fo}")
            if j.op == "trim" or j.options.get("start") or j.options.get("seconds"):
                start = float(j.options.get("start") or 0)
                seconds = float(j.options.get("seconds") or 0)
                if start > 0:
                    before += ["-ss", str(max(0, start))]
                if seconds > 0:
                    before += ["-t", str(min(seconds, 24 * 3600))]
            audio_filter = ["-af", ",".join(filters)] if filters else []
            return ["ffmpeg", "-hide_banner", "-nostdin", "-y", *before, "-i", str(src), *maps, "-map_metadata", "0",
                    *audio_filter, *self._audio_codec(j.to, j.options),
                    "-threads", "3", "-progress", "pipe:1", "-nostats", str(out)]
        try:
            self._exec(j, cmd(keep_pic), TIMEOUTS["audio"], tmp, info["duration"] or 1)
        except ConvertError as e:
            if not keep_pic or "cancelled" in str(e):
                raise
            out.unlink(missing_ok=True)  # the cover art didn't fit the new file: without it
            self._exec(j, cmd(False), TIMEOUTS["audio"], tmp, info["duration"] or 1)
        return out

    def _ffmpeg_video(self, j: Job, tmp: Path, src: Path, out: Path) -> Path:
        o = j.options
        info = self._probe(src)
        dur = info["duration"] or 1
        height = int(o.get("height") or 0)
        vf = [f"scale=-2:{min(height, 4320)}"] if height > 0 else []
        base = ["ffmpeg", "-hide_banner", "-nostdin", "-y"]
        tail = ["-threads", "3", "-progress", "pipe:1", "-nostats", str(out)]
        if j.to == "gif":
            start, secs = float(o.get("start") or 0), min(float(o.get("seconds") or 15), 120)
            width = int(o.get("width") or 480)
            j.stage = "making a GIF"
            self._exec(j, base + ["-ss", str(start), "-t", str(secs), "-i", str(src), "-vf",
                                  f"fps={int(o.get('fps') or 10)},scale={width}:-2:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse",
                                  "-loop", "0"] + tail, TIMEOUTS["video"], tmp, min(dur, secs))
            return out
        if j.to in ("mp4", "mkv", "mov") and not vf and j.op != "rotate" and category(ext_of(src.name)) == "video":
            j.stage = "copying the streams (fast)"
            try:  # a new box for the same streams: seconds instead of an hour, when the codecs fit
                self._exec(j, base + ["-i", str(src), "-map", "0:v:0", "-map", "0:a?", "-c", "copy"]
                           + (["-movflags", "+faststart"] if j.to in ("mp4", "mov") else []) + tail, TIMEOUTS["video"], tmp, dur)
                return out
            except ConvertError as e:
                if "cancelled" in str(e):
                    raise
                out.unlink(missing_ok=True)
        j.stage = f"encoding {j.to} (slow)"
        if j.to == "webm":
            codec = ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "34", "-row-mt", "1", "-deadline", "good", "-cpu-used", "4", "-c:a", "libopus", "-b:a", "128k"]
        else:
            codec = ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(int(o.get("crf") or 23)), "-pix_fmt", "yuv420p",
                     "-c:a", "aac", "-b:a", "160k"] + (["-movflags", "+faststart"] if j.to in ("mp4", "mov") else [])
        if not vf:
            vf = ["scale=trunc(iw/2)*2:trunc(ih/2)*2"]
        if j.op == "rotate":
            turns = int(o.get("rotate") or 90)
            vf.insert(0, {90: "transpose=1", 180: "transpose=2,transpose=2", 270: "transpose=0"}.get(turns, "transpose=1"))
        self._exec(j, base + ["-i", str(src), "-map", "0:v:0", "-map", "0:a?", "-vf", ",".join(vf), *codec] + tail, TIMEOUTS["video"], tmp, dur)
        return out

    def _cover_video(self, j: Job, tmp: Path, name: str) -> Path:
        audio = next((s.path for s in j.sources if category(ext_of(s.name)) == "audio"), None)
        pic = next((s.path for s in j.sources if category(ext_of(s.name)) == "image"), None)
        if audio is None:
            raise ConvertError("needs an audio file")
        info = self._probe(audio)
        out = tmp / name
        if pic is None:  # the file's own cover art, else a plain dark frame
            if any(s.get("codec_type") == "video" for s in info["streams"]):
                pic = tmp / "cover.png"
                self._exec(j, ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-i", str(audio), "-map", "0:v:0", "-frames:v", "1", str(pic)], 120, tmp)
        j.stage = "making the video"
        pic_in = ["-loop", "1", "-framerate", "1", "-i", str(pic)] if pic else ["-f", "lavfi", "-i", "color=c=0x1c1b1a:s=1280x720:r=1"]
        self._exec(j, ["ffmpeg", "-hide_banner", "-nostdin", "-y", *pic_in, "-i", str(audio), "-map", "0:v", "-map", "1:a",
                       "-vf", "scale='min(1920,iw)':-2,scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast",
                       "-tune", "stillimage", "-r", "1", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart",
                       "-threads", "3", "-progress", "pipe:1", "-nostats", str(out)], TIMEOUTS["video"], tmp, info["duration"] or 1)
        return out

    def _audiobook(self, j: Job, tmp: Path, name: str) -> Path:
        # owner's audio editor: the chapter list can be reordered and renamed from the phone; natural file-name
        # order is only the default. `order` names the files in the wanted sequence, `chapter_titles` names the chapters.
        files = list(j.sources)
        order = j.options.get("order")
        if isinstance(order, list) and len(order) == len(files) and {str(x) for x in order} == {s.name for s in files}:
            by_name = {s.name: s for s in files}
            files = [by_name[str(x)] for x in order]
        elif j.options.get("sort", True):
            files.sort(key=lambda s: _natural(s.name))
        titles = j.options.get("chapter_titles")
        titles = [str(x) for x in titles] if isinstance(titles, list) else []
        j.stage = "reading the chapters"
        meta = [";FFMETADATA1", f"title={_meta(j.options.get('title') or Path(name).stem)}"]
        if j.options.get("author"):
            meta.append(f"artist={_meta(j.options['author'])}")
        t = 0.0
        total = 0.0
        lst = []
        for i, s in enumerate(files):
            d = self._probe(s.path)["duration"]
            if d <= 0:
                raise ConvertError(f"{s.name}: can't read its length")
            start, t = t, t + d
            label = titles[i] if i < len(titles) and titles[i].strip() else Path(s.name).stem
            meta += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(start * 1000)}", f"END={int(t * 1000)}", f"title={_meta(label)}"]
            lst.append("file '" + str(s.path).replace("'", "'\\''") + "'")
            total = t
        (tmp / "chapters.txt").write_text("\n".join(meta) + "\n", encoding="utf-8")
        (tmp / "list.txt").write_text("\n".join(lst) + "\n", encoding="utf-8")
        cover = next((s.path for s in j.sources if category(ext_of(s.name)) == "image"), None)
        out = tmp / name
        j.stage = f"joining {len(files)} files"
        cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-f", "concat", "-safe", "0", "-i", "list.txt", "-i", "chapters.txt"]
        cmd += (["-i", str(cover)] if cover else [])
        cmd += ["-map", "0:a", "-map_metadata", "1", "-map_chapters", "1"] + (["-map", "2:v", "-c:v", "mjpeg", "-disposition:v:0", "attached_pic"] if cover else [])
        cmd += self._audio_codec(j.to if j.to in AUDIO_OUT else "m4b", j.options) + ["-threads", "3", "-progress", "pipe:1", "-nostats", str(out)]
        self._exec(j, cmd, TIMEOUTS["audiobook"], tmp, total)
        return out

    # --- pictures (Pillow in a child process, so the memory cap and the timeout hold)
    def _pillow(self, j: Job, tmp: Path, what: str, paths: list[Path], out: Path) -> Path:
        j.stage = "converting the picture" if what == "image" else f"putting {len(paths)} pictures into a PDF"
        spec = {"what": what, "src": [str(p) for p in paths], "out": str(out), "to": j.to, "options": j.options}
        (tmp / "spec.json").write_text(json.dumps(spec))
        self._exec(j, [sys.executable, "-I", str(Path(__file__).resolve()), "_pillow", str(tmp / "spec.json")], TIMEOUTS["image"], tmp)
        return out

    # --- pdf
    def _pdf(self, j: Job, tmp: Path, src: Path, stem: str) -> Path:
        if j.op == "compress":
            j.stage = "making the PDF smaller"
            out = tmp / f"{stem} smaller.pdf"
            q = {"screen": "/screen", "ebook": "/ebook", "printer": "/printer"}.get(str(j.options.get("quality") or "ebook"), "/ebook")
            self._exec(j, ["gs", "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.5",
                           f"-dPDFSETTINGS={q}", f"-sOutputFile={out}", str(src)], TIMEOUTS["pdf"], tmp)
            if out.exists() and out.stat().st_size >= src.stat().st_size:
                raise ConvertError("this PDF is already as small as it gets")
            return out
        if j.op == "split":
            j.stage = "one PDF per page"
            pages = tmp / "pages"
            pages.mkdir()
            self._exec(j, ["qpdf", "--split-pages", str(src), str(pages / f"{stem} page %d.pdf")], TIMEOUTS["pdf"], tmp)
            return _zip(sorted(pages.iterdir(), key=lambda p: _natural(p.name)), tmp / f"{stem} pages.zip")
        if j.to == "txt":
            j.stage = "reading the text"
            out = tmp / f"{stem}.txt"
            self._exec(j, ["pdftotext", "-layout", "-enc", "UTF-8", str(src), str(out)], TIMEOUTS["pdf"], tmp)
            return out
        if j.to in ("png", "jpg"):
            j.stage = "drawing the pages"
            pages = tmp / "pages"
            pages.mkdir()
            dpi = max(36, min(int(j.options.get("dpi") or 150), 600))
            self._exec(j, ["pdftoppm", "-r", str(dpi), "-png" if j.to == "png" else "-jpeg", str(src), str(pages / stem)], TIMEOUTS["pdf"], tmp)
            got = sorted(pages.iterdir(), key=lambda p: _natural(p.name))
            if len(got) == 1:
                return got[0].rename(tmp / f"{stem}.{j.to}")
            return _zip(got, tmp / f"{stem} pages ({j.to}).zip")
        raise ConvertError("can't do that with a PDF")

    def _pdf_merge(self, j: Job, tmp: Path, name: str) -> Path:
        j.stage = f"merging {len(j.sources)} PDFs"
        out = tmp / name
        self._exec(j, ["qpdf", "--empty", "--pages", *[str(s.path) for s in j.sources], "--", str(out)], TIMEOUTS["pdf"], tmp)
        return out

    # --- documents (LibreOffice / pandoc)
    def _soffice(self, j: Job, tmp: Path, src: Path, to: str) -> Path:
        filt = {"txt": "txt:Text (encoded):UTF8", "csv": "csv:Text - txt - csv (StarCalc):44,34,76,1", "html": "html",
                "docx": "docx:MS Word 2007 XML", "xlsx": "xlsx:Calc MS Excel 2007 XML", "pptx": "pptx:Impress MS PowerPoint 2007 XML"}.get(to, to)
        outdir = tmp / f"lo-{to}"
        outdir.mkdir(exist_ok=True)
        prof = self.work / "lo-profile"
        exe = shutil.which("soffice") or shutil.which("libreoffice") or "soffice"
        j.stage = f"LibreOffice: making {to}"
        self._exec(j, [exe, "--headless", "--norestore", "--nolockcheck", "--nodefault", f"-env:UserInstallation=file://{prof}",
                       "--convert-to", filt, "--outdir", str(outdir), str(src)], TIMEOUTS["doc"], tmp, env={"HOME": str(self.work)})
        got = [p for p in outdir.iterdir() if p.is_file()]
        if not got:
            raise ConvertError("LibreOffice made no file (is the document damaged or protected?)")
        return got[0]

    def _pandoc(self, j: Job, tmp: Path, src: Path, ext: str, to: str, out: Path) -> Path:
        j.stage = f"pandoc: making {to}"
        frm = {"md": "markdown", "txt": "markdown", "htm": "html"}.get(ext, ext)
        fmt = {"txt": "plain", "md": "markdown"}.get(to, to)
        extra = ["--standalone", "--embed-resources"] if to == "html" else []
        self._exec(j, ["pandoc", "-f", frm, "-t", fmt, *extra, "-o", str(out), str(src)], TIMEOUTS["doc"], tmp)
        return out

    def _document(self, j: Job, tmp: Path, src: Path, ext: str, stem: str) -> Path:
        to = j.to
        final = tmp / f"{stem}.{to}"
        if ext in MD + ("md",) or ext == "epub" or to == "epub":
            if to == "pdf":
                mid = self._pandoc(j, tmp, src, ext, "docx", tmp / f"{stem}.docx")
                return self._soffice(j, tmp, mid, "pdf")
            if to == "epub" and ext in ("doc", "rtf"):
                src, ext = self._soffice(j, tmp, src, "docx"), "docx"
            return self._pandoc(j, tmp, src, ext, to, final)
        out = self._soffice(j, tmp, src, to)
        return out


def _kill(p: subprocess.Popen) -> None:
    try:
        if os.name == "posix" and hasattr(os, "killpg"):
            os.killpg(p.pid, signal.SIGKILL)
        else:
            p.kill()                                             # Windows has no process groups here
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _natural(s: str) -> list[Any]:
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", s)]


def _file_stem(s: Any) -> str:  # noqa: ANN401
    return re.sub(r"[\x00-\x1f/\\]", "_", str(s)).strip()[:120]


def _meta(s: Any) -> str:  # noqa: ANN401
    return re.sub(r"([=;#\\\n])", r"\\\1", str(s)[:200])      # cut first: a cut escape would swallow the next line


def _zip(files: list[Path], out: Path) -> Path:
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(f, f.name)
    return out


# --------------------------------------------------------------------------- the Pillow child process
def _pillow_main(spec_path: str) -> int:
    from PIL import Image, ImageOps

    try:
        import pillow_heif  # type: ignore[import-not-found]
        pillow_heif.register_heif_opener()
    except Exception:  # noqa: BLE001
        pass
    Image.MAX_IMAGE_PIXELS = 200_000_000
    spec = json.loads(Path(spec_path).read_text())
    o = spec.get("options") or {}
    to = spec["to"]
    biggest = int(o.get("max") or 0)
    quality = max(1, min(int(o.get("quality") or (80 if spec["what"] == "image" else 85)), 100))

    def prep(im: Any, rgb: bool) -> Any:  # noqa: ANN401
        im = ImageOps.exif_transpose(im)
        if biggest > 0 and max(im.size) > biggest:
            im.thumbnail((biggest, biggest), Image.LANCZOS)
        if rgb and im.mode != "RGB":
            if im.mode in ("RGBA", "LA", "P", "PA"):
                im = im.convert("RGBA")
                bg = Image.new("RGB", im.size, (255, 255, 255))
                bg.paste(im, mask=im.split()[-1])
                return bg
            return im.convert("RGB")
        return im

    if spec["what"] == "images_pdf":
        pages = []
        for p in spec["src"]:
            with Image.open(p) as im:
                pages.append(prep(im, True).copy())
        if not pages:
            return 2
        pages[0].save(spec["out"], "PDF", save_all=True, append_images=pages[1:], resolution=150.0, quality=quality)
        return 0
    with Image.open(spec["src"][0]) as im:
        fmt = {"jpg": "JPEG", "png": "PNG", "webp": "WEBP", "gif": "GIF", "bmp": "BMP", "tiff": "TIFF", "heic": "HEIF", "avif": "AVIF", "pdf": "PDF"}[to]
        animated = getattr(im, "is_animated", False) and to in ("gif", "webp") and not biggest
        if animated:
            im.save(spec["out"], fmt, save_all=True, quality=quality, loop=0)
            return 0
        img = prep(im, to in ("jpg", "pdf", "bmp", "heic"))
        kw: dict[str, Any] = {}
        if to in ("jpg", "webp", "heic", "avif"):
            kw["quality"] = quality
        if to == "jpg":
            kw.update(optimize=True, progressive=True)
            exif = im.getexif()
            if exif:
                exif.pop(0x0112, None)  # turned upright already
                kw["exif"] = exif.tobytes()
        if to == "png":
            kw["optimize"] = True
        if to == "gif" and img.mode not in ("P", "L"):
            img = img.convert("RGB").quantize(256)
        if to == "pdf":
            kw["resolution"] = 150.0
        img.save(spec["out"], fmt, **kw)
    return 0


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "_pillow":
    sys.exit(_pillow_main(sys.argv[2]))
