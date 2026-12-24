"""Startup pictures for the handhelds: photos picked on the phone, one shared list; each handheld chooses from it itself.

Kept as plain JPEGs in <retro>/startup, named <id>.jpg, with their names in list.json."""

from __future__ import annotations

import hashlib
import io
import re
import threading
import time
from pathlib import Path
from typing import Any

import jsonfile

MAX = 40            # pictures
LONGEST = 1920      # pixels; no handheld here has a bigger screen
ID = re.compile(r"^[0-9a-f]{16}$")


class StartupPictures:
    def __init__(self, root: str | Path) -> None:
        self.dir = Path(root) / "startup"
        self.index = self.dir / "list.json"
        self._lock = threading.Lock()

    def _load(self) -> list[dict[str, Any]]:
        rows = (jsonfile.load(self.index, {}) or {}).get("pictures") or []
        return [r for r in rows if ID.match(str(r.get("id"))) and (self.dir / f"{r['id']}.jpg").is_file()]

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return self._load()

    def add(self, data: bytes, name: str = "") -> dict[str, Any]:
        """ValueError = not a picture, or the list is full. The same picture twice is one entry."""
        from PIL import Image, ImageOps
        try:
            im = Image.open(io.BytesIO(data))
            if im.width * im.height > 60_000_000:
                raise ValueError("that picture is too big")
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((LONGEST, LONGEST))
        except (OSError, SyntaxError, Image.DecompressionBombError):
            raise ValueError("that file is not a picture") from None
        out = io.BytesIO()
        im.save(out, "JPEG", quality=92)      # a new file: no camera or location details go along
        blob = out.getvalue()
        pid = hashlib.sha256(blob).hexdigest()[:16]
        name = " ".join("".join(c if c.isprintable() else " " for c in name).split())[:40] or "Picture"
        with self._lock:
            rows = self._load()
            old = next((r for r in rows if r["id"] == pid), None)
            if old:
                return old
            if len(rows) >= MAX:
                raise ValueError(f"{MAX} pictures are the most - remove one first")
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / f".{pid}.tmp"
            tmp.write_bytes(blob)
            tmp.replace(self.dir / f"{pid}.jpg")
            row = {"id": pid, "name": name, "w": im.width, "h": im.height, "size": len(blob), "at": int(time.time())}
            jsonfile.save(self.index, {"pictures": [*rows, row]}, indent=1, private=False)
        return row

    def read(self, pid: str) -> bytes | None:
        try:
            return (self.dir / f"{pid}.jpg").read_bytes() if ID.match(pid) else None
        except OSError:
            return None

    def remove(self, pid: str) -> bool:
        with self._lock:
            rows = self._load()
            if not any(r["id"] == pid for r in rows):
                return False
            jsonfile.save(self.index, {"pictures": [r for r in rows if r["id"] != pid]}, indent=1, private=False)
            (self.dir / f"{pid}.jpg").unlink(missing_ok=True)
        return True
