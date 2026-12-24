"""End-to-end encryption between the watch and the bridge, plus Wi-Fi pairing.

Every request from the watch is one `POST /x` whose body is AES-256-GCM encrypted
with a key derived from the token, so Cloudflare (and anyone on the Wi-Fi) only
ever sees random bytes. The token itself never travels over the network.

Envelope (both directions):  version(1) | nonce(12) | ciphertext+tag
  request plaintext :  flag(1: 0 raw / 1 gzip) | {"m","p","t"} JSON | "\n" | body
  response plaintext:  flag(1)                 | {"s","ct"}    JSON | "\n" | body
  AAD: b"req" for requests, b"resp" + request nonce for responses (a response can't be
  replayed for another request). Requests older than 5 minutes or seen before are refused.

Pairing (watch lost its token / new watch): the PC shows five words; the watch derives
PBKDF2(words) and receives {token, url} encrypted with it. Single use, 10 minutes,
5 attempts.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import hmac
import ipaddress
import json
import re
import os
import secrets
import threading
import time
from typing import Any, Awaitable, Callable
from urllib.parse import quote, unquote

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import jsonfile
import tunnel_guard

VERSION = 1
MAX_BODY = 4 * 1024 * 1024
CLOCK_SKEW_MS = 5 * 60 * 1000
BIG = 256 * 1024          # from this size on, sealing and opening run off the event loop
PAIR_ITERATIONS = 200_000


def hkdf_sha256(ikm: bytes, salt: bytes, info: bytes) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()


class Channel:
    def __init__(self, token: str) -> None:
        self.key = hkdf_sha256(token.encode(), b"claude-watch/v1", b"aes-256-gcm")
        self.aead = AESGCM(self.key)
        # Lets the watch recognise *its* PC on the Wi-Fi without revealing the key.
        self.fingerprint = hmac.new(self.key, b"fingerprint", hashlib.sha256).hexdigest()[:12]
        self._seen: dict[bytes, float] = {}
        self._seen_lock = threading.Lock()   # big requests are opened in a worker thread

    def open_request(self, blob: bytes) -> tuple[bytes, dict[str, Any], bytes]:
        if len(blob) < 1 + 12 + 16 or blob[0] != VERSION:
            raise ValueError("bad envelope")
        nonce = blob[1:13]
        plain = self.aead.decrypt(nonce, blob[13:], b"req")  # raises if key/tamper mismatch
        data = gzip.decompress(plain[1:]) if plain[0] == 1 else plain[1:]
        line, _, body = data.partition(b"\n")
        header = json.loads(line)
        if abs(time.time() * 1000 - float(header.get("t", 0))) > CLOCK_SKEW_MS:
            raise ValueError("clock")
        now = time.time()
        with self._seen_lock:
            if len(self._seen) > 5000:
                self._seen = {n: exp for n, exp in self._seen.items() if exp > now}
            if nonce in self._seen:
                raise ValueError("replay")
            self._seen[nonce] = now + 2 * CLOCK_SKEW_MS / 1000
        return nonce, header, body

    def seal_response(self, request_nonce: bytes, status: int, ctype: str, body: bytes, compress: bool = True) -> bytes:
        data = json.dumps({"s": status, "ct": ctype}).encode() + b"\n" + body
        compressible = compress and not ctype.startswith(("image/", "application/octet-stream"))
        plain = b"\x01" + gzip.compress(data, 6) if compressible and len(data) > 300 else b"\x00" + data
        nonce = os.urandom(12)
        return bytes([VERSION]) + nonce + self.aead.encrypt(nonce, plain, b"resp" + request_nonce)

    # -- client side (mirror of the above): seal a request, open the server's response.
    # Lets one agent talk to another's encrypted `/x` endpoint (e.g. the homelab agent
    # proxying Claude to the Claude-watch bridge) exactly as the watch would.
    def seal_request(self, method: str, path: str, body: bytes = b"") -> tuple[bytes, bytes]:
        header = json.dumps({"m": method, "p": path, "t": int(time.time() * 1000)}).encode()
        data = header + b"\n" + body
        plain = b"\x01" + gzip.compress(data, 6) if len(data) > 300 else b"\x00" + data
        nonce = os.urandom(12)
        return nonce, bytes([VERSION]) + nonce + self.aead.encrypt(nonce, plain, b"req")

    def open_response(self, request_nonce: bytes, blob: bytes) -> tuple[int, str, bytes]:
        if len(blob) < 1 + 12 + 16 or blob[0] != VERSION:
            raise ValueError("bad envelope")
        nonce = blob[1:13]
        plain = self.aead.decrypt(nonce, blob[13:], b"resp" + request_nonce)
        data = gzip.decompress(plain[1:]) if plain[0] == 1 else plain[1:]
        line, _, body = data.partition(b"\n")
        meta = json.loads(line)
        return int(meta.get("s", 500)), str(meta.get("ct", "application/json")), body


WORDS = (
    "apple anchor arrow autumn badge bamboo banana basket beacon berry bishop blanket bottle breeze bridge bubble "
    "butter button cabin camel candle canyon carbon carpet castle cattle cedar cherry chess circle clever cloud "
    "clover cobalt coconut comet copper coral cotton cousin coyote crayon cricket crystal dancer desert dolphin domino "
    "donkey dragon dream eagle easel echo elbow ember engine falcon feather fence ferry fiddle finger flame "
    "flower forest fossil fountain fox galaxy garden garlic gentle giant ginger glacier globe goblin gold gorilla "
    "grape gravel guitar hammer harbor harvest hazel helmet hero honey horizon hunter igloo island ivory jacket "
    "jaguar jelly jungle kettle kitten koala ladder lagoon lantern lemon leopard letter lily lion lizard lobster "
    "locket lotus magnet mango maple marble meadow melon meteor mirror monkey moose mosaic motor muffin museum "
    "napkin nectar needle nickel noodle nutmeg oasis ocean olive onion orange orbit orchid otter owl oyster "
    "paddle palace panda paper parrot pasta peach peanut pebble pencil pepper piano pickle pillow pilot pine "
    "pirate planet plum pocket polar pony poppy potato prism pumpkin puzzle quartz rabbit radar radio rainbow "
    "raven ribbon river robot rocket rose ruby saddle salmon sandal saturn scarf shadow shark shell silver "
    "sketch sled snail socket spider spoon squash squirrel star stone sugar summer sunset swan tablet tango "
    "teapot tiger timber toast tomato topaz tractor trumpet tulip tunnel turtle umbrella unicorn valley velvet violin "
    "volcano wagon walnut walrus water whale whistle willow window winter wizard wolf yogurt zebra zero zipper "
    "acorn alpine amber apron atlas bagel beetle bison blossom cactus canoe cello cider coffee daisy denim"
).split()
assert len(set(WORDS)) == 256


class Pairing:
    """Five spoken words (40 bits, PBKDF2-hardened) hand the token to a watch once."""

    def __init__(self) -> None:
        self.words: str | None = None
        self.salt = b""
        self.expires = 0.0
        self.attempts = 0
        self.iters = PAIR_ITERATIONS
        self._key = b""
        self._making = threading.Lock()

    def new(self, minutes: int = 10, digits: int = 0) -> str:
        """Five words, or (digits=6..8, 2026-12-17 owner: "a 6 to 8 digit true random number for easier access" on the
        handhelds' D-pad keyboard) a number from the OS's CSPRNG. Same proof/seal scheme - the client just derives the
        key from the digits - but a number has fewer bits (8 digits ~27 vs 40), so it gets 6x the PBKDF2 work."""
        self.words = None   # the old words stop working at once
        if digits:
            n = max(6, min(int(digits), 8))
            words, iters = str(secrets.randbelow(10 ** n)).zfill(n), PAIR_ITERATIONS * 6
        else:
            words, iters = " ".join(secrets.choice(WORDS) for _ in range(5)), PAIR_ITERATIONS
        salt = os.urandom(16)
        key = hashlib.pbkdf2_hmac("sha256", "-".join(words.split()).encode(), salt, iters, 32)
        with self._making:
            self.words = None   # `words` goes in last: pairing is never open with a key that doesn't belong to it
            self.salt, self.iters, self._key, self.attempts = salt, iters, key, 0
            self.expires = time.time() + minutes * 60
            self.words = words
        return words

    @property
    def active(self) -> bool:
        return self.words is not None and time.time() < self.expires

    def hello(self) -> dict[str, Any]:
        if not self.active:
            return {}
        return {"salt": base64.b64encode(self.salt).decode(), "it": self.iters}

    def answer(self, proof_hex: str, payload: dict[str, Any] | Callable[[], dict[str, Any]]) -> bytes | None:
        """`payload` may be a function: it then runs only after the words checked out (so a wrong
        guess never mints anything)."""
        if not self.active:
            return None
        self.attempts += 1
        expected = hmac.new(self._key, b"pair-request", hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, proof_hex or ""):
            if self.attempts >= 5:
                self.words = None
            return None
        if callable(payload):
            payload = payload()
        nonce = os.urandom(12)
        sealed = nonce + AESGCM(self._key).encrypt(nonce, json.dumps(payload).encode(), b"pair")
        self.words = None  # single use
        return sealed


class DeviceKeys:
    """Each phone/watch gets its OWN channel key, bound to its device id and kind.

    The key that opens an envelope tells the agent which device is talking, so a device can't
    pretend to be another one and a single device can be cut off (revoke) without re-pairing the
    rest. Keys come from pairing (the words hand a fresh key instead of the shared token) or from a
    one-time upgrade of a device that was paired with the shared token. Stored beside config.toml
    (`device-keys.json`, readable by the agent's account only)."""

    KINDS = ("phone", "watch", "retro")

    def __init__(self, path: Any, protect: Callable[[Any], None] | None = None) -> None:
        self.path = path
        self.protect = protect or (lambda p: None)
        try:
            self.state: dict[str, dict[str, Any]] = json.loads(path.read_text())
        except (OSError, ValueError):
            self.state = {}
        self._channels: dict[str, Channel] = {}

    def _save(self) -> None:
        jsonfile.save(self.path, self.state, indent=1, private=False)
        self.protect(self.path)

    def mint(self, device_id: str, kind: str, name: str = "") -> str:
        if not device_id or kind not in self.KINDS:
            raise ValueError("a phone/watch device id is required")
        token = secrets.token_urlsafe(32)
        old = self.state.get(device_id, {}).get("key")
        if old:
            self._channels.pop(old, None)
        self.state[device_id] = {"key": token, "kind": kind, "name": name[:60], "created": int(time.time()),
                                 "used": False, "last": 0}
        self._save()
        return token

    def revoke(self, device_id: str) -> bool:
        rec = self.state.pop(device_id, None)
        if rec is None:
            return False
        self._channels.pop(rec["key"], None)
        self._save()
        return True

    def has_active(self, device_id: str) -> bool:
        """True once the device has used its own key - from then on the shared token can't speak for it."""
        return bool(self.state.get(device_id, {}).get("used"))

    def open(self, blob: bytes) -> tuple[Channel, str, dict[str, Any], tuple[bytes, dict[str, Any], bytes]] | None:
        """Try every device key. ValueError (clock/replay) propagates; a wrong key just moves on."""
        for did, rec in list(self.state.items()):
            ch = self._channels.get(rec["key"])
            if ch is None:
                ch = self._channels[rec["key"]] = Channel(rec["key"])
            try:
                opened = ch.open_request(blob)
            except ValueError:
                raise
            except Exception:  # noqa: BLE001 - not this device's key
                continue
            if not rec.get("used") or time.time() - rec.get("last", 0) > 60:
                rec["used"], rec["last"] = True, int(time.time())
                try:
                    self._save()
                except OSError:
                    pass
            return ch, did, rec, opened
        return None

    def list(self) -> list[dict[str, Any]]:
        return [{"id": did, "kind": r["kind"], "name": r.get("name", ""), "created": r.get("created", 0),
                 "used": bool(r.get("used")), "last": r.get("last", 0)} for did, r in self.state.items()]


class DesktopApprovals:
    """The desktop app holds the same token as a phone, but each launch must be approved on a
    manager phone/watch before the agent answers it. The app asks (`request`), the phone/watch sees
    an alert with a 4-digit code (`pending_alerts`, aid "desk:<rid>"), Approve (`resolve`) hands the
    waiting app a session (`wait`) that every later envelope must carry ("ds"). Memory only: an
    agent restart means approving again."""

    APPROVAL_SECONDS = 120
    SESSION_SECONDS = 12 * 60 * 60

    def __init__(self, on_pending: Callable[[], None] | None = None) -> None:
        self.on_pending = on_pending or (lambda: None)
        self._pending: dict[str, dict[str, Any]] = {}
        self._sessions: dict[str, dict[str, Any]] = {}

    def request(self, device_id: str, name: str, ip: str) -> dict[str, Any] | None:
        self._gc()
        if len(self._pending) >= 5:
            return None
        rid = secrets.token_urlsafe(12)
        code = f"{secrets.randbelow(10_000):04d}"
        self._pending[rid] = {"did": device_id, "name": name or "a PC", "ip": ip, "code": code,
                              "created": time.time(), "state": "wait", "event": asyncio.Event()}
        self.on_pending()
        return {"rid": rid, "code": code, "ttl": self.APPROVAL_SECONDS}

    async def wait(self, rid: str, device_id: str, timeout: float = 25) -> tuple[int, dict[str, Any]]:
        self._gc()
        p = self._pending.get(rid)
        if p is None or p["did"] != device_id:
            return 410, {"detail": "request expired - ask again"}
        if p["state"] == "wait":
            try:
                await asyncio.wait_for(p["event"].wait(), timeout)
            except TimeoutError:
                return 202, {"waiting": True}
        self._pending.pop(rid, None)
        if p["state"] == "wait":
            return 410, {"detail": "nobody approved in time - ask again"}
        if p["state"] != "ok":
            return 403, {"detail": "this PC was denied on your phone/watch"}
        sess = secrets.token_urlsafe(24)
        self._sessions[sess] = {"did": device_id, "expires": time.time() + self.SESSION_SECONDS}
        return 200, {"ds": sess, "ttl": self.SESSION_SECONDS}

    def valid(self, sess: str, device_id: str) -> bool:
        s = self._sessions.get(sess or "")
        if s is None or s["did"] != device_id:
            return False
        if time.time() > s["expires"]:
            self._sessions.pop(sess, None)
            return False
        return True

    def pending_alerts(self) -> list[dict[str, str]]:
        # Desk 4-digit approval is retired; never surface desk: alerts/codes. Old pending
        # requests (from before upgrade) are ignored and cannot block desktop access.
        self._gc()
        return []

    def resolve(self, rid: str, ok: bool) -> bool:
        p = self._pending.get(rid)
        if p is None or p["state"] != "wait":
            return False
        # Harmless retirement path: resolve and drop any legacy pending desk request.
        p["state"] = "ok" if ok else "no"
        p["event"].set()
        self._pending.pop(rid, None)
        return True

    def revoke_all(self) -> None:
        self._sessions.clear()

    def _gc(self) -> None:
        now = time.time()
        for rid in [r for r, p in self._pending.items() if now - p["created"] > self.APPROVAL_SECONDS]:
            self._pending.pop(rid)["event"].set()


Send = Callable[[dict[str, Any]], Awaitable[None]]


class Gate:
    """ASGI wrapper around the FastAPI app.

    * `POST /x` - encrypted envelope, dispatched to the normal API inside.
    * `/lan/hello`, `/lan/pair` - discovery and pairing (no secrets in the clear).
    * `/local/pairing` - new pairing words, only from this computer.
    * Anything else from outside this computer (through the tunnel or the LAN port) is
      refused, so the plain bearer-token API is only usable locally.
    """

    app_name = "claude-watch"

    def __init__(
        self, app: Any, token: str, lan_ports: set[int], tunnel_url: Callable[[], str],
        hello_extra: Callable[[], dict[str, Any]] | None = None,
        pair_extra: Callable[[], dict[str, Any]] | None = None,
        web: Any = None,
        limited_token: str = "",
        limited_paths: tuple[tuple[str, str], ...] = (),
        on_seen: Callable[..., None] | None = None,
        desktop: DesktopApprovals | None = None,
        scopes: dict[str, tuple[str, tuple[tuple[str, str], ...] | None]] | None = None,
        device_keys: DeviceKeys | None = None,
        require_device_keys: Callable[[], bool] | None = None,
        push: Any = None,
        shares: Any = None,
        voice: Any = None,
        publics: list[Any] | None = None,
    ) -> None:
        self.hello_extra = hello_extra or dict
        self.pair_extra = pair_extra or dict
        self.app = app
        self.token = token
        self.channel = Channel(token)
        self.pairing = Pairing()
        self.lan_ports = lan_ports
        self.tunnel_url = tunnel_url
        self.web = web  # optional password-authenticated browser UI (webui_server.WebUI)
        # A second, restricted key (e.g. the Watch Finder app): requests sealed with it may only
        # reach `limited_paths` (method, path-prefix) — anything else is 403, whatever the app asks.
        self.limited = Channel(limited_token) if limited_token else None
        self.limited_token_value = limited_token
        self.limited_paths = limited_paths
        self.on_seen = on_seen  # callback(device_id, ip=, via=, name=, kind=) per sealed request
        self.desktop = desktop  # when set, the desktop app ("k":"desktop") needs a phone/watch-approved session
        # Per-client-type keys ("desktop", "pen"): the agent knows WHICH kind of client is talking from
        # the key that opened the envelope, never from what the client says. A key with a path list may
        # only reach those (method, path-prefix) pairs; None = everything else the API allows that kind.
        self.scoped = {name: (Channel(tok), tok, paths) for name, (tok, paths) in (scopes or {}).items() if tok}
        # Per-device phone/watch keys. With `require_device_keys()` true (security_enforce), the shared
        # token no longer works over the network at all: every phone/watch must hold its own key.
        self.device_keys = device_keys
        self.require_device_keys = require_device_keys or (lambda: False)
        # Optional UnifiedPush server (push.PushServer): public on purpose - a distributor app listens
        # there; it only carries "something changed", and only the agent can publish.
        self.push = push
        # Optional share links (shares.ShareServer, F3): public on purpose - /s/<random token> pages only
        # ever reach what one account chose to share, until the link expires.
        self.shares = shares
        # ESP32 / wall-panel voice devices on the home network (smart.VoiceServer): own key, LAN only, assistant only
        self.voice = voice
        # 2026-12-21: more public-on-purpose handlers, each with claims(path) and handle(scope, receive, send), added by
        # route modules after the gate exists (routes_recorders: /r/<random token>/... for the audioDB recorder)
        self.publics = publics if publics is not None else []

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Send) -> None:
        if scope["type"] == "websocket":  # only the signed-in web page's screen viewer, with a one-time ticket
            if self.web is not None and scope["path"] == "/ui/ws/screen":
                return await self.web.handle_ws(scope, receive, send)
            await receive()
            return await send({"type": "websocket.close", "code": 1008})
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        method = scope["method"]
        if path == "/x" and method == "POST":
            return await self._envelope(scope, receive, send)
        if self.push is not None and self.push.claims(path):
            return await self.push.handle(scope, receive, send)
        if self.voice is not None and self.voice.claims(path):
            return await self.voice.handle(scope, receive, send)
        if self.shares is not None and self.shares.claims(path):
            return await self.shares.handle(scope, receive, send)
        for h in self.publics:
            if h.claims(path):
                return await h.handle(scope, receive, send)
        # The browser UI is password-authenticated in its own right, so (unlike the plain
        # bearer API) it is allowed to answer external requests coming through the tunnel.
        if self.web is not None and self.web.claims(path):
            async def call_api(m: str, p: str, q: bytes, b: bytes, ps: str = "") -> tuple[int, str, bytes]:
                # `ps`: the profile session of a browser signed in to an account (set by the web UI,
                # never taken from the browser), so the cloud routes check that account's permissions
                # `p` is decoded already and _call_app decodes: quoted again, so the app gets exactly the path the
                # web UI checked (and a name with a "%" in it survives)
                return await self._call_app(scope, receive, m, quote(p), q, b, kind="web", profile_session=ps)
            return await self.web.handle(scope, receive, send, call_api)
        if path in ("/tor.pac", "/tor-onion.pac") and method == "GET":
            # 2026-12-06 (owner: Tor for any phone browser): proxy auto-config. It only names the server's own
            # HTTP->Tor proxy (port 8118), which refuses everyone outside home / Tailscale. No secrets in it.
            host = ""
            for k, v in scope.get("headers") or []:
                if k == b"host":
                    host = v.decode("latin-1", "replace")
            host = re.sub(r":\d+$", "", host.strip()).strip("[]") or "127.0.0.1"
            if not re.fullmatch(r"[A-Za-z0-9.:-]{1,120}", host):
                host = "127.0.0.1"
            proxy = f"PROXY {host}:8118"
            rule = (f'  if (shExpMatch(host, "*.onion")) return "{proxy}";\n  return "DIRECT";\n' if path == "/tor-onion.pac"
                    else f'  if (isPlainHostName(host) || shExpMatch(host, "*.local")) return "DIRECT";\n  return "{proxy}";\n')
            body = ("function FindProxyForURL(url, host) {\n" + rule + "}\n").encode()
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/x-ns-proxy-autoconfig"),
                                    (b"content-length", str(len(body)).encode())]})
            return await send({"type": "http.response.body", "body": body})
        if path == "/lan/hello":
            return await self._json(send, 200, {
                "app": self.app_name, "v": VERSION, "fp": self.channel.fingerprint,
                **self.hello_extra(), **self.pairing.hello(),
            })
        if path == "/lan/pair" and method == "POST":
            body = json.loads(await self._read(receive) or b"{}")
            # A client that only needs the restricted scope asks for it, and gets ONLY that key.
            # `fp` is the main fingerprint so it can still recognise this PC on the Wi-Fi.
            want = str(body.get("scope", ""))
            limited = want == "locator" and self.limited is not None
            if limited:
                token, scope = self.limited_token_value, "locator"
            elif want in self.scoped:
                token, scope = self.scoped[want][1], want
            else:
                token, scope = self.token, "full"
            dev = body.get("device") if isinstance(body.get("device"), dict) else {}
            per_device = (scope == "full" and self.device_keys is not None
                          and str(dev.get("k", "")) in DeviceKeys.KINDS and str(dev.get("d", "")))

            def payload() -> dict[str, Any]:
                tok, sc = token, scope
                if per_device:  # this phone/watch gets its own key instead of the shared token
                    tok, sc = self.device_keys.mint(str(dev["d"]), str(dev["k"]), str(dev.get("n", ""))), "device"
                return {"token": tok, "url": self.tunnel_url(), "fp": self.channel.fingerprint,
                        "scope": sc, **self.pair_extra()}

            sealed = self.pairing.answer(str(body.get("proof", "")), payload)
            if sealed is None:
                return await self._json(send, 403, {"detail": "wrong or expired pairing words"})
            return await self._json(send, 200, {"box": base64.b64encode(sealed).decode()})
        if self._is_external(scope):
            return await self._json(send, 403, {"detail": "use the encrypted channel"})
        if path == "/local/pairing" and method == "POST":
            req = json.loads(await self._read(receive) or b"{}")
            digits = int(req.get("digits") or 0) if isinstance(req, dict) else 0
            return await self._json(send, 200, {"words": await asyncio.to_thread(self.pairing.new, digits=digits), "minutes": 10})
        return await self.app(scope, receive, send)

    def _is_external(self, scope: dict[str, Any]) -> bool:
        if (scope.get("server") or (None, None))[1] in self.lan_ports:
            return True
        headers = dict(scope.get("headers") or [])
        if b"cf-connecting-ip" in headers or b"cf-ray" in headers:
            return True
        client = (scope.get("client") or ("127.0.0.1", 0))[0]
        try:
            return not ipaddress.ip_address(client).is_loopback
        except ValueError:
            return True

    async def _read(self, receive: Any) -> bytes:
        chunks, size = [], 0
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                break
            chunks.append(msg.get("body", b""))
            size += len(chunks[-1])
            if size > MAX_BODY:
                raise ValueError("body too large")
            if not msg.get("more_body"):
                break
        return b"".join(chunks)

    async def _json(self, send: Send, status: int, obj: Any) -> None:
        body = json.dumps(obj).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    _last_rejected = 0.0

    def _log_rejected(self, scope: dict[str, Any], why: str) -> None:
        """One line in the agent log (at most one a minute) so "rejected this phone" can be explained."""
        now = time.time()
        if now - self._last_rejected < 60:
            return
        self._last_rejected = now
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] rejected a request from {self._client_ip(scope)} "
              f"({'tunnel' if self._is_external(scope) else 'local'}): {why}", flush=True)

    async def _envelope(self, scope: dict[str, Any], receive: Any, send: Send) -> None:
        blob = await self._read(receive)
        channel = self.channel
        dev_rec: dict[str, Any] | None = None
        dev_id = ""

        def open_any() -> tuple[Any, str, dict[str, Any] | None, Any, dict[str, Any], bytes]:
            try:
                n, h, b = self.channel.open_request(blob)
                return self.channel, "", None, n, h, b
            except ValueError:
                raise
            except Exception:  # noqa: BLE001 - wrong key: maybe a device / restricted / per-client-type one
                hit = self.device_keys.open(blob) if self.device_keys is not None else None
                if hit is not None:
                    ch, did, rec, (n, h, b) = hit
                    return ch, did, rec, n, h, b
                ch, (n, h, b) = self._open_alt(blob)
                return ch, "", None, n, h, b

        try:
            # Review API-12: AES-GCM + gunzip + JSON of a big upload (up to 4 MB) runs off the event loop.
            if len(blob) > BIG:
                channel, dev_id, dev_rec, nonce, header, body = await asyncio.to_thread(open_any)
            else:
                channel, dev_id, dev_rec, nonce, header, body = open_any()
        except ValueError as e:
            # "clock" is worth telling the watch; everything else is just "no".
            self._log_rejected(scope, "clock is off by more than the allowed time" if str(e) == "clock" else "not a valid request")
            return await self._json(send, 401, {"detail": "clock" if str(e) == "clock" else "rejected"})
        except Exception:  # noqa: BLE001 - InvalidTag etc.
            self._log_rejected(scope, "the key is not one this server knows (pair that app again with new words)")
            return await self._json(send, 401, {"detail": "rejected"})
        limited = self.limited is not None and channel is self.limited
        key_scope = next((n for n, (c, _, _) in self.scoped.items() if c is channel), "")

        full_path = str(header.get("p", "/"))
        method = str(header.get("m", "GET")).upper()
        raw_path, _, query = full_path.partition("?")
        # Review A1 (2026-11-24): every check below (tunnel, peer/ROM, limited and scoped keys) uses the DECODED path -
        # the one FastAPI routes on - so "/v1%2Fpeer/info" can't slip past a prefix check and still reach /v1/peer/info.
        path = unquote(raw_path)
        kind = "finder" if limited else key_scope or str(header.get("k", ""))
        device_id = str(header.get("d", ""))
        shared = channel is self.channel
        if dev_rec is not None:
            # The key says who this is; whatever the envelope claims about itself is ignored.
            kind, device_id = dev_rec["kind"], dev_id
        if self.on_seen is not None:
            try:
                self.on_seen(device_id, ip=self._client_ip(scope), via=self._via(scope),
                             name=str(header.get("n", "")), kind=kind)
            except Exception:  # noqa: BLE001 - bookkeeping must never break a request
                pass

        if full_path == "/v1/tunnel":
            payload = json.dumps({"url": self.tunnel_url(), "ts": str(self.pair_extra().get("ts", ""))}).encode()
            return await self._sealed(send, nonce, 200, "application/json", payload, channel)
        if self.device_keys is not None:
            if path == "/v1/device/key" and method == "POST" and (shared or dev_rec is not None):
                # One-time upgrade from the shared token to this device's own key (or a key rotation).
                if shared and self.require_device_keys():
                    st, obj = 401, {"detail": "device-key-required: pair this device again with new words"}
                elif kind not in DeviceKeys.KINDS or not device_id:
                    st, obj = 400, {"detail": "only a phone or watch gets its own key"}
                else:
                    st, obj = 200, {"token": self.device_keys.mint(device_id, kind, str(header.get("n", ""))),
                                    "fp": self.channel.fingerprint}
                return await self._sealed(send, nonce, st, "application/json", json.dumps(obj).encode(), channel)
            if shared and (self.require_device_keys() or self.device_keys.has_active(device_id)):
                # The shared token can't speak for a device that has its own key, and with
                # security_enforce on it can't speak over the network at all.
                out = json.dumps({"detail": "device-key-required: pair this device again with new words"}).encode()
                return await self._sealed(send, nonce, 401, "application/json", out, channel)
        if limited and not any(method == m and (path == p or path.startswith(p + "/"))
                               for m, p in self.limited_paths):
            out = json.dumps({"detail": "this app is only allowed to see the watch's location"}).encode()
            return await self._sealed(send, nonce, 403, "application/json", out, channel)
        paths = self.scoped[key_scope][2] if key_scope else None
        if paths is not None and not any(method == m and (path == p or path.startswith(p + "/")) for m, p in paths):
            out = json.dumps({"detail": f"not allowed for a {key_scope}"}).encode()
            return await self._sealed(send, nonce, 403, "application/json", out, channel)

        # Contact is deliberately separate from every feature route: no overview, no filesystem walk, no
        # dependency on a long book/film/manga job finishing. The key was already opened and checked above;
        # answer right here so a slow handler elsewhere can never make the phone's pill say "no contact".
        if path == "/v1/contact" and method == "GET":
            out = json.dumps({"ok": True, "ts": time.time(), "v": VERSION}).encode()
            return await self._sealed(send, nonce, 200, "application/json", out, channel, compress=False)

        if self.desktop is not None and kind == "desktop":
            # The standalone desktop app used to need a per-launch 4-digit phone/watch approval.
            # That extra gate is retired: a valid desktop manager session (authenticated by the
            # desktop scoped key + normal manager auth on routes) is enough. Keep the unlock
            # endpoints harmless for older clients, but never block or emit desk: alerts/codes.
            if path == "/v1/desktop/unlock" and method == "POST":
                return await self._sealed(send, nonce, 200, "application/json",
                                          json.dumps({"ok": True, "retired": True}).encode(), channel)
            if path == "/v1/desktop/unlock/wait" and method == "POST":
                return await self._sealed(send, nonce, 200, "application/json",
                                          json.dumps({"ok": True, "ds": "", "ttl": 0, "retired": True}).encode(), channel)

        status, ctype, out = await self._call_app(
            scope, receive, method, raw_path, query.encode(), body,
            device_id=device_id, kind=kind,
            profile_session="" if limited or key_scope == "pen" else str(header.get("ps", "")))
        await self._sealed(send, nonce, status, ctype, out, channel, compress=header.get("z", 1) != 0)  # "z":0 = a small client with no inflate

    def _open_alt(self, blob: bytes) -> tuple[Channel, tuple[bytes, dict[str, Any], bytes]]:
        """The restricted (finder) and per-client-type (desktop, pen) keys. Raises if none fits."""
        for alt in ([self.limited] if self.limited else []) + [c for c, _, _ in self.scoped.values()]:
            try:
                return alt, alt.open_request(blob)
            except ValueError:
                raise
            except Exception:  # noqa: BLE001
                continue
        raise PermissionError("no key fits")

    @staticmethod
    def _client_ip(scope: dict[str, Any]) -> str:
        headers = dict(scope.get("headers") or [])
        cf = headers.get(b"cf-connecting-ip")
        if cf:
            return cf.decode("ascii", "ignore")
        return str((scope.get("client") or ("", 0))[0])

    @staticmethod
    def _via(scope: dict[str, Any]) -> str:
        return "tunnel" if tunnel_guard.is_tunnel(scope) else "wifi"

    async def _call_app(self, scope: dict[str, Any], receive: Any, method: str, path: str,
                        query: bytes, body: bytes, device_id: str = "",
                        profile_session: str = "", kind: str = "") -> tuple[int, str, bytes]:
        """Dispatch one request into the inner FastAPI app with the bearer token injected.

        `body` is delivered once, then the real `receive` is forwarded so long-polls
        (e.g. /v1/sync?wait=) still notice the client disconnecting.
        """
        raw = path
        path = unquote(raw)   # review A1: check exactly the path the app will route on
        if tunnel_guard.is_tunnel(scope):  # one place for the encrypted API and the web UI's proxy
            # Games only move over the home Wi-Fi or Tailscale, never the free tunnel - checked here
            # (the outer scope, before `inner` below replaces its headers) because that is the only
            # place `cf-ray`/`cf-connecting-ip` are still visible; a per-route check in routes_retro.py
            # would see the rewritten inner headers and always read as "not the tunnel".
            if path == "/v1/peer" or path.startswith("/v1/peer/"):
                # Server-to-server sync hands over this server's identity and data: local network only.
                return 403, "application/json", json.dumps({"detail":
                    "peer-lan-only: server-to-server sync only works on the local network, never through the tunnel"}).encode()
            if path.startswith(("/v1/retro/roms/upload", "/v1/retro/roms/download", "/v1/retro/portmaster/file",
                                "/v1/retro/pcgame/file", "/v1/retro/portmaster/bundle", "/v1/retro/pcgame/bundle")):
                return 403, "application/json", json.dumps({"detail":
                    "roms-lan-only: ROM transfers only work on the home Wi-Fi or Tailscale, not the free tunnel"}).encode()
            # Last: its own words for games ("games-over-tunnel") are not the ones the phone app knows.
            why = tunnel_guard.refuse(method, path, query, len(body))
            if why:
                return 403, "application/json", json.dumps({"detail": why}).encode()
        inner = dict(scope)
        headers = [
            (b"authorization", f"Bearer {self.token}".encode()),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
        ]
        # The device id comes from the DECRYPTED envelope header, so the agent can trust it (it is
        # authenticated by the channel key, unlike a plain HTTP header an attacker could forge).
        if device_id:
            headers.append((b"x-device-id", device_id.encode("ascii", "ignore")))
        # Which kind of client this is ("phone", "watch", "desktop", "web", ...): only phone/watch
        # managers may approve sign-ins. Set here, never taken from a client's plain HTTP headers.
        if kind:
            headers.append((b"x-device-kind", kind.encode("ascii", "ignore")))
        if profile_session:
            headers.append((b"x-profile-session", profile_session.encode("ascii", "ignore")))
        # ASGI: `path` is the DECODED path, `raw_path` the bytes as sent. Handing the %-encoded path on as `path`
        # left every route parameter encoded ("36%3Ac9..." for a MAC, "My%20Book" for a name), so app buttons whose
        # URL carries such a value failed (found 2026-11-15: "Mark as known" -> "not a MAC address").
        inner.update(
            method=method.upper(),
            path=path,
            raw_path=raw.encode(),
            query_string=query,
            headers=headers,
        )
        delivered = False

        async def inner_receive() -> dict[str, Any]:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        status, ctype, chunks = 500, "application/json", []

        async def inner_send(msg: dict[str, Any]) -> None:
            nonlocal status, ctype
            if msg["type"] == "http.response.start":
                status = msg["status"]
                for k, v in msg.get("headers", []):
                    if k.lower() == b"content-type":
                        ctype = v.decode()
            elif msg["type"] == "http.response.body":
                chunks.append(msg.get("body", b""))

        await self.app(inner, inner_receive, inner_send)
        out = b"".join(chunks)
        if tunnel_guard.is_tunnel(scope) and tunnel_guard.answer_too_big(len(out), path, query):
            return 413, "application/json", json.dumps({"detail": tunnel_guard.REASON}).encode()
        return status, ctype, out

    async def _sealed(self, send: Send, nonce: bytes, status: int, ctype: str, body: bytes,
                      channel: Channel | None = None, compress: bool = True) -> None:
        seal = (channel or self.channel).seal_response
        if len(body) > BIG:
            sealed = await asyncio.to_thread(seal, nonce, status, ctype, body, compress)
        else:
            sealed = seal(nonce, status, ctype, body, compress)
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/octet-stream"),
                                (b"content-length", str(len(sealed)).encode())]})
        await send({"type": "http.response.body", "body": sealed})
