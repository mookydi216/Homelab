"""Device identity, lockdown mode, manager role and a master control code.

This is the server-enforced core of the homelab's security (Pillar 1). It is deliberately
standalone and has NO side effects on the request path until the agent wires it in behind the
`security_enforce` config flag, so it can be added and tested without risk of locking anyone out.

What it provides
----------------
* **Unique token per device + recorded device id.** Each enrolled device gets its own secret
  token and a recorded hardware/install device id. A request carries both. If a *known* token is
  presented with a *different* device id (a copied/stolen token), the agent drops into **lockdown**.
  An *unknown* token is just rejected (not a lockdown — that would let anyone trigger one).
* **Lockdown mode.** Blocks all access except a send-only log feed for the manager device. It can
  only be lifted by (a) a command run on the server, or (b) the manager device **plus** the master
  control code. Entering lockdown kills every live connection.
* **Master control code.** A 10–15 digit code generated once on first run; only a scrypt hash is
  stored. Shown to the operator once (by the agent/installer), never again.
* **Manager role.** The first enrolled device becomes the manager; more can be promoted later. The
  manager may list and kill any live connection (lockdown does this automatically). Non-managers
  never see the manager surface (the agent hides it by role).

Nothing here stores a password or a raw token in the clear, logs a secret, or deletes anything.
"""

from __future__ import annotations

import functools
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Optional

import jsonfile

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1
MASTER_DIGITS = 12           # within the 10–15 the user asked for
LOG_MAX = 500
SIGNIN_TRIES = 5             # wrong account passwords before that device is blocked
MASTER_TRIES = 3             # wrong master control codes before that device is blocked


class Locked(PermissionError):
    """Raised when the network is in lockdown and the caller is not allowed through."""


class Unauthorized(PermissionError):
    """Raised for an unknown/disabled device or token — without tripping lockdown."""


class Blocked(Locked):
    """This device guessed wrong too often: no account sign-in or master code from it until a manager
    unblocks it (there is no timed unlock)."""

    def __init__(self) -> None:
        super().__init__("This device is blocked after too many wrong passwords — ask a manager to unblock it")


def _scrypt(secret: str, salt: bytes) -> bytes:
    return hashlib.scrypt(secret.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)


def _locked(method: Any) -> Any:  # noqa: ANN401
    """Status screens read this state in worker threads while the event loop changes it: without a lock a
    re-read of the file could put an older copy back over a change (a lockdown, a block) being made."""
    @functools.wraps(method)
    def call(self: Any, *args: Any, **kw: Any) -> Any:  # noqa: ANN401
        with self._lock:
            return method(self, *args, **kw)
    return call


def _sha(token: str) -> str:
    # Tokens are high-entropy secrets, so a plain SHA-256 is a safe lookup handle (no salt needed).
    return hashlib.sha256(b"homelab-device-token/v1" + token.encode()).hexdigest()


