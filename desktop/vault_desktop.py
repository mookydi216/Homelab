"""Passwords on the computer (2026-12-19, owner's pick): the same vault as on the phone. It is opened here with the passphrase;
the server only ever holds the sealed file. Locks itself after five minutes without use. The browser add-on (browser-addon/)
asks this program over 127.0.0.1, after it was paired once with a code shown on the Passwords page."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import struct
import threading
import time
from typing import Any, Callable

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ITER, IDLE = 600_000, 300
PORTS = (47811, 47812, 47813)          # the add-on looks on these
SHARED = {"co.uk", "org.uk", "ac.uk", "gov.uk", "com.br", "com.pt", "com.au", "co.jp", "co.nz", "com.mx", "com.ar", "co.za", "com.tr", "co.in",
          "github.io", "gitlab.io", "pages.dev", "workers.dev", "vercel.app", "netlify.app", "web.app", "firebaseapp.com", "herokuapp.com", "blogspot.com",
          "duckdns.org", "trycloudflare.com", "azurewebsites.net", "cloudfront.net", "amazonaws.com", "onrender.com", "fly.dev"}
_b, _u = (lambda x: base64.b64encode(x).decode()), base64.b64decode


def derive(passphrase: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode(), salt, ITER, 32)


def clean(s: str) -> str:
    s = s.strip().lower().split("://")[-1]
    s = re.split(r"[/?#]", s)[0].split("@")[-1].split(":")[0]
    return s.removeprefix("www.").strip(".")


def fits(saved: str, host: str) -> int:
    """3 = this site, 2 = a part of it (login.example.com for a login saved at example.com), 0 = another site."""
    s, d = clean(saved), clean(host)
    if not s or not d:
        return 0
    return 3 if s == d else 2 if "." in s and s not in SHARED and d.endswith("." + s) else 0


def code(e: dict[str, Any], now: float | None = None) -> str:
    s = re.sub(r"[^A-Z2-7]", "", str(e.get("totpSecret") or "").upper())
    if not s:
        return ""
    algo = {"SHA256": hashlib.sha256, "SHA512": hashlib.sha512}.get(str(e.get("totpAlgo", "SHA1")).upper().replace("-", ""), hashlib.sha1)
    h = hmac.new(base64.b32decode(s + "=" * (-len(s) % 8)), struct.pack(">Q", int((now or time.time()) // max(1, int(e.get("totpPeriod") or 30)))), algo).digest()
    o, n = h[-1] & 15, min(8, max(6, int(e.get("totpDigits") or 6)))
    return str((int.from_bytes(h[o:o + 4], "big") & 0x7FFFFFFF) % 10 ** n).zfill(n)


def make_password(n: int = 20) -> str:
    sets = ["abcdefghijkmnopqrstuvwxyz", "ABCDEFGHJKLMNPQRSTUVWXYZ", "23456789", "!@#$%^&*()-_=+[]{};:,.?"]
    out = [secrets.choice(x) for x in sets] + [secrets.choice("".join(sets)) for _ in range(max(12, n) - 4)]
    secrets.SystemRandom().shuffle(out)
    return "".join(out)


class Locked(Exception):
    pass


class Vault:
    """`rpc(method, path, body)` talks to the server; it raises an error with .code (409 = changed elsewhere)."""

    def __init__(self, rpc: Callable[..., Any], now: Callable[[], float] = time.time) -> None:
        self.rpc, self.now, self._key, self._salt, self._rows, self._at = rpc, now, b"", b"", [], 0.0
        self.lock_ = threading.RLock()

    def locked(self) -> bool:
        with self.lock_:
            if self._key and self.now() - self._at > IDLE:
                self.lock()
            return not self._key

    def lock(self) -> None:
        with self.lock_:
            self._key, self._salt, self._rows = b"", b"", []

    def _open(self, blob: dict[str, Any], key: bytes) -> list[dict[str, Any]]:
        return json.loads(AESGCM(key).decrypt(_u(blob["iv"]), _u(blob["ciphertext"]), None))

    def unlock(self, passphrase: str) -> int:
        blob = self.rpc("GET", "/v1/vault/state") or {}
        if not blob.get("salt"):
            raise ValueError("No vault yet. Make it on the phone first (Passwords).")
        salt = _u(blob["salt"])
        key = derive(passphrase, salt)
        try:
            rows = self._open(blob, key)
        except InvalidTag:
            raise ValueError("Wrong passphrase.") from None
        with self.lock_:
            self._key, self._salt, self._rows, self._at = key, salt, rows, self.now()
        return len(rows)

    def rows(self) -> list[dict[str, Any]]:
        if self.locked():
            raise Locked
        self._at = self.now()
        return self._rows

    def change(self, edit: Callable[[list[dict[str, Any]]], list[dict[str, Any]]]) -> None:
        """Takes the newest copy from the server, changes that, and sends it back; a save from another device in between is
        picked up and the change is made again on top of it, so nothing is lost."""
        self.rows()
        for _ in range(4):
            blob = self.rpc("GET", "/v1/vault/state") or {}
            if _u(blob.get("salt", "")) != self._salt:
                self.lock()
                raise ValueError("The passphrase was changed on another device. Unlock again.")
            try:
                new = edit(self._open(blob, self._key))
            except InvalidTag:
                self.lock()
                raise ValueError("The passphrase was changed on another device. Unlock again.") from None
            iv = secrets.token_bytes(12)
            body = {"salt": blob["salt"], "iv": _b(iv), "ciphertext": _b(AESGCM(self._key).encrypt(iv, json.dumps(new).encode(), None)), "prev_updated_at": blob.get("updated_at")}
            if blob.get("recovery"):
                body["recovery"] = blob["recovery"]
            try:
                self.rpc("POST", "/v1/vault/state", body)
            except Exception as e:  # noqa: BLE001
                if getattr(e, "code", 0) == 409:
                    continue
                raise
            with self.lock_:
                self._rows, self._at = new, self.now()
            return
        raise ValueError("Other devices keep changing the vault. Try again in a moment.")

    def save(self, f: dict[str, Any]) -> str:
        """New (no id) or changed. Fields this program does not know are kept as they are."""
        t, eid = int(self.now()), str(f.get("id") or "") or secrets.token_hex(8)
        known = {k: str(v) for k, v in f.items() if k in ("title", "username", "password", "domain", "note", "totpSecret", "kind", "cardNumber", "cardExpiry", "cardCode")}
        if "domain" in known:
            known["domain"] = clean(known["domain"])
        if "totpSecret" in known:
            known["totpSecret"] = re.sub(r"\s", "", known["totpSecret"]).upper()

        def edit(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            old = next((e for e in rows if e["id"] == eid), None)
            if old is None:
                new = {"title": known.get("domain") or "Login", "username": "", "password": "", "domain": "", "totpSecret": "", "created": t, "passwordChanged": t, "lastUsed": 0,
                       "totpDigits": 6, "totpPeriod": 30, "totpAlgo": "SHA1", "apps": [], "note": "", "kind": "login", "cardNumber": "", "cardExpiry": "", "cardCode": "", **{k: v for k, v in known.items() if v}, "id": eid}
                return [*rows, new]
            changed = t if known.get("password", old.get("password")) != old.get("password") else old.get("passwordChanged", t)
            return [{**e, **known, "passwordChanged": changed} if e["id"] == eid else e for e in rows]
        self.change(edit)
        return eid

    def remove(self, eid: str) -> None:
        self.change(lambda rows: [e for e in rows if e["id"] != eid])

    def get(self, eid: str) -> dict[str, Any]:
        e = next((e for e in self.rows() if e["id"] == eid), None)
        if e is None:
            raise ValueError("That login is gone.")
        return e

    def find(self, host: str) -> list[dict[str, Any]]:
        hit = [(fits(e.get("domain", ""), host), e) for e in self.rows() if e.get("kind", "login") == "login"]
        return [e for s, e in sorted((x for x in hit if x[0]), key=lambda x: (-x[0], -int(x[1].get("lastUsed") or 0)))]


def listed(e: dict[str, Any]) -> dict[str, Any]:
    """What a list shows: never a password or a card number."""
    return {"id": e["id"], "title": e.get("title", ""), "user": e.get("username", ""), "domain": e.get("domain", ""), "kind": e.get("kind", "login"), "code": bool(e.get("totpSecret"))}


class Addon:
    """The browser add-on's side. Only a paired add-on is answered, only for the site in its tab, and never a web page."""

    def __init__(self, vault: Vault, keys: list[str], keep: Callable[[list[str]], None]) -> None:
        self.vault, self.keys, self.keep, self.code_, self.until, self.tries = vault, keys, keep, "", 0.0, 0

    def new_code(self) -> str:
        self.code_, self.until, self.tries = f"{secrets.randbelow(10 ** 6):06d}", time.time() + 180, 0
        return self.code_

    def handle(self, what: str, b: dict[str, Any], origin: str, host: str, token: str) -> tuple[int, dict[str, Any]]:
        # a page cannot reach this: pages send their own origin, and a renamed address (DNS trick) has another Host
        if host.rsplit(":", 1)[0] not in ("127.0.0.1", "localhost") or not origin.startswith(("chrome-extension://", "moz-extension://")):
            return 403, {"error": "only the Homelab add-on may ask"}
        if what == "pair":
            self.tries += 1
            if not self.code_ or time.time() > self.until or self.tries > 5:
                self.code_ = ""
                return 403, {"error": "Press Connect a browser on the Passwords page first."}
            if not hmac.compare_digest(str(b.get("code", "")), self.code_):
                return 403, {"error": "That code is not right."}
            self.code_, t = "", secrets.token_urlsafe(32)
            self.keys.append(hashlib.sha256(t.encode()).hexdigest())
            self.keep(self.keys)
            return 200, {"token": t}
        if not token or not any(hmac.compare_digest(k, hashlib.sha256(token.encode()).hexdigest()) for k in self.keys):
            return 401, {"error": "not paired"}
        try:
            site = clean(str(b.get("host", "")))
            if what == "find":
                return 200, {"rows": [listed(e) for e in self.vault.find(site)]}
            if what == "get":
                e = self.vault.get(str(b.get("id", "")))
                if not fits(e.get("domain", ""), site) or e.get("kind", "login") != "login":
                    return 403, {"error": "That login is for another site."}
                return 200, {"user": e.get("username", ""), "password": e.get("password", ""), "code": code(e)}
            if what == "make":
                return 200, {"password": make_password()}
            if what == "save":
                user, pw = str(b.get("user", "")), str(b.get("password", ""))
                if not site or not pw:
                    return 400, {"error": "nothing to save"}
                same = next((e for e in self.vault.find(site) if e.get("username", "").lower() == user.lower()), None)
                if same and same.get("password") == pw:
                    return 200, {"ok": True, "did": "already saved"}
                if b.get("ask"):
                    return 200, {"ask": "change" if same else "new"}
                self.vault.save({"id": same["id"], "password": pw} if same else {"title": site, "domain": site, "username": user, "password": pw})
                return 200, {"ok": True, "did": "changed" if same else "saved"}
        except Locked:
            return 423, {"error": "The passwords are locked. Open Homelab Desktop, Passwords."}
        except ValueError as e:
            return 400, {"error": str(e)}
        return 404, {"error": "unknown"}
