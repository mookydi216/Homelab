"""Saving state files safely: write a unique temporary file next to it, then swap it in, so a crash
or a second writer never leaves half a file. `private=True` makes it readable by the agent's account
only (on Windows chmod is a no-op; the folder's ACL covers it)."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()
_UMASK = os.umask(0o022)      # can only be read by setting it
os.umask(_UMASK)


def _lock_for(path: Path) -> threading.Lock:
    """One lock per destination inside this process (different temp files cover other processes)."""
    key = str(path.resolve())
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def write_bytes(path: Path, data: bytes) -> None:
    """Replace a user's file in one step, so a crash never leaves half of it; its permissions stay as they were."""
    fd, tmp_name = tempfile.mkstemp(prefix=".hl-", suffix=".tmp", dir=path.parent)   # short: the name itself may be 255 bytes long
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            mode = path.stat().st_mode & 0o7777
        except FileNotFoundError:
            mode = 0o666 & ~_UMASK
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def write(path: str | os.PathLike[str], text: str, private: bool = True) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock_for(path):
        # A fixed `state.tmp` raced: two phone writes could both open it, then the first os.replace()
        # deleted it before the second, giving FileNotFoundError on every later save. mkstemp gives
        # each writer its own file; os.replace() still publishes only a complete file.
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            if private:
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
            os.replace(tmp, path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise


def save(path: str | os.PathLike[str], data: Any, indent: int | None = 1, private: bool = True) -> None:  # noqa: ANN401
    write(path, json.dumps(data, indent=indent), private)


def load(path: str | os.PathLike[str], default: Any = None) -> Any:  # noqa: ANN401
    """The saved data, or `default` when the file is missing or broken."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
