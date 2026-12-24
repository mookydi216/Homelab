"""Bounded, device-scoped storage for large AI-chat attachments.

A sealed request body is capped at ~1 MB over the public tunnel, so a file up to 1 GB is uploaded as
<=900 KiB chunks through ``/v1/ai/chat/attachment/{aid}/chunk``. The server issues the id; a caller never
chooses a path. Ownership comes from the trusted ``x-device-id`` header that ``secure.py`` sets after
decrypting the envelope, so one paired device cannot read another's upload.
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

MAX_BYTES = 1024 ** 3                 # owner: any file type, up to 1 GB
CHUNK = 900 * 1024                    # stays under secure.py's 4 MB and tunnel_guard's 1 MB body caps
READ_CHUNK = 4 * 1024 * 1024          # one download piece, the same ceiling the other file routes use
DONE_TTL = 24 * 60 * 60               # finished attachments expire after a day
PART_TTL = 2 * 60 * 60                # abandoned partial uploads expire after two hours
MAX_DEVICE_BYTES = 4 * 1024 ** 3      # per-device cap; oldest finished files go first
BASE: Path | None = None              # set by routes_home from CONFIG_PATH.parent
# 2026-11-30 (owner: "the agent can send photos, files, APKs to the Local AI chat"): files the AI sends belong to the
# owner on every paired device, not to one device, so they live under one shared owner key and are kept 30 days.
SHARED_DEV = "__homelab_ai_outbox__"
SHARED_TTL = 30 * 24 * 60 * 60
SHARED_MAX = 2 * 1024 ** 3


def _root() -> Path:
    if BASE is None:
        raise RuntimeError("chat attachment root is not configured")
    return Path(BASE)


def _dev_key(dev: str) -> str:
    return hashlib.sha256(str(dev).encode("utf-8", "replace")).hexdigest()[:32]


def _clean(value: Any, limit: int) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value or "")).strip()
    return text[:limit]


def _meta_file(folder: Path) -> Path:
    return folder / "meta.json"


def _write_meta(folder: Path, meta: dict[str, Any]) -> None:
    tmp = folder / "meta.tmp"
    tmp.write_text(json.dumps(meta), encoding="utf-8")
    os.replace(tmp, _meta_file(folder))


def _load(dev: str, aid: str, shared: bool = True) -> tuple[Path, dict[str, Any]]:
    if not dev:
        raise ValueError("no device id on this request")
    if not re.fullmatch(r"[0-9a-f]{24}", aid or ""):
        raise ValueError("unknown attachment")
    folder = _root() / _dev_key(dev) / aid
    if shared and not _meta_file(folder).exists():
        # a file the AI sent: any of the owner's devices may read it (profile accounts never reach this: see routes)
        alt = _root() / _dev_key(SHARED_DEV) / aid
        if _meta_file(alt).exists():
            folder, dev = alt, SHARED_DEV
    try:
        meta = json.loads(_meta_file(folder).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError("unknown attachment") from None
    if meta.get("dev") != _dev_key(dev):
        raise ValueError("unknown attachment")
    return folder, meta


def add_file(src: Path, name: str = "", mime: str = "") -> dict[str, Any]:
    """Put one server file into the shared outbox (a hard link when possible, else a copy). Returns the chat row."""
    src = Path(src)
    if not src.is_file():
        raise ValueError("not a file")
    size = src.stat().st_size
    if size > SHARED_MAX:
        raise ValueError("files sent to the phone must be 2 GB or smaller")
    aid = secrets.token_hex(12)
    folder = _root() / _dev_key(SHARED_DEV) / aid
    folder.mkdir(parents=True, exist_ok=False)
    blob = folder / "file.bin"
    try:
        os.link(src, blob)
    except OSError:
        shutil.copyfile(src, blob)
    nm = _clean(name or src.name, 180) or "file"
    mt = _clean(mime or mimetypes.guess_type(nm)[0] or ("application/vnd.android.package-archive"
                                                       if nm.lower().endswith(".apk") else "application/octet-stream"), 100)
    now = time.time()
    _write_meta(folder, {"aid": aid, "dev": _dev_key(SHARED_DEV), "name": nm, "size": size, "mime": mt,
                         "sha256": "", "created": now, "finished": now, "done": True, "outbox": True})
    return {"aid": aid, "name": nm, "size": size, "mime": mt}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def start(dev: str, name: Any, size: Any, mime: Any) -> dict[str, Any]:
    """Create a new attachment slot. Only the server chooses the id and the folder."""
    if not dev:
        raise ValueError("no device id on this request")
    try:
        total = int(size)
    except (TypeError, ValueError):
        raise ValueError("invalid file size") from None
    if total < 0 or total > MAX_BYTES:
        raise ValueError("files must be 1 GB or smaller")
    aid = secrets.token_hex(12)
    folder = _root() / _dev_key(dev) / aid
    folder.mkdir(parents=True, exist_ok=False)
    _write_meta(folder, {
        "aid": aid, "dev": _dev_key(dev), "name": _clean(name, 180) or "file",
        "size": total, "mime": _clean(mime, 100) or "application/octet-stream",
        "sha256": "", "created": time.time(), "finished": 0.0, "done": False,
    })
    sweep()
    return {"aid": aid, "chunk": CHUNK, "size": total}


def chunk(dev: str, aid: str, offset: Any, data: bytes, total: Any,
          final: bool = False, sha256: str = "") -> dict[str, Any]:
    """Append one piece. Offsets must be contiguous; the final piece is size- and checksum-verified."""
    folder, meta = _load(dev, aid, shared=False)   # uploads never touch the AI outbox
    if meta["done"]:
        raise ValueError("attachment is already complete")
    try:
        at, total_n = int(offset), int(total)
    except (TypeError, ValueError):
        raise ValueError("invalid upload offset") from None
    if total_n != int(meta["size"]):
        raise ValueError("upload size does not match this attachment")
    if at < 0 or at > total_n or len(data) > CHUNK or at + len(data) > total_n:
        raise ValueError("invalid upload piece")
    part = folder / "file.part"
    have_now = part.stat().st_size if part.exists() else 0
    if at != have_now:
        raise ValueError("send the next piece at offset %d" % have_now)
    with part.open("r+b" if part.exists() else "wb") as fh:
        fh.seek(at)
        fh.write(data)
        fh.truncate(at + len(data))
        fh.flush()
    have = at + len(data)
    done = False
    if final:
        if have != total_n:
            raise ValueError("not all bytes received yet")
        digest = _sha256(part)
        if sha256 and sha256.strip().lower() != digest:
            part.unlink(missing_ok=True)
            raise ValueError("checksum mismatch - upload it again")
        os.replace(part, folder / "file.bin")
        meta.update(done=True, sha256=digest, finished=time.time())
        _write_meta(folder, meta)
        done = True
        sweep()
    return {"aid": aid, "have": have, "done": done}


def info(dev: str, aid: str, shared: bool = True) -> dict[str, Any]:
    """Public metadata for one attachment owned by this device (or sent by the AI, when `shared`)."""
    folder, meta = _load(dev, aid, shared)
    blob = folder / ("file.bin" if meta["done"] else "file.part")
    return {k: meta[k] for k in ("aid", "name", "size", "mime", "sha256", "created", "finished", "done")} | {
        "have": blob.stat().st_size if blob.exists() else 0}


def _range_bounds(rng: str, size: int) -> tuple[int, int] | None:
    """Parse one simple ``bytes=start-end`` request; suffix ranges work too. No multi-range support."""
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", str(rng or "").strip())
    if not m:
        return None
    first, last = m.groups()
    if not first and not last:
        return None
    if not first:
        want = int(last or 0)
        return (max(0, size - want), size - 1) if want > 0 and size else None
    start = int(first)
    end = int(last) if last else size - 1
    if size <= 0 or start >= size or end < start:
        return None
    return start, min(end, size - 1)


def read(dev: str, aid: str, offset: Any = -1, length: Any = READ_CHUNK,
         range_header: str = "", shared: bool = True) -> tuple[bytes, dict[str, str], int]:
    """One bounded piece of a finished upload: ``(bytes, headers, status)``.

    ``offset >= 0`` is the phone's chunk form (capped at READ_CHUNK); an HTTP Range header returns 206.
    The same device check as ``info`` runs first, so a paired device cannot read another's file.
    """
    folder, meta = _load(dev, aid, shared)
    if not meta.get("done"):
        raise ValueError("attachment is not complete yet")
    blob = folder / "file.bin"
    if not blob.exists():
        raise ValueError("attachment is not complete yet")
    size = blob.stat().st_size
    headers = {"accept-ranges": "bytes", "x-file-size": str(size),
               "x-file-name": quote(meta["name"]), "x-file-mime": str(meta.get("mime") or "application/octet-stream")}
    ranged = False
    try:
        want = int(length)
    except (TypeError, ValueError):
        want = READ_CHUNK
    try:
        at = int(offset) if offset is not None else -1
    except (TypeError, ValueError):
        at = -1
    status = 200
    if at >= 0:
        start = min(max(0, at), size)
        end = min(size, start + max(1, min(want, READ_CHUNK))) - 1
        ranged = True
    elif range_header:
        bounds = _range_bounds(range_header, size)
        if bounds is None:
            return b"", {**headers, "content-range": f"bytes */{size}"}, 416
        start, end = bounds[0], min(bounds[1], bounds[0] + READ_CHUNK - 1)
        ranged, status = True, 206
    else:
        start, end = 0, min(size, READ_CHUNK) - 1
    if size <= 0 or end < start:
        return b"", headers, status
    with blob.open("rb") as fh:
        fh.seek(start)
        data = fh.read(end - start + 1)
    if ranged:
        headers["content-range"] = f"bytes {start}-{end}/{size}"
    return data, headers, status


def sweep() -> int:
    """Expire old uploads and cap per-device bytes. Safe to call on every start/final piece."""
    root = _root()
    if not root.exists():
        return 0
    now, removed = time.time(), 0
    for dev_dir in root.iterdir():
        if not dev_dir.is_dir():
            continue
        finished: list[tuple[float, Path, int]] = []
        total = 0
        for folder in dev_dir.iterdir():
            if not folder.is_dir():
                continue
            try:
                meta = json.loads(_meta_file(folder).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                # a folder is made before its meta.json (a big file is copied in between): leave a young one alone
                try:
                    young = now - folder.stat().st_mtime < PART_TTL
                except OSError:
                    continue
                if not young:
                    shutil.rmtree(folder, ignore_errors=True)
                    removed += 1
                continue
            done = bool(meta.get("done"))
            blob = folder / ("file.bin" if done else "file.part")
            stamp = float(meta.get("finished") or meta.get("created") or 0)
            try:
                st = blob.stat()
                size = st.st_size
                if not done:                       # abandoned = no new piece for PART_TTL, however long the upload takes
                    stamp = max(stamp, st.st_mtime)
            except OSError:
                size = 0
            ttl = SHARED_TTL if meta.get("outbox") else (DONE_TTL if done else PART_TTL)
            if now - stamp > ttl:
                shutil.rmtree(folder, ignore_errors=True)
                removed += 1
                continue
            total += size
            if done:
                finished.append((stamp, folder, size))
        for _, folder, size in sorted(finished):   # oldest first
            if total <= MAX_DEVICE_BYTES:
                break
            shutil.rmtree(folder, ignore_errors=True)
            total -= size
            removed += 1
    return removed
