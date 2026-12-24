"""2026-12-06 (owner): a locked place for Tor downloads and other private files and videos.

"Add a locked video and file place for Tor downloads and other stuff that needs a password and can only be accessed
through the manager account and device, with the ability to see videos."

* Every file is encrypted on disk (AES-256-CTR, a random 16-byte nonce per file at the start of the file). CTR can be
  decrypted from any byte, so a video streams and seeks without ever writing a plain copy anywhere.
* The key comes from the owner's password (PBKDF2-SHA256, 600 000 rounds, random salt). The password is never stored;
  `meta.json` holds only the salt and an AES-GCM check value. The key lives in RAM only while a manager device has the
  place unlocked, and is forgotten after IDLE_S without use or on Lock.
* File names, sizes and types are in `index.bin` (AES-GCM, same key); files on disk are random ids. Nobody who reads
  the disk (a backup, a stolen drive) sees names or content.
* Unlocking is per device: only the device that typed the password may read, and only while it is a manager.
Deleting moves the encrypted file into `.trash/` inside the store (still encrypted; the owner empties it).
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any, BinaryIO, Iterable

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

ROUNDS = 600_000
IDLE_S = 15 * 60
NONCE = 16
CHUNK = 1024 * 1024
VIDEO = {"mp4", "m4v", "mkv", "webm", "mov", "avi", "ts"}
IMAGE = {"jpg", "jpeg", "png", "gif", "webp", "heic", "bmp"}
AUDIO = {"mp3", "m4a", "m4b", "flac", "ogg", "opus", "wav"}


class LockedError(Exception):
    pass


def kind_of(ext: str) -> str:
    e = ext.lower().lstrip(".")
    return "video" if e in VIDEO else "image" if e in IMAGE else "audio" if e in AUDIO else "file"


def _derive(password: str, salt: bytes, rounds: int = ROUNDS) -> bytes:
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=rounds).derive(password.encode())


def _ctr(key: bytes, nonce: bytes, offset: int) -> Any:  # noqa: ANN401
    """A CTR cipher positioned at byte `offset` (counter = nonce + offset // 16; the caller skips offset % 16)."""
    counter = (int.from_bytes(nonce, "big") + offset // 16) % (1 << 128)
    return Cipher(algorithms.AES(key), modes.CTR(counter.to_bytes(16, "big"))).decryptor()


class LockedStore:
    def __init__(self, root: Path, idle_s: int = IDLE_S, rounds: int = ROUNDS) -> None:
        self.root = Path(root)
        self.idle_s, self.rounds = int(idle_s), int(rounds)
        self._key: bytes | None = None
        self._devices: dict[str, float] = {}      # device id -> last use
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ password / sessions
    @property
    def _meta(self) -> Path:
        return self.root / "meta.json"

    def is_setup(self) -> bool:
        return self._meta.is_file()

    def setup(self, password: str, device: str) -> None:
        if len(password or "") < 8:
            raise LockedError("Use at least 8 characters.")
        with self._lock:
            if self.is_setup():
                raise LockedError("The locked place already has a password.")
            self.root.mkdir(parents=True, exist_ok=True)
            os.chmod(self.root, 0o700)
            (self.root / "data").mkdir(exist_ok=True)
            salt = secrets.token_bytes(16)
            key = _derive(password, salt, self.rounds)
            iv = secrets.token_bytes(12)
            check = AESGCM(key).encrypt(iv, b"homelab-locked", None)
            tmp = self._meta.with_suffix(".tmp")
            tmp.write_text(json.dumps({"v": 1, "salt": salt.hex(), "rounds": self.rounds,
                                       "iv": iv.hex(), "check": check.hex()}))
            os.chmod(tmp, 0o600)
            tmp.replace(self._meta)
            self._key = key
            self._devices = {device: time.time()}
            self._save_index({})

    def unlock(self, password: str, device: str) -> bool:
        if not self.is_setup():
            raise LockedError("Set a password first.")
        m = json.loads(self._meta.read_text())
        key = _derive(password, bytes.fromhex(m["salt"]), int(m.get("rounds") or ROUNDS))   # slow on purpose: not under the lock
        try:
            AESGCM(key).decrypt(bytes.fromhex(m["iv"]), bytes.fromhex(m["check"]), None)
        except Exception:  # noqa: BLE001 - wrong password
            return False
        with self._lock:
            self._key = key
            self._devices[device] = time.time()
            return True

    def lock(self, device: str | None = None) -> None:
        with self._lock:
            if device is None:
                self._devices.clear()
            else:
                self._devices.pop(device, None)
            if not self._devices:
                self._key = None

    def unlocked(self, device: str) -> bool:
        with self._lock:
            now = time.time()
            for d, t in list(self._devices.items()):
                if now - t > self.idle_s:
                    self._devices.pop(d, None)
            if not self._devices:
                self._key = None
            if device in self._devices and self._key is not None:
                self._devices[device] = now
                return True
            return False

    def _need(self, device: str) -> bytes:
        if not self.unlocked(device):
            raise LockedError("The locked place is locked. Unlock it with your password.")
        assert self._key is not None
        return self._key

    def any_unlocked(self) -> bool:
        with self._lock:
            return self._key is not None and bool(self._devices)

    # ------------------------------------------------------------------ index
    def _load_index(self, key: bytes) -> dict[str, dict[str, Any]]:
        p = self.root / "index.bin"
        if not p.is_file():
            return {}
        raw = p.read_bytes()
        return json.loads(AESGCM(key).decrypt(raw[:12], raw[12:], None))

    def _save_index(self, idx: dict[str, dict[str, Any]], key: bytes | None = None) -> None:
        k = key or self._key
        assert k is not None
        iv = secrets.token_bytes(12)
        tmp = self.root / "index.tmp"
        with open(tmp, "wb") as f:
            f.write(iv + AESGCM(k).encrypt(iv, json.dumps(idx).encode(), None))
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        tmp.replace(self.root / "index.bin")

    def list(self, device: str) -> list[dict[str, Any]]:
        key = self._need(device)
        with self._lock:
            idx = self._load_index(key)
        rows = [self._row(k, v) for k, v in idx.items()]
        return sorted(rows, key=lambda r: -float(r.get("added") or 0))

    def info(self, device: str, fid: str) -> dict[str, Any]:
        key = self._need(device)
        with self._lock:
            row = self._load_index(key).get(fid)
        if not row:
            raise LockedError("That file is not in the locked place.")
        return self._row(fid, row)

    @staticmethod
    def _row(fid: str, row: dict[str, Any]) -> dict[str, Any]:
        """Phone uploads made before 2026-12-23 were saved without their type, so it is read from the name."""
        if not row.get("ext") and "." in str(row.get("name") or ""):
            ext = str(row["name"]).rsplit(".", 1)[-1].lower()
            row = {**row, "ext": ext, "kind": kind_of(ext)}
        return dict(row, id=fid)

    # ------------------------------------------------------------------ write
    def add_stream(self, device: str, name: str, chunks: Iterable[bytes], source: str = "") -> dict[str, Any]:
        key = self._need(device)
        fid = secrets.token_hex(12)
        nonce = secrets.token_bytes(NONCE)
        enc = Cipher(algorithms.AES(key), modes.CTR(nonce)).encryptor()
        data = self.root / "data"
        data.mkdir(parents=True, exist_ok=True)
        part = data / (fid + ".part")
        size = 0
        try:
            with open(part, "wb") as out:
                os.chmod(part, 0o600)
                out.write(nonce)
                for c in chunks:
                    if c:
                        out.write(enc.update(c))
                        size += len(c)
                out.write(enc.finalize())
                out.flush()
                os.fsync(out.fileno())      # the plain original is deleted next: this copy must really be on the disk
            part.replace(data / (fid + ".bin"))
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        clean = Path(str(name or "file")).name[:180] or "file"
        ext = clean.rsplit(".", 1)[-1].lower() if "." in clean else ""
        row = {"name": clean, "size": size, "ext": ext, "kind": kind_of(ext), "added": int(time.time()), "source": source[:200]}
        with self._lock:
            idx = self._load_index(key)
            idx[fid] = row
            self._save_index(idx, key)
        return dict(row, id=fid)

    def add_file(self, device: str, src: Path, keep_original: bool = False, source: str = "", name: str = "") -> dict[str, Any]:
        """Encrypt a plain file on the server into the store, then (unless kept) remove the plain copy."""
        src = Path(src)
        if not src.is_file():
            raise LockedError("That file is not there any more.")

        def read(fh: BinaryIO) -> Iterable[bytes]:
            while True:
                b = fh.read(CHUNK)
                if not b:
                    return
                yield b

        with open(src, "rb") as fh:
            row = self.add_stream(device, name or src.name, read(fh), source or str(src.parent))
        if row["size"] != src.stat().st_size:
            raise LockedError("The copy came out a different size; the original was kept.")
        if not keep_original:
            src.unlink()
        return row

    # ------------------------------------------------------------------ read
    def read(self, device: str, fid: str, offset: int = 0, length: int = 4 * 1024 * 1024) -> tuple[bytes, int]:
        """(plain bytes from `offset`, total size). Decrypted in memory only."""
        key = self._need(device)
        p = self.root / "data" / (fid + ".bin")
        if not p.is_file() or not fid.isalnum():
            raise LockedError("That file is not in the locked place.")
        total = p.stat().st_size - NONCE
        offset = max(0, min(int(offset), total))
        n = max(0, min(int(length), total - offset))
        with open(p, "rb") as fh:
            nonce = fh.read(NONCE)
            start = offset - offset % 16
            fh.seek(NONCE + start)
            raw = fh.read(n + (offset - start))
        plain = _ctr(key, nonce, start).update(raw)
        return plain[offset - start:offset - start + n], total

    def remove(self, device: str, fid: str) -> None:
        key = self._need(device)
        with self._lock:
            idx = self._load_index(key)
            if fid not in idx:
                raise LockedError("That file is not in the locked place.")
            trash = self.root / ".trash"
            trash.mkdir(exist_ok=True)
            p = self.root / "data" / (fid + ".bin")
            if p.is_file():
                shutil.move(str(p), str(trash / p.name))   # still encrypted; the owner empties it
            idx.pop(fid)
            self._save_index(idx, key)

    def rename(self, device: str, fid: str, name: str) -> None:
        key = self._need(device)
        with self._lock:
            idx = self._load_index(key)
            if fid not in idx:
                raise LockedError("That file is not in the locked place.")
            idx[fid]["name"] = Path(str(name)).name[:180] or idx[fid]["name"]
            self._save_index(idx, key)

    def status(self, device: str) -> dict[str, Any]:
        on = self.unlocked(device)
        out: dict[str, Any] = {"setup": self.is_setup(), "unlocked": on, "idle_minutes": self.idle_s // 60}
        if on:
            out["count"] = len(self.list(device))
        return out
