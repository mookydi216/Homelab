#!/usr/bin/env python3
"""Watch locator server: the encrypted gate + the find-my-watch routes of Homelab, nothing else.

    python run.py            # listens on 0.0.0.0:8791 (LOCATOR_PORT), data in ./data (LOCATOR_DATA)
    LOCATOR_TUNNEL=https://example.trycloudflare.com python run.py    # the address shown to apps

Pair the watch and the Watch Finder app with the words from  curl http://127.0.0.1:8791/local/pairing  (this computer only).
"""

from __future__ import annotations

import os

import uvicorn

import routes_find_watch  # noqa: F401  (registers the /v1/locator routes on `app`)
from secure import Gate
from server_app import FINDER_TOKEN, TOKEN, app, seen

# What a finder-scoped connection may do: see the watch, pause/resume sharing, ask for faster fixes.
FINDER_PATHS = (("GET", "/v1/locator"), ("POST", "/v1/locator/settings"), ("POST", "/v1/locator/boost"),
                ("POST", "/v1/locator/locate"))


class LocatorGate(Gate):
    app_name = "homelab-watch"


gate = LocatorGate(
    app, TOKEN, set(), lambda: os.environ.get("LOCATOR_TUNNEL", ""),
    hello_extra=lambda: {"name": os.environ.get("LOCATOR_NAME", "Watch locator"), "version": "locator"},
    pair_extra=lambda: {"name": os.environ.get("LOCATOR_NAME", "Watch locator"), "mac": "", "bc": ""},
    limited_token=FINDER_TOKEN, limited_paths=FINDER_PATHS, on_seen=seen.touch,
)

if __name__ == "__main__":
    uvicorn.run(gate, host=os.environ.get("LOCATOR_HOST", "0.0.0.0"), port=int(os.environ.get("LOCATOR_PORT", "8791")))  # noqa: S104
