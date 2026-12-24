"""An encrypted file store on the pen — "use the pen as a normal pen", privately.

Files you keep on the USB live here encrypted, so a lost or borrowed pen reveals
nothing. The vault is a plain folder you can copy anywhere:

    vault/
      vault.json        kdf parameters + a verifier (no secrets)
      index             encrypted list of {id: name, size, mtime}
      <id>              one encrypted blob per file

The key is derived from your passphrase with scrypt (memory-hard). Each blob and the
index are AES-256-GCM. Nothing outside this folder is touched, and the vault never
needs the network — it works with the pen alone.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Iterator

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

VERSION = 1
SCRYPT_N = 2 ** 15
SCRYPT_R = 8
SCRYPT_P = 1


class VaultLocked(Exception):
    """Wrong passphrase, or the vault has not been unlocked yet."""


def _seal(key: bytes, plain: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, plain, aad)


def _open(key: bytes, blob: bytes, aad: bytes) -> bytes:
    return AESGCM(key).decrypt(blob[:12], blob[12:], aad)


class Vault:
    def __init__(self, folder: str | os.PathLike[str]) -> None:
        self.folder = Path(folder)
        self.meta_path = self.folder / "vault.json"
        self.index_path = self.folder / "index"
        self._key: bytes | None = None
        self._meta: dict[str, Any] = {}

    # ------------------------------------------------------------------ lifecycle

    @property
    def exists(self) -> bool:
        return self.meta_path.exists()

    @property
    def unlocked(self) -> bool:
        return self._key is not None

    def _derive(self, passphrase: str, salt: bytes) -> bytes:
        kdf = Scrypt(salt=salt, length=32, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P)
        return kdf.derive(passphrase.encode())

    def create(self, passphrase: str) -> None:
        """Make a brand-new vault in an empty folder."""
        if self.exists:
            raise FileExistsError("a vault already exists here")
        if not passphrase:
            raise ValueError("choose a passphrase")
        self.folder.mkdir(parents=True, exist_ok=True)
        salt = os.urandom(16)
        key = self._derive(passphrase, salt)
        verifier = _seal(key, b"homelab-pen-vault", b"verify")
        self._meta = {
            "v": VERSION, "salt": salt.hex(),
            "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P,
            "verify": verifier.hex(),
        }
        self._write_meta()
        self._key = key
        self._write_index({})

    def unlock(self, passphrase: str) -> None:
        """Open an existing vault; raises VaultLocked on a wrong passphrase."""
        if not self.exists:
            raise FileNotFoundError("no vault here")
        self._finish_rekey()
        self._meta = json.loads(self.meta_path.read_text())
        salt = bytes.fromhex(self._meta["salt"])
        kdf = Scrypt(salt=salt, length=32, n=int(self._meta["n"]), r=int(self._meta["r"]), p=int(self._meta["p"]))
        key = kdf.derive(passphrase.encode())
        try:
            if _open(key, bytes.fromhex(self._meta["verify"]), b"verify") != b"homelab-pen-vault":
                raise VaultLocked("wrong passphrase")
        except Exception:
            raise VaultLocked("wrong passphrase") from None
        self._key = key

    def lock(self) -> None:
        self._key = None

    def _require(self) -> bytes:
        if self._key is None:
            raise VaultLocked("vault is locked")
        return self._key

    def _write_meta(self) -> None:
        tmp = self.meta_path.with_name(self.meta_path.name + ".tmp")
        _write_synced(tmp, json.dumps(self._meta, indent=2).encode())
        os.replace(tmp, self.meta_path)

    # ------------------------------------------------------------------ index

    def _read_index(self) -> dict[str, dict[str, Any]]:
        key = self._require()
        if not self.index_path.exists():
            return {}
        return json.loads(_open(key, self.index_path.read_bytes(), b"index").decode())

    def _write_index(self, index: dict[str, dict[str, Any]]) -> None:
        key = self._require()
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_bytes(_seal(key, json.dumps(index).encode(), b"index"))
        _chmod_600(tmp)
        os.replace(tmp, self.index_path)

    def list(self) -> list[dict[str, Any]]:
        """Entries sorted by name: [{id, name, size, mtime}, ...]."""
        index = self._read_index()
        out = [{"id": fid, **meta} for fid, meta in index.items()]
        return sorted(out, key=lambda e: e["name"].lower())

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return iter(self.list())

    # ------------------------------------------------------------------ files

    def add(self, name: str, data: bytes) -> str:
        """Store ``data`` under display name ``name``; returns the new entry id."""
        key = self._require()
        name = _clean_name(name)
        fid = secrets.token_hex(16)
        blob_path = self.folder / fid
        tmp = blob_path.with_suffix(".tmp")
        tmp.write_bytes(_seal(key, data, b"file:" + fid.encode()))
        _chmod_600(tmp)
        os.replace(tmp, blob_path)
        index = self._read_index()
        index[fid] = {"name": name, "size": len(data), "mtime": int(time.time())}
        self._write_index(index)
        return fid

    def add_path(self, path: str | os.PathLike[str], name: str | None = None) -> str:
        p = Path(path)
        return self.add(name or p.name, p.read_bytes())

    def get(self, fid: str) -> bytes:
        key = self._require()
        blob_path = self.folder / fid
        if fid not in self._read_index() or not blob_path.exists():
            raise FileNotFoundError(fid)
        return _open(key, blob_path.read_bytes(), b"file:" + fid.encode())

    def extract(self, fid: str, dest: str | os.PathLike[str]) -> Path:
        """Decrypt one file out of the vault to ``dest`` (a file or a directory)."""
        data = self.get(fid)
        name = self._read_index()[fid]["name"]
        out = Path(dest)
        if out.is_dir():
            out = out / name
        out.write_bytes(data)
        return out

    def rename(self, fid: str, new_name: str) -> None:
        index = self._read_index()
        if fid not in index:
            raise FileNotFoundError(fid)
        index[fid]["name"] = _clean_name(new_name)
        self._write_index(index)

    def remove(self, fid: str) -> None:
        index = self._read_index()
        index.pop(fid, None)
        self._write_index(index)
        blob_path = self.folder / fid
        if blob_path.exists():
            _wipe(blob_path)

    def change_passphrase(self, old: str, new: str) -> None:
        """Re-key the vault. Everything is written beside the old files first; the new meta file is the go-ahead, so a pen
        that is pulled out half-way opens with the old passphrase (before it) or the new one (after it)."""
        self.unlock(old)
        if not new:
            raise ValueError("choose a passphrase")
        old_key = self._require()
        index = self._read_index()
        plains = {fid: _open(old_key, (self.folder / fid).read_bytes(), b"file:" + fid.encode()) for fid in index}

        salt = os.urandom(16)
        new_key = self._derive(new, salt)
        self._meta.update(salt=salt.hex(), n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
                          verify=_seal(new_key, b"homelab-pen-vault", b"verify").hex())
        self._key = new_key
        for fid, data in plains.items():
            _write_synced(self.folder / f"{fid}.new", _seal(new_key, data, b"file:" + fid.encode()))
        _write_synced(_beside(self.index_path), _seal(new_key, json.dumps(index).encode(), b"index"))
        ready = _beside(self.meta_path)
        _write_synced(ready.with_name(ready.name + ".tmp"), json.dumps(self._meta, indent=2).encode())
        os.replace(ready.with_name(ready.name + ".tmp"), ready)
        self._finish_rekey()

    def _finish_rekey(self) -> None:
        """Put the re-encrypted files in place, or throw them away when the go-ahead was never written."""
        ready = _beside(self.meta_path)
        for f in self.folder.glob("*.new"):
            if f == ready:
                continue
            if ready.exists():
                os.replace(f, f.with_name(f.name[:-len(".new")]))
            else:
                f.unlink()
        if ready.exists():
            os.replace(ready, self.meta_path)


# --------------------------------------------------------------------------- helpers


def _clean_name(name: str) -> str:
    """Keep only the base name; never let an entry name escape the vault folder."""
    name = os.path.basename(name.strip().replace("\\", "/"))
    return name or "unnamed"


def _beside(path: Path) -> Path:
    return path.with_name(path.name + ".new")


def _write_synced(path: Path, data: bytes) -> None:
    with open(path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    _chmod_600(path)


def _chmod_600(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass  # e.g. FAT on the pen has no POSIX modes


def _wipe(path: Path) -> None:
    """Best-effort overwrite before unlink (on flash this is not a guarantee)."""
    try:
        size = path.stat().st_size
        with open(path, "r+b", buffering=0) as f:
            f.write(os.urandom(size))
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        pass
    try:
        path.unlink()
    except OSError:
        pass
