"""Recent Claude Code conversations on this server, for the phone's Claude page (owner, 2026-11-16: "start recent
sessions", all in the background mode that keeps running when the app closes - ~/.local/bin/cbg).

  GET /v1/claude/sessions   {sessions: [{id, title, folder, at, running}]}   newest first, at most 15
Manager devices only. Only reads the session files' first user message (the title); nothing else leaves them.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import Depends

from server_app import app, manager_auth

ROOT = Path.home() / ".claude" / "projects"


def _title(f: Path) -> tuple[str, str]:
    """(first thing the owner typed, the folder it ran in) - read from the start of the file only."""
    title, cwd = "", ""
    try:
        with open(f, encoding="utf-8", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i > 400 or (title and cwd):
                    break
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                cwd = cwd or str(d.get("cwd") or "")
                if not title and d.get("type") == "user":
                    c = (d.get("message") or {}).get("content")
                    if isinstance(c, list):
                        c = " ".join(x.get("text", "") for x in c if isinstance(x, dict) and x.get("type") == "text")
                    t = " ".join(str(c or "").split())
                    if t and not t.startswith("<"):
                        title = t[:90]
    except OSError:
        pass
    return title, cwd


def _running() -> str:
    out = []
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                out.append((p / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace"))
            except OSError:
                pass
    return "\n".join(c for c in out if "claude" in c)


def sessions(limit: int = 15) -> list[dict[str, Any]]:
    files = sorted(ROOT.glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    run = _running()
    rows = []
    for f in files:
        title, cwd = _title(f)
        rows.append({"id": f.stem, "title": title or "(no message yet)", "folder": cwd.replace(str(Path.home()), "~") or f.parent.name,
                     "at": int(f.stat().st_mtime * 1000), "running": f.stem in run})
    return rows


@app.get("/v1/claude/sessions", dependencies=[Depends(manager_auth)])
async def claude_sessions() -> Any:  # noqa: ANN401
    return {"sessions": await asyncio.to_thread(sessions)}
