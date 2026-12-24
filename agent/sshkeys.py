"""Multiple SSH access — manage several authorized public keys for logging into this PC.

A small named registry (ssh_keys.json) of authorized SSH public keys, rendered into the OpenSSH
`authorized_keys` file(s) so several people/devices can SSH in, each with their own key. Set from the
Manager app; nothing here enables the SSH server itself (that's a one-time system step — see agent.py
`ssh enable`). Pure logic + a file write, so it is unit-testable without OpenSSH present.

Key-file locations (chosen by the caller):
  * Windows, administrator login: C:\\ProgramData\\ssh\\administrators_authorized_keys
  * otherwise:                    ~/.ssh/authorized_keys
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any

import jsonfile

# Accept the common OpenSSH public-key types; the blob must be valid base64.
_KEY_RE = re.compile(r"^(?P<type>ssh-ed25519|ssh-rsa|ssh-dss|ecdsa-sha2-[a-z0-9\-]+)\s+(?P<blob>[A-Za-z0-9+/]+=*)(?:\s+(?P<comment>\S.*))?$")


def validate_key(line: str) -> tuple[str, str, str]:
    """Return (type, blob, comment) for a valid single-line public key, else raise ValueError."""
    m = _KEY_RE.match(line.strip())
    if not m:
        raise ValueError("not a valid SSH public key (expected e.g. 'ssh-ed25519 AAAA... comment')")
    try:
        base64.b64decode(m.group("blob"), validate=True)
    except Exception as e:  # noqa: BLE001
        raise ValueError("public key blob is not valid base64") from e
    return m.group("type"), m.group("blob"), (m.group("comment") or "").strip()


def fingerprint(line: str) -> str:
    """OpenSSH-style SHA256 fingerprint of a public key (SHA256:base64, no padding)."""
    _, blob, _ = validate_key(line)
    digest = hashlib.sha256(base64.b64decode(blob)).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


class SshKeys:
    def __init__(self, state_path: str | os.PathLike[str], authorized_paths: list[str | os.PathLike[str]]):
        self.state_path = Path(state_path)
        self.authorized_paths = [Path(p) for p in authorized_paths]
        self.keys: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        try:
            if self.state_path.exists():
                self.keys = json.loads(self.state_path.read_text())
        except Exception:  # noqa: BLE001
            self.keys = {}

    def _save(self) -> None:
        jsonfile.save(self.state_path, self.keys, indent=2)

    def add(self, name: str, key: str) -> dict[str, Any]:
        ktype, blob, comment = validate_key(key)
        fp = fingerprint(key)
        # Reject a key that's already registered (same blob).
        for e in self.keys.values():
            if e["fp"] == fp:
                raise ValueError("that key is already authorized")
        kid = secrets.token_hex(6)
        self.keys[kid] = {
            "name": name.strip() or (comment or ktype),
            "key": f"{ktype} {blob}" + (f" {comment}" if comment else ""),
            "type": ktype,
            "fp": fp,
            "added": int(time.time()),
            "enabled": True,
        }
        self._save()
        self.render()
        return {"id": kid, **self.keys[kid]}

    def set_enabled(self, kid: str, enabled: bool) -> None:
        if kid not in self.keys:
            raise KeyError(kid)
        self.keys[kid]["enabled"] = bool(enabled)
        self._save()
        self.render()

    def remove(self, kid: str) -> None:
        if self.keys.pop(kid, None) is None:
            raise KeyError(kid)
        self._save()
        self.render()

    def list(self) -> list[dict[str, Any]]:
        return [{"id": k, "name": v["name"], "type": v["type"], "fp": v["fp"],
                 "added": v["added"], "enabled": v.get("enabled", True)} for k, v in self.keys.items()]

    def authorized_text(self) -> str:
        """The authorized_keys file body for all enabled keys (one per line)."""
        lines = [v["key"] for v in self.keys.values() if v.get("enabled", True)]
        return ("\n".join(lines) + "\n") if lines else ""

    def render(self) -> None:
        """Write the enabled keys into every configured authorized_keys file."""
        body = self.authorized_text()
        for p in self.authorized_paths:
            try:
                p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                self._keep_foreign(p)
                if os.name == "nt":
                    p.write_text(body)
                    if p.name == "administrators_authorized_keys":
                        _lock_admin_keyfile(p)
                else:   # in one step and 0600: sshd ignores a file others can write to
                    jsonfile.write(p.resolve(), body)
            except Exception:  # noqa: BLE001
                pass  # a path we can't write (e.g. no admin) is skipped, not fatal


    def _keep_foreign(self, p: Path) -> None:
        """This registry owns the file, so keys someone put there by hand are about to go: keep one copy of them."""
        copy = p.with_name(p.name + ".before-homelab")
        if copy.exists() or not p.exists():
            return
        old = p.read_text(errors="replace")
        ours = {v["key"].split()[1] for v in self.keys.values()}
        if any(ln.strip() and not ln.lstrip().startswith("#") and not ours & set(ln.split()) for ln in old.splitlines()):
            jsonfile.write(copy, old)


def _lock_admin_keyfile(p: Path) -> None:
    """sshd ignores administrators_authorized_keys unless ONLY Administrators + SYSTEM can touch it.
    SIDs, not names: on a Portuguese Windows the group is "Administradores", so a name fails."""
    import subprocess

    subprocess.run(["icacls", str(p), "/inheritance:r", "/grant", "*S-1-5-32-544:F", "*S-1-5-18:F"],
                   capture_output=True, timeout=30, check=False)


# --------------------------------------------------------------------------- status helpers
def key_type_label(ktype: str) -> str:
    """A friendly algorithm name for an SSH key type, for a list chip."""
    k = str(ktype or "")
    if not k:
        return "unknown"
    return {"ssh-ed25519": "Ed25519", "ssh-rsa": "RSA", "ssh-dss": "DSA"}.get(k, k.replace("ecdsa-sha2-", "ECDSA ").upper())


def short_fingerprint(fp: str) -> str:
    """A short fingerprint for a compact row: 'SHA256:AbCd...wXyz'."""
    s = str(fp or "")
    if len(s) <= 20:
        return s or "-"
    return s[:12] + "..." + s[-5:]


def key_line(entry: dict[str, Any]) -> str:
    """One line for an authorized key: name, algorithm, enabled state and short fingerprint."""
    e = entry or {}
    state = "enabled" if e.get("enabled", True) else "disabled"
    return f"{e.get('name') or '?'} - {key_type_label(e.get('type'))} - {state} - {short_fingerprint(e.get('fp'))}"


def keys_summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for the key registry: total / enabled counts and a per-type breakdown."""
    rows = entries or []
    enabled = [e for e in rows if e.get("enabled", True)]
    by_type: dict[str, int] = {}
    for e in rows:
        t = key_type_label(e.get("type"))
        by_type[t] = by_type.get(t, 0) + 1
    return {"total": len(rows), "enabled": len(enabled), "disabled": len(rows) - len(enabled),
            "by_type": by_type,
            "text": f"{len(enabled)} of {len(rows)} key{'s' if len(rows) != 1 else ''} enabled"}


def mask_key(key: str) -> str:
    """A public key shortened for a log / list: keep the type and comment, hide the blob."""
    parts = str(key or "").split()
    if not parts:
        return ""
    head = parts[0]
    tail = parts[2] if len(parts) > 2 else ""
    return f"{head} ••••" + (f" {tail}" if tail else "")