class Security:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.state: dict[str, Any] = {
            "master": None,                 # {"salt": hex, "hash": hex}
            "devices": {},                  # device_id -> {name, token_sha, role, perms, enrolled, disabled, last}
            "token_index": {},              # token_sha -> device_id
            "lockdown": {"on": False, "reason": "", "since": 0},
            "log": [],
            "fails": {},                    # device_id -> {signin, master, blocked: "" | "signin" | "master", since, name}
        }
        self._sig: tuple[int, int] | None = None
        self._lock = threading.RLock()
        self._fresh()
        # Live connections: conn_id -> {device_id, ip, started, killed}. In memory only.
        self._conns: dict[str, dict[str, Any]] = {}
        # Called when lockdown toggles, so the agent can wake the watch/phone. No-op by default.
        self.notify: Any = lambda: None

    # ------------------------------------------------------------------ persistence / log

    def _stat(self) -> tuple[int, int] | None:
        try:
            st = self.path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    @_locked
    def _fresh(self) -> None:
        """Re-read the file if something else changed it — `agent.py master reset`, `lockdown lift` or
        `enroll` run while the agent is up — so the change applies at once and is never written over."""
        sig = self._stat()
        if sig is None or sig == self._sig:
            return
        loaded = json.loads(self.path.read_text())
        self.state = {"master": None, "devices": {}, "token_index": {},
                      "lockdown": {"on": False, "reason": "", "since": 0}, "log": [], "fails": {}, **loaded}
        self._sig = sig

    @_locked
    def _save(self) -> None:
        jsonfile.save(self.path, self.state, indent=2)
        self._sig = self._stat()

    @_locked
    def log(self, kind: str, detail: str = "", device_id: str = "") -> None:
        """Append a security event. Never records tokens, codes or file contents."""
        self._fresh()
        name = self.state["devices"].get(device_id, {}).get("name", "") if device_id else ""
        self.state["log"].append({"t": int(time.time()), "k": kind, "x": detail,
                                  "dev": device_id[:12], "name": name})
        self.state["log"] = self.state["log"][-LOG_MAX:]
        self._save()

    def log_tail(self, limit: int = 100) -> list[dict[str, Any]]:
        self._fresh()
        return list(reversed(self.state["log"][-limit:]))

    # ------------------------------------------------------------------ master control code

    @property
    def has_master(self) -> bool:
        self._fresh()
        return bool(self.state.get("master"))

    @_locked
    def ensure_master(self) -> Optional[str]:
        """Create the master code on first run. Returns it ONCE (to show the operator), else None."""
        if self.has_master:
            return None
        code = "".join(secrets.choice("0123456789") for _ in range(MASTER_DIGITS))
        self.set_master(code)
        return code

    def set_master(self, code: str) -> None:
        self._fresh()
        if not (code.isdigit() and 10 <= len(code) <= 15):
            raise ValueError("master control code must be 10–15 digits")
        salt = os.urandom(16)
        self.state["master"] = {"salt": salt.hex(), "hash": _scrypt(code, salt).hex()}
        self._save()
        self.log("master", "master control code set")

    def verify_master(self, code: str) -> bool:
        self._fresh()
        m = self.state.get("master")
        if not m or not code:
            return False
        got = _scrypt(code, bytes.fromhex(m["salt"]))
        return hmac.compare_digest(got, bytes.fromhex(m["hash"]))

    # ------------------------------------------------------------------ devices & manager role

    @_locked
    def enroll_device(self, device_id: str, name: str = "", role: Optional[str] = None,
                      perms: Optional[list[str]] = None) -> str:
        """Register a device and return its new secret token (shown once). First device = manager."""
        self._fresh()
        if not device_id:
            raise ValueError("a device id is required")
        token = secrets.token_urlsafe(24)
        token_sha = _sha(token)
        first = not self.state["devices"]
        resolved_role = role or ("manager" if first else "user")
        # Drop any previous token this device had (re-enroll replaces it).
        old = self.state["devices"].get(device_id, {}).get("token_sha")
        if old:
            self.state["token_index"].pop(old, None)
        self.state["devices"][device_id] = {
            "name": name or device_id[:8], "token_sha": token_sha, "role": resolved_role,
            "perms": perms or [], "enrolled": int(time.time()), "disabled": False, "last": 0,
        }
        self.state["token_index"][token_sha] = device_id
        self._save()
        self.log("enroll", f"enrolled '{name or device_id[:8]}' ({resolved_role})", device_id)
        return token

    def device(self, device_id: str) -> Optional[dict[str, Any]]:
        self._fresh()
        return self.state["devices"].get(device_id)

    @_locked
    def devices(self) -> list[dict[str, Any]]:
        self._fresh()
        return [{"id": did, "name": d.get("name", ""), "role": d.get("role", "user"),
                 "disabled": d.get("disabled", False), "perms": d.get("perms", []),
                 "enrolled": d.get("enrolled", 0), "last": d.get("last", 0)}
                for did, d in self.state["devices"].items()]

    def is_manager(self, device_id: str) -> bool:
        self._fresh()
        d = self.state["devices"].get(device_id, {})
        return d.get("role") == "manager" and not d.get("disabled")

    def last_manager(self, device_id: str) -> bool:
        """True when no other enabled manager would be left without this device."""
        return self.is_manager(device_id) and not any(
            d["role"] == "manager" and not d["disabled"] and d["id"] != device_id for d in self.devices())

    @_locked
    def set_role(self, device_id: str, role: str) -> None:
        self._fresh()
        if role not in ("manager", "user"):
            raise ValueError("role must be 'manager' or 'user'")
        if device_id not in self.state["devices"]:
            raise Unauthorized("no such device")
        self.state["devices"][device_id]["role"] = role
        self._save()
        self.log("role", f"role set to {role}", device_id)

    @_locked
    def rename_device(self, device_id: str, name: str) -> None:
        """The manager's name for an enrolled device (the registry's own copy; Seen keeps the label shown everywhere)."""
        self._fresh()
        d = self.state["devices"].get(device_id)
        if not d:
            raise Unauthorized("no such device")
        d["name"] = " ".join(str(name).split())[:40]
        self._save()
        self.log("rename", d["name"], device_id)

    @_locked
    def set_disabled(self, device_id: str, disabled: bool) -> None:
        self._fresh()
        d = self.state["devices"].get(device_id)
        if not d:
            raise Unauthorized("no such device")
        d["disabled"] = disabled
        self._save()
        self.log("disable" if disabled else "enable", "", device_id)
        if disabled:
            for cid in [c for c, v in self._conns.items() if v["device_id"] == device_id]:
                self._conns.pop(cid, None)

    @_locked
    def remove_device(self, device_id: str) -> None:
        self._fresh()
        d = self.state["devices"].pop(device_id, None)
        if d and d.get("token_sha"):
            self.state["token_index"].pop(d["token_sha"], None)
        self._save()
        self.log("remove", "", device_id)

    # ------------------------------------------------------------------ the gate

    @_locked
    def check(self, token: str, device_id: str) -> dict[str, Any]:
        """Authorise one request. The core rule: a known token on the wrong device → LOCKDOWN."""
        self._fresh()
        sha = _sha(token or "")
        owner = self.state["token_index"].get(sha)
        if owner is None:
            # Unknown token: reject, but never let an outsider trigger lockdown with a bad guess.
            raise Unauthorized("unknown token")
        if owner != device_id:
            self.enter_lockdown(f"token for '{self._name(owner)}' used from another device")
            raise Locked("network is in lockdown")
        dev = self.state["devices"][owner]
        if dev.get("disabled"):
            raise Unauthorized("device disabled")
        if self.state["lockdown"]["on"] and dev.get("role") != "manager":
            raise Locked("network is in lockdown")
        dev["last"] = int(time.time())
        return dev

    def _name(self, device_id: str) -> str:
        return self.state["devices"].get(device_id, {}).get("name", device_id[:8])

    # ------------------------------------------------------------------ lockdown

    @property
    def locked(self) -> bool:
        self._fresh()
        return bool(self.state["lockdown"]["on"])

    def lockdown_info(self) -> dict[str, Any]:
        self._fresh()
        return dict(self.state["lockdown"])

    @_locked
    def enter_lockdown(self, reason: str) -> None:
        self._fresh()
        if self.state["lockdown"]["on"]:
            return
        self.state["lockdown"] = {"on": True, "reason": reason, "since": int(time.time())}
        self._conns.clear()  # kill every live connection
        self._save()
        self.log("lockdown", f"ENTERED: {reason}")
        self.notify()

    def server_lift(self) -> None:
        """Lift lockdown from a trusted command run on the server itself."""
        self._lift("server command")

    @_locked
    def lift_with_code(self, device_id: str, code: str) -> None:
        """Lift lockdown from the manager device, with the master control code. Wrong codes count
        towards blocking the device (`agent.py lockdown lift` on the PC always works)."""
        if not self.is_manager(device_id):
            raise Unauthorized("only the manager device can lift lockdown")
        self.check_blocked(device_id)
        if not self.verify_master(code):
            self.log("lockdown", "failed lift (bad master code)", device_id)
            if self.record_failure(device_id, "master"):
                raise Blocked()
            raise Unauthorized("wrong master control code")
        self.record_success(device_id, "master")
        self._lift(f"manager '{self._name(device_id)}' + master code", device_id)

    # ------------------------------------------------------------------ too many wrong passwords

    def is_blocked(self, device_id: str) -> bool:
        self._fresh()
        return bool(self.state["fails"].get(device_id, {}).get("blocked"))

    def check_blocked(self, device_id: str) -> None:
        """Raise `Blocked` for a blocked device — even when this time the password is right."""
        if self.is_blocked(device_id):
            raise Blocked()

    @_locked
    def record_failure(self, device_id: str, what: str, name: str = "") -> bool:
        """Count one wrong password ("signin") or master code ("master"). Returns True when this one
        blocks the device. Kept in the state file, so a restart doesn't reset it."""
        self._fresh()
        f = self.state["fails"].setdefault(device_id, {"signin": 0, "master": 0, "blocked": "", "since": 0, "name": ""})
        f[what] = f.get(what, 0) + 1
        if name:
            f["name"] = name
        now_blocked = not f["blocked"] and f[what] >= (SIGNIN_TRIES if what == "signin" else MASTER_TRIES)
        if now_blocked:
            f["blocked"], f["since"] = what, int(time.time())
        self._save()
        if now_blocked:
            self.log("blocked", f"after {f[what]} wrong {'account passwords' if what == 'signin' else 'master codes'}"
                     + (f" ({f['name']})" if f["name"] else ""), device_id)
            self.notify()
        return now_blocked

    @_locked
    def record_success(self, device_id: str, what: str) -> None:
        """A right password clears the count — but never a block (only a manager does that)."""
        self._fresh()
        f = self.state["fails"].get(device_id)
        if f and not f.get("blocked") and f.get(what):
            f[what] = 0
            self._save()

    @_locked
    def unblock(self, device_id: str, by: str = "") -> bool:
        self._fresh()
        f = self.state["fails"].pop(device_id, None)
        if f is None:
            return False
        self._save()
        self.log("unblocked", f"by '{self._name(by)}'" if by else "on the PC", device_id)
        self.notify()
        return True

    @_locked
    def blocked(self) -> list[dict[str, Any]]:
        self._fresh()
        return [{"id": did, "name": f.get("name") or self._name(did), "why": f["blocked"], "since": f.get("since", 0)}
                for did, f in self.state["fails"].items() if f.get("blocked")]

    @_locked
    def _lift(self, how: str, device_id: str = "") -> None:
        self._fresh()
        if not self.state["lockdown"]["on"]:
            return
        self.state["lockdown"] = {"on": False, "reason": "", "since": 0}
        self._save()
        self.log("lockdown", f"LIFTED via {how}", device_id)
        self.notify()

    # ------------------------------------------------------------------ live connections

    def register_connection(self, device_id: str, ip: str = "") -> str:
        cid = secrets.token_hex(6)
        self._conns[cid] = {"device_id": device_id, "ip": ip, "started": int(time.time()), "killed": False}
        return cid

    def end_connection(self, cid: str) -> None:
        self._conns.pop(cid, None)

    def connection_alive(self, cid: str) -> bool:
        c = self._conns.get(cid)
        return bool(c) and not c["killed"] and not self.locked

    def connections(self) -> list[dict[str, Any]]:
        return [{"cid": cid, "device_id": c["device_id"], "name": self._name(c["device_id"]),
                 "ip": c["ip"], "started": c["started"]} for cid, c in list(self._conns.items())]

    @_locked
    def kill_connection(self, cid: str) -> bool:
        c = self._conns.get(cid)
        if not c:
            return False
        c["killed"] = True
        self._conns.pop(cid, None)
        self.log("kill", f"connection from {c['ip'] or '?'} ended", c["device_id"])
        return True


