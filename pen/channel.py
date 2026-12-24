"""Client side of the encrypted channel to a home agent.

This is the mirror of ``secure.py`` (the server). The agent speaks one endpoint,
``POST /x``, whose body is AES-256-GCM encrypted with a key derived from the shared
token, so anything in between (Cloudflare, a Wi-Fi sniffer) only ever sees random
bytes and the token itself never crosses the network.

Envelope (both directions):  version(1) | nonce(12) | ciphertext+tag
  request plaintext :  flag(1: 0 raw / 1 gzip) | {"m","p","t"} JSON | "\n" | body
  response plaintext:  flag(1)                 | {"s","ct"}    JSON | "\n" | body
  AAD: b"req" for requests, b"resp" + request nonce for responses.

Keep this in sync with ``agent/secure.py``; the four Python/Kotlin vectors in
``CryptoTest`` pin the format.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = 1
PAIR_ITERATIONS = 200_000


def hkdf_sha256(ikm: bytes, salt: bytes, info: bytes) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()


class Channel:
    """Seals requests to the agent and opens its replies, using the shared token."""

    def __init__(self, token: str) -> None:
        self.key = hkdf_sha256(token.encode(), b"claude-watch/v1", b"aes-256-gcm")
        self.aead = AESGCM(self.key)
        self.fingerprint = hmac.new(self.key, b"fingerprint", hashlib.sha256).hexdigest()[:12]

    def seal_request(self, method: str, path: str, body: bytes = b"") -> tuple[bytes, bytes]:
        header = json.dumps({"m": method, "p": path, "t": int(time.time() * 1000)}).encode()
        data = header + b"\n" + body
        if len(data) > 300:
            plain = b"\x01" + gzip.compress(data, 6)
        else:
            plain = b"\x00" + data
        nonce = os.urandom(12)
        envelope = bytes([VERSION]) + nonce + self.aead.encrypt(nonce, plain, b"req")
        return nonce, envelope

    def open_response(self, request_nonce: bytes, blob: bytes) -> tuple[int, str, bytes]:
        if len(blob) < 1 + 12 + 16 or blob[0] != VERSION:
            raise ValueError("bad envelope")
        nonce = blob[1:13]
        plain = self.aead.decrypt(nonce, blob[13:], b"resp" + request_nonce)
        data = gzip.decompress(plain[1:]) if plain[0] == 1 else plain[1:]
        line, _, body = data.partition(b"\n")
        head = json.loads(line)
        return int(head.get("s", 500)), str(head.get("ct", "application/json")), body


class AgentError(Exception):
    def __init__(self, code: int, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


class Agent:
    """A home agent reachable over the encrypted channel, at a base URL."""

    def __init__(self, base: str, token: str, name: str = "") -> None:
        self.base = base.rstrip("/")
        self.name = name
        self.channel = Channel(token)

    def call(self, method: str, path: str, body: Any = None, timeout: float = 30.0) -> Any:
        raw_body = b"" if body is None else json.dumps(body).encode()
        nonce, envelope = self.channel.seal_request(method, path, raw_body)
        req = urllib.request.Request(
            self.base + "/x", data=envelope, method="POST",
            headers={"Content-Type": "application/octet-stream"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                blob = resp.read()
        except urllib.error.HTTPError as e:
            raise AgentError(e.code, e.reason or f"HTTP {e.code}") from None
        status, ctype, data = self.channel.open_response(nonce, blob)
        if status >= 400:
            try:
                detail = json.loads(data).get("detail", "")
            except Exception:  # noqa: BLE001
                detail = data.decode(errors="replace")[:200]
            raise AgentError(status, detail or f"error {status}")
        if status == 204 or not data:
            return None
        if ctype.startswith("application/json"):
            return json.loads(data)
        return data

    def tunnel_url(self, timeout: float = 10.0) -> str:
        """The agent's current public (tunnel) address, asked over the channel."""
        out = self.call("GET", "/v1/tunnel", timeout=timeout)
        return str(out.get("url", "")) if isinstance(out, dict) else ""


# --------------------------------------------------------------------------- discovery & pairing


def hello(base: str, timeout: float = 1.5) -> dict[str, Any] | None:
    """Ask a candidate agent who it is, without any secret (used to find your PC)."""
    try:
        req = urllib.request.Request(base.rstrip("/") + "/lan/hello")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            out = json.loads(resp.read())
        return out if str(out.get("app", "")).endswith("-watch") else None
    except Exception:  # noqa: BLE001
        return None


def pair(base: str, words: str) -> dict[str, Any]:
    """Turn five spoken pairing words into a saved {token, url, name, ...} for this agent.

    The agent must have pairing open (``./pair.sh`` / ``agent.py pair``). The words are
    PBKDF2-hardened; we prove we know them and receive the token sealed with that key.
    """
    info = hello(base, timeout=3.0)
    if not info or not info.get("salt"):
        raise AgentError(400, "Pairing is not open on that agent. Run its pair command first.")
    salt = base64.b64decode(info["salt"])
    iters = int(info.get("it", PAIR_ITERATIONS))
    normalized = "-".join(w for w in words.lower().replace("\n", " ").split() if w)
    key = hashlib.pbkdf2_hmac("sha256", normalized.encode(), salt, iters, 32)
    proof = hmac.new(key, b"pair-request", hashlib.sha256).hexdigest()
    req = urllib.request.Request(
        base.rstrip("/") + "/lan/pair", data=json.dumps({"proof": proof, "scope": "pen"}).encode(),  # the pen-only key
        method="POST", headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            reply = json.loads(resp.read())
    except urllib.error.HTTPError:
        raise AgentError(403, "Those words were wrong or expired.") from None
    box = base64.b64decode(reply["box"])
    secret = json.loads(AESGCM(key).decrypt(box[:12], box[12:], b"pair"))
    secret.setdefault("name", info.get("name", ""))
    secret["lan"] = base.rstrip("/")
    secret["fp"] = info.get("fp", "")
    return secret
