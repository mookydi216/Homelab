"""Card firmware packages the server offers to the T1000 Companion app, like app updates (apps.py).

Layout: <root>/<board>/<file>.zip (one current package per board; publishing replaces it, the old one is kept as
<file>.zip.prev until the next publish). Boards are named after the build env, e.g. "tracker-t1000-e-lp".
The version comes from the file name (the build stamps it: ...-2.8.1.2611152351.zip), the same way the app reads it.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

CHUNK_MAX = 512 * 1024
_BOARD = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_VERSION = re.compile(r"(\d+\.\d+\.\d+(?:\.[0-9a-f]+)?)")


class FirmwareError(ValueError):
    pass


def board_of(name: str) -> str:
    """'tracker-t1000-e-lp-firmware-tracker-t1000-e-lp-2.8.1.2611152351.zip' -> 'tracker-t1000-e-lp'."""
    m = re.match(r"^(.+?)-firmware-", Path(name).name)
    if not m:
        raise FirmwareError("can't tell the board from the file name (expected <env>-firmware-...zip)")
    return m.group(1)


class FirmwareStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _dir(self, board: str) -> Path:
        if not _BOARD.match(board):
            raise FirmwareError("bad board name")
        return self.root / board

    def _current(self, board: str) -> Path | None:
        d = self._dir(board)
        zips = sorted(d.glob("*.zip")) if d.is_dir() else []
        return zips[-1] if zips else None

    def publish(self, src: str | Path) -> dict[str, Any]:
        src = Path(src)
        if src.suffix.lower() != ".zip":
            raise FirmwareError("Bluetooth updates need the .zip package")
        import zipfile
        with zipfile.ZipFile(src) as z:
            if "manifest.json" not in z.namelist():
                raise FirmwareError("not a firmware update package (no manifest.json inside)")
        board = board_of(src.name)
        d = self._dir(board)
        d.mkdir(parents=True, exist_ok=True)
        dest = d / src.name
        part = d / (src.name + ".part")   # copied first: a full disk must not leave the board without its current package
        try:
            shutil.copyfile(src, part)
            for old in d.glob("*.zip"):
                for p in d.glob("*.prev"):
                    p.unlink()
                old.rename(old.with_name(old.name + ".prev"))
            part.replace(dest)
        finally:
            part.unlink(missing_ok=True)
        return {"board": board, **self.latest(board), "path": str(dest)}

    def latest(self, board: str) -> dict[str, Any]:
        f = self._current(board)
        if f is None:
            return {"board": board, "has_firmware": False}
        data = f.read_bytes()
        m = _VERSION.search(f.name)
        return {"board": board, "has_firmware": True, "name": f.name, "version": m.group(1) if m else "",
                "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    def chunk(self, board: str, offset: int, length: int) -> bytes:
        f = self._current(board)
        if f is None:
            raise FileNotFoundError(board)
        length = max(1, min(int(length), CHUNK_MAX))
        with f.open("rb") as fh:
            fh.seek(max(0, int(offset)))
            return fh.read(length)

    def boards(self) -> list[dict[str, Any]]:
        if not self.root.is_dir():
            return []
        return [self.latest(d.name) for d in sorted(self.root.iterdir()) if d.is_dir()]


# --------------------------------------------------------------------------- status helpers
def version_newer(a: str, b: str) -> bool:
    """Whether firmware version `a` is newer than `b` (numeric parts compared, build stamp ignored on ties)."""
    def parts(v: str) -> list[int]:
        m = _VERSION.search(str(v or ""))
        return [int(x) for x in m.group(1).split(".")[:3]] if m else [0, 0, 0]
    pa, pb = parts(a), parts(b)
    return (pa + [0] * (3 - len(pa))) > (pb + [0] * (3 - len(pb)))


def update_line(info: dict[str, Any]) -> str:
    """One line for a board's firmware card: board, version and size, or 'no firmware'."""
    i = info or {}
    if not i.get("has_firmware"):
        return f"{i.get('board', '?')}: no firmware yet"
    return f"{i.get('board', '?')}: v{i.get('version') or '?'} ({i.get('size', 0) // 1024} KB)"


def boards_summary(boards: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for the firmware store: boards with / without a package."""
    rows = boards or []
    ready = [b for b in rows if b.get("has_firmware")]
    return {"boards": len(rows), "ready": len(ready), "empty": len(rows) - len(ready),
            "text": f"{len(ready)} of {len(rows)} board{'s' if len(rows) != 1 else ''} have firmware"}


def board_label(board: str) -> str:
    """A friendlier board name for a list (the build env name with 'tracker' spelled out)."""
    s = str(board or "")
    return s.replace("tracker-", "Tracker ").replace("-e-", " E ").replace("-lp", " (low power)").replace("-", " ")


def update_available(current: str, offered: str) -> bool:
    """Whether an offered firmware version is newer than the one on the card."""
    return bool(offered) and version_newer(offered, current)


if __name__ == "__main__":  # tiny manual check: python3 firmware_store.py <root>
    import sys
    print(json.dumps(FirmwareStore(Path(sys.argv[1])).boards(), indent=1))