# ---------------------------------------------------------------------------- seen devices

ONLINE_S = 180  # a device that made a request this recently counts as connected


class Seen:
    """Every device that talks to the agent over the encrypted channel, enrolled or not.

    The security registry only knows *enrolled* devices, so before enrolment the Manager showed
    "0 devices" while a watch and two phones were happily using the agent. This records each
    device id from the (authenticated) envelope: its self-reported name/kind, last IP, whether it
    came over the home Wi-Fi or the tunnel, and when it was last heard from. Small and throttled
    to disk so it survives restarts without a write per request.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.devices: dict[str, dict[str, Any]] = {}
        self._saved = 0.0
        try:
            if self.path.exists():
                self.devices = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.devices = {}

    def touch(self, device_id: str, ip: str = "", via: str = "", name: str = "", kind: str = "",
              now: Optional[float] = None) -> None:
        if not device_id:
            return
        now = time.time() if now is None else now
        d = self.devices.get(device_id)
        new = d is None
        if new:
            d = self.devices[device_id] = {"first": int(now), "req": 0, "name": "", "kind": ""}
        d.update(last=int(now), ip=ip, via=via)
        d["req"] = d.get("req", 0) + 1
        if name:
            d["name"] = name[:60]
        if kind and not d.get("kind"):
            d["kind"] = kind[:20]
        if new or now - self._saved > 120:
            self.save(now)

    def label(self, device_id: str, kind: str) -> None:
        """Fill in the kind from what a device does (e.g. location reports = a watch) if it didn't say."""
        d = self.devices.get(device_id)
        if d is not None and not d.get("kind"):
            d["kind"] = kind[:20]

    def save(self, now: Optional[float] = None) -> None:
        self._saved = time.time() if now is None else now
        try:
            jsonfile.save(self.path, self.devices, indent=1, private=False)
        except OSError:
            pass

    def forget(self, device_id: str) -> None:
        self.devices.pop(device_id, None)
        self.save()

    def set_label(self, device_id: str, label: str) -> bool:
        """A manager gives a device a name of their own ("Mum's phone"); it wins over the name the device reports. '' removes it."""
        d = self.devices.get(device_id)
        if d is None:
            return False
        label = " ".join(str(label).split())[:40]
        if label:
            d["label"] = label
        else:
            d.pop("label", None)
        self.save()
        return True

    def name_of(self, device_id: str, fallback: str = "") -> str:
        """The name to show for a device: the manager's label, else what it reported, else `fallback`."""
        d = self.devices.get(device_id) or {}
        return d.get("label") or d.get("name") or fallback

    def list(self, now: Optional[float] = None) -> list[dict[str, Any]]:
        now = time.time() if now is None else now
        out = [{"id": k, **v, "reported": v.get("name", ""), "name": v.get("label") or v.get("name", ""),
                "online": now - v.get("last", 0) < ONLINE_S} for k, v in self.devices.items()]
        return sorted(out, key=lambda d: -d.get("last", 0))


