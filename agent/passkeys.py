"""Passkeys for the web page (2026-12-19, owner's pick 9): sign in with a fingerprint, face or security key instead of the web
password. Only the public half is kept here. A passkey is added from a browser that is already signed in and works only on the
web address it was made on. The browser must have checked the person (user verification), so it stands for password + phone."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.serialization import load_der_public_key

import jsonfile

TTL = 120


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Refused(ValueError):
    pass


class Passkeys:
    def __init__(self, path: Path) -> None:
        self.path, self._ch, self._lock = path, {}, threading.Lock()   # cid -> (challenge, time, use)

    def all(self) -> list[dict[str, Any]]:
        return jsonfile.load(self.path, []) or []

    def rows(self) -> list[dict[str, Any]]:
        return [{"id": k["id"], "name": k["name"], "site": k["site"], "made": k["made"], "used": k.get("used")} for k in self.all()]

    def challenge(self, use: str) -> dict[str, str]:
        now = time.time()
        with self._lock:
            self._ch = {c: v for c, v in self._ch.items() if now - v[1] < TTL}
            if len(self._ch) >= 64:
                raise Refused("busy; try again in a minute")
            cid, ch = secrets.token_urlsafe(12), secrets.token_bytes(32)
            self._ch[cid] = (ch, now, use)
        return {"cid": cid, "challenge": b64(ch)}

    def _client(self, cid: str, use: str, raw: bytes, kind: str, host: str) -> bytes:
        """Checks the browser's statement: our challenge (once), the right action, this very address."""
        with self._lock:
            c = self._ch.pop(cid, None)
        if c is None or c[2] != use or time.time() - c[1] > TTL:
            raise Refused("that took too long - try again")
        d = json.loads(raw)
        name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        if d.get("type") != kind or not hmac.compare_digest(unb64(str(d.get("challenge", ""))), c[0]) or d.get("crossOrigin"):
            raise Refused("the browser's answer does not fit")
        if d.get("origin") not in (f"https://{host}", *([f"http://{host}"] if name == "localhost" else [])):
            raise Refused("this passkey was used on another address")
        return hashlib.sha256(raw).digest()

    @staticmethod
    def _auth(data: bytes, host: str) -> int:
        name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        if len(data) < 37 or not hmac.compare_digest(data[:32], hashlib.sha256(name.encode()).digest()):
            raise Refused("this passkey belongs to another address")
        if data[32] & 5 != 5:                                        # present + verified (finger, face or PIN)
            raise Refused("the browser did not check that it is you")
        return int.from_bytes(data[33:37], "big")

    def add(self, b: dict[str, Any], host: str) -> dict[str, Any]:
        try:
            self._client(str(b["cid"]), "add", unb64(b["client"]), "webauthn.create", host)
            data, spki, cred = unb64(b["auth"]), unb64(b["key"]), unb64(b["id"])
            count = self._auth(data, host)
            # the key's id inside the signed data must be the one that is sent along
            n = int.from_bytes(data[53:55], "big")
            if not data[32] & 64 or not 16 <= n <= 1023 or data[55:55 + n] != cred:
                raise Refused("the browser's answer does not fit")
            pk = load_der_public_key(spki)
            if not (isinstance(pk, ec.EllipticCurvePublicKey) and pk.curve.name == "secp256r1" or isinstance(pk, rsa.RSAPublicKey) and pk.key_size >= 2048):
                raise Refused("this kind of passkey is not supported")
        except Refused:
            raise
        except Exception:  # noqa: BLE001 - anything malformed
            raise Refused("the browser's answer does not fit") from None
        ks = self.all()
        if any(k["id"] == b64(cred) for k in ks):
            raise Refused("that passkey is already here")
        if len(ks) >= 20:
            raise Refused("there are already 20 passkeys; remove one first")
        ks.append({"id": b64(cred), "key": b64(spki), "name": str(b.get("name") or "Passkey").strip()[:40], "site": host, "count": count, "made": int(time.time())})
        jsonfile.save(self.path, ks)
        return {"ok": True}

    def check(self, b: dict[str, Any], host: str) -> str:
        """The passkey's name when the sign-in is right; Refused otherwise."""
        try:
            h = self._client(str(b["cid"]), "login", unb64(b["client"]), "webauthn.get", host)
            data, sig = unb64(b["auth"]), unb64(b["sig"])
            ks = self.all()
            k = next((x for x in ks if hmac.compare_digest(x["id"], b64(unb64(b["id"])))), None)
            if k is None:
                raise Refused("this passkey is not known here")
            count = self._auth(data, host)
            pk = load_der_public_key(unb64(k["key"]))
            if isinstance(pk, ec.EllipticCurvePublicKey):
                pk.verify(sig, data + h, ec.ECDSA(hashes.SHA256()))
            else:
                pk.verify(sig, data + h, padding.PKCS1v15(), hashes.SHA256())
            if (count or k["count"]) and count <= k["count"]:
                raise Refused("this passkey looks copied; remove it and make a new one")
        except Refused:
            raise
        except (InvalidSignature, Exception):  # noqa: BLE001
            raise Refused("wrong passkey") from None
        k.update(count=count, used=int(time.time()))
        jsonfile.save(self.path, ks)
        return str(k["name"])

    def remove(self, kid: str) -> bool:
        ks = self.all()
        left = [k for k in ks if k["id"] != kid]
        jsonfile.save(self.path, left)
        return len(left) < len(ks)
