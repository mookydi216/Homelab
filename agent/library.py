"""Photo/file auto-sync + gallery support for a profile's cloud (Pillars 3 + 4).

* **Sync keys** - a phone signs in to its profile once and gets a long-lived, per-device key, so the
  background sync worker can upload while nobody is looking (profile sessions are short-lived and in
  memory only). Keys are stored hashed, can be listed and revoked, and only grant that profile's cloud.
* **Chunked upload** - the encrypted channel caps one request at 4 MB, so files arrive in pieces
  appended to `<name>.part` and are renamed into place only when every byte is there (a dropped
  connection never leaves a half photo in the gallery). The original bytes are stored untouched.
* **Duplicate check** - the phone asks which of its files the server lacks (same path + size = have).
* **Library index + thumbnails** - newest-first list of the profile's photos/videos, and small
  cached JPEG thumbnails (Pillow), so a gallery never downloads full-size originals to scroll.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

import jsonfile

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".dng"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".3gp", ".mkv", ".webm", ".avi"}
CHUNK_MAX = 3 * 1024 * 1024  # under the 4 MB envelope cap, with room for the header


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def kind_of(name: str) -> str:
    ext = os.path.splitext(name)[1].lower()
    return "image" if ext in IMAGE_EXT else "video" if ext in VIDEO_EXT else "file"


CATEGORIES = ("photo", "video", "screenshot")
# Folder names (lower case, matched as a prefix of a path part) and file-name starts that Android, iOS and desktop use for screenshots.
_SHOT_DIRS = ("screenshot", "screen shot", "screen capture", "captura de ecr", "captura de pantalla", "capturas de ecr", "capturas de pantalla",
              "capture d", "captures d", "bildschirmfoto", "schermafbeelding", "schermopname")
_SHOT_NAME = re.compile(r"^(screenshot|screen[ _-]?shot|screen[ _-]?capture|captura de (ecr|pantalla)|capture d.?[ée]cran|bildschirmfoto|schermafbeelding)", re.I)
_IOS_SHOT = re.compile(r"^img_\d+\.png$", re.I)  # weak hint: iPhones save screenshots as IMG_1234.PNG (their photos are HEIC/JPG)


def category(rel: str, kind: str) -> str:
    """`photo` | `video` | `screenshot` from the path alone (no file reads, so it is cheap to cache): a video by its kind; an image is a
    screenshot when a folder or the file name says so (Screenshots/, Screenshot_2026..., Captura de ecrã..., Screen Shot..., iOS IMG_n.PNG)."""
    if kind == "video":
        return "video"
    parts = rel.replace("\\", "/").split("/")
    name = parts[-1]
    if any(p.lower().startswith(_SHOT_DIRS) for p in parts[:-1]) or _SHOT_NAME.match(name) or _IOS_SHOT.match(name):
        return "screenshot"
    return "photo"


class SyncKeys:
    """Long-lived per-device keys that act as a profile login for background sync only."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.keys: dict[str, dict[str, Any]] = {}
        try:
            if self.path.exists():
                self.keys = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.keys = {}

    def _save(self) -> None:
        jsonfile.save(self.path, self.keys, indent=1, private=False)

    def bind(self, profile: str, device_id: str, device_name: str = "") -> str:
        """Issue a key for (profile, device). Re-binding the same device replaces its old key."""
        for k in [k for k, v in self.keys.items() if v["profile"] == profile and v["device"] == device_id]:
            self.keys.pop(k)
        key = "sk_" + secrets.token_urlsafe(32)
        self.keys[_sha(key)] = {"profile": profile, "device": device_id, "name": device_name[:60],
                                "created": int(time.time()), "last": 0}
        self._save()
        return key

    def resolve(self, key: str) -> str | None:
        """The profile this key may sync into, or None."""
        if not key.startswith("sk_"):
            return None
        v = self.keys.get(_sha(key))
        if v is None:
            return None
        now = int(time.time())
        if now - v.get("last", 0) > 300:  # throttle the bookkeeping write
            v["last"] = now
            self._save()
        return v["profile"]

    def list(self, profile: str | None = None) -> list[dict[str, Any]]:
        return [{"id": k[:16], **v} for k, v in self.keys.items() if profile is None or v["profile"] == profile]

    def revoke(self, kid: str) -> bool:
        hit = [k for k in self.keys if k.startswith(kid)] if len(kid) >= 8 else []
        for k in hit:
            self.keys.pop(k)
        if hit:
            self._save()
        return bool(hit)


