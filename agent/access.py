"""Three-factor access control for the portable pen client.

A pen may reach the sensitive portable features (files, terminal) only after all three:

  1. Device key  - the pen signs a fresh challenge with its enrolled Ed25519 key.
                   An un-enrolled copy has no trusted key, so a copied pen is rejected.
  2. Home password - the pen proves it with an HMAC over the challenge; the password
                   itself never crosses the wire, and only a derived verifier is stored.
  3. App approval - the connect waits for an Approve on your phone/watch. If no device
                   approves in time, the connect fails closed (no session).

Only then does the agent issue a short-lived session token, bound to that device and to a
read-only / files / shell permission set, that the portable endpoints require. Sessions
expire and are revoked on disconnect. Nothing here deletes files or touches OS logs.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

import jsonfile

CHALLENGE_TTL = 90          # seconds a challenge stays valid
APPROVAL_TTL = 120          # seconds to approve on the phone/watch
SESSION_TTL = 3600          # seconds a session lives without activity
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1
LEVELS = ("view", "files", "shell")


def _pw_salt_key(password: str, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P).derive(password.encode())


class Access:
    AUDIT_MAX = 300

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.state: dict[str, Any] = {"pw": None, "devices": {}, "audit": []}
        self._sig: tuple[int, int] | None = None
        self._fresh()
        self._chal: dict[str, tuple[bytes, float]] = {}
        self._pending: dict[str, dict[str, Any]] = {}
        self._sessions: dict[str, dict[str, Any]] = {}
        # Called when a pending request appears or resolves, so the agent can wake the
        # watch/phone's quiet background sync (set by agent.py). No-op by default.
        self.notify: Any = lambda: None

    # ------------------------------------------------------------------ persistence

    def _stat(self) -> tuple[int, int] | None:
        try:
            st = self.path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _fresh(self) -> None:
        """Re-read the file if `agent.py password` changed it while the agent runs, so the new home
        password applies at once (and the old one stops working) without a restart."""
        sig = self._stat()
        if sig is None or sig == self._sig:
            return
        old_pw = self.state.get("pw")
        self.state = {"pw": None, "devices": {}, "audit": [], **json.loads(self.path.read_text())}
        self._sig = sig
        if old_pw and self.state.get("pw") != old_pw and hasattr(self, "_sessions"):
            self._sessions.clear()  # pens connected with the old password must connect again

    def _save(self) -> None:
        jsonfile.save(self.path, self.state, indent=2)
        self._sig = self._stat()

    def audit(self, kind: str, detail: str = "", fp: str = "") -> None:
        """Record who/what/when. Never stores passwords, keys, or file contents."""
        self._fresh()
        name = (self.device(fp) or {}).get("name", "") if fp else ""
        self.state["audit"].append({"t": int(time.time()), "k": kind, "x": detail,
                                    "fp": fp[:8], "name": name})
        self.state["audit"] = self.state["audit"][-self.AUDIT_MAX:]
        self._save()

    def audit_log(self, limit: int = 100) -> list[dict[str, Any]]:
        self._fresh()
        return list(reversed(self.state["audit"][-limit:]))

    @property
    def has_password(self) -> bool:
        self._fresh()
        return bool(self.state.get("pw"))

    def set_password(self, password: str) -> None:
        self._fresh()
        if not password:
            raise ValueError("choose a home password")
        salt = os.urandom(16)
        self.state["pw"] = {"salt": salt.hex(), "key": _pw_salt_key(password, salt).hex()}
        self._save()
        self._sessions.clear()  # pens connected with the old password must connect again

    def _pw_key(self) -> bytes:
        return bytes.fromhex(self.state["pw"]["key"])

    def _check_pw(self, proof_hex: str, challenge: bytes) -> bool:
        self._fresh()
        if not self.has_password:
            return False
        expected = hmac.new(self._pw_key(), b"connect" + challenge, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, proof_hex or "")

    # ------------------------------------------------------------------ devices

    def device(self, fp: str) -> dict[str, Any] | None:
        self._fresh()
        return self.state["devices"].get(fp)

    def devices(self) -> list[dict[str, Any]]:
        self._fresh()
        out = []
        for fp, d in self.state["devices"].items():
            out.append({"fp": fp, "name": d.get("name", ""), "disabled": d.get("disabled", False),
                        "last": d.get("last", 0), "enrolled": d.get("enrolled", 0)})
        return sorted(out, key=lambda d: d["name"].lower())

    def set_disabled(self, fp: str, disabled: bool) -> None:
        self._fresh()
        if fp in self.state["devices"]:
            self.state["devices"][fp]["disabled"] = disabled
            self._save()
            if disabled:
                self.revoke_device(fp)

    def remove_device(self, fp: str) -> None:
        self._fresh()
        self.state["devices"].pop(fp, None)
        self._save()
        self.revoke_device(fp)

    # ------------------------------------------------------------------ challenge

    def new_challenge(self) -> dict[str, Any]:
        self._fresh()
        self._gc()
        cid = secrets.token_hex(8)
        challenge = os.urandom(32)
        self._chal[cid] = (challenge, time.time() + CHALLENGE_TTL)
        salt = self.state["pw"]["salt"] if self.has_password else ""
        return {"cid": cid, "challenge": base64.b64encode(challenge).decode(),
                "pw_salt": salt, "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P,
                "set_pw": 0 if self.has_password else 1}

    def _take_challenge(self, cid: str) -> bytes:
        item = self._chal.pop(cid, None)
        if not item or item[1] < time.time():
            raise PermissionError("challenge expired")
        return item[0]

    @staticmethod
    def _verify_sig(pub_hex: str, challenge: bytes, sig_b64: str) -> bool:
        try:
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub_hex)).verify(base64.b64decode(sig_b64), challenge)
            return True
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------------ enrollment

    def enroll(self, cid: str, pub_hex: str, name: str, pw_proof: str, sig_b64: str) -> dict[str, Any]:
        """Register a new pen's public key. Needs the home password + a signature + approval."""
        challenge = self._take_challenge(cid)
        if not self._check_pw(pw_proof, challenge):
            raise PermissionError("wrong home password")
        if not self._verify_sig(pub_hex, challenge, sig_b64):
            raise PermissionError("bad device signature")
        fp = hashlib.sha256(b"homelab-pen-device" + bytes.fromhex(pub_hex)).hexdigest()[:16]
        return self._await_approval(fp, name or fp, "enroll", on_ok=lambda: self._store_device(fp, pub_hex, name))

    def _store_device(self, fp: str, pub_hex: str, name: str) -> dict[str, Any]:
        self._fresh()  # the approval took up to two minutes: saving the older state would undo a password changed meanwhile
        self.state["devices"][fp] = {"pub": pub_hex, "name": name or fp, "enrolled": int(time.time()), "disabled": False}
        self._save()
        self.audit("enroll", f"enrolled pen '{name or fp}'", fp)
        return {"fp": fp}

    # ------------------------------------------------------------------ connect

    def connect(self, cid: str, fp: str, pw_proof: str, sig_b64: str, level: str) -> dict[str, Any]:
        challenge = self._take_challenge(cid)
        dev = self.device(fp)
        if not dev or dev.get("disabled"):
            raise PermissionError("this pen is not enrolled (or was revoked)")
        if not self._check_pw(pw_proof, challenge):
            raise PermissionError("wrong home password")
        if not self._verify_sig(dev["pub"], challenge, sig_b64):
            raise PermissionError("bad device signature")
        if level not in LEVELS:
            level = "view"

        def grant() -> dict[str, Any]:
            cur = self.device(fp)  # looked up again: the pen may have been revoked while this waited for approval
            if not cur or cur.get("disabled"):
                raise PermissionError("this pen is not enrolled (or was revoked)")
            sess = secrets.token_urlsafe(24)
            self._sessions[sess] = {"fp": fp, "level": level, "expires": time.time() + SESSION_TTL}
            cur["last"] = int(time.time())
            self._save()
            self.audit("connect", f"session granted ({level})", fp)
            return {"sess": sess, "level": level, "ttl": SESSION_TTL, "name": dev.get("name", "")}

        return self._await_approval(fp, dev.get("name", fp), level, on_ok=grant)

    # ------------------------------------------------------------------ approvals (phone/watch)

    def _await_approval(self, fp: str, name: str, kind: str, on_ok: Any) -> dict[str, Any]:
        aid = secrets.token_hex(6)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[aid] = {"aid": aid, "fp": fp, "name": name, "kind": kind,
                              "created": time.time(), "fut": fut, "on_ok": on_ok}
        self.notify()  # wake background sync so the watch/phone shows the request at once
        return {"await": aid}

    async def wait_approval(self, aid: str) -> dict[str, Any]:
        item = self._pending.get(aid)
        if not item:
            raise PermissionError("no such approval")
        try:
            ok = await asyncio.wait_for(item["fut"], APPROVAL_TTL)
        except TimeoutError:
            raise PermissionError("approval timed out on your phone/watch") from None
        finally:
            self._pending.pop(aid, None)
        if not ok:
            raise PermissionError("denied on your phone/watch")
        return item["on_ok"]()

    def resolve_approval(self, aid: str, ok: bool) -> bool:
        item = self._pending.get(aid)
        if not item or item["fut"].done():
            return False
        item["fut"].set_result(ok)
        if not ok:
            self.audit("deny", f"denied {item['kind']} for '{item['name']}'", item["fp"])
        self.notify()  # the request is gone now; refresh the watch/phone
        return True

    def pending_alerts(self) -> list[dict[str, str]]:
        self._gc()
        verb = {"enroll": "Enroll pen", "view": "Connect (view)", "files": "Connect (files)", "shell": "Connect (terminal)"}
        return [{"id": f"access:{a['aid']}", "aid": a["aid"],
                 "x": f"{verb.get(a['kind'], 'Connect')}: {a['name']}"}
                for a in self._pending.values() if not a["fut"].done()]

    # ------------------------------------------------------------------ sessions

    def check_session(self, sess: str, need: str = "view") -> dict[str, Any]:
        s = self._sessions.get(sess or "")
        if not s or s["expires"] < time.time():
            self._sessions.pop(sess or "", None)
            raise PermissionError("session expired - connect again")
        order = {lvl: i for i, lvl in enumerate(LEVELS)}
        if order[s["level"]] < order.get(need, 0):
            raise PermissionError(f"this session is '{s['level']}', not '{need}'")
        s["expires"] = time.time() + SESSION_TTL  # activity keeps it alive
        return s

    def revoke(self, sess: str) -> None:
        s = self._sessions.pop(sess or "", None)
        if s:
            self.audit("disconnect", "session ended", s["fp"])

    def revoke_device(self, fp: str) -> None:
        for sess in [k for k, v in self._sessions.items() if v["fp"] == fp]:
            self._sessions.pop(sess, None)

    def sessions(self) -> list[dict[str, Any]]:
        now = time.time()
        return [{"fp": v["fp"], "level": v["level"], "left": int(v["expires"] - now)}
                for v in self._sessions.values() if v["expires"] > now]

    def _gc(self) -> None:
        now = time.time()
        self._chal = {k: v for k, v in self._chal.items() if v[1] > now}
        for aid in [k for k, v in self._pending.items() if now - v["created"] > APPROVAL_TTL + 5]:
            self._pending.pop(aid, None)
        self._sessions = {k: v for k, v in self._sessions.items() if v["expires"] > now}


