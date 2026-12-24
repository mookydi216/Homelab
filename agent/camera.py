"""Nikon camera over Wi-Fi (R20): live view, shutter, focus, thumbnails, downloads and stacking.

Uses the open-source `gphoto2` program (libgphoto2, LGPL) over PTP/IP: `gphoto2 --port ptpip:<camera ip>`.
The server has to be on the camera's own Wi-Fi network (the D5500 makes one: usually 192.168.1.1) - or the
camera on the home network if its menu lets it join one. Everything here goes through `run`, which tests replace.
"""

from __future__ import annotations

import re
import shutil
import subprocess

import textfmt
from typing import Any, Callable

Runner = Callable[[list[str], float], tuple[int, bytes]]
FILE_LINE = re.compile(r"^#(\d+)\s+(\S.*?)\s+(?:rd|r-|-d|--)\s+(\d+)\s*(KB|MB|B)\s+(\S+)(?:\s+(\d+))?\s*$")
UNIT = {"B": 1, "KB": 1024, "MB": 1024 * 1024}
FOCUS_STEPS = {"near": "Near", "far": "Far"}


def default_run(argv: list[str], timeout: float) -> tuple[int, bytes]:
    try:
        p = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)
        return p.returncode, p.stdout if p.returncode == 0 else p.stdout + p.stderr
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e).encode()


def parse_files(text: str) -> list[dict[str, Any]]:
    """`gphoto2 --list-files` -> [{id, name, size, mime, t}] for pictures (movies and others are listed too)."""
    out = []
    for line in text.splitlines():
        m = FILE_LINE.match(line.strip())
        if m:
            out.append({"id": int(m.group(1)), "name": m.group(2), "size": int(m.group(3)) * UNIT[m.group(4)],
                        "mime": m.group(5), "t": int(m.group(6) or 0)})
    return out


def size_text(n: int | float) -> str:
    """A picture's size as '2.4 MB' for a file row. One formatter: `textfmt.bytes_text`."""
    return textfmt.bytes_text(n)


def is_jpeg(data: bytes | None) -> bool:
    """Whether bytes start with a JPEG marker (thumbnails / live view)."""
    return (data or b"")[:2] == b"\xff\xd8"


def file_kind(mime: str) -> str:
    """'picture' / 'movie' / 'other' from a gphoto2 MIME type, for a filter chip."""
    m = str(mime or "").lower()
    if m.startswith("image/"):
        return "picture"
    if m.startswith("video/"):
        return "movie"
    return "other"


def filter_files(files: list[dict[str, Any]], kind: str = "all") -> list[dict[str, Any]]:
    """Camera files of one kind ('picture', 'movie', 'all'), newest first by camera time."""
    rows = [f for f in files if kind == "all" or file_kind(f.get("mime", "")) == kind]
    return sorted(rows, key=lambda f: -int(f.get("t") or 0))


def file_summary(files: list[dict[str, Any]]) -> dict[str, Any]:
    """One card for a camera roll: picture / movie counts and the total size."""
    kinds = [file_kind(f.get("mime", "")) for f in files]
    return {"total": len(files), "pictures": kinds.count("picture"), "movies": kinds.count("movie"),
            "others": kinds.count("other"), "bytes": sum(int(f.get("size") or 0) for f in files)}


class Camera:
    def __init__(self, ip: str = "192.168.1.1", run: Runner = default_run, binary: str = "") -> None:
        self.ip, self.run, self.binary = ip, run, binary or shutil.which("gphoto2") or "gphoto2"

    def _cmd(self, *args: str) -> list[str]:
        return [self.binary, "--port", f"ptpip:{self.ip}", *args]

    def installed(self) -> bool:
        return bool(shutil.which(self.binary)) or self.run is not default_run

    def status(self) -> dict[str, Any]:
        if not self.installed():
            return {"installed": False, "connected": False, "hint": "Install gphoto2 on the server (apt install gphoto2)."}
        code, out = self.run(self._cmd("--summary"), 12)
        model = re.search(r"Model:\s*(.+)", out.decode("utf-8", "replace"))
        return {"installed": True, "connected": code == 0, "model": model.group(1).strip() if model else "",
                "hint": "" if code == 0 else "Join the camera's Wi-Fi from this server, turn Wi-Fi on in the camera, and try again."}

    def files(self) -> list[dict[str, Any]]:
        code, out = self.run(self._cmd("--list-files"), 60)
        return parse_files(out.decode("utf-8", "replace")) if code == 0 else []

    def thumbnail(self, n: int) -> bytes | None:
        code, out = self.run(self._cmd("--get-thumbnail", str(int(n)), "--stdout"), 30)
        return out if code == 0 and out[:2] == b"\xff\xd8" else None

    def download(self, n: int) -> bytes | None:
        code, out = self.run(self._cmd("--get-file", str(int(n)), "--stdout"), 180)
        return out if code == 0 and out else None

    def preview(self) -> bytes | None:
        """One live-view frame (JPEG)."""
        code, out = self.run(self._cmd("--capture-preview", "--stdout"), 15)
        return out if code == 0 and out[:2] == b"\xff\xd8" else None

    def capture(self) -> bool:
        """Press the shutter and leave the picture on the camera's card."""
        return self.run(self._cmd("--capture-image"), 60)[0] == 0

    def autofocus(self) -> bool:
        return self.run(self._cmd("--set-config", "autofocusdrive=1"), 20)[0] == 0

    def focus(self, direction: str, step: int = 2) -> bool:
        """Nudge manual focus near / far; `step` 1-3 (small, medium, large)."""
        d = FOCUS_STEPS.get(direction)
        if d is None:
            raise ValueError("focus near or far")
        return self.run(self._cmd("--set-config", f"manualfocusdrive={d} {max(1, min(3, int(step)))}"), 20)[0] == 0