# --------------------------------------------------------------------------- status helpers
ROLE_WORDS = {"manager": "manager", "user": "user", "admin": "admin", "guest": "guest"}


def role_word(role: str) -> str:
    """A friendly word for a device's role."""
    return ROLE_WORDS.get(str(role), str(role or "unknown"))


def known_device_line(device: dict[str, Any]) -> str:
    """One line for a known network device: name / id, label and online state."""
    d = device or {}
    name = str(d.get("name") or d.get("id") or "?")[:32]
    line = f"{name} - {role_word(d.get('role'))}"
    if d.get("label"):
        line += f" ({d['label']})"
    if "online" in d:
        line += " - online" if d["online"] else " - offline"
    return line


def lockdown_text(info: dict[str, Any]) -> str:
    """Plain language for the lockdown state, for a status card."""
    i = info or {}
    if not i.get("locked"):
        return "not locked"
    why = str(i.get("reason") or "")
    return "locked" + (f" ({why[:60]})" if why else "")


def device_summary(devices: list[dict[str, Any]]) -> dict[str, Any]:
    """A card for paired devices: total, managers and enabled count."""
    rows = devices or []
    managers = sum(1 for d in rows if d.get("role") == "manager")
    return {"total": len(rows), "managers": managers,
            "enabled": sum(1 for d in rows if not d.get("disabled")),
            "text": f"{len(rows)} device{'s' if len(rows) != 1 else ''}, {managers} manager{'s' if managers != 1 else ''}"}


def blocked_line(device: dict[str, Any]) -> str:
    """One line for a blocked device: name and number of failed attempts."""
    d = device or {}
    fails = int(d.get("fails") or 0)
    return f"{d.get('name') or d.get('id') or '?'} - {fails} failed attempt{'s' if fails != 1 else ''}"
