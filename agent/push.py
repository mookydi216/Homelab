"""Instant push alerts without Google (F1): UnifiedPush, with the agent as its own push server.

How it fits together:
  * The phone app registers with a UnifiedPush *distributor* app (e.g. ntfy from F-Droid) whose server
    is this PC: `https://<this agent's address>/push`. The distributor keeps one connection open to it.
  * The distributor hands the app an endpoint (`…/push/<topic>?up=1`); the app gives it to the agent
    through the encrypted channel (`POST /v1/push/register`).
  * When an alert or an approval request appears, the agent publishes a tiny "sync" message to that
    topic; the distributor wakes the app, which fetches the details through the encrypted channel.
    The message itself carries nothing private.

The server side speaks the part of ntfy's protocol a distributor needs: `GET /push/<topic>/json`
(a stream of newline-delimited JSON: open, keepalive, message), `?poll=1`, `?since=`, and
`GET /push/v1/health`. Nobody but the agent can publish: POST/PUT from outside is refused, so a
stranger can at most listen to a random topic name they would have to guess.

An app can also bring an endpoint on another UnifiedPush server (ntfy.sh, …); the agent then POSTs
to it, but only over https and only to public addresses, so a paired device can't make the agent
reach into the home network.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable

import jsonfile

TOPIC = re.compile(r"^[-_A-Za-z0-9]{1,64}$")
KEEPALIVE_S = 45
CACHE_S = 12 * 3600
MAX_SUBSCRIBERS = 64

Send = Callable[[dict[str, Any]], Awaitable[None]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The address was checked to be a public one; a redirect could still point into the home network."""

    def redirect_request(self, *_: Any) -> None:  # noqa: ANN401
        return None


def _event(topic: str, event: str, **extra: Any) -> dict[str, Any]:
    return {"id": secrets.token_urlsafe(9), "time": int(time.time()), "event": event, "topic": topic, **extra}


