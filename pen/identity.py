"""The pen's own cryptographic identity, and the secrets it must protect.

A copy of ordinary USB files can always be made — no program stops that. What this does
is make a copy *useless*: the connection token and a per-pen Ed25519 private key are kept
encrypted under a passphrase that only you know (scrypt + AES-256-GCM). Copying the pen
yields ciphertext; without the passphrase nothing can be unlocked, so the copy cannot talk
to the agent at all. The agent additionally only trusts the pen's *public* key (enrolled
once, with your approval) and checks a signature on every connect, so an extracted token
still cannot connect from an un-enrolled machine.

Stored on the pen:
  device.json   public key + fingerprint + name   (not secret; for display / enrollment)
  device.bin    salt + AES-GCM( private key | token | url )   (locked by the passphrase)
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
import hashlib

SCRYPT_N = 2 ** 15
SCRYPT_R = 8
SCRYPT_P = 1


class BadPassphrase(Exception):
    pass


def _derive(passphrase: str, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P).derive(passphrase.encode())


def fingerprint(pub_raw: bytes) -> str:
    return hashlib.sha256(b"homelab-pen-device" + pub_raw).hexdigest()[:16]


class Identity:
    def __init__(self, folder: str | os.PathLike[str]) -> None:
        self.folder = Path(folder)
        self.pub_path = self.folder / "device.json"
        self.sec_path = self.folder / "device.bin"
        self._priv: Ed25519PrivateKey | None = None
        self.token: str = ""
        self.url: str = ""
        self.public: dict[str, Any] = {}

    @property
    def exists(self) -> bool:
        return self.pub_path.exists() and self.sec_path.exists()

    @property
    def unlocked(self) -> bool:
        return self._priv is not None

    @property
    def pub_raw(self) -> bytes:
        return bytes.fromhex(self.public["pub"])

    def create(self, passphrase: str, token: str, url: str, name: str) -> None:
        """Enroll-time: make the keypair and lock the token under the passphrase."""
        if not passphrase:
            raise ValueError("choose a pen passphrase")
        self.folder.mkdir(parents=True, exist_ok=True)
        priv = Ed25519PrivateKey.generate()
        pub_raw = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        fp = fingerprint(pub_raw)
        self.public = {"pub": pub_raw.hex(), "fp": fp, "name": name}
        self.pub_path.write_text(json.dumps(self.public, indent=2))
        priv_raw = priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                      serialization.NoEncryption())
        self._lock(passphrase, priv_raw, token, url)
        self._priv, self.token, self.url = priv, token, url

    def _lock(self, passphrase: str, priv_raw: bytes, token: str, url: str) -> None:
        salt = os.urandom(16)
        key = _derive(passphrase, salt)
        payload = json.dumps({"priv": priv_raw.hex(), "token": token, "url": url}).encode()
        nonce = os.urandom(12)
        blob = salt + nonce + AESGCM(key).encrypt(nonce, payload, b"pen-device")
        tmp = self.sec_path.with_suffix(".tmp")
        tmp.write_bytes(blob)
        _chmod_600(tmp)
        os.replace(tmp, self.sec_path)

    def unlock(self, passphrase: str) -> None:
        if not self.exists:
            raise FileNotFoundError("this pen has no identity yet")
        self.public = json.loads(self.pub_path.read_text())
        blob = self.sec_path.read_bytes()
        salt, nonce, ct = blob[:16], blob[16:28], blob[28:]
        key = _derive(passphrase, salt)
        try:
            payload = json.loads(AESGCM(key).decrypt(nonce, ct, b"pen-device"))
        except Exception:
            raise BadPassphrase("wrong pen passphrase") from None
        self._priv = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(payload["priv"]))
        self.token = payload["token"]
        self.url = payload.get("url", "")

    def lock(self) -> None:
        self._priv = None
        self.token = ""

    def sign(self, challenge: bytes) -> bytes:
        if self._priv is None:
            raise BadPassphrase("identity is locked")
        return self._priv.sign(challenge)

    def set_url(self, passphrase: str, url: str) -> None:
        """Remember a fresh tunnel address, re-locking the record."""
        self.unlock(passphrase)
        priv_raw = self._priv.private_bytes(  # type: ignore[union-attr]
            serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
        self._lock(passphrase, priv_raw, self.token, url)
        self.url = url

    def change_passphrase(self, old: str, new: str) -> None:
        self.unlock(old)
        if not new:
            raise ValueError("choose a passphrase")
        priv_raw = self._priv.private_bytes(  # type: ignore[union-attr]
            serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
        self._lock(new, priv_raw, self.token, self.url)


def verify(pub_raw: bytes, challenge: bytes, signature: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(pub_raw).verify(signature, challenge)
        return True
    except Exception:  # noqa: BLE001
        return False


def _chmod_600(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
