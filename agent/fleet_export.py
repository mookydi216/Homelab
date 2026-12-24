"""Export/import this server's device-fleet identity (L): config, device keys, security state,
profiles, and the per-client-kind tokens - everything an already-paired phone/watch/pen/desktop/
retro device needs to keep recognizing this server as itself after a move to new hardware.

Sealed as one AES-256-GCM blob under a password you supply - GCM's own authentication tag is the
"signed" part: a wrong password or any tampering both fail to decrypt, there is no separate
signature step to add. Deliberately excludes bulk content (the ROM/BIOS library, cloud files,
photos, books) - that is data to sync or copy separately, not fleet identity, and would make the
export huge for no benefit.

CLI only (agent.py export-fleet / import-fleet) - never a live HTTP endpoint. Restoring this data
overwrites the running server's own identity, which is exactly the kind of action that should need
someone sitting at the machine, not a network call.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import time
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"HLFE1"
FORMAT_VERSION = 1
PBKDF2_ITERATIONS = 400_000  # an offline file on disk, not a login check - can afford to be slow
AAD = b"homelab-fleet-export/v1"


def _derive(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS, 32)


def export_bundle(paths: dict[str, Path], out_file: Path, password: str) -> list[str]:
    """Zips whichever of `paths` actually exist (a fresh install may not have a pen token yet,
    say), then seals the zip bytes. Returns the names actually included."""
    buf = io.BytesIO()
    included: list[str] = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("_manifest.json", json.dumps({"version": FORMAT_VERSION, "exported_at": int(time.time())}))
        for name, path in paths.items():
            if path.is_file():
                zf.writestr(name, path.read_bytes())
                included.append(name)
    salt, nonce = os.urandom(16), os.urandom(12)
    sealed = AESGCM(_derive(password, salt)).encrypt(nonce, buf.getvalue(), AAD)
    out_file.write_bytes(MAGIC + salt + nonce + sealed)
    return included


def import_bundle(in_file: Path, password: str) -> dict[str, bytes]:
    """{name: bytes} for every file in the export, once the password/integrity check (AES-GCM's
    tag) passes - a wrong password and a tampered file fail the exact same way."""
    raw = in_file.read_bytes()
    if raw[:len(MAGIC)] != MAGIC:
        raise ValueError("not a Homelab fleet export file")
    salt, nonce, sealed = raw[5:21], raw[21:33], raw[33:]
    try:
        plain = AESGCM(_derive(password, salt)).decrypt(nonce, sealed, AAD)
    except Exception as e:  # noqa: BLE001 - wrong password and corruption both land here
        raise ValueError("wrong password, or the file is corrupted/tampered with") from e
    out: dict[str, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(plain)) as zf:
        for info in zf.infolist():
            if info.filename != "_manifest.json":
                out[info.filename] = zf.read(info.filename)
    return out
