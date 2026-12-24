"""Talk to the assistant through WhatsApp (owner 2026-12-02: "messaging assistant through WhatsApp, able to send access
links and files, through the watch or phone"; plan task H14).

How it works
  * A WAHA container (`tools/services/whatsapp`, REST gateway around WhatsApp Web) is linked ONCE to the owner's
    WhatsApp by scanning a QR code (the owner does that, see the README there). The agent never sees the password.
  * WAHA posts every incoming message to `POST /v1/whatsapp/webhook/<secret>`; this module decides what it means.
  * ONLY the numbers in config `[whatsapp] owner_numbers` are answered (everyone else is ignored, no reply at all),
    and only messages typed on the owner's own phone/watch count, so the same chat works from either.

What it can do (plain words)
  "send me the dentist invoice"       -> the file itself (<= 64 MB), found by the file concierge
  "link to the dentist invoice"       -> an expiring share link (3 days, 5 downloads) through the existing cloud share system
  anything the assistant understands  -> its answer ("what did you do today", "movie night", "where am I", ...)
  "pack my phone for the trip"        -> asks the phone to prepare the trip reading now

What it deliberately will NOT send: the server token, API keys, passwords, pairing words, SSH/signing keys. WhatsApp
is a third party; those secrets only travel inside the app's encrypted channel. Asking for them gets a short refusal
that says where to find them. Share links are the safe way to give a person access (expiring, download-capped).

Pure helpers here (tested in test_whatsapp_bridge.py); the network calls live in `Gateway`, the wiring in routes_whatsapp.py.
"""

from __future__ import annotations

import base64
import hmac
import json
import mimetypes
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

MAX_FILE = 64 * 2**20
REFUSAL = ("I won't send tokens, keys, passwords or pairing words over WhatsApp - it's a third-party app. "
           "Open the Homelab app > Server > Security to see them, or ask me for an expiring share link to a file instead.")
_SECRET = re.compile(r"\b(token|api[- ]?key|passwords?|passcode|pairing (?:words|code)|private key|ssh key|signing key|"
                     r"master key|secret|credentials?|login details)\b", re.I)
_SECRET_VERB = re.compile(r"\b(send|give|show|tell|what'?s|what is|share|text|read|paste|list|print)\b", re.I)
_LINK = re.compile(r"^\s*(?:please\s+)?(?:can you\s+|could you\s+)?(?:send|give|make|create|get)?\s*(?:me\s+)?(?:a\s+|an\s+)?"
                   r"(?:share\s+|download\s+|access\s+)?link\s+(?:to|for|of)\s+(.+)$", re.I)
_TRIP = re.compile(r"\b(?:pack|prepare|load|fill)\s+(?:my\s+)?phone\b.*\b(?:trip|school|work|bus|train|commute)\b|"
                   r"\b(?:trip|commute)\s+(?:reading|pack)\b", re.I)


def digits(s: str) -> str:
    return re.sub(r"\D", "", str(s or ""))


def chat_number(chat_id: str) -> str:
    """'351912345678@c.us' -> '351912345678' (groups '...@g.us' and lids are not numbers we answer)."""
    cid = str(chat_id or "")
    return digits(cid.split("@")[0]) if cid.endswith("@c.us") else ""


def is_owner(chat_id: str, owner_numbers: list[str]) -> bool:
    n = chat_number(chat_id)
    return bool(n) and any(digits(o) and digits(o) == n for o in owner_numbers or [])


def secret_ok(given: str, expected: str) -> bool:
    return bool(expected) and len(expected) >= 16 and hmac.compare_digest(str(given).encode(), str(expected).encode())