class PushServer:
    """The ntfy-compatible part: topics, a short message cache, and the streams listening to them."""

    def __init__(self, prefix: str = "/push") -> None:
        self.prefix = prefix
        self._subs: dict[str, set[asyncio.Queue]] = {}
        self._cache: dict[str, deque] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self.keepalive_s = KEEPALIVE_S

    def claims(self, path: str) -> bool:
        return path == self.prefix or path.startswith(self.prefix + "/")

    # ------------------------------------------------------------------ publishing (the agent only)
    def publish(self, topic: str, message: str) -> None:
        """Deliver to everyone listening on `topic` now, and keep it a while for `since=` / `poll=1`.
        Safe to call from any thread."""
        if not TOPIC.match(topic):
            raise ValueError("bad topic")
        ev = _event(topic, "message", message=message, expires=int(time.time()) + CACHE_S)
        q = self._cache.setdefault(topic, deque(maxlen=50))
        q.append(ev)
        loop = self._loop
        if loop is None:
            return
        for sub in list(self._subs.get(topic, ())):
            loop.call_soon_threadsafe(sub.put_nowait, ev)

    def _cached(self, topic: str, since: str) -> list[dict[str, Any]]:
        now = time.time()
        msgs = [m for m in self._cache.get(topic, ()) if m["expires"] > now]
        if not since:
            return []
        if since == "all":
            return msgs
        if since.isdigit():
            return [m for m in msgs if m["time"] > int(since)]
        ids = [m["id"] for m in msgs]
        return msgs[ids.index(since) + 1:] if since in ids else msgs

    # ------------------------------------------------------------------ the HTTP side (ASGI)
    async def handle(self, scope: dict[str, Any], receive: Any, send: Send) -> None:
        self._loop = asyncio.get_running_loop()
        path = scope["path"][len(self.prefix):].strip("/")
        method = scope["method"]
        query = urllib.parse.parse_qs((scope.get("query_string") or b"").decode())
        if path == "v1/health":
            return await self._json(send, 200, {"healthy": True})
        parts = path.split("/")
        topic = parts[0]
        if not TOPIC.match(topic):
            return await self._json(send, 404, {"error": "no such topic"})
        if method in ("POST", "PUT"):
            return await self._json(send, 403, {"error": "only this Homelab server publishes here"})
        if method != "GET" or len(parts) != 2 or parts[1] != "json":
            return await self._json(send, 404, {"error": "use GET /push/<topic>/json"})
        since = (query.get("since") or [""])[0]
        if (query.get("poll") or ["0"])[0] in ("1", "true", "yes"):
            body = "".join(json.dumps(m) + "\n" for m in self._cached(topic, since or "all")).encode()
            return await self._raw(send, 200, "application/x-ndjson; charset=utf-8", body)
        if sum(len(s) for s in self._subs.values()) >= MAX_SUBSCRIBERS:
            return await self._json(send, 429, {"error": "too many listeners"})
        await self._stream(topic, since, receive, send)

    async def _stream(self, topic: str, since: str, receive: Any, send: Send) -> None:
        q: asyncio.Queue = asyncio.Queue()
        self._subs.setdefault(topic, set()).add(q)
        try:
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/x-ndjson; charset=utf-8"),
                                    (b"cache-control", b"no-cache"), (b"x-accel-buffering", b"no")]})

            async def line(ev: dict[str, Any]) -> None:
                await send({"type": "http.response.body", "body": (json.dumps(ev) + "\n").encode(), "more_body": True})

            await line(_event(topic, "open"))
            for m in self._cached(topic, since):
                await line(m)
            gone = asyncio.ensure_future(self._disconnected(receive))
            getter = None
            while not gone.done():
                getter = asyncio.ensure_future(q.get())
                await asyncio.wait({getter, gone}, timeout=self.keepalive_s, return_when=asyncio.FIRST_COMPLETED)
                if getter.done():
                    await line(getter.result())
                else:
                    getter.cancel()
                    if not gone.done():
                        await line(_event(topic, "keepalive"))
            await send({"type": "http.response.body", "body": b"", "more_body": False})
        except (OSError, RuntimeError):  # the client went away mid-write
            pass
        finally:
            subs = self._subs.get(topic, set())
            subs.discard(q)
            if not subs:   # anyone may ask for any topic name: keep none of them
                self._subs.pop(topic, None)
            for t in (locals().get("gone"), locals().get("getter")):   # review A6: no watcher left waiting
                if t is not None and not t.done():
                    t.cancel()

    @staticmethod
    async def _disconnected(receive: Any) -> None:
        while (await receive())["type"] != "http.disconnect":
            pass

    @staticmethod
    async def _raw(send: Send, status: int, ctype: str, body: bytes) -> None:
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", ctype.encode()), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    async def _json(self, send: Send, status: int, obj: Any) -> None:
        await self._raw(send, status, "application/json", json.dumps(obj).encode())


def public_https(url: str) -> bool:
    """An endpoint on another push server must be https and resolve only to public addresses."""
    u = urllib.parse.urlparse(url)
    if u.scheme != "https" or not u.hostname:
        return False
    try:
        addrs = {ai[4][0] for ai in socket.getaddrinfo(u.hostname, u.port or 443, proto=socket.IPPROTO_TCP)}
    except OSError:
        return False
    for a in addrs:
        ip = ipaddress.ip_address(a.split("%")[0])
        if not ip.is_global:
            return False
    return bool(addrs)


