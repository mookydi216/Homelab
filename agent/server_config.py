"""Where the agent keeps its files, and config.toml. Light on purpose: commands such as
`agent.py pair` and `agent.py status` load only this, so they work without the admin-only state files.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import socket
import threading
import tomllib
from pathlib import Path
from typing import Any

import jsonfile

HERE = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("HOMELAB_AGENT_CONFIG", HERE / "config.toml"))
ACCESS_PATH = Path(os.environ.get("HOMELAB_ACCESS", CONFIG_PATH.parent / "access.json"))
SECURITY_PATH = Path(os.environ.get("HOMELAB_SECURITY", CONFIG_PATH.parent / "security.json"))
PROFILES_PATH = Path(os.environ.get("HOMELAB_PROFILES", CONFIG_PATH.parent / "profiles.json"))
MODULES_PATH = Path(os.environ.get("HOMELAB_MODULES", CONFIG_PATH.parent / "modules.json"))
LOCATOR_PATH = Path(os.environ.get("HOMELAB_LOCATOR", CONFIG_PATH.parent / "locator.json"))
SEEN_PATH = Path(os.environ.get("HOMELAB_SEEN", CONFIG_PATH.parent / "seen.json"))
FINDER_TOKEN_PATH = CONFIG_PATH.parent / "finder-token.txt"
WEB_KEY_PATH = CONFIG_PATH.parent / "web-password.json"  # the web UI password, as a salted key only


_WRITE = threading.Lock()  # several requests may change config.toml at the same moment


def _read_text() -> str:
    return CONFIG_PATH.read_text(encoding="utf-8") if CONFIG_PATH.exists() else ""


def _save_text(text: str) -> None:
    """Whole or not at all: a half-written config.toml has no token, and a new token unpairs every phone."""
    if os.name == "nt":  # a new file would lose the permissions that keep other accounts away from the token
        CONFIG_PATH.write_text(text, encoding="utf-8")
    else:
        jsonfile.write(CONFIG_PATH.resolve(), text)


def _quoted(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)  # TOML's basic strings use the same escapes


def set_config_value(key: str, value: str) -> None:
    """Rewrite a top-level `key = \"value\"` line in config.toml (adds it if missing). Always lands
    before the first `[table]` header, and removes any stray copy of the key that ended up inside a
    `[table]` - TOML scoping makes a key inside a table invisible to a top-level CFG.get(), so a value
    trapped there silently reverts to its default. (Found happening for real: adding a never-before-set
    key appended it to the literal end of the file, which lands inside whichever `[table]` is last if
    one follows the top-level keys - `tunnel_allow` got stuck inside `[screen]` this way.)"""
    with _WRITE:
        _save_text(_with_value(_read_text(), key, value))


def _with_value(text: str, key: str, value: str, strays: bool = True) -> str:
    """`strays`: also drop the key from every [table] (not for "token": tables have one of their own)."""
    line = f"{key} = {_quoted(value)}"
    first_table = re.search(r'(?m)^\s*\[', text)
    split_at = first_table.start() if first_table else len(text)
    top, rest = text[:split_at], text[split_at:]
    pattern = re.compile(rf'(?m)^\s*{re.escape(key)}\s*=.*$')
    top = pattern.sub(lambda _: line, top, count=1) if pattern.search(top) else (top.rstrip() + "\n" + line + "\n")
    if strays:
        rest = re.sub(rf'(?m)^\s*{re.escape(key)}\s*=.*\n?', "", rest)
    return top + rest


def set_config_table_value(table: str, key: str, value: Any) -> None:  # noqa: ANN401
    """Set `key` inside `[table]` in config.toml (creating the table if needed).

    Strings are quoted, booleans/numbers written raw. Unlike set_config_value(), this one keeps the
    key scoped to its table - needed for optional features such as [annas], whose keys are
    deliberately invisible to top-level CFG.get().
    """
    with _WRITE:
        _save_text(_with_table_value(_read_text(), table, key, value))


def _with_table_value(text: str, table: str, key: str, value: Any) -> str:  # noqa: ANN401
    if isinstance(value, bool):
        line = f"{key} = {str(value).lower()}"
    elif isinstance(value, str):
        line = f"{key} = {_quoted(value)}"
    else:
        line = f"{key} = {value}"
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines) if re.match(rf'^\s*\[{re.escape(table)}\]\s*(#.*)?$', l)), None)
    if start is None:
        if text and not text.endswith("\n"):
            text += "\n"
        return text + f"\n[{table}]\n{line}\n"
    end = next((j for j in range(start + 1, len(lines)) if re.match(r'^\s*\[', lines[j])), len(lines))
    pat = re.compile(rf'^\s*{re.escape(key)}\s*=')
    for j in range(start + 1, end):
        if pat.match(lines[j]):
            lines[j] = line
            break
    else:
        lines.insert(end, line)
    return "\n".join(lines) + "\n"


LAST_GOOD = CONFIG_PATH.with_name("config.last-good.toml")
CONFIG_ERROR = ""   # 2026-12-09 (idea 4, config guard): why config.toml was refused at start ("" = it loaded)


def load_config() -> dict[str, Any]:
    global CONFIG_ERROR
    cfg: dict[str, Any] = {}
    readable = True
    if CONFIG_PATH.exists():
        try:
            text = CONFIG_PATH.read_text()
            cfg = tomllib.loads(text)
            # remember the last version that parsed (0600: it holds the token), for the guard below
            try:
                if not LAST_GOOD.exists() or LAST_GOOD.read_text() != text:
                    jsonfile.write(LAST_GOOD, text)
            except OSError:
                pass
        except tomllib.TOMLDecodeError as e:
            # A typo in config.toml used to stop the agent from starting at all - and with no token found it would
            # have APPENDED a new one, unpairing every phone. Run on the last version that worked and say why.
            CONFIG_ERROR = f"config.toml has an error ({e}); running on the last working settings until it is fixed"
            print(f"config guard: {CONFIG_ERROR}", flush=True)
            readable = False
            try:
                cfg = tomllib.loads(LAST_GOOD.read_text())
            except (OSError, tomllib.TOMLDecodeError):
                cfg = {}
        except PermissionError:
            # config.toml is locked to SYSTEM/Administrators because it holds the token. A non-admin
            # run (e.g. the pairing shortcut) can't read it - fall back to defaults. The server itself
            # runs as SYSTEM and reads it fine; the CLI only needs the port to reach the local agent.
            readable = False
    if not cfg.get("token"):
        cfg["token"] = secrets.token_urlsafe(24)
        if readable:  # never try to write back a file we couldn't even read
            try:
                _save_text(_with_value(_read_text(), "token", cfg["token"], strays=False))
            except OSError:
                pass
    return cfg


CFG = load_config()
TOKEN: str = CFG["token"]
NAME: str = CFG.get("name") or socket.gethostname()
PORT: int = int(CFG.get("port", 8791))
TUNNEL: str = str(CFG.get("tunnel", "quick"))  # "quick" | "none" | "https://your.fixed.address"