# --------------------------------------------------------------------------- status helpers
LEVEL_WORDS = {"view": "view only", "control": "control", "manage": "manager", "full": "full access"}


def level_word(level: str) -> str:
    """A friendly word for a device / session access level."""
    return LEVEL_WORDS.get(str(level), str(level or "unknown"))


def device_line(device: dict[str, Any]) -> str:
    """One line for an enrolled device: name, short fingerprint and enabled state."""
    d = device or {}
    fp = str(d.get("fp") or "")[:8] or "?"
    state = "disabled" if d.get("disabled") else "enabled"
    return f"{d.get('name') or 'Unnamed'} ({fp}) - {state}"


def session_line(session: dict[str, Any]) -> str:
    """One line for a live session: device, level and time left in minutes."""
    s = session or {}
    mins = max(0, int(s.get("left", 0) / 60))
    return f"{str(s.get('fp') or '?')[:8]} - {level_word(s.get('level'))} - {mins} min left"


def access_summary(devices: list[dict[str, Any]], sessions: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for home access: enrolled / enabled devices and live sessions."""
    devs = devices or []
    enabled = sum(1 for d in devs if not d.get("disabled"))
    return {"devices": len(devs), "enabled": enabled, "disabled": len(devs) - enabled,
            "sessions": len(sessions or []),
            "text": f"{enabled} of {len(devs)} devices enabled, {len(sessions or [])} connected"}


def audit_line(entry: dict[str, Any]) -> str:
    """One line for an audit-log entry: kind, who and detail."""
    e = entry or {}
    who = str(e.get("name") or e.get("fp") or "system")
    detail = str(e.get("x") or "")
    return f"{e.get('k', 'event')} - {who}" + (f": {detail[:60]}" if detail else "")
