"""User profiles, permissions and per-profile cloud quotas (Pillar 2).

Each profile has a name, a password (only a scrypt hash is stored — the password is never saved or
transmitted in the clear; login is challenge-response, like the pen's home password), a permission set
(it only sees features it is allowed), a personal cloud quota, and an opt-in to the dual-drive mirror.
Profiles are created/managed by the manager (device role in security.py, or a profile holding the
`manage` permission). This module is pure logic + a JSON state file, so it is fully unit-testable.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import threading
import time
from functools import wraps
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import jsonfile
import textfmt

# PBKDF2-HMAC-SHA256 so phone/watch clients (which have PBKDF2 built in, not scrypt) can compute the
# login proof locally and never send the password. 200k iterations matches the pairing KDF.
PBKDF2_ITERATIONS = 200_000

# The features a profile may be granted. `manage` is the admin permission (create profiles, see the
# manager surface, allocate quotas). Clients hide whatever the profile lacks.
MEDIA_KINDS = ("movies", "series", "anime", "music", "youtube")

PERMISSIONS = ("view", "files", "cloud", "media", "actions", "power", "terminal", "network", "manage",
               "pc", "location", "ai", "ai_full", "receive", "upload", "stream", "books", "screen", "vm", "browser", "camera", "notes",
               "ai_local", "home", "voice", "dns", "metrics", "sandbox", "clipboard", "phones", "memos", "photos", "retro", "mesh")

# What each permission does, for the account screens (phone app, web, `agent.py account`). Each one is
# a separate switch, so an account can be "cloud only", "watch location only", "Claude only", and so on.
PERMISSION_INFO = {
    "view": "See the module tiles shared with this account",
    "cloud": "Private cloud: files, upload, trash, auto-sync from the phone",
    "media": "Gallery: photos and videos, editor, convert, stack",
    "actions": "Press the buttons on shared module tiles (alarm, camera, ...)",
    "pc": "See the PC read-only: CPU, memory, disks, temperatures (cannot change anything)",
    "location": "See only the watch's location on the map (nothing else about the PC)",
    "ai": "Claude chat, basic: answers questions, cannot touch the PC",
    "ai_full": "Claude chat, full: can also read files and run tools on the PC (still asks you to approve)",
    "receive": "Make receive links, so other people can send this account files",
    "stream": "Watch movies and listen to music from the server's library",
    "books": "Read books from the server's library (and keep bookmarks)",
    "screen": "See and control the PC's screen from the browser (mouse and keyboard)",
    "vm": "Use the Linux test machine (a virtual computer on the server) from the browser",
    "browser": "Use the remote web browser that runs on the server (for blocked or local sites)",
    "notes": "Write notes with pictures in the browser (private to this account)",
    "camera": "Use the Nikon camera over Wi-Fi: live view, shutter, focus, download and stack photos",
    "upload": "Send files to the owner (like a receive link, but permanent; nothing else)",
    "ai_local": "Ask the local AI (the model on your own hardware); never reaches the cloud",
    "home": "Smart home: lights, scenes and MQTT devices",
    "voice": "Talk to the home assistant (voice or text) to control lights and ask questions",
    "dns": "See the ad-blocker (Pi-hole / AdGuard) numbers: blocked domains, query load",
    "metrics": "See the PC's CPU, memory, disk and network history over days and weeks",
    "sandbox": "Open a throw-away Linux container with strict limits, for testing commands",
    "clipboard": "Send text and snippets between your devices through the server",
    "phones": "See where the phones that allowed it are, and use lost mode on them",
    "memos": "Voice memos from the watch, turned into notes",
    "photos": "Search photos by date, place and what is in them",
    "retro": "Manage the retro-handheld ROM/BIOS library and see paired handhelds and their saves",
    "mesh": "See the T1000-E card's location, messages, nodes and routes (same visibility as the watch's location)",
}
# Ready-made sets, so making an account is one choice instead of a dozen checkboxes.
PRESETS = {
    "cloud": ["view", "cloud", "media"],
    "family": ["view", "cloud", "media", "actions"],
    "viewer": ["view"],
    "location": ["location"],
    "claude": ["ai"],
    "uploader": ["upload"],
    "streaming": ["stream", "books"],
    "cloud-only": ["cloud"],
    "local-ai": ["ai_local"],
    "smart-home": ["home", "voice"],
    "dns-viewer": ["dns", "metrics"],
    "find-phones": ["phones", "location"],
}

# What the manager's personal account gets (everything except `manage`, which is a device role)
OWNER_PERMS = ("view", "cloud", "media", "actions", "pc", "location", "ai", "ai_full", "receive", "stream", "books", "screen", "vm", "browser", "camera", "notes",
               "ai_local", "home", "voice", "dns", "metrics", "sandbox", "clipboard", "phones", "memos", "photos", "retro", "mesh")

_NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,31}$")
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)), *(f"lpt{i}" for i in range(10))}


def check_name(name: str) -> str:
    """An account name is also its cloud folder's name, so keep it simple and safe on every OS."""
    name = name.strip()
    if not _NAME_OK.match(name) or name.endswith((".", " ")) or name.lower() in _RESERVED:
        raise ValueError("use 1-32 letters, digits, spaces, '.', '-' or '_' (starting with a letter or digit)")
    return name


