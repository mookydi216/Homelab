"""Where thousands of PC games keep their saves (2026-12-17, owner: "make the agent automatically look for more
possible games").

The community Ludusavi manifest (github.com/mtkennerly/ludusavi-manifest, MIT) lists the save locations of ~10 000
games, whatever store sold them. Once a week the agent downloads it and keeps only what it can use here: Windows save
files ("save" tag, os windows or any) under a Windows user folder - <home>, <winAppData>, <winLocalAppData>,
<winDocuments>. Paths inside a game's own install folder (<base>/<root>) are left out: those move with the game.

The YAML is ~18 MB, so it is read line by line (no full parse, low memory). The result is a small JSON index:
[[game name, folder relative to the user folder, glob pattern inside it], ...].
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from pathlib import Path
from typing import Any

URL = "https://raw.githubusercontent.com/mtkennerly/ludusavi-manifest/master/data/manifest.yaml"
WEEK = 7 * 86400
PREFIX = {"<home>": "", "<winAppData>": "AppData/Roaming", "<winLocalAppData>": "AppData/Local",
          "<winDocuments>": "Documents"}
WILD = re.compile(r"[*?\[]")


def _unquote(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        s = s[1:-1]
        s = s.replace("''", "'") if s and "'" in s else s
    return s


def parse(lines: Any) -> list[list[str]]:  # noqa: ANN401
    """Line-by-line reader for the manifest's regular layout (game: / files: / "path": / tags: / when:)."""
    out: list[list[str]] = []
    game, in_files, path, tags, oses, sub = "", False, "", [], [], ""

    def flush() -> None:
        if game and path and ("save" in tags) and (not oses or "windows" in oses):
            rel = path
            for ph, repl in PREFIX.items():
                if rel.startswith(ph + "/"):
                    rel = (repl + "/" if repl else "") + rel[len(ph) + 1:]
                    break
            else:
                return
            if "<" in rel.replace("<storeUserId>", "").replace("<osUserName>", ""):
                return   # <base>, <game> etc. inside the path: not a fixed user-folder location
            rel = rel.replace("<storeUserId>", "*")
            parts = rel.split("/")
            fixed = []
            for p in parts:
                if WILD.search(p) or p == "<osUserName>":
                    break
                fixed.append(p)
            rest = parts[len(fixed):]
            if len(fixed) < 2:      # e.g. just "AppData/Roaming": far too wide to be one game's folder
                return
            out.append([game, "/".join(fixed), "/".join(rest)])

    for raw in lines:
        line = raw.rstrip("\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        ind = len(line) - len(line.lstrip(" "))
        text = line.strip()
        if ind == 0 and text.endswith(":"):
            flush()
            game, in_files, path, tags, oses, sub = _unquote(text[:-1]), False, "", [], [], ""
        elif ind == 2:
            flush()
            path, tags, oses, sub = "", [], [], ""
            in_files = text == "files:"
        elif in_files and ind == 4 and text.endswith(":"):
            flush()
            path, tags, oses, sub = _unquote(text[:-1]), [], [], ""
        elif in_files and path and ind == 6:
            sub = text[:-1] if text.endswith(":") else ""
        elif in_files and path and ind >= 8:
            if sub == "tags" and text.startswith("- "):
                tags.append(text[2:].strip())
            elif sub == "when":
                m = re.search(r"os:\s*(\w+)", text)
                if m:
                    oses.append(m.group(1))
    flush()
    return out


def index(cache: Path, fetch: bool = True) -> list[list[str]]:
    """The cached index; refreshed weekly (a failed download keeps the old one)."""
    try:
        if cache.is_file() and (not fetch or time.time() - cache.stat().st_mtime < WEEK):
            return json.loads(cache.read_text())
    except (OSError, ValueError):
        pass
    if not fetch:
        return []
    try:
        req = urllib.request.Request(URL, headers={"User-Agent": "homelab-agent"})
        with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310 - fixed https URL
            rows = parse(line.decode("utf-8", "replace") for line in r)
        if len(rows) > 1000:
            tmp = cache.with_suffix(".tmp")
            tmp.write_text(json.dumps(rows))
            tmp.replace(cache)
            return rows
    except Exception:  # noqa: BLE001 - offline: keep what we had
        pass
    try:
        return json.loads(cache.read_text())
    except (OSError, ValueError):
        return []


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.lower())[:60] or "game"
