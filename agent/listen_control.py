"""Lets a watch (or any other paired device) see what book is being read aloud on the phone right
now, and send it play/pause/stop commands - relayed through this server since the watch and phone
don't talk to each other directly, each only to this server (the same pattern as everything else
here, e.g. the locator's boost/silence directives). The phone's own ReadAloudService reports its
status here every few seconds while playing and gets back any pending command in that same call -
no separate push channel needed for something this low-stakes.
"""

from __future__ import annotations

import time
from typing import Any

STALE_SECONDS = 30  # no report in this long = treat as "nothing playing", not a stuck ghost status


class ListenControl:
    def __init__(self) -> None:
        self._status: dict[str, Any] = {"playing": False, "title": "", "paused": False, "at": 0.0}
        self._command: str | None = None  # "pause" | "resume" | "stop" - consumed once read

    def report(self, playing: bool, title: str, paused: bool) -> str | None:
        self._status = {"playing": playing, "title": title, "paused": paused, "at": time.time()}
        cmd = self._command
        self._command = None
        return cmd

    def status(self) -> dict[str, Any]:
        st = dict(self._status)
        if st["playing"] and time.time() - st["at"] > STALE_SECONDS:
            st["playing"] = False
        return st

    def send(self, command: str) -> None:
        self._command = command