def _derive(secret: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", secret.encode(), salt, PBKDF2_ITERATIONS, dklen=32)


def _locked(fn: Callable[..., Any]) -> Callable[..., Any]:
    """One change at a time: uploads and recounts call from worker threads, and a re-read of the file between another
    thread's change and its save would lose that change."""
    @wraps(fn)
    def wrapped(self: Profiles, *a: Any, **kw: Any) -> Any:  # noqa: ANN401
        with self._lock:
            return fn(self, *a, **kw)
    return wrapped


class Profiles:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self._lock = threading.RLock()
        self.path = Path(path)
        self.state: dict[str, Any] = {"profiles": {}}
        self._raw = b""
        self._fresh()

    # ------------------------------------------------------------------ persistence
    @_locked
    def _fresh(self) -> None:
        """Re-read the file if something else changed it — `agent.py profile …` / `agent.py account`
        while the agent runs — so the agent sees the change at once and never writes over it."""
        try:
            raw = self.path.read_bytes()  # a few KB; comparing bytes beats coarse file timestamps
        except OSError:
            return
        if raw != self._raw:
            self.state = {"profiles": {}, **json.loads(raw)}
            self._raw = raw

    def _save(self) -> None:
        jsonfile.save(self.path, self.state, indent=2)
        self._raw = self.path.read_bytes()

    # ------------------------------------------------------------------ profiles
    @_locked
    def create(self, name: str, password: str, perms: Optional[Iterable[str]] = None,
               quota_bytes: int = 0, dual_drive: bool = False) -> None:
        self._fresh()
        name = check_name(name)
        if name in self.state["profiles"]:
            raise ValueError("a profile with that name already exists")
        if not password:
            raise ValueError("choose a password for the profile")
        bad = [p for p in (perms or []) if p not in PERMISSIONS]
        if bad:
            raise ValueError(f"unknown permission(s): {', '.join(bad)}")
        salt = os.urandom(16)
        self.state["profiles"][name] = {
            "pw": {"salt": salt.hex(), "key": _derive(password, salt).hex()},
            "perms": sorted(set(perms or ["view"])),
            "quota": int(quota_bytes), "dual": bool(dual_drive),
            "created": int(time.time()), "cloud_used": 0,
        }
        self._save()

    @_locked
    def ensure_owner(self, name: str, password: str) -> None:
        """The manager's own cloud account: same name and password as the web sign-in, every switch on,
        no quota. Made when the web password is set; later calls just keep the password in step."""
        self._fresh()
        name = check_name(name)
        if name in self.state["profiles"]:
            self.set_password(name, password)
            self._get(name)["perms"] = sorted(set(self._get(name)["perms"]) | set(OWNER_PERMS))
            self._save()
        else:
            self.create(name, password, OWNER_PERMS)

    @_locked
    def remove(self, name: str) -> None:
        self._fresh()
        self.state["profiles"].pop(name, None)
        self._save()

    def exists(self, name: str) -> bool:
        self._fresh()
        return name in self.state["profiles"]

    def list(self) -> list[dict[str, Any]]:
        self._fresh()
        return [{"name": n, "perms": p["perms"], "media": {"off": p.get("media_off") or [], "music_folders": p.get("music_folders") or []}, "quota": p["quota"], "dual": p["dual"],
                 "used": p.get("cloud_used", 0), "created": p.get("created", 0), "duress": bool(p.get("duress"))}
                for n, p in self.state["profiles"].items()]

    # ------------------------------------------------------------------ passwords (never stored clear)
    @_locked
    def set_password(self, name: str, password: str) -> None:
        p = self._get(name)
        if not password:
            raise ValueError("choose a password")
        salt = os.urandom(16)
        p["pw"] = {"salt": salt.hex(), "key": _derive(password, salt).hex()}
        p.pop("duress", None)  # the duress key is tied to the old salt: set it again after a password change
        self._save()

    def _key(self, name: str) -> bytes:
        return bytes.fromhex(self._get(name)["pw"]["key"])

    def login_salt(self, name: str) -> dict[str, Any]:
        """What a client needs to compute the proof locally (so the password never leaves the device)."""
        p = self._get(name)
        return {"salt": p["pw"]["salt"], "iterations": PBKDF2_ITERATIONS}

    def verify(self, name: str, password: str) -> bool:
        """Direct check (CLI/tests)."""
        if not self.exists(name):
            return False
        p = self.state["profiles"][name]["pw"]
        got = _derive(password, bytes.fromhex(p["salt"]))
        return hmac.compare_digest(got, bytes.fromhex(p["key"]))

    def verify_proof(self, name: str, proof_hex: str, challenge: bytes) -> bool:
        """Challenge-response: client sends HMAC(scrypt_key, b'login'+challenge); password never sent."""
        if not self.exists(name):
            return False
        expected = hmac.new(self._key(name), b"login" + challenge, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, proof_hex or "")

    # ------------------------------------------------------------------ duress passcode
    # A second password for the same account. It signs in exactly like the real one (same salt, so a client cannot tell),
    # but the session it gets is empty, and the server is told to go into its emergency mode (see webui_server / routes_cloud).
    @_locked
    def set_duress(self, name: str, password: str) -> None:
        p = self._get(name)
        if not password:
            raise ValueError("choose a duress passcode")
        if self.verify(name, password):
            raise ValueError("the duress passcode must differ from the real password")
        p["duress"] = _derive(password, bytes.fromhex(p["pw"]["salt"])).hex()
        self._save()

    @_locked
    def clear_duress(self, name: str) -> None:
        self._get(name).pop("duress", None)
        self._save()

    def has_duress(self, name: str) -> bool:
        return bool(self.exists(name) and self._get(name).get("duress"))

    def verify_duress_proof(self, name: str, proof_hex: str, challenge: bytes) -> bool:
        if not self.has_duress(name):
            return False
        expected = hmac.new(bytes.fromhex(self._get(name)["duress"]), b"login" + challenge, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, proof_hex or "")

    # ------------------------------------------------------------------ permissions
    def perms(self, name: str) -> list[str]:
        return list(self._get(name)["perms"])

    # ------------------------------------------------------------------ media rules (2026-11-22)
    # Watching and listening are split per account: films, series, anime and music each have their own rule on top
    # of `stream`, and music can be limited to some folders. Stored as what is switched OFF, so accounts made
    # before these rules keep everything they had.
    def media_rules(self, name: str) -> dict[str, Any]:
        p = self._get(name)
        return {"off": list(p.get("media_off") or []), "music_folders": list(p.get("music_folders") or [])}

    @_locked
    def set_media_rules(self, name: str, off: Iterable[str], music_folders: Iterable[str]) -> None:
        bad = [k for k in off if k not in MEDIA_KINDS]
        if bad:
            raise ValueError(f"unknown media kind(s): {', '.join(bad)}")
        p = self._get(name)
        p["media_off"] = sorted(set(off))
        p["music_folders"] = sorted({str(f).strip().strip("/") for f in music_folders if str(f).strip().strip("/")})
        self._save()

    def can_media(self, name: str, kind: str) -> bool:
        p = self._get(name)
        return "stream" in p["perms"] and kind not in (p.get("media_off") or [])

    def effective_perms(self, name: str) -> list[str]:
        """The switches plus the media rules as words the apps can test: movies, series, anime, music."""
        return sorted(set(self.perms(name)) | {k for k in MEDIA_KINDS if self.can_media(name, k)})

    def has_perm(self, name: str, perm: str) -> bool:
        return perm in self._get(name)["perms"]

    @_locked
    def set_perms(self, name: str, perms: Iterable[str]) -> None:
        bad = [p for p in perms if p not in PERMISSIONS]
        if bad:
            raise ValueError(f"unknown permission(s): {', '.join(bad)}")
        self._get(name)["perms"] = sorted(set(perms))
        self._save()

    # ------------------------------------------------------------------ cloud quota
    @_locked
    def set_quota(self, name: str, quota_bytes: int) -> None:
        self._get(name)["quota"] = int(quota_bytes)
        self._save()

    @_locked
    def set_dual(self, name: str, dual: bool) -> None:
        self._get(name)["dual"] = bool(dual)
        self._save()

    @_locked
    def set_cloud_used(self, name: str, used_bytes: int) -> None:
        p, used = self._get(name), max(0, int(used_bytes))
        if p.get("cloud_used") != used:
            p["cloud_used"] = used
            self._save()

    @_locked
    def add_cloud_used(self, name: str, delta: int) -> None:
        """Adjust the stored usage by `delta` bytes (a sync upload: no need to walk the whole cloud for one file)."""
        p = self._get(name)
        p["cloud_used"] = max(0, int(p.get("cloud_used", 0)) + int(delta))
        self._save()

    def within_quota(self, name: str, additional_bytes: int) -> bool:
        """True if the profile can store `additional_bytes` more. quota 0 = unlimited."""
        p = self._get(name)
        if p["quota"] <= 0:
            return True
        return p.get("cloud_used", 0) + max(0, additional_bytes) <= p["quota"]

    def _get(self, name: str) -> dict[str, Any]:
        self._fresh()
        p = self.state["profiles"].get(name)
        if p is None:
            raise KeyError(f"no such profile: {name}")
        return p


# --------------------------------------------------------------------------- status helpers
PERM_WORDS = {"view": "View", "files": "Files", "cloud": "Cloud", "media": "Gallery", "actions": "Buttons",
              "pc": "PC status", "location": "Location", "ai": "Claude", "ai_full": "Claude (full)", "manage": "Manage",
              "books": "Books", "stream": "Streaming", "notes": "Notes", "home": "Smart home", "voice": "Voice",
              "upload": "Upload", "photos": "Photo search", "retro": "Retro", "mesh": "Mesh"}


def perm_word(code: str) -> str:
    """A short friendly word for a permission code, for a chip."""
    return PERM_WORDS.get(str(code), str(code or "unknown").replace("_", " ").title())


def perms_text(codes: list[str]) -> str:
    """Permissions as readable text, e.g. 'View, Cloud and Gallery'."""
    words = [perm_word(c) for c in (codes or [])]
    if not words:
        return "no permissions"
    if len(words) == 1:
        return words[0]
    return ", ".join(words[:-1]) + " and " + words[-1]


def _size_text(n: int | float) -> str:
    """Account quota sizes use the one shared formatter (textfmt.bytes_text)."""
    return textfmt.bytes_text(n)


def quota_line(profile: dict[str, Any]) -> str:
    """One line for an account's storage quota: used / limit plus the mirror and duress flags."""
    p = profile or {}
    q = int(p.get("quota") or 0)
    used = int(p.get("used") or 0)
    bits = [f"{_size_text(used)} used of {_size_text(q)}" if q else f"{_size_text(used)} used (no limit)"]
    if p.get("dual"):
        bits.append("mirrored")
    if p.get("duress"):
        bits.append("has duress password")
    return " · ".join(bits)


def profile_line(profile: dict[str, Any]) -> str:
    """One line for a profile in the account list: name and its permissions."""
    p = profile or {}
    return f"{p.get('name', '?')} - {perms_text(p.get('perms') or [])}"


def preset_choices() -> list[dict[str, str]]:
    """The ready-made account presets for a picker, with a short description each."""
    return [{"id": k, "text": k.replace("-", " ").title(), "perms": ", ".join(v)} for k, v in PRESETS.items()]
