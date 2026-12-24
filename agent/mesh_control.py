"""Lets a watch (or any other paired manager device) ask the T1000-E card app to send a mesh message,
relayed through this server since the watch and the T1000 Companion app never talk to each other
directly - each only talks to this server, the same pattern as `listen_control.py`. Outgoing text is
genuinely lost if never delivered (no manager device ever confirms receipt), so this is a short queue
of pending sends the app drains and reports back on, not a single last-write-wins slot like
`ListenControl` - losing an earlier queued message to a later one would be a worse failure here than
for a play/pause/stop button.
"""

from __future__ import annotations

import time
from typing import Any

MAX_TEXT = 200  # matches Lp.MAX_PAYLOAD-ish bound the app itself enforces on send
MAX_QUEUED = 20  # a manager spamming "send" faster than the app drains it should not grow unbounded


class MeshControl:
    def __init__(self) -> None:
        self._queue: list[dict[str, Any]] = []
        self._next_id = 1

    def queue_send(self, conv: str, text: str) -> int:
        text = text.strip()[:MAX_TEXT]
        if not conv or not text:
            raise ValueError("conv and text are required")
        if len(self._queue) >= MAX_QUEUED:
            self._queue.pop(0)  # drop the oldest rather than refuse the newest
        mid = self._next_id
        self._next_id += 1
        self._queue.append({"id": mid, "conv": conv, "text": text, "at": time.time()})
        return mid

    def drain(self) -> list[dict[str, Any]]:
        """The T1000 Companion app calls this, gets everything queued, and the queue is cleared -
        at-most-once delivery (same accepted risk as `ListenControl`'s single pending command: if the
        app crashes between fetching and actually sending, that message is gone, not retried)."""
        out = self._queue
        self._queue = []
        return out