def missing(resolve: Callable[[str], Path], items: list[dict[str, Any]]) -> list[str]:
    """Paths from `items` ([{p, size}]) the server doesn't already hold with the same size."""
    out = []
    for it in items[:2000]:
        rel = str(it.get("p", ""))
        try:
            f = resolve(rel)
        except Exception:  # noqa: BLE001 - unsafe path: just say "missing" and let the upload refuse it
            out.append(rel)
            continue
        if not (f.is_file() and f.stat().st_size == int(it.get("size", -1))):
            out.append(rel)
    return out


def write_chunk(dst: Path, offset: int, data: bytes, total: int, mtime: float | None = None) -> dict[str, Any]:
    """Append one piece at `offset` to `<dst>.part`; move into place once `total` bytes are there.

    Idempotent for retries: a chunk for an offset already written is accepted again (the part file
    is truncated to `offset` first), and the reply always says how much the server holds.
    """
    if len(data) > CHUNK_MAX:
        raise ValueError("chunk too large")
    if offset < 0 or total < 0 or offset + len(data) > total:
        raise ValueError("bad offset/total")
    part = dst.with_name(dst.name + ".part")
    dst.parent.mkdir(parents=True, exist_ok=True)
    have = part.stat().st_size if part.exists() else 0
    if offset > have:
        return {"done": False, "have": have}  # a gap: client resumes from `have`
    with open(part, "r+b" if part.exists() else "wb") as fh:
        fh.truncate(offset)
        fh.seek(offset)
        fh.write(data)
    have = offset + len(data)
    if have == total:
        os.replace(part, dst)
        if mtime:
            os.utime(dst, (mtime, mtime))
        return {"done": True, "have": have}
    return {"done": False, "have": have}


class Library:
    """Newest-first media index of a profile folder, plus cached thumbnails."""

    def __init__(self, thumbs_dir: str | os.PathLike[str]) -> None:
        self.thumbs = Path(thumbs_dir)
        self._cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    def index(self, root: Path, kind: str = "", ttl: float = 30.0, cat: str = "") -> list[dict[str, Any]]:
        """Newest first.  `kind` is the old filter (image | video); `cat` the new one (photo | video | screenshot).  Every item carries both."""
        if kind in CATEGORIES:                 # a client may send the category as `kind`
            kind, cat = "", cat or kind
        key = str(root)
        hit = self._cache.get(key)
        if hit is None or time.time() - hit[0] > ttl:
            items = []
            if root.is_dir():
                for dirpath, dirs, files in os.walk(root):
                    dirs[:] = [d for d in dirs if not d.startswith(".")]  # skip .trash etc.
                    for n in files:
                        k = kind_of(n)
                        if k == "file" or n.endswith(".part"):
                            continue
                        f = Path(dirpath) / n
                        try:
                            st = f.stat()
                        except OSError:
                            continue
                        rel = f.relative_to(root).as_posix()
                        items.append({"p": rel, "size": st.st_size, "mtime": int(st.st_mtime), "kind": k, "cat": category(rel, k)})
            items.sort(key=lambda i: -i["mtime"])
            self._cache[key] = (time.time(), items)
            hit = self._cache[key]
        return [i for i in hit[1] if (not kind or i["kind"] == kind) and (not cat or i["cat"] == cat)]

    def counts(self, root: Path) -> dict[str, int]:
        """How many of each category the folder holds (for the filter badges); cached with the index."""
        items = self.index(root)
        out = {"all": len(items), **{c: 0 for c in CATEGORIES}}
        for i in items:
            out[i["cat"]] += 1
        return out

    def invalidate(self, root: Path) -> None:
        self._cache.pop(str(root), None)

    def thumbnail(self, src: Path, size: int = 320, ffmpeg: str | None = None, ffprobe: str | None = None) -> bytes:
        """A small JPEG of an image (needs Pillow) or of a frame of a video (needs ffmpeg), cached on
        disk by path + mtime + size."""
        size = max(64, min(int(size), 1024))
        st = src.stat()
        name = _sha(f"{src}|{st.st_mtime}|{st.st_size}|{size}")[:32] + ".jpg"
        cached = self.thumbs / name
        if cached.exists():
            return cached.read_bytes()
        if kind_of(src.name) == "video":
            import video

            if not ffmpeg:
                raise video.VideoError("video thumbnails need ffmpeg on the server")
            self.thumbs.mkdir(parents=True, exist_ok=True)
            video.thumbnail(src, cached, size, ffmpeg, ffprobe)
            return cached.read_bytes()
        data = image_thumb(src, size)
        self.thumbs.mkdir(parents=True, exist_ok=True)
        tmp = cached.with_suffix(f".{threading.get_ident()}.tmp")   # the gallery may ask for one picture twice at once
        tmp.write_bytes(data)
        os.replace(tmp, cached)
        return data