class Devices:
    """Which device gets pushes where: device id -> endpoint, kept in push-devices.json."""

    def __init__(self, path: str | os.PathLike[str], server: PushServer) -> None:
        self.path = Path(path)
        self.server = server
        self._lock = threading.Lock()
        try:
            self.state: dict[str, dict[str, Any]] = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.state = {}
        self._last = 0.0
        self._late: threading.Timer | None = None

    def _save(self) -> None:
        jsonfile.save(self.path, self.state, indent=1, private=False)

    def own_topic(self, endpoint: str) -> str | None:
        """The topic if `endpoint` is this agent's own push server - by any of its addresses (the tunnel,
        a fixed domain, the home Wi-Fi address). Taking an endpoint as ours only ever publishes locally,
        so this needs no address check."""
        u = urllib.parse.urlparse(endpoint)
        parts = u.path.rstrip("/").split("/")
        if u.scheme in ("http", "https") and len(parts) == 3 and parts[1] == self.server.prefix.strip("/") \
                and TOPIC.match(parts[2]):
            return parts[2]
        return None

    def register(self, device_id: str, endpoint: str, name: str = "") -> str:
        """Returns "own" (this agent delivers) or "external" (a public https push server)."""
        if not device_id:
            raise ValueError("the device has no id")
        if len(endpoint) > 1000:
            raise ValueError("endpoint too long")
        kind = "own" if self.own_topic(endpoint) else "external" if public_https(endpoint) else ""
        if not kind:
            raise ValueError("the endpoint must be this server's /push address or a public https push server")
        with self._lock:
            self.state[device_id] = {"endpoint": endpoint, "kind": kind, "name": name, "t": int(time.time())}
            self._save()
        return kind

    def unregister(self, device_id: str) -> bool:
        with self._lock:
            gone = self.state.pop(device_id, None) is not None
            if gone:
                self._save()
        return gone

    def list(self) -> list[dict[str, Any]]:
        return [{"id": d, **{k: v for k, v in e.items() if k != "endpoint"}} for d, e in self.state.items()]

    def notify(self, reason: str = "sync") -> int:
        """Wake every registered device ("sync": fetch the news through the encrypted channel).
        At most once per 2 s: a burst of changes is one push now and one after it, because the phone may already
        have fetched the first change when the last one comes. Returns how many were sent."""
        now = time.time()
        if now - self._last < 2:
            if self._late is None and self.state:
                self._late = threading.Timer(2.1, self._after_burst, (reason,))
                self._late.daemon = True
                self._late.start()
            return 0
        self._last = now
        msg = json.dumps({"homelab": reason})
        sent = 0
        for e in list(self.state.values()):
            topic = self.own_topic(e["endpoint"])
            if topic:
                self.server.publish(topic, msg)
                sent += 1
            elif e.get("kind") == "external":
                threading.Thread(target=self._post, args=(e["endpoint"], msg), daemon=True).start()
                sent += 1
        return sent

    def _after_burst(self, reason: str) -> None:
        self._late = None
        self.notify(reason)

    @staticmethod
    def _post(endpoint: str, msg: str) -> None:
        if not public_https(endpoint):  # checked again: DNS may have changed since it was registered
            return
        try:
            req = urllib.request.Request(endpoint, data=msg.encode(), method="POST",
                                         headers={"Content-Type": "application/octet-stream", "TTL": "3600"})
            urllib.request.build_opener(_NoRedirect).open(req, timeout=10).close()
        except Exception:  # noqa: BLE001 - best effort; polling still catches it
            pass


# --------------------------------------------------------------------------- status helpers
def push_kind_word(kind: str) -> str:
    """A plain word for how a device gets its push notices."""
    return "this server" if str(kind) == "own" else "public push server" if str(kind) == "external" else "unknown"


def device_line(d: dict[str, Any]) -> str:
    """One line for a registered push device: name / id and how it is notified."""
    row = d or {}
    name = str(row.get("name") or row.get("id") or "?")[:32]
    return f"{name} - {push_kind_word(row.get('kind'))}"


def push_summary(devices: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for push devices: total and how many use this server."""
    rows = devices or []
    own = sum(1 for d in rows if d.get("kind") == "own")
    return {"devices": len(rows), "own": own, "external": len(rows) - own,
            "text": f"{len(rows)} device{'s' if len(rows) != 1 else ''} ({own} on this server)"}


def event_line(event: dict[str, Any]) -> str:
    """One line for a push event: topic and message snippet."""
    e = event or {}
    msg = str(e.get("message") or "")[:60]
    return f"{e.get('topic') or '?'} - {msg}" if msg else str(e.get('topic') or '?')


def sent_word(count: int) -> str:
    """A one-liner for how many push notices were sent."""
    n = int(count or 0)
    return "no push notices sent" if n == 0 else f"{n} push notice{'s' if n != 1 else ''} sent"
