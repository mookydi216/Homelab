"""The few things `routes_find_watch.py` takes from the full Homelab agent's server_app, for the locator-only server.

Same names and behaviour for these; everything else of the full agent (cloud, backups, screen, ...) is simply absent.
"""

from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request

import locator as locator_mod
import security as security_mod

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("LOCATOR_DATA", HERE / "data"))
DATA.mkdir(parents=True, exist_ok=True)


def key_file(path: Path) -> str:
    """A long-lived random key kept in a file (made on first use)."""
    try:
        t = path.read_text().strip()
        if len(t) >= 24:
            return t
    except OSError:
        pass
    t = secrets.token_urlsafe(24)
    path.write_text(t)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return t


TOKEN = key_file(DATA / "token.txt")
FINDER_TOKEN = key_file(DATA / "finder-token.txt")  # what the Watch Finder app pairs with: locator routes only
app = FastAPI(title="Watch locator")
security = security_mod.Security(DATA / "security.json")
locator = locator_mod.Locator(DATA / "locator.json")
seen = security_mod.Seen(DATA / "seen.json")


def auth(request: Request) -> None:
    if not hmac.compare_digest(request.headers.get("authorization", "").encode(), f"Bearer {TOKEN}".encode()):
        raise HTTPException(401)
