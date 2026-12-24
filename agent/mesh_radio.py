"""Sending mesh text through the server's own USB radio (2026-11-13).

`mesh_serial_bridge.py` (user service `homelab-mesh-serial`) owns the radio's serial port, so the agent
can't open it itself. The bridge listens on a tiny command port, localhost only, and every request must
carry the secret from `mesh-radio-token.txt` (written by the bridge, mode 600, next to config.toml). This
module is the agent's side of that: `status()` and `send()`. `routes_mesh.py` decides when to use it
(Meshtastic conversations while the radio is up) and when to fall back to the phone-app queue
(`mesh_control.py`).

Conversation ids are the T1000 Companion app's own: `m:ch:<index>` = a channel broadcast,
`m:dm:<node num>` = a direct message. The personal mesh (`p:...`) is the card's own protocol, which a stock
Meshtastic radio can't speak, so it always goes through the phone.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

MAX_BYTES = 200  # a Meshtastic text payload is ~228 bytes at most; 200 leaves room and matches the phone path
DEFAULT_PORT = 8796
TOKEN_NAME = "mesh-radio-token.txt"


def conv_target(conv: str) -> tuple[str | int, int] | None:
    """(destination, channel index) for a Meshtastic conversation id, or None if the radio can't send it."""
    try:
        if conv.startswith("m:ch:"):
            ch = int(conv[5:])
            return ("^all", ch) if 0 <= ch <= 7 else None
        if conv.startswith("m:dm:"):
            num = int(conv[5:])
            return (num, 0) if 0 < num < 0xFFFFFFFF else None
    except ValueError:
        return None
    return None


def check_text(text: str) -> str:
    text = (text or "").strip()
    if not text:
        raise ValueError("text is required")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError(f"a mesh message is at most {MAX_BYTES} bytes")
    return text


class MeshRadio:
    def __init__(self, token_path: str | Path, port: int = DEFAULT_PORT, timeout: float = 4.0) -> None:
        self.token_path = Path(token_path)
        self.url = f"http://127.0.0.1:{int(port)}"
        self.timeout = timeout

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        token = self.token_path.read_text().strip()
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method,
                                     headers={"X-Radio-Token": token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:  # noqa: S310 - fixed localhost URL
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read() or b"{}").get("error") or str(e)
            except ValueError:
                detail = str(e)
            raise RuntimeError(detail) from None

    def status(self) -> dict[str, Any]:
        """{connected, id, num, name} - connected False (with `error`) when the bridge isn't running."""
        try:
            return self._call("GET", "/status")
        except (OSError, RuntimeError, ValueError) as e:
            return {"connected": False, "error": str(e)}

    def send(self, conv: str, text: str, dry_run: bool = False) -> dict[str, Any]:
        """Sends now; returns {ok, id (packet id), num (the radio's own node number), dry_run}."""
        target = conv_target(conv)
        if target is None:
            raise ValueError("the USB radio can only send to Meshtastic channels (m:ch:N) or DMs (m:dm:NUM)")
        to, ch = target
        return self._call("POST", "/send", {"to": to, "channel": ch, "text": check_text(text), "dry_run": bool(dry_run)})
