"""Talk to the Claude-watch bridge's encrypted `/x` endpoint from the homelab agent.

The homelab agent runs as SYSTEM on Windows, where Claude Code isn't logged in. The
Claude-watch bridge (in WSL, as the user) IS logged in and already drives Claude Code
sessions for the watch and phone. So the browser web UI's Claude tab proxies through here
to the bridge, giving it the same sessions the watch shows - over the same AES-256-GCM
envelope the watch uses, so the bridge token never travels in the clear.
"""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request

from secure import Channel


class BridgeClient:
    def __init__(self, url: str, token: str) -> None:
        self.url = url.rstrip("/")
        self.channel = Channel(token)

    async def call(self, method: str, path: str, body: bytes = b"", timeout: float = 100.0) -> tuple[int, str, bytes]:
        """Dispatch one request to the bridge; returns (status, content_type, body)."""
        return await asyncio.to_thread(self._call, method, path, body, timeout)

    def _call(self, method: str, path: str, body: bytes, timeout: float) -> tuple[int, str, bytes]:
        nonce, blob = self.channel.seal_request(method, path, body)
        req = urllib.request.Request(
            self.url + "/x", data=blob, method="POST",
            headers={"content-type": "application/octet-stream"})
        try:
            raw = urllib.request.urlopen(req, timeout=timeout).read()
        except urllib.error.HTTPError as e:
            # The gate answers a bad token / bad envelope as JSON in the clear.
            return (e.code, "application/json", e.read() or b'{"detail":"bridge rejected"}')
        except Exception as e:  # noqa: BLE001 - network / DNS / refused
            return (503, "application/json", json.dumps({"detail": f"Claude bridge unreachable: {e}"}).encode())
        try:
            status, ctype, out = self.channel.open_response(nonce, raw)
        except Exception as e:  # noqa: BLE001 - wrong key / tamper
            return (502, "application/json", json.dumps({"detail": f"bridge reply could not be read: {e}"}).encode())
        return (status, ctype, out)
