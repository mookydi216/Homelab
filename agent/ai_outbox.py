"""Files the AI sends to the owner's phone (owner 2026-11-30).

"Add a way for the agent to send photos, files, APKs etc. to the Local AI app or page, like in the Claude Code app,
so I can just download it from there."

* ``send(path)`` copies (hard-links when possible) one file into the shared chat-attachment outbox and remembers it.
  Only files under the owner's home and ``/fast`` are accepted, up to 2 GB.
* The agent can call it three ways: the ``send-to-phone <file>`` command (tools/send-to-phone, for OpenCode's
  shell tool and anything else), ``POST /v1/ai/outbox {path}``, or a line ``[[send: /full/path]]`` in its reply
  (``extract_sends`` turns those lines into files and removes them from the visible text).
* ``since(t)`` gives the files sent after ``t``: an agent answer that is running picks them up and the phone shows
  them as cards with a Download button in that answer (the existing chat attachment rendering).
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Any

import chat_attachments
import jsonfile

ALLOWED_ROOTS = (Path.home(), Path("/fast"))
_SEND_LINE = re.compile(r"^[ \t]*\[\[\s*send\s*:\s*(.+?)\s*\]\][ \t]*$", re.M | re.I)
_LOCK = threading.Lock()
_STATE: Path | None = None      # set by the routes from CONFIG_PATH.parent / "ai-outbox.json"
_KEEP = 200

PROMPT = (
    "You can send files to the owner's phone. When you create or find a file the owner may want (a photo, a "
    f"document, an APK, a video, a zip), run `{Path.home()}/.local/bin/send-to-phone /full/path/to/file` in the shell — or write a line "
    "`[[send: /full/path/to/file]]` on its own in your answer — and it appears in this chat with a Download button. "
    "Use it whenever the owner asks for a file or when the result of your work is a file. Only files under the "
    "home folder or /fast can be sent, up to 2 GB. When the owner asks for a file he already has (\"send me the "
    f"dentist invoice\", \"the photo of the cat\"), run `{Path.home()}/.local/bin/homelab-find his words`: it "
    "searches his files, documents, books and photos and sends a clear match by itself, or lists the best paths.")


def _allowed(p: Path) -> bool:
    try:
        rp = p.resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    return any(rp == r.resolve() or r.resolve() in rp.parents for r in ALLOWED_ROOTS)


def _load() -> list[dict[str, Any]]:
    if _STATE is None:
        return []
    data = jsonfile.load(_STATE, [])
    return data if isinstance(data, list) else []


def send(path: str, caption: str = "", chat: str = "") -> dict[str, Any]:
    """Register one file; returns its chat row {aid, name, size, mime, at, caption}. Raises ValueError."""
    p = Path(str(path or "").strip()).expanduser()
    if not str(path or "").strip() or not p.is_absolute():
        raise ValueError("give the full path of the file")
    if not p.is_file():
        raise ValueError(f"no such file: {p}")
    if not _allowed(p):
        raise ValueError("only files under the home folder or /fast can be sent")
    row = chat_attachments.add_file(p.resolve())
    row.update(at=time.time(), caption=str(caption or "")[:300], chat=str(chat or "")[:64])
    with _LOCK:
        rows = _load()
        rows.append(row)
        if _STATE is not None:
            jsonfile.save(_STATE, rows[-_KEEP:])
    return row


def recent(limit: int = 50) -> list[dict[str, Any]]:
    with _LOCK:
        return list(reversed(_load()))[:max(1, min(int(limit), _KEEP))]


def since(t: float) -> list[dict[str, Any]]:
    """Files sent at or after ``t`` (oldest first) - what a running answer should show."""
    with _LOCK:
        return [r for r in _load() if float(r.get("at") or 0) >= float(t or 0)]


def extract_sends(text: str) -> tuple[str, list[dict[str, Any]], list[str]]:
    """Turn ``[[send: /path]]`` lines into sent files. Returns (text without those lines, rows, errors)."""
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    for m in _SEND_LINE.finditer(str(text or "")):
        try:
            rows.append(send(m.group(1).strip().strip("`'\"")))
        except ValueError as e:
            errors.append(str(e))
    clean = _SEND_LINE.sub("", str(text or "")) if rows or errors else str(text or "")
    return re.sub(r"\n{3,}", "\n\n", clean).strip() if (rows or errors) else clean, rows, errors


def as_job_fields(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Split rows into the chat job's ``images`` / ``files`` lists (the phone renders both, with Download)."""
    out: dict[str, list[dict[str, Any]]] = {"images": [], "files": []}
    for r in rows:
        view = {k: r[k] for k in ("aid", "name", "size", "mime") if k in r}
        (out["images"] if str(r.get("mime") or "").startswith("image/") else out["files"]).append(view)
    return out
