"""Password vault sync: stores one opaque encrypted blob the phone app's own vault tab
encrypts/decrypts entirely client-side (AES-GCM, key from the user's vault passphrase via
PBKDF2) -- this agent never sees a passphrase or a plaintext password, only ciphertext bytes.
Same zero-knowledge design as the sandboxed `homelab-password-vault/` prototype this is based on.

Reached only through the existing phone pairing/session (Gate / DeviceKeys in secure.py), same as
every other route here -- no new device kind or enrollment step needed, just the shared `auth`
dependency every other v1 route already uses.
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import Depends, HTTPException, Request

import jsonfile

from server_app import app, auth, security

VAULT_PATH = security.path.parent / "vault.json"


def _device_id(request: Request) -> str:
    return request.headers.get("x-device-id", "")


@app.get("/v1/vault/state", dependencies=[Depends(auth)])
async def vault_state() -> Any:  # noqa: ANN401
    """The stored {salt, iv, ciphertext, updated_at} blob, or {} if no vault has been saved yet --
    the phone app treats an empty response as "create a new vault", not an error."""
    return jsonfile.load(VAULT_PATH, default={})


@app.post("/v1/vault/state", dependencies=[Depends(auth)])
async def vault_save(request: Request) -> Any:  # noqa: ANN401
    """Overwrites the stored blob with {salt, iv, ciphertext} from the body -- all three required,
    all opaque base64 strings from the client's own AES-GCM encryption, never inspected here.

    `prev_updated_at` (optional) is the `updated_at` the client last saw. If it doesn't match what's
    actually stored, another device saved in between -- return 409 with the CURRENT stored blob so
    the client can decide how to merge, rather than silently overwriting a newer save with an
    older one (the same optimistic-concurrency shape `/v1/retro/saves/put`'s own version counter
    protects against, just a direct timestamp compare instead of an auto-incrementing counter since
    there's only ever one vault, not many independent save slots)."""
    body = await request.json()
    salt, iv, ciphertext = body.get("salt"), body.get("iv"), body.get("ciphertext")
    if not (salt and iv and ciphertext):
        raise HTTPException(400, "salt, iv, and ciphertext are all required")

    existing = jsonfile.load(VAULT_PATH, default=None)
    prev_updated_at = body.get("prev_updated_at")
    if existing is not None and prev_updated_at != existing.get("updated_at"):
        raise HTTPException(409, "vault changed on another device since you last loaded it")

    record = {
        "salt": salt, "iv": iv, "ciphertext": ciphertext,
        "updated_at": time.time(), "updated_by": _device_id(request),
    }
    # 2026-12-19: the recovery sheet - the vault key sealed with a key made from the printed code. Opaque here too. A client
    # that doesn't know about it (an older app) doesn't send it; the stored one is then kept, not lost.
    rec = body.get("recovery", (existing or {}).get("recovery") if (existing or {}).get("salt") == salt else None)
    if isinstance(rec, dict) and all(isinstance(rec.get(k), str) and len(rec[k]) < 400 for k in ("salt", "iv", "ciphertext")):
        record["recovery"] = {**{k: rec[k] for k in ("salt", "iv", "ciphertext")}, "made": rec.get("made")}
    jsonfile.save(VAULT_PATH, record)
    security.log("vault", "password vault updated", _device_id(request))
    return {"updated_at": record["updated_at"]}