def parse_webhook(body: dict[str, Any]) -> dict[str, Any] | None:
    """WAHA 'message' event -> {chat, text, id, media}; None for anything else (status, reactions, our own messages)."""
    if not isinstance(body, dict) or body.get("event") not in ("message", "message.any"):
        return None
    p = body.get("payload") or {}
    if not isinstance(p, dict):
        return None
    chat = str(p.get("from") or "")
    me = bool(p.get("fromMe"))
    to = str(p.get("to") or "")
    # Messages the owner types to themselves ("message yourself" chat) arrive with fromMe=true and to=their own number.
    if me and chat != to:
        return None
    if me:
        chat = to
    text = str(p.get("body") or "").strip()
    # 2026-12-06: the linked account IS the owner's number, so the assistant's own replies also land in the self chat
    # as fromMe messages. Every reply starts with BOT_MARK; those are never read as a new question (no loop).
    if me and text.startswith(BOT_MARK):
        return None
    if not chat or (not text and not p.get("hasMedia")):
        return None
    return {"chat": chat, "text": text[:1000], "id": str(p.get("id") or ""), "media": bool(p.get("hasMedia")), "self": me}


def classify(text: str) -> tuple[str, str]:
    """-> (kind, argument): secret | link | trip | other (the assistant's own intents / chat handle the rest)."""
    t = str(text or "").strip()
    if _SECRET.search(t) and _SECRET_VERB.search(t):
        return "secret", ""
    m = _LINK.match(t)
    if m:
        return "link", m.group(1).strip().rstrip("?.")
    if _TRIP.search(t):
        return "trip", ""
    return "other", t


BOT_MARK = "🤖 "   # every message the assistant sends starts with this


class Gateway:
    """The WAHA REST API (https://waha.devlike.pro): send text / a file as the linked WhatsApp account."""

    def __init__(self, url: str, api_key: str = "", session: str = "default", timeout: float = 30) -> None:
        self.url, self.key, self.session, self.timeout = url.rstrip("/"), api_key, session or "default", timeout

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
        req = urllib.request.Request(self.url + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", **({"X-Api-Key": self.key} if self.key else {})})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:  # noqa: S310 - the configured local gateway
                raw = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"WhatsApp gateway {e.code}: {e.read().decode('utf-8', 'replace')[:200]}") from None
        except (urllib.error.URLError, OSError) as e:
            raise RuntimeError(f"WhatsApp gateway not reachable: {e}") from None
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            return {}

    def status(self) -> dict[str, Any]:
        d = self._call("GET", f"/api/sessions/{self.session}")
        return {"state": str(d.get("status") or "unknown"), "me": (d.get("me") or {}).get("id", "")}

    # ---- 2026-12-06 (owner: "add a way to pair WhatsApp through the app")
    def ensure_started(self) -> None:
        try:
            self._call("POST", "/api/sessions/start", {"name": self.session})
        except RuntimeError as e:
            if "422" not in str(e) and "already" not in str(e).lower():   # already started is fine
                raise

    def restart(self) -> None:
        self._call("POST", f"/api/sessions/{self.session}/restart", {})

    def pair_code(self, phone: str) -> str:
        """An 8-character code to type in WhatsApp > Linked devices > Link with phone number instead."""
        d = self._call("POST", f"/api/{self.session}/auth/request-code", {"phoneNumber": digits(phone)})
        return str(d.get("code") or "")

    def qr_png(self) -> bytes:
        req = urllib.request.Request(f"{self.url}/api/{self.session}/auth/qr?format=image",
                                     headers={"Accept": "image/png", **({"X-Api-Key": self.key} if self.key else {})})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:  # noqa: S310 - the configured local gateway
                return r.read(2 * 1024 * 1024)
        except (urllib.error.URLError, OSError) as e:
            raise RuntimeError(f"no QR right now ({e})") from None

    def send_text(self, chat: str, text: str) -> None:
        self._call("POST", "/api/sendText", {"session": self.session, "chatId": chat, "text": (BOT_MARK + str(text))[:3500]})

    def send_file(self, chat: str, path: Path, caption: str = "") -> None:
        size = path.stat().st_size
        if size > MAX_FILE:
            raise ValueError(f"{path.name} is {size // 2**20} MB - too big for WhatsApp here (max {MAX_FILE // 2**20} MB); ask for a link instead")
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self._call("POST", "/api/sendFile", {"session": self.session, "chatId": chat, "caption": (BOT_MARK + caption)[:900],
                                              "file": {"mimetype": mime, "filename": path.name,
                                                       "data": base64.b64encode(path.read_bytes()).decode()}})