def image_thumb(src: Path, size: int = 320, quality: int = 78) -> bytes:
    """A picture shrunk to fit `size` x `size` as JPEG bytes, stood upright (phone photos are often stored sideways
    plus an EXIF flag). HEIC works when pillow-heif is installed. Needs Pillow (ImportError otherwise).
    The one thumbnail maker: the library, the file browser and photo search all use it."""
    from PIL import Image, ImageOps  # imported lazily: the agent runs without Pillow too

    try:
        import pillow_heif  # type: ignore  # optional: HEIC support

        pillow_heif.register_heif_opener()
    except Exception:  # noqa: BLE001
        pass
    with Image.open(src) as im:
        im.draft("RGB", (size, size))  # JPEG: decode at a reduced size (much faster)
        im = ImageOps.exif_transpose(im)
        im.thumbnail((size, size))
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=quality)
        return buf.getvalue()


# --------------------------------------------------------------------------- status helpers
CAT_LABELS = {"photo": "photos", "video": "videos", "screenshot": "screenshots"}


def cat_label(cat: str) -> str:
    """A friendly plural label for a gallery category."""
    return CAT_LABELS.get(str(cat), str(cat or "items"))


def counts_text(counts: dict[str, int]) -> str:
    """A one-line gallery count summary: '12 photos · 3 videos · 2 screenshots'."""
    c = counts or {}
    bits = [f"{c.get(k, 0)} {CAT_LABELS[k]}" for k in CATEGORIES if c.get(k, 0)]
    return " · ".join(bits) if bits else "no items"


def badge_counts(counts: dict[str, int]) -> list[dict[str, Any]]:
    """Filter badges for the gallery, always including 'all' plus the three categories."""
    c = counts or {}
    out = [{"id": "all", "text": "All", "count": int(c.get("all", 0))}]
    for k in CATEGORIES:
        out.append({"id": k, "text": CAT_LABELS[k].title(), "count": int(c.get(k, 0))})
    return out


def item_line(item: dict[str, Any]) -> str:
    """One line for a gallery item: name, category and size."""
    i = item or {}
    name = str(i.get("name") or i.get("rel") or "?")
    size = int(i.get("size") or 0)
    kb = size / 1024
    sz = f"{kb / 1024:.1f} MB" if kb >= 1024 else f"{kb:.0f} KB"
    return f"{name} - {cat_label(i.get('cat'))[:-1] if i.get('cat') else 'item'} - {sz}"


def by_category(items: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group gallery items by their category, for a grouped view."""
    out: dict[str, list[dict[str, Any]]] = {}
    for i in items or []:
        out.setdefault(i.get("cat") or "photo", []).append(i)
    return out
