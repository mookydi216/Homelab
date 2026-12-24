"""Password-protected browser UI served by the homelab agent over the tunnel.

The watch and phone talk to the agent with the AES `POST /x` envelope (see secure.py).
A web browser can't speak that, so this module adds a separate, password-authenticated
HTTP surface that the Gate routes to *before* its "external requests must be encrypted"
block. Sign-in is three things together:

  1. The password never leaves the browser: it proves it knows it (challenge-response,
     PBKDF2-SHA256 + HMAC over a one-time server challenge, like the pen and profile logins).
  2. A manager phone/watch must Approve the sign-in (it shows a 4-digit code the browser shows).
  3. Approved, the browser gets a random session token kept only in that tab
     (sessionStorage, sent as `Authorization: Bearer`) - NO cookie; closing the tab ends it,
     and an agent restart ends every session.

Pages carry a per-response CSP nonce, so only the scripts the agent itself served can run.
The agent token never reaches the browser: `/ui/api/*` proxies to `/v1/*` server-side.

Surface:
  GET  /                 the sign-in page (forwards to the app when this tab already has a session)
  GET  /ui/app           the single-page app shell (no data; every call needs the session token)
  GET  /ui/account       the page an *account* session gets (its own cloud, gallery, albums, tiles)
  GET  /ui/code          manager-only code chat, talking to OpenCode through /ui/api/opencode/*
  POST /ui/challenge     {account?} -> {cid, salt, it, label, challenge}
  POST /ui/login         {cid, proof} -> 202 {pending, code, ttl} for a manager phone/watch to
                         approve (or 200 {session} when approval is off / local-skip)
  POST /ui/login/wait    {rid}  long-poll: 200 {session} once approved, 202 still waiting,
                         403 denied, 410 expired
  POST /ui/logout        ends this tab's session
  POST /ui/device/pair   {cid, proof, device:{k,d,n}} -> same shape as /ui/login (202 pending /
                         200), but mints a device key (phone/watch/retro, see secure.DeviceKeys)
                         instead of a browser session - so pairing a new retro handheld needs only
                         this PC's own address + the web password, no separate spoken pairing words
                         or physical access to run `pair.sh`. The SAME challenge (account = this
                         PC's sign-in name) and the SAME /ui/login/wait poll the browser uses.
  *    /ui/api/<path>     authenticated proxy -> /v1/<path> (GET/POST/DELETE/PUT)

Two kinds of sign-in (F9): the PC's web password (the whole UI, as before), or one of the cloud
accounts (profiles.py) with that account's own password. An account session reaches only the
account's own areas (ACCOUNT_API), with a profile session the agent mints for it, so the cloud
routes check its permissions exactly as they do for a phone signed in to that account.

Everything is stdlib + raw ASGI so it stays independent of FastAPI, exactly like the Gate.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import ipaddress
import json
import re
import secrets
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

import jsonfile
import tunnel_guard

Send = Callable[[dict[str, Any]], Awaitable[None]]
# call_api(method, path, query, body[, profile_session]) -> (status, content_type, body_bytes)
CallApi = Callable[..., Awaitable[tuple[int, str, bytes]]]

SESSION_SECONDS = 12 * 60 * 60  # a sign-in lasts at most half a day (and only while the tab is open)
APPROVAL_SECONDS = 120  # a sign-in waiting for the phone/watch expires after this
CHALLENGE_SECONDS = 120
KDF_ITERATIONS = 100_000  # PBKDF2-SHA256; the browser does this once per sign-in
MAX_BODY = 80 * 1024 * 1024  # file uploads go through the proxy body (FileStore caps reads at 64 MB)
# What an account session may reach (path prefix -> the permission it also needs, "" = the route
# checks it itself). Everything else - the PC's controls, Claude, managers - stays home-password only.
ACCOUNT_API = {"/v1/cloud": "", "/v1/media": "", "/v1/albums": "", "/v1/modules": "view", "/v1/upload": "upload", "/v1/library": "", "/v1/books": "books", "/v1/chat": "", "/v1/screen": "", "/v1/notes": "notes", "/v1/camera": "",
               # read-only views of the PC and of the watch (GET only, see READ_ONLY below)
               "/v1/sync": "pc", "/v1/disks": "pc", "/v1/history": "pc", "/v1/health": "pc", "/v1/network": "pc",
               "/v1/locator": "location", "/v1/metrics": "metrics", "/v1/smart": "pc",
               "/v1/home": "home", "/v1/assistant/ask": "voice", "/v1/assistant/audio": "voice", "/v1/dns/stats": "dns", "/v1/ai/chat": "ai_local", "/v1/aichats": "ai_local", "/v1/jellyfin": "stream",
               "/v1/clip": "clipboard", "/v1/memos": "memos", "/v1/photos": "photos", "/v1/sandbox": "sandbox", "/v1/panels": "", "/v1/panel": "",
               "/v1/retro": "retro"}
READ_ONLY = ("/v1/sync", "/v1/disks", "/v1/history", "/v1/health", "/v1/network", "/v1/locator", "/v1/metrics", "/v1/smart")


class BodyError(ValueError):
    """The request's body is too big, or stopped halfway (status 0: nobody is there to answer)."""

    def __init__(self, status: int, text: str) -> None:
        super().__init__(text)
        self.status = status


_HERE = Path(__file__).resolve().parent
_page_cache: dict[str, tuple[float, str]] = {}


def _page(name: str, fallback: str) -> str:
    """Serve the page from `webui_<name>.html` next to this module if present (re-read when it
    changes, so UI tweaks need no agent restart); otherwise the embedded copy below."""
    f = _HERE / f"webui_{name}.html"
    try:
        mtime = f.stat().st_mtime
        cached = _page_cache.get(name)
        if not cached or cached[0] != mtime:
            _page_cache[name] = (mtime, f.read_text(encoding="utf-8"))
        return _page_cache[name][1]
    except OSError:
        return fallback


def derive_key(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, KDF_ITERATIONS, 32)


DEFAULT_USER = "admin"


def stored_user(path: str | Path) -> str:
    """The manager's web sign-in name (kept next to the password key); "admin" until one is chosen."""
    try:
        return str(json.loads(Path(path).read_text()).get("user") or DEFAULT_USER)
    except (OSError, ValueError, AttributeError):
        return DEFAULT_USER


def clean_user(value: object) -> str | None:
    """A sign-in name from config.toml's `web_user` (the installer's "admin username" question): the
    same simple shape as an account name, or None - which keeps "admin" / the name already stored."""
    name = str(value or "").strip()
    return name if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,31}", name) and not name.endswith((".", " ")) else None


def store_password(path: str | Path, password: str, user: str | None = None) -> None:
    """Save the web UI password as a salted PBKDF2 key only (never the password), with the manager's
    sign-in name. Blank password = UI off. `user=None` keeps the name already stored. A running agent
    picks the change up at once and signs every browser out."""
    path = Path(path)
    if not password:
        path.unlink(missing_ok=True)
        return
    user = (user or "").strip()[:64] or stored_user(path)
    salt = secrets.token_bytes(16)
    jsonfile.save(path, {"salt": salt.hex(), "key": derive_key(password, salt).hex(), "user": user}, indent=None)


def login_proof(password: str, salt: bytes, challenge: bytes, iterations: int = KDF_ITERATIONS,
                label: str = "web-login") -> str:
    """What the browser computes (also used by tests): HMAC(PBKDF2(password), label + challenge).
    The label is "web-login" for the web password and "login" for an account (profiles.verify_proof)."""
    key = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations, 32)
    return hmac.new(key, label.encode() + challenge, hashlib.sha256).hexdigest()


def account_api_allowed(path: str, perms: list[str], method: str = "GET") -> bool:
    """May an account session call this /v1 path? Whole path segments only, no dot tricks. The PC and
    watch views are read-only: anything but GET is refused there."""
    parts = path.split("/")
    if any(p in ("", ".", "..") for p in parts[1:]) or "\\" in path:
        return False
    for prefix, perm in ACCOUNT_API.items():
        if path == prefix or path.startswith(prefix + "/"):
            if prefix in READ_ONLY and method != "GET":
                return False
            return not perm or perm in perms
    return False


# Static allowlist of desktop shells a *manager* browser can jump to. Every href is a same-origin /ui/
# page this server serves below; nothing here reaches a /v1 path or an outside site. `gate` only hides
# library shortcuts whose whole library is switched off (the keys match server_app's caps.library).
WEBUI_SHORTCUTS: tuple[dict[str, str], ...] = (
    {"id": "chat", "href": "/ui/chat", "label": "Claude chat", "desc": "Talk to Claude on this PC"},
    {"id": "code", "href": "/ui/code", "label": "Code chat", "desc": "Ask OpenCode about the homelab workspace"},
    {"id": "reader", "href": "/ui/reader", "label": "Books", "desc": "Your book library", "gate": "books"},
    {"id": "media", "href": "/ui/media", "label": "Media", "desc": "Films, music and more", "gate": "media"},
    {"id": "screen", "href": "/ui/screen", "label": "Screens", "desc": "See and control the PC screen"},
    {"id": "camera", "href": "/ui/camera", "label": "Camera", "desc": "Live cameras"},
    {"id": "sandbox", "href": "/ui/sandbox", "label": "Sandbox", "desc": "Isolated browser tools"},
    {"id": "filetools", "href": "/ui/filetools", "label": "CyberChef", "desc": "File and text toolbox"},
    {"id": "extras", "href": "/ui/extras", "label": "More", "desc": "Other desktop tools"},
)


def webui_shortcuts(caps: dict[str, Any]) -> list[dict[str, str]]:
    """Pure filter: the shortcuts to show for these caps. Account sessions (which carry an `account`
    name) get none - their own shell never renders this list. Library shortcuts follow the manager's
    enabled libraries when caps says so; a fresh copy is returned, never the registry itself."""
    if not isinstance(caps, dict) or caps.get("account"):
        return []
    library = caps.get("library")
    library = library if isinstance(library, dict) else {}
    library_known = ("books", "movies", "music", "manga", "youtube")
    has_library = any(k in library for k in library_known)
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in WEBUI_SHORTCUTS:
        href = str(entry.get("href", ""))
        sid = str(entry.get("id", ""))
        if not sid or sid in seen or not href.startswith("/ui/") or href.startswith("/ui/api/") or "v1/" in href:
            continue
        gate = entry.get("gate")
        if gate == "books" and has_library and not library.get("books"):
            continue
        if gate == "media" and has_library and not any(library.get(k) for k in library_known if k != "books"):
            continue
        seen.add(sid)
        out.append({k: v for k, v in entry.items() if k != "gate"})
    return out


class WebUI:
    """Serves the browser UI and proxies its calls to the agent API."""

    def __init__(self, password: str, token: str, server_name: str,
                 caps: Callable[[], dict[str, Any]] | None = None,
                 approval: bool = True, on_pending: Callable[[], None] | None = None,
                 local_skip: bool = False, key_file: str | Path | None = None,
                 accounts: Any = None, tickets: Any = None, guard: Any = None,  # noqa: ANN401
                 on_duress: Callable[[str, str], None] | None = None,
                 on_anomaly: Callable[[str, str, list[str]], None] | None = None,
                 device_pair: Callable[[str, str, str], dict[str, Any]] | None = None) -> None:
        self.enabled = bool(password)  # the web password is set (the whole UI); accounts are separate
        self.name = server_name
        self.caps = caps or (lambda: {})
        # Without a key file the salt is stable for this password+token (so nothing extra is stored);
        # the derived key is what proofs are checked against - the password itself is never compared
        # or sent. With a key file (store_password), its salt and key win and are re-read on change.
        self._salt = hmac.new(token.encode(), b"homelab-webui/salt/v2", hashlib.sha256).digest()[:16]
        self._key = derive_key(password or "", self._salt)
        self._key_file = Path(key_file) if key_file else None
        self._key_sig: tuple[int, int] | None = None
        self.user = stored_user(key_file) if key_file else DEFAULT_USER  # the manager's sign-in name
        # Account sign-in (F9): server_app.WebAccounts, or None. Unknown names get a stable fake salt.
        self.accounts = accounts
        self.ws_take: Callable[[str], tuple[str, int] | None] | None = None  # one-time screen tickets (screen.py)
        self.guard = guard  # session_guard.Guard: cuts a token that shows up from another browser or network
        self.on_duress = on_duress or (lambda acct, ip: None)  # the duress passcode was typed (emergency mode)
        self.on_anomaly = on_anomaly or (lambda who, ip, why: None)
        self.tickets = tickets  # media_library.Tickets: secret URLs that stream a file with Range support
        # (kind, device_id, name) -> {"token","url","ts"} on success or {} if that kind/id is refused.
        # Lets a device (phone/watch/retro handheld) pair with just this PC's address + the web
        # password, reusing the same proof/lockout/approval pipeline as a browser sign-in.
        self.device_pair = device_pair
        self._fake_salt_key = hmac.new(token.encode(), b"homelab-webui/fake-salt", hashlib.sha256).digest()
        self._challenges: dict[str, tuple[bytes, float, str]] = {}  # cid -> (challenge, time, account)
        # session token -> {"exp", "acct": "" for the web password or the account name, "ps": its
        # profile session} (memory only)
        self._sessions: dict[str, dict[str, Any]] = {}
        self._fails: list[float] = []  # recent failed sign-ins (brute-force brake)
        self._lock_until = 0.0
        # Second factor: the right proof only opens a *request*; a manager phone/watch approves it.
        # That includes a browser on this PC itself, unless `local_skip` (config web_local_skip) is on.
        self.approval = approval
        self.local_skip = local_skip
        self.on_pending = on_pending or (lambda: None)
        self._pending: dict[str, dict[str, Any]] = {}
        import passkeys                    # 2026-12-19: sign in with a fingerprint or security key
        self.passkeys = passkeys.Passkeys(Path(key_file).parent / "passkeys.json") if key_file else None
        self.on_passkey: Callable[[str, str], None] = lambda what, ip: None
        self._refresh()

    def _refresh(self) -> None:
        """Pick up a password changed by `agent.py webpassword` or the phone, without a restart."""
        if self._key_file is None:
            return
        try:
            st = self._key_file.stat()
            sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        if sig == self._key_sig:
            return
        self._key_sig = sig
        try:
            d = json.loads(self._key_file.read_text()) if sig else {}
            salt, key = bytes.fromhex(d["salt"]), bytes.fromhex(d["key"])
            self.user = str(d.get("user") or DEFAULT_USER)
        except (OSError, ValueError, KeyError, TypeError):
            salt, key = b"", b""
        if key != self._key or not key:
            # browsers signed in with the old password are signed out (account sign-ins stay)
            for t in [t for t, s in self._sessions.items() if not s["acct"]]:
                self._drop(t)
            for p in self._pending.values():   # nor may a sign-in made with it still be approved
                if not p["acct"] and p["state"] == "wait":
                    p["state"] = "no"
                    p["event"].set()
        self.enabled, self._salt, self._key = bool(key), salt or self._salt, key or self._key

    # -- routing ----------------------------------------------------------------
    def accounts_on(self) -> bool:
        return self.accounts is not None and bool(self.accounts.enabled) and self.accounts.any()

    def claims(self, path: str) -> bool:
        self._refresh()
        return (self.enabled or self.accounts_on()) and (path == "/" or path == "/favicon.ico" or path.startswith("/ui"))

    async def handle(self, scope: dict[str, Any], receive: Any, send: Send, call_api: CallApi) -> None:
        path = scope["path"]
        method = scope["method"]
        if path == "/favicon.ico":
            return await self._raw(send, 200, "image/svg+xml", _FAVICON.encode())
        # 2026-11-23, owner's choice "A" (films failed with "Can't play: Response code: 403" on home Wi-Fi): only
        # /ui/m/<ticket> - the app's own one-time media link for its players, no session, no login, just the film or
        # song bytes - may use the plain home-Wi-Fi address, as the app was designed (Repo.mediaBase). Every other
        # /ui page stays https-only.
        if method == "GET" and path.startswith("/ui/m/"):
            return await self._media(scope, send, path[len("/ui/m/"):])
        if method == "PUT" and path.startswith("/ui/up/"):
            return await self._upload(scope, receive, send, path[len("/ui/up/"):])
        if not self._secure_transport(scope):
            # Plain HTTP from another device (e.g. the home-Wi-Fi address): nothing crosses it unencrypted.
            return await self._html(send, _HTTPS_ONLY_HTML.replace("{{NAME}}", html.escape(self.name)), 403)
        if method == "POST" and path == "/ui/challenge":
            return await self._challenge(receive, send)
        if method == "POST" and path == "/ui/login":
            return await self._login(scope, receive, send)
        if method == "POST" and path == "/ui/login/wait":
            return await self._login_wait(receive, send)
        if path.startswith("/ui/passkey/") and self.passkeys is not None:
            return await self._passkey(scope, receive, send, method, path[len("/ui/passkey/"):])
        if method == "POST" and path == "/ui/device/pair":
            return await self._device_pair(scope, receive, send)
        if method == "POST" and path == "/ui/logout":
            s = self._drop(self._bearer(scope))
            if s and s["ps"] and self.accounts is not None:
                self.accounts.end(s["ps"])
            return await self._raw(send, 200, "application/json", b'{"ok":true}')
        if path.startswith("/ui/api/"):
            s = self._valid_session(scope)
            if s is None:
                return await self._raw(send, 401, "application/json", b'{"detail":"sign in"}')
            if s.get("decoy"):  # duress sign-in: an account with nothing in it
                return await self._raw(send, 200, "application/json", b'{"entries":[],"items":[],"files":[],"notes":[],"albums":[],"modules":[],"used":0,"quota":0,"path":""}')
            return await self._proxy(scope, receive, send, call_api, s)
        if method == "GET" and path == "/ui/caps":
            s = self._valid_session(scope)
            if s is None:
                return await self._raw(send, 401, "application/json", b'{"detail":"sign in"}')
            if s.get("decoy"):
                return await self._raw(send, 200, "application/json", json.dumps({"name": self.name, "account": s["acct"], "perms": ["cloud"]}).encode())
            if s["acct"]:  # an account sees its own name and permissions, nothing about the PC
                perms = self._account_perms(s)
                if perms is None:
                    return await self._raw(send, 401, "application/json", b'{"detail":"sign in"}')
                return await self._raw(send, 200, "application/json", json.dumps(
                    {"name": self.name, "account": s["acct"], "perms": perms}).encode())
            out = {"name": self.name, **self.caps()}
            out["shortcuts"] = webui_shortcuts(out)  # manager password session only; account shells get none
            mine = self._mine(s)
            if mine is not None:  # the manager's own cloud account (same name and password)
                out["mine"] = {"account": self.user, "perms": mine}
            return await self._raw(send, 200, "application/json", json.dumps(out).encode())
        if method == "GET" and path.startswith("/ui/m/"):
            return await self._media(scope, send, path[len("/ui/m/"):])
        if method == "GET" and path.startswith("/ui/lib/"):
            return await self._lib(send, path[len("/ui/lib/"):])
        if method == "GET" and path.startswith("/ui/cc/"):
            return await self._cc(send, path[len("/ui/cc/"):])
        if method == "GET" and path in ("/ui/media", "/ui/reader", "/ui/chat", "/ui/code", "/ui/screen", "/ui/camera", "/ui/notes", "/ui/sandbox", "/ui/extras", "/ui/filetools", "/ui/retro", "/ui/setup"):
            return await self._html(send, _page(path[4:], ""), scripts_self=True)  # the player / reader shells, no data
        if method == "GET" and path == "/ui/key":  # 2026-11-22: the T-Dongle USB key start page (no data, no session)
            return await self._html(send, _page("key", "not available"))
        if method == "GET" and path == "/ui/key/sw.js":  # its service worker; scope /ui/ only while a dongle is unlocked
            try:
                js = (_HERE / "webui_key_sw.js").read_bytes()
            except OSError:
                return await self._raw(send, 404, "text/plain; charset=utf-8", b"not found")
            return await self._raw(send, 200, "text/javascript; charset=utf-8", js,
                                   extra=[(b"service-worker-allowed", b"/ui/"), (b"cache-control", b"no-store")])
        if method == "GET" and path == "/ui/app":
            return await self._html(send, _page("app", _APP_HTML))  # just the shell: no data, no caps
        if method == "GET" and path == "/ui/account":
            return await self._html(send, _page("account", _ACCOUNT_HTML))  # the account shell, no data
        if method == "GET" and path in ("/", "/ui", "/ui/"):
            return await self._html(send, self._login_html(""))
        return await self._raw(send, 404, "text/html; charset=utf-8", b"not found")

    # -- sign-in ------------------------------------------------------------------
    async def _challenge(self, receive: Any, send: Send) -> None:
        now = time.time()
        try:
            acct = str(json.loads(await self._read(receive) or b"{}").get("account", "") or "").strip()[:64]
        except (ValueError, AttributeError):
            acct = ""
        if not acct:
            return await self._raw(send, 400, "application/json", b'{"detail":"type your username"}')
        home = self.enabled and acct.lower() == self.user.lower()  # the manager's own sign-in
        for cid in [c for c, v in self._challenges.items() if now - v[1] > CHALLENGE_SECONDS]:
            self._challenges.pop(cid, None)
        if len(self._challenges) >= 64:
            return await self._raw(send, 429, "application/json", b'{"detail":"busy; try again in a minute"}')
        cid, ch = secrets.token_urlsafe(12), secrets.token_bytes(32)
        self._challenges[cid] = (ch, now, "" if home else acct)
        if not home:
            # An unknown name gets a made-up salt that stays the same, so nobody can tell who exists.
            salt = (self.accounts_on() and self.accounts.salt(acct)) or hmac.new(
                self._fake_salt_key, acct.encode(), hashlib.sha256).hexdigest()[:32]
            out = {"cid": cid, "salt": salt, "it": self.accounts.iterations if self.accounts else KDF_ITERATIONS,
                   "label": "login", "challenge": ch.hex()}
        else:
            out = {"cid": cid, "salt": self._salt.hex(), "it": KDF_ITERATIONS, "label": "web-login", "challenge": ch.hex()}
        return await self._raw(send, 200, "application/json", json.dumps(out).encode())

    async def _login(self, scope: dict[str, Any], receive: Any, send: Send) -> None:
        now = time.time()
        if now < self._lock_until:
            wait = int(self._lock_until - now) + 1
            return await self._raw(send, 429, "application/json",
                                   json.dumps({"detail": f"too many tries; wait {wait}s"}).encode())
        try:
            b = json.loads(await self._read(receive) or b"{}")
            cid, proof = str(b.get("cid", "")), str(b.get("proof", ""))
        except (ValueError, AttributeError):
            cid, proof = "", ""
        if not proof.isascii():   # compare_digest raises on those: they must count as a wrong password
            proof = ""
        ch = self._challenges.pop(cid, None)  # single use
        if ch is None or now - ch[1] > CHALLENGE_SECONDS:
            return await self._raw(send, 410, "application/json", b'{"detail":"sign-in expired - try again"}')
        acct = ch[2]
        if acct:
            ok = self.accounts_on() and bool(proof) and self.accounts.verify(acct, proof, ch[0])
            if not ok and self.accounts_on() and proof and getattr(self.accounts, "verify_duress", None) \
                    and self.accounts.verify_duress(acct, proof, ch[0]):
                self._fails.clear()
                self.on_duress(acct, self._client_ip(scope))
                tok = self._mint_decoy(acct)  # looks like a normal sign-in (no approval step): an empty account
                return await self._raw(send, 200, "application/json", json.dumps({"session": tok, "account": acct}).encode())
        else:  # no web password set (accounts only): the PC sign-in is simply off
            want = hmac.new(self._key, b"web-login" + ch[0], hashlib.sha256).hexdigest()
            ok = self.enabled and bool(proof) and hmac.compare_digest(want, proof)
        if not ok:
            self._fails = [t for t in self._fails if t > now - 300] + [now]
            if len(self._fails) >= 5:
                self._lock_until = now + 60 * min(10, len(self._fails) - 4)
            return await self._raw(send, 401, "application/json", b'{"detail":"wrong password"}')
        self._fails.clear()
        if self.approval and not (self.local_skip and self._is_local(scope)):
            self._gc()
            if len(self._pending) >= 5:
                return await self._raw(send, 429, "application/json",
                                       b'{"detail":"too many sign-ins waiting; try again in a minute"}')
            rid = secrets.token_urlsafe(12)
            code = f"{secrets.randbelow(10_000):04d}"
            self._pending[rid] = {"code": code, "ip": self._client_ip(scope), "ua": self._agent(scope), "acct": acct,
                                  "created": now, "state": "wait", "event": asyncio.Event()}
            self.on_pending()
            return await self._raw(send, 202, "application/json",
                                   json.dumps({"pending": rid, "code": code, "ttl": APPROVAL_SECONDS}).encode())
        return await self._signed_in(send, acct)

    async def _passkey(self, scope: dict[str, Any], receive: Any, send: Send, method: str, what: str) -> None:
        """Passkeys stand for the manager's password and phone approval together: they are only made from a manager session
        (which had both), the browser checks finger, face or PIN, and five wrong tries lock every kind of sign-in."""
        import passkeys

        async def out(code: int, o: Any) -> None:  # noqa: ANN401
            await self._raw(send, code, "application/json", json.dumps(o).encode())
        host = dict(scope.get("headers") or []).get(b"host", b"").decode("ascii", "ignore").lower()
        pk, now, ip = self.passkeys, time.time(), self._client_ip(scope)
        try:
            b = json.loads(await self._read(receive) or b"{}") if method == "POST" else {}
            assert isinstance(b, dict)
        except (ValueError, AssertionError):
            return await out(400, {"detail": "bad request"})
        try:
            if what == "start" and method == "POST":
                if not self.enabled or not any(k["site"] == host for k in pk.rows()):
                    return await out(404, {"detail": "no passkey was made for this address yet"})
                return await out(200, pk.challenge("login"))
            if what == "login" and method == "POST":
                if now < self._lock_until:
                    return await out(429, {"detail": f"too many tries; wait {int(self._lock_until - now) + 1}s"})
                try:
                    if not self.enabled:
                        raise passkeys.Refused("the web page is off")
                    name = await asyncio.to_thread(pk.check, b, host)
                except passkeys.Refused as e:
                    self._fails = [t for t in self._fails if t > now - 300] + [now]
                    if len(self._fails) >= 5:
                        self._lock_until = now + 60 * min(10, len(self._fails) - 4)
                    return await out(401, {"detail": str(e)})
                self._fails.clear()
                self.on_passkey(f"signed in with the passkey {name}", ip)
                return await self._signed_in(send, "")
            s = self._valid_session(scope)
            if s is None or s["acct"] or s.get("decoy"):
                return await out(401, {"detail": "sign in"})
            if what == "list" and method == "GET":
                return await out(200, {"rows": pk.rows(), "here": host})
            if what == "new" and method == "POST":
                return await out(200, {**pk.challenge("add"), "user": self.user, "have": [k["id"] for k in pk.rows() if k["site"] == host]})
            if what == "add" and method == "POST":
                r = await asyncio.to_thread(pk.add, b, host)
                self.on_passkey(f"a passkey was added: {str(b.get('name') or 'Passkey')[:40]}", ip)
                return await out(200, r)
            if what == "remove" and method == "POST":
                self.on_passkey("a passkey was removed", ip)
                return await out(200, {"ok": pk.remove(str(b.get("id", "")))})
        except passkeys.Refused as e:
            return await out(400, {"detail": str(e)})
        return await out(404, {"detail": "not found"})

    async def _signed_in(self, send: Send, acct: str) -> None:
        tok = self._mint(acct)
        if not tok:
            return await self._raw(send, 403, "application/json", b'{"detail":"that account no longer exists"}')
        return await self._raw(send, 200, "application/json", json.dumps({"session": tok, "account": acct}).encode())

    async def _device_paired(self, send: Send, device: dict[str, str]) -> None:
        out = self.device_pair(device["k"], device["d"], device["n"]) if self.device_pair else {}
        if not out:
            return await self._raw(send, 403, "application/json", b'{"detail":"pairing is not available"}')
        return await self._raw(send, 200, "application/json", json.dumps(out).encode())

    async def _login_wait(self, receive: Any, send: Send) -> None:
        try:
            rid = str(json.loads(await self._read(receive) or b"{}").get("rid", ""))
        except (ValueError, AttributeError):
            rid = ""
        self._gc()
        p = self._pending.get(rid)
        if p is None:
            return await self._raw(send, 410, "application/json", b'{"detail":"sign-in expired - try again"}')
        if p["state"] == "wait":
            try:
                await asyncio.wait_for(p["event"].wait(), 25)
            except TimeoutError:
                return await self._raw(send, 202, "application/json", b'{"waiting":true}')
        self._pending.pop(rid, None)
        if p["state"] == "wait":
            return await self._raw(send, 410, "application/json", b'{"detail":"nobody approved in time - try again"}')
        if p["state"] != "ok":
            return await self._raw(send, 403, "application/json", b'{"detail":"sign-in was denied"}')
        if p.get("device"):
            return await self._device_paired(send, p["device"])
        return await self._signed_in(send, p["acct"])

    async def _device_pair(self, scope: dict[str, Any], receive: Any, send: Send) -> None:
        """Same proof/lockout/approval pipeline as `_login`, for a device (phone/watch/retro
        handheld) instead of a browser - see the docstring at the top of this file."""
        now = time.time()
        if now < self._lock_until:
            wait = int(self._lock_until - now) + 1
            return await self._raw(send, 429, "application/json",
                                   json.dumps({"detail": f"too many tries; wait {wait}s"}).encode())
        try:
            b = json.loads(await self._read(receive) or b"{}")
            cid, proof = str(b.get("cid", "")), str(b.get("proof", ""))
            d = b.get("device") if isinstance(b.get("device"), dict) else {}
            device = {"k": str(d.get("k", "")), "d": str(d.get("d", "")), "n": str(d.get("n", ""))[:60]}
        except (ValueError, AttributeError):
            cid, proof, device = "", "", {"k": "", "d": "", "n": ""}
        if self.device_pair is None or not device["k"] or not device["d"]:
            return await self._raw(send, 400, "application/json", b'{"detail":"bad device pairing request"}')
        if not proof.isascii():   # compare_digest raises on those: they must count as a wrong password
            proof = ""
        ch = self._challenges.pop(cid, None)  # single use; only a "home" (PC password) challenge pairs a device
        if ch is None or now - ch[1] > CHALLENGE_SECONDS or ch[2]:
            return await self._raw(send, 410, "application/json", b'{"detail":"sign-in expired - try again"}')
        want = hmac.new(self._key, b"web-login" + ch[0], hashlib.sha256).hexdigest()
        ok = self.enabled and bool(proof) and hmac.compare_digest(want, proof)
        if not ok:
            self._fails = [t for t in self._fails if t > now - 300] + [now]
            if len(self._fails) >= 5:
                self._lock_until = now + 60 * min(10, len(self._fails) - 4)
            return await self._raw(send, 401, "application/json", b'{"detail":"wrong password"}')
        self._fails.clear()
        if self.approval and not (self.local_skip and self._is_local(scope)):
            self._gc()
            if len(self._pending) >= 5:
                return await self._raw(send, 429, "application/json",
                                       b'{"detail":"too many sign-ins waiting; try again in a minute"}')
            rid = secrets.token_urlsafe(12)
            code = f"{secrets.randbelow(10_000):04d}"
            self._pending[rid] = {"code": code, "ip": self._client_ip(scope), "ua": self._agent(scope), "acct": "",
                                  "created": now, "state": "wait", "event": asyncio.Event(), "device": device}
            self.on_pending()
            return await self._raw(send, 202, "application/json",
                                   json.dumps({"pending": rid, "code": code, "ttl": APPROVAL_SECONDS}).encode())
        return await self._device_paired(send, device)

    # -- approval (called by the agent for the phone/watch) -----------------------
    def pending_alerts(self) -> list[dict[str, str]]:
        """Waiting sign-ins, shaped like the pen's approval alerts so the apps show Approve/Deny."""
        self._gc()
        def _label(p: dict[str, Any]) -> str:
            if p.get("device"):
                return f"Pair a {p['device']['k']} · {p['device']['n'] or p['device']['d']}"
            return f"Web sign-in · account {p['acct']}" if p["acct"] else "Web sign-in"
        return [{"id": f"access:web:{rid}", "aid": f"web:{rid}",
                 "x": f"{_label(p)} · code {p['code']} · {p['ip']} · {p['ua']}"}
                for rid, p in self._pending.items() if p["state"] == "wait"]

    def resolve(self, rid: str, ok: bool) -> bool:
        p = self._pending.get(rid)
        if p is None or p["state"] != "wait":
            return False
        p["state"] = "ok" if ok else "no"
        p["event"].set()
        return True

    def end_all_sessions(self) -> None:
        for s in self._sessions.values():
            if s["acct"] and self.accounts is not None:
                self.accounts.end(s["ps"])
        self._sessions.clear()

    def _gc(self) -> None:
        now = time.time()
        for rid in [r for r, p in self._pending.items() if now - p["created"] > APPROVAL_SECONDS]:
            p = self._pending.pop(rid)
            p["event"].set()

    def _is_local(self, scope: dict[str, Any]) -> bool:
        """A browser on this PC: loopback client and NOT arriving through the tunnel."""
        headers = dict(scope.get("headers") or [])
        if b"cf-ray" in headers or b"cf-connecting-ip" in headers:
            return False
        try:
            return ipaddress.ip_address((scope.get("client") or ("", 0))[0]).is_loopback
        except ValueError:
            return False

    @staticmethod
    def _client_ip(scope: dict[str, Any]) -> str:
        headers = dict(scope.get("headers") or [])
        cf = headers.get(b"cf-connecting-ip")
        return cf.decode("ascii", "ignore") if cf else str((scope.get("client") or ("?", 0))[0])

    @staticmethod
    def _agent(scope: dict[str, Any]) -> str:
        """A short browser/OS label from the User-Agent, so you can tell the request is yours."""
        ua = dict(scope.get("headers") or []).get(b"user-agent", b"").decode("latin-1", "ignore")
        browser = next((b for k, b in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"),
                                        ("Chrome/", "Chrome"), ("Safari/", "Safari")) if k in ua), "browser")
        system = next((o for k, o in (("Windows", "Windows"), ("Android", "Android"), ("iPhone", "iPhone"),
                                       ("iPad", "iPad"), ("Mac OS", "Mac"), ("Linux", "Linux")) if k in ua), "")
        return f"{browser} on {system}" if system else browser

    # -- sessions (memory only, no cookie) ------------------------------------------
    def _drop(self, tok: str) -> dict[str, Any] | None:
        if self.guard is not None:
            self.guard.forget(tok)
        return self._sessions.pop(tok, None)

    def _mint(self, acct: str = "") -> str:
        now = time.time()
        for t in [t for t, s in self._sessions.items() if s["exp"] < now]:
            self._drop(t)
        ps = ""
        if acct:
            ps = self.accounts.session(acct, "") if self.accounts is not None else ""
            if not ps:
                return ""
        tok = secrets.token_urlsafe(32)
        self._sessions[tok] = {"exp": now + SESSION_SECONDS, "acct": acct, "ps": ps}
        return tok

    def _mint_decoy(self, acct: str) -> str:
        tok = secrets.token_urlsafe(32)
        self._sessions[tok] = {"exp": time.time() + SESSION_SECONDS, "acct": acct, "ps": "", "decoy": True}
        return tok

    def app_session(self, acct: str = "") -> str:
        """A web session for a paired phone, so the app's in-app browser opens the web tools without a
        second sign-in. `acct` = the account the phone is signed in to, "" = the manager. "" = not possible."""
        self._refresh()
        if acct and not self.accounts_on() or not acct and not self.enabled:
            return ""
        return self._mint(acct)

    @staticmethod
    def _bearer(scope: dict[str, Any]) -> str:
        auth = dict(scope.get("headers") or []).get(b"authorization", b"").decode("latin-1", "ignore")
        return auth[7:].strip() if auth[:7].lower() == "bearer " else ""

    def _valid_session(self, scope: dict[str, Any]) -> dict[str, Any] | None:
        tok = self._bearer(scope)
        s = self._sessions.get(tok) if tok else None
        if s is None:
            return None
        if s["exp"] < time.time() or (s["acct"] and not self.accounts_on()):
            self._drop(tok)
            return None
        if self.guard is not None and not s.get("decoy"):
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in (scope.get("headers") or [])}
            why = self.guard.check(tok, headers, self._client_ip(scope), s["acct"] or "web password")
            if why:
                self._sessions.pop(tok, None)
                if s["acct"] and self.accounts is not None:
                    self.accounts.end(s["ps"])
                self.on_anomaly(s["acct"] or "web password", self._client_ip(scope), why)
                return None
        return s

    def _mine(self, s: dict[str, Any]) -> list[str] | None:
        """The manager's personal cloud account (named like the web username, same password): its
        permissions, with a live profile session kept on this web session. None = there is none."""
        if s["acct"] or self.accounts is None or not self.accounts.has(self.user):
            return None
        s["ps"] = self.accounts.session(self.user, s["ps"])
        return self.accounts.perms(self.user) if s["ps"] else None

    def _account_perms(self, s: dict[str, Any]) -> list[str] | None:
        """Keep the account's profile session alive (a fresh one if it timed out while the tab sat
        idle). None = the account is gone, so this browser is signed out."""
        ps = self.accounts.session(s["acct"], s["ps"]) if self.accounts is not None else ""
        if not ps:
            self._sessions = {t: v for t, v in self._sessions.items() if v is not s}
            return None
        s["ps"] = ps
        return self.accounts.perms(s["acct"])

    # -- api proxy --------------------------------------------------------------
    async def _proxy(self, scope: dict[str, Any], receive: Any, send: Send, call_api: CallApi,
                     s: dict[str, Any]) -> None:
        inner = "/v1/" + scope["path"][len("/ui/api/"):]
        query = scope.get("query_string", b"")
        if s["acct"]:
            perms = self._account_perms(s)
            if perms is None:
                return await self._raw(send, 401, "application/json", b'{"detail":"sign in"}')
            if not account_api_allowed(inner, perms, scope["method"]):
                return await self._raw(send, 403, "application/json", b'{"detail":"not available to an account"}')
        try:
            body = await self._read(receive) if scope["method"] in ("POST", "PUT", "PATCH", "DELETE") else b""
        except BodyError as e:
            if e.status:
                await self._raw(send, e.status, "application/json", json.dumps({"detail": str(e)}).encode())
            return None
        part = inner.split("/")[2] if len(inner.split("/")) > 2 else ""
        mine = self._mine(s) if not s["acct"] and part in ("cloud", "media", "albums", "notes") else None
        if mine is not None and account_api_allowed(inner, mine if part == "notes" else ["view"], scope["method"]):
            # The manager's own account: the PC-password session works on the account named like the manager.
            # Notes are included so the web UI sees the same notes as the phone's manager-account session.
            status, ctype, out = await call_api(scope["method"], inner, query, body, s["ps"])
        elif s["acct"]:
            status, ctype, out = await call_api(scope["method"], inner, query, body, s["ps"])
        else:
            status, ctype, out = await call_api(scope["method"], inner, query, body)
        await self._raw(send, status, ctype, out)

    # -- media: a ticket URL streams one file, with Range so seeking works ---------
    async def _media(self, scope: dict[str, Any], send: Send, tok: str) -> None:
        info = self.tickets.get(tok.split("/")[0]) if self.tickets is not None else None
        if info is not None and info.get("upload"):
            info = None   # an upload ticket (pc_encoder) is write-only: never readable here
        if tunnel_guard.is_tunnel(scope):  # film/audio/photo streams through the free Cloudflare tunnel only when that kind is allowed
            kind = tunnel_guard.kind_of_name(str(info["path"])) if info is not None else ""
            if info is None or kind not in tunnel_guard.allowed:
                return await self._raw(send, 403, "text/plain; charset=utf-8",
                                       (tunnel_guard.VIDEO_REASON if kind == "videos" else tunnel_guard.REASON).encode())
        if info is None:
            return await self._raw(send, 404, "text/plain; charset=utf-8", b"expired - reload the page")
        if info.get("url"):
            return await self._media_proxy(scope, send, info)
        path: Path = info["path"]
        try:
            if info.get("convert") == "srt":  # subtitles: SubRip -> WebVTT for <track>
                from media_library import srt_to_vtt
                data = srt_to_vtt(path.read_bytes().decode("utf-8", "replace")).encode()
                return await self._raw(send, 200, "text/vtt; charset=utf-8", data)
            size = path.stat().st_size
        except OSError:
            return await self._raw(send, 404, "text/plain; charset=utf-8", b"gone")
        start, end, status = 0, size - 1, 200
        rng = dict(scope.get("headers") or []).get(b"range", b"").decode("latin-1")
        if rng.startswith("bytes=") and "," not in rng:
            a, _, b = rng[6:].partition("-")
            try:
                if a == "":  # the last N bytes
                    start = max(0, size - int(b))
                else:
                    start = int(a)
                    end = min(size - 1, int(b)) if b else size - 1
            except ValueError:
                start, end = 0, size - 1
            if start > end or start >= size:
                return await self._raw(send, 416, "text/plain; charset=utf-8", b"bad range",
                                       extra=[(b"content-range", f"bytes */{size}".encode())])
            status = 206
        length = end - start + 1
        headers = [(b"content-type", info["ctype"].encode()), (b"content-length", str(length).encode()),
                   (b"accept-ranges", b"bytes"), (b"cache-control", b"private, max-age=3600"),
                   (b"x-content-type-options", b"nosniff"), (b"cross-origin-resource-policy", b"same-origin"),
                   (b"content-security-policy", b"sandbox; default-src 'none'")]
        if status == 206:
            headers.append((b"content-range", f"bytes {start}-{end}/{size}".encode()))
        await send({"type": "http.response.start", "status": status, "headers": headers})
        sent = 0
        try:
            with open(path, "rb") as fh:
                fh.seek(start)
                while sent < length:
                    chunk = await asyncio.to_thread(fh.read, min(262144, length - sent))
                    if not chunk:
                        break
                    sent += len(chunk)
                    await send({"type": "http.response.body", "body": chunk, "more_body": sent < length})
        except OSError:
            pass
        if sent < length:
            await send({"type": "http.response.body", "body": b""})

    async def _upload(self, scope: dict[str, Any], receive: Any, send: Send, tok: str) -> None:  # noqa: ANN401
        """One-time upload of a finished encode from the gaming PC (pc_encoder.py). Only a ticket made for it, only
        from the PC's own home-network address, never through the tunnel; the body goes to the ticket's temp file."""
        info = self.tickets.get(tok) if self.tickets is not None else None
        headers = dict(scope.get("headers") or [])
        client = str((scope.get("client") or ("", 0))[0])
        try:
            ip = ipaddress.ip_address(client)
            lan = ip.is_private and not ip.is_loopback
        except ValueError:
            lan = False
        if tunnel_guard.is_tunnel(scope) or b"cf-connecting-ip" in headers or not lan:
            return await self._raw(send, 403, "text/plain; charset=utf-8", b"home network only")
        if info is None or not info.get("upload") or info.get("received") or info.get("from_ip") != client:
            return await self._raw(send, 404, "text/plain; charset=utf-8", b"no such upload")
        dest: Path = info["path"]
        limit = int(info.get("max_bytes") or 0)
        got, buf = 0, bytearray()
        fh = await asyncio.to_thread(open, dest, "wb")
        try:
            while True:
                msg = await receive()
                if msg.get("type") == "http.disconnect":
                    raise ConnectionError("the upload stopped")
                chunk = msg.get("body", b"")
                got += len(chunk)
                if limit and got > limit:
                    raise ValueError("too big")
                buf += chunk
                if len(buf) >= 8 << 20 or not msg.get("more_body"):
                    await asyncio.to_thread(fh.write, bytes(buf))
                    buf.clear()
                if not msg.get("more_body"):
                    break
        except (OSError, ValueError) as e:   # gone, too big, or this disk is full
            await asyncio.to_thread(fh.close)
            dest.unlink(missing_ok=True)
            return await self._raw(send, 413 if isinstance(e, ValueError) else 400, "text/plain; charset=utf-8", str(e).encode())
        await asyncio.to_thread(fh.close)
        info["received"] = got
        return await self._raw(send, 200, "application/json", json.dumps({"ok": True, "bytes": got}).encode())

    async def _media_proxy(self, scope: dict[str, Any], send: Send, info: dict[str, Any]) -> None:
        """A ticket for another server's stream (Jellyfin): fetched by the agent with its own headers, Range passed on."""
        import urllib.error
        import urllib.request

        rng = dict(scope.get("headers") or []).get(b"range", b"").decode("latin-1")
        req = urllib.request.Request(info["url"], headers={**info.get("headers", {}), **({"Range": rng} if rng else {})})
        try:
            r = await asyncio.to_thread(urllib.request.urlopen, req, timeout=60)  # noqa: S310 - an address the agent made
        except urllib.error.HTTPError as e:
            return await self._raw(send, e.code if e.code in (404, 416) else 502, "text/plain; charset=utf-8", f"the media server answered {e.code}".encode())
        except OSError:
            return await self._raw(send, 502, "text/plain; charset=utf-8", b"the media server is not answering")
        try:
            headers = [(b"content-type", (r.headers.get("Content-Type") or info["ctype"]).encode()), (b"cache-control", b"private, max-age=600"),
                       (b"x-content-type-options", b"nosniff"), (b"cross-origin-resource-policy", b"same-origin"),
                       (b"content-security-policy", b"sandbox; default-src 'none'")]
            for h in ("Content-Length", "Content-Range", "Accept-Ranges"):
                if r.headers.get(h):
                    headers.append((h.lower().encode(), r.headers[h].encode()))
            await send({"type": "http.response.start", "status": r.status, "headers": headers})
            while True:
                chunk = await asyncio.to_thread(r.read, 262144)
                if not chunk:
                    break
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            await send({"type": "http.response.body", "body": b""})
        finally:
            r.close()

    async def handle_ws(self, scope: dict[str, Any], receive: Any, send: Send) -> None:  # noqa: ANN401
        """The screen viewer's WebSocket: a one-time ticket (asked for through the signed-in API) names the local
        VNC port to bridge to. Same-origin pages only, over HTTPS or on this PC."""
        import screen as screen_mod

        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers") or []}
        origin, host = headers.get("origin", ""), headers.get("host", "")
        ticket = dict(p.split("=", 1) for p in scope.get("query_string", b"").decode().split("&") if "=" in p).get("t", "")
        addr = self.ws_take(ticket) if self.ws_take and self._secure_transport(scope) and origin.split("://", 1)[-1] == host else None
        if addr is None:
            await receive()
            return await send({"type": "websocket.close", "code": 1008})
        await screen_mod.bridge(receive, send, *addr, subprotocol="binary" if "binary" in (scope.get("subprotocols") or []) else None)

    async def _lib(self, send: Send, name: str) -> None:
        """The bundled open-source script/wasm/css files (`vendor_<name>` next to this module)."""
        safe = re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name or "")
        f = _HERE / f"vendor_{name}" if safe and not name.startswith(".") else None
        types = {"js": "text/javascript; charset=utf-8", "mjs": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8",
                 "wasm": "application/wasm", "json": "application/json", "map": "application/json", "svg": "image/svg+xml"}
        ctype = types.get(name.rsplit(".", 1)[-1].lower())
        if f is None or not f.is_file() or ctype is None:
            return await self._raw(send, 404, "text/plain; charset=utf-8", b"not found")
        body = await asyncio.to_thread(f.read_bytes)
        await self._raw(send, 200, ctype, body, extra=[(b"cache-control", b"public, max-age=86400")])

    _CC_TYPES = {"html": "text/html; charset=utf-8", "js": "text/javascript; charset=utf-8", "mjs": "text/javascript; charset=utf-8",
                 "css": "text/css; charset=utf-8", "wasm": "application/wasm", "json": "application/json", "map": "application/json",
                 "svg": "image/svg+xml", "ico": "image/x-icon", "png": "image/png", "woff": "font/woff", "woff2": "font/woff2",
                 "ttf": "font/ttf", "fnt": "text/plain; charset=utf-8", "txt": "text/plain; charset=utf-8"}

    async def _cc(self, send: Send, rel: str) -> None:
        """CyberChef (client-side file/text encoding, hashing and conversion tool, bundled as-is from its
        own GCHQ Apache-2.0 release) served from webui_cyberchef/ next to this module. Unlike /ui/lib/ this
        keeps its own multi-folder layout (assets/, modules/, images/) because it loads its own chunks by
        relative path (e.g. modules/Crypto.js) - flattening the names would break that loader."""
        rel = (rel or "CyberChef_v11.5.0.html").split("?", 1)[0] or "CyberChef_v11.5.0.html"
        parts = [p for p in rel.split("/") if p not in ("", ".", "..")]
        f = (_HERE / "webui_cyberchef").joinpath(*parts) if parts and "/".join(parts) == rel else None
        ctype = self._CC_TYPES.get(f.suffix.lstrip(".").lower()) if f else None
        if ctype is None or not f.is_file():
            return await self._raw(send, 404, "text/plain; charset=utf-8", b"not found")
        body = await asyncio.to_thread(f.read_bytes)
        await self._raw(send, 200, ctype, body, extra=[(b"cache-control", b"public, max-age=86400")], scripts_self=True)

    # -- helpers ----------------------------------------------------------------
    async def _read(self, receive: Any) -> bytes:
        chunks, size = [], 0
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":   # half a body must never be used: it could be saved as the file
                raise BodyError(0, "the sender went away")
            chunks.append(msg.get("body", b""))
            size += len(chunks[-1])
            if size > MAX_BODY:
                raise BodyError(413, f"that is more than {MAX_BODY >> 20} MB at once")
            if not msg.get("more_body"):
                break
        return b"".join(chunks)

    # Hardening headers on every response: only scripts carrying this response's nonce may run (no
    # injected or external script), no framing (clickjacking), no <base> hijacking or form
    # exfiltration, and no leak-prone referrers or APIs. Inline *styles* stay allowed (the UI uses them).
    _CSP = ("default-src 'self'; script-src 'nonce-{n}'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; font-src 'self'; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
    _SEC_HEADERS = [
        (b"referrer-policy", b"no-referrer"),
        (b"x-frame-options", b"DENY"),
        (b"cross-origin-opener-policy", b"same-origin"),
        (b"permissions-policy", b"geolocation=(), camera=(), microphone=(), usb=(), payment=()"),
    ]

    def _secure_transport(self, scope: dict[str, Any]) -> bool:
        """HTTPS (the tunnel) or a browser on this PC itself. The home-Wi-Fi address is plain HTTP, so
        the web UI refuses it rather than send a session or any data unencrypted."""
        headers = dict(scope.get("headers") or [])
        if b"cf-ray" in headers or b"cf-connecting-ip" in headers or scope.get("scheme") == "https":
            return True
        return self._is_local(scope)

    async def _html(self, send: Send, body: str, status: int = 200, scripts_self: bool = False) -> None:
        nonce = secrets.token_urlsafe(16)
        body = body.replace("<script>", f'<script nonce="{nonce}">')
        await self._raw(send, status, "text/html; charset=utf-8", body.encode(), nonce=nonce, scripts_self=scripts_self)

    # The player and reader pages also run the bundled open-source libraries (pdf.js, epub.js, ...) that
    # this server itself serves from /ui/lib/: scripts from 'self', workers from 'self' or blob:, wasm.
    _CSP_LIBS = ("default-src 'self'; script-src 'self' 'nonce-{n}' 'wasm-unsafe-eval'; worker-src 'self' blob:; "
                 "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self' blob:; "
                 "frame-src 'self' blob:; "  # the book reader shows each EPUB chapter in a blob: frame
                 "font-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")

    async def _raw(self, send: Send, status: int, ctype: str, body: bytes,
                   extra: list[tuple[bytes, bytes]] | None = None, nonce: str = "", scripts_self: bool = False) -> None:
        csp = (self._CSP_LIBS if scripts_self else self._CSP).format(n=nonce or "none")
        headers = [(b"content-type", ctype.encode()), (b"content-length", str(len(body)).encode()),
                   (b"x-content-type-options", b"nosniff"), (b"content-security-policy", csp.encode())]
        if not any(k == b"cache-control" for k, _ in extra or []):
            headers.append((b"cache-control", b"no-store"))
        headers += self._SEC_HEADERS
        headers += extra or []
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    def _login_html(self, err: str) -> str:
        # "both" / "home" / "accounts": which sign-ins this PC offers, so the page shows the right fields
        mode = ("both" if self.enabled else "accounts") if self.accounts_on() else "home"
        return (_page("login", _LOGIN_HTML).replace("{{NAME}}", html.escape(self.name))
                .replace("{{ERR}}", html.escape(err)).replace("{{MODE}}", mode))


_FAVICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="7" fill="#c96442"/>'
    '<rect x="8" y="9" width="16" height="11" rx="2" fill="#fff"/>'
    '<rect x="12" y="22" width="8" height="2.5" rx="1.25" fill="#fff"/></svg>'
)


_HTTPS_ONLY_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{{NAME}}</title>
<style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#121417;
color:#eceef1;font:16px/1.5 system-ui,sans-serif;padding:16px}div{max-width:380px;text-align:center}</style></head>
<body><div><h1 style="font-size:19px">{{NAME}}</h1><p>For your safety the web UI only opens over a secure
(https) address. Use the <b>tunnel address</b> shown in the phone/watch app, or open it on the PC itself.</p></div>
</body></html>"""


# The account page lives in webui_account.html (installed next to this file); this stands in if it is missing.
_ACCOUNT_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Homelab</title></head>
<body style="background:#121417;color:#eceef1;font:16px system-ui,sans-serif;padding:24px">
<p>The account page (webui_account.html) is missing on this PC. Run the installer again to repair it.</p></body></html>"""


_LOGIN_HTML = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{NAME}} - sign in</title>
<link rel="icon" href="/favicon.ico">
<style>
:root{--bg:#262624;--panel:#30302e;--line:#403f3b;--txt:#e8e6e3;--mut:#a39f99;--acc:#c96442;}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
  background:var(--bg);color:var(--txt);font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;padding:16px}
.card{width:100%;max-width:360px;background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:28px}
.logo{width:44px;height:44px;border-radius:11px;background:var(--acc);display:flex;align-items:center;
  justify-content:center;margin:0 auto 16px;font-size:22px}
h1{font-size:19px;font-weight:600;text-align:center;margin:0 0 4px}
p.sub{text-align:center;color:var(--mut);font-size:13px;margin:0 0 22px}
label{display:block;font-size:13px;color:var(--mut);margin:0 0 6px}
input{width:100%;padding:12px 14px;border-radius:10px;border:1px solid var(--line);background:#1f1e1d;
  color:var(--txt);font-size:16px;outline:none}
input:focus{border-color:var(--acc)}
button{width:100%;margin-top:16px;padding:12px;border:0;border-radius:10px;background:var(--acc);
  color:#fff;font-size:15px;font-weight:600;cursor:pointer}
button:disabled{opacity:.6;cursor:default}
.err{color:#e5897a;font-size:13px;text-align:center;min-height:18px;margin-top:12px}
</style>
<style id="looks">
/* ---- Looks: the same five themes as the phone/watch apps (design/theme-*.png). Each theme sets
   both naming schemes in use (web UI: --panel/--txt/--mut/--acc/--ok, pen: --card/--fg/--dim/--accent). */
:root[data-look]{--panel2:var(--surf2)}
:root[data-look]{--panel:var(--surf);--card:var(--surf);--txt:var(--text);--fg:var(--text);--mut:var(--mute);--dim:var(--mute);
  --acc:var(--a1);--accent:var(--a1);--acc2:var(--a2);--accent2:var(--a2);--ok:var(--good)}
:root[data-look=basic]{--bg:#121417;--surf:#1b1e23;--surf2:#2a2f36;--line:#2c3138;--text:#eceef1;--mute:#98a0aa;
  --a1:#4c8dff;--a2:#7aa7ff;--good:#3ecf8e;--warn:#f5a524;--bad:#f0605d}
@media (prefers-color-scheme: light){:root[data-look=basic]{--bg:#f5f6f8;--surf:#fff;--surf2:#e6e9ee;--line:#d9dde3;
  --text:#15181c;--mute:#5f6874;--a1:#2f6fe0;--a2:#5a8cf0;--good:#1f9d63;--warn:#c77d00;--bad:#d23f3b}}
:root[data-look=forest]{--bg:#161a13;--surf:#20251b;--surf2:#2a3022;--line:#3d4632;--text:#e6e1cc;--mute:#9b9a80;
  --a1:#a8b86a;--a2:#c9a54e;--good:#8fb35a;--warn:#d9a441;--bad:#c8553d;--deco:#262d20}
:root[data-look=sand]{--bg:#e6dfcb;--surf:#f1ecdd;--surf2:#ddd4bb;--line:#b9ad8a;--text:#2b2a1f;--mute:#6f6a52;
  --a1:#56662b;--a2:#9a4e24;--good:#4f7a2a;--warn:#b07a12;--bad:#a3361f;--deco:#d3c9ab}
:root[data-look=tactical]{--bg:#0a0c09;--surf:#10140e;--surf2:#1c2318;--line:#2d3826;--text:#d6e4c4;--mute:#7c8c6c;
  --a1:#ff8a1f;--a2:#b4e04e;--good:#a5d84a;--warn:#ff8a1f;--bad:#ff4b3a;--deco:#1a2116}
:root[data-look=hightech]{--bg:#070b14;--surf:#111a2d;--surf2:#1a2740;--line:#20345a;--text:#e6f1ff;--mute:#7d93b5;
  --a1:#22d3ee;--a2:#a78bfa;--good:#34d399;--warn:#fbbf24;--bad:#fb7185}
/* backdrops */
:root[data-look=forest] body,:root[data-look=sand] body{background-color:var(--bg);background-attachment:fixed;
  background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='520' height='520' fill='none' stroke='%23888' stroke-opacity='.16' stroke-width='1.2'%3E%3Cellipse cx='380' cy='300' rx='150' ry='90'/%3E%3Cellipse cx='380' cy='300' rx='110' ry='62'/%3E%3Cellipse cx='382' cy='300' rx='70' ry='36'/%3E%3Cellipse cx='384' cy='301' rx='32' ry='14'/%3E%3Cpath d='M-10 110C80 60 150 150 250 100S420 40 530 90'/%3E%3Cpath d='M-10 150C90 100 150 195 260 140S420 85 530 130'/%3E%3Cellipse cx='90' cy='420' rx='90' ry='50'/%3E%3Cellipse cx='90' cy='420' rx='50' ry='26'/%3E%3C/svg%3E")}
:root[data-look=tactical] body{background-color:var(--bg);background-attachment:fixed;
  background-image:repeating-linear-gradient(0deg,rgba(180,224,78,.03) 0 1px,transparent 1px 3px),
  linear-gradient(var(--deco) 1px,transparent 1px),linear-gradient(90deg,var(--deco) 1px,transparent 1px);
  background-size:auto,34px 34px,34px 34px}
:root[data-look=hightech] body{background-color:var(--bg);background-attachment:fixed;
  background-image:radial-gradient(rgba(125,147,181,.22) 1px,transparent 1px),
  radial-gradient(120% 60% at 85% 0%,rgba(34,211,238,.14),transparent 60%),radial-gradient(90% 50% at 0% 100%,rgba(167,139,250,.14),transparent 60%);
  background-size:18px 18px,auto,auto}
/* lettering + shape */
:root[data-look=forest] body,:root[data-look=sand] body{font-family:Bahnschrift,"DIN Alternate","Roboto Condensed",system-ui,sans-serif}
:root[data-look=forest] :is(h1,h2,h3,header,.name,.title,button,.tab,label),:root[data-look=sand] :is(h1,h2,h3,header,.name,.title,button,.tab,label){letter-spacing:.08em}
:root[data-look=tactical] body,:root[data-look=tactical] :is(input,button,textarea,select){font-family:Consolas,"Cascadia Mono","DejaVu Sans Mono",monospace}
:root[data-look=tactical] :is(h1,h2,h3,header,.name,.title,button,.tab,label){letter-spacing:.12em;text-transform:uppercase}
:root[data-look=hightech] body{font-family:"Segoe UI Variable Display","Segoe UI",Inter,system-ui,sans-serif}
:root:is([data-look=forest],[data-look=sand],[data-look=tactical]) *:not(.dot):not(.look-dot){border-radius:2px!important}
:root[data-look=tactical] :is(.card,.panel,section,.box){box-shadow:inset 3px 0 0 var(--a2)}
:root[data-look=hightech] :is(.card,.panel,section,.box,header){box-shadow:0 0 0 1px rgba(34,211,238,.10),0 10px 30px rgba(0,0,0,.35)}
:root[data-look] .tabs{background:var(--surf2)}
:root[data-look=hightech] button.bad{background:transparent;color:var(--bad);border-color:var(--bad)}
:root[data-look=hightech] button:not(.tab):not(.ic):not(.bad){background-image:linear-gradient(90deg,#22d3ee,#a78bfa);color:#04101c;border-color:transparent}
:root[data-look] :is(input,textarea,select){background:var(--surf2);color:var(--text);border-color:var(--line)}
/* the picker */
#look{position:fixed;right:10px;bottom:10px;z-index:99;display:flex;gap:6px;align-items:center;padding:6px 8px;
  background:var(--surf,#222);border:1px solid var(--line,#444);border-radius:20px;font:12px system-ui,sans-serif;color:var(--mute,#aaa);opacity:.85}
#look:hover{opacity:1}
#look .look-dot{width:16px;height:16px;border-radius:50%;cursor:pointer;border:2px solid transparent}
#look .look-dot.sel{border-color:var(--text,#fff)}
</style>
<script>
(function(){var L=["basic","forest","sand","tactical","hightech"],N={basic:"Basic",forest:"Forest",sand:"Sand",tactical:"Tactical",hightech:"High-tech"},
 C={basic:"#4c8dff",forest:"#a8b86a",sand:"#c8b88a",tactical:"#ff8a1f",hightech:"#22d3ee"},cur="basic";
 try{cur=localStorage.getItem("look")||"basic"}catch(e){}
 if(L.indexOf(cur)<0)cur="basic";document.documentElement.setAttribute("data-look",cur);
 addEventListener("DOMContentLoaded",function(){var b=document.createElement("div");b.id="look";b.title="Look";
  b.appendChild(document.createTextNode("Look"));
  L.forEach(function(k){var d=document.createElement("span");d.className="look-dot"+(k==cur?" sel":"");d.title=N[k];d.style.background=C[k];
   d.onclick=function(){cur=k;document.documentElement.setAttribute("data-look",k);try{localStorage.setItem("look",k)}catch(e){}
    b.querySelectorAll(".look-dot").forEach(function(x){x.classList.toggle("sel",x===d)})};b.appendChild(d)});
  document.body.appendChild(b)})})();
</script>
</head>
<body>
<form class="card" id="f" data-mode="{{MODE}}">
  <div class="logo">&#128274;</div>
  <h1>{{NAME}}</h1>
  <p class="sub">Sign in with your username and password.</p>
  <div id="acctbox">
    <label for="acct" id="acctl">Username</label>
    <input id="acct" autocomplete="username" autocapitalize="off" spellcheck="false" autofocus style="margin-bottom:14px">
  </div>
  <label for="pw">Password</label>
  <input id="pw" type="password" autocomplete="current-password">
  <button id="go" type="submit">Sign in</button>
  <button id="pk" type="button" hidden style="background:none;border:1px solid var(--line);color:var(--txt)">Use a passkey</button>
  <div class="err" id="err">{{ERR}}</div>
  <p class="sub" style="margin:14px 0 0;font-size:12px">Your password never leaves this browser, and a manager
    phone or watch must approve every sign-in.</p>
</form>
<script>
// Already signed in in this tab? Go straight to the app.
try{if(sessionStorage.getItem('hl_s')){location.replace(sessionStorage.getItem('hl_a')?'/ui/account':'/ui/app')}}catch(_){}
const f=document.getElementById('f'),pw=document.getElementById('pw'),acct=document.getElementById('acct'),
  err=document.getElementById('err'),go=document.getElementById('go'),sub=f.querySelector('.sub');
const HINT='Sign in with your username and password.';
sub.textContent=HINT;
const hex=b=>Array.from(new Uint8Array(b),x=>x.toString(16).padStart(2,'0')).join('');
const unhex=h=>new Uint8Array(h.match(/../g).map(x=>parseInt(x,16)));
const enc=t=>new TextEncoder().encode(t);
const cat=(a,b)=>{const o=new Uint8Array(a.length+b.length);o.set(a);o.set(b,a.length);return o};
// proof = HMAC-SHA256(PBKDF2-SHA256(password, salt, it), label + challenge); the label is
// "web-login" for the PC password and "login" for an account (the server says which)
async function proofSubtle(pass,salt,it,ch,label){
  const base=await crypto.subtle.importKey('raw',enc(pass),'PBKDF2',false,['deriveBits']);
  const key=await crypto.subtle.deriveBits({name:'PBKDF2',hash:'SHA-256',salt,iterations:it},base,256);
  const hk=await crypto.subtle.importKey('raw',key,{name:'HMAC',hash:'SHA-256'},false,['sign']);
  return hex(await crypto.subtle.sign('HMAC',hk,cat(enc(label||'web-login'),ch)))}
const post=(u,b)=>fetch(u,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(b||{})});
function done(j){try{sessionStorage.setItem('hl_s',j.session);sessionStorage.setItem('hl_a',j.account||'')}catch(_){}
  location.replace(j.account?'/ui/account':'/ui/app')}
// passkey: fingerprint, face or security key instead of password + approval (made under More > Passkeys once signed in)
const ub=s=>Uint8Array.from(atob(s.replace(/-/g,'+').replace(/_/g,'/')),c=>c.charCodeAt(0)),
  bu=b=>btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'');
const pk=document.getElementById('pk');if(window.PublicKeyCredential)pk.hidden=false;
pk.onclick=async()=>{err.textContent='';pk.disabled=true;
  try{const r=await post('/ui/passkey/start'),c=await r.json();if(!r.ok)throw c.detail;
    const k=await navigator.credentials.get({publicKey:{challenge:ub(c.challenge),userVerification:'required',timeout:90000}});
    const a=k.response,q=await post('/ui/passkey/login',{cid:c.cid,id:bu(k.rawId),client:bu(a.clientDataJSON),auth:bu(a.authenticatorData),sig:bu(a.signature)}),j=await q.json();
    if(!q.ok)throw j.detail;return done(j)
  }catch(x){err.textContent=typeof x==='string'?x:'The passkey was not used.'}
  pk.disabled=false};
f.addEventListener('submit',async e=>{
  e.preventDefault();err.textContent='';err.style.color='';
  const who=acct.value.trim();
  if(!who){err.textContent='Type your username.';acct.focus();return}
  go.disabled=true;
  try{
    const cr=await post('/ui/challenge',{account:who});
    const c=await cr.json();
    if(!cr.ok){err.textContent=c.detail||'Could not sign in.';throw 0}
    sub.textContent='Checking…';
    const salt=unhex(c.salt),ch=unhex(c.challenge);
    const proof=await proofSubtle(pw.value,salt,c.it,ch,c.label);
    pw.value='';
    const r=await post('/ui/login',{cid:c.cid,proof});
    if(r.status===202){
      const p=await r.json();
      sub.textContent='Waiting for approval';
      err.style.color='var(--txt)';
      err.innerHTML='Approve this sign-in on your manager phone or watch.<br>Code: <b style="font-size:22px;letter-spacing:4px">'+String(p.code).replace(/\D/g,'')+'</b>';
      pw.disabled=true;acct.disabled=true;
      while(true){
        const w=await post('/ui/login/wait',{rid:p.pending});
        if(w.status===202)continue;
        if(w.ok){return done(await w.json())}
        const j=await w.json().catch(()=>({}));
        err.style.color='';err.textContent=j.detail||'Not approved.';break;
      }
      pw.disabled=false;acct.disabled=false;
    }else if(r.ok){return done(await r.json())}
    else{const j=await r.json().catch(()=>({}));err.textContent=j.detail||'Could not sign in.'}
  }catch(x){if(x!==0)err.textContent='Network error.'}
  sub.textContent=HINT;go.disabled=false;pw.focus();
});
</script>
</body></html>"""


_APP_HTML = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Homelab</title>
<link rel="icon" href="/favicon.ico">
<style>
:root{--bg:#262624;--panel:#2f2f2d;--panel2:#363634;--line:#403f3b;--txt:#e8e6e3;--mut:#a39f99;
  --acc:#c96442;--acc2:#d97757;--ok:#7fae71;--warn:#d6a74a;--bad:#d16a5a;}
*{box-sizing:border-box}
html,body{margin:0;height:100%}
body{background:var(--bg);color:var(--txt);font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
  display:flex;flex-direction:column}
header{display:flex;align-items:center;gap:10px;padding:10px 16px;border-bottom:1px solid var(--line);flex-wrap:wrap;
  background:var(--panel);position:sticky;top:0;z-index:5}
.logo{width:30px;height:30px;border-radius:8px;background:var(--acc);display:flex;align-items:center;
  justify-content:center;font-size:16px;flex:0 0 auto}
.name{font-weight:600}
.pill{font-size:12px;color:var(--mut);display:flex;align-items:center;gap:6px}
.dot{width:8px;height:8px;border-radius:50%;background:var(--mut)}
.dot.on{background:var(--ok)}.dot.off{background:var(--bad)}
.spacer{flex:1}
.tabs{display:flex;gap:4px;background:#1f1e1d;border-radius:10px;padding:3px}
.tab{padding:6px 14px;border-radius:8px;font-size:13px;cursor:pointer;color:var(--mut);border:0;background:none}
.tab.sel{background:var(--panel2);color:var(--txt)}
.ic{background:none;border:1px solid var(--line);color:var(--mut);border-radius:8px;padding:6px 10px;
  cursor:pointer;font-size:13px}
.ic:hover{color:var(--txt)}
main{flex:1;min-height:0;overflow:auto}
.wrap{max-width:860px;margin:0 auto;padding:16px}
.view{display:none}.view.sel{display:block}
#chat.sel,#files.sel,#notes.sel{height:100%}
/* dashboard */
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin-bottom:16px}
.stat{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px}
.stat .k{font-size:12px;color:var(--mut)}
.stat .v{font-size:24px;font-weight:600;margin-top:2px}
.stat .v small{font-size:13px;color:var(--mut);font-weight:400}
.bar{height:6px;background:#1f1e1d;border-radius:3px;overflow:hidden;margin-top:8px}
.bar>i{display:block;height:100%;background:var(--acc)}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px;margin-bottom:14px}
.card h3{margin:0 0 10px;font-size:13px;font-weight:600;color:var(--mut);text-transform:uppercase;letter-spacing:.04em}
.row{display:flex;align-items:center;gap:10px;padding:8px 0;border-top:1px solid var(--line)}
.row:first-of-type{border-top:0}
.row .t{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.row .sub{color:var(--mut);font-size:12px}
.btns{display:flex;gap:6px;flex-wrap:wrap}
.b{border:1px solid var(--line);background:var(--panel2);color:var(--txt);border-radius:8px;
  padding:7px 12px;font-size:13px;cursor:pointer}
.b:hover{border-color:var(--acc)}
.b.pri{background:var(--acc);border-color:var(--acc);color:#fff}
.b.bad{color:var(--bad);border-color:#5a3a35}
.b:disabled{opacity:.5;cursor:default}
.sdot{width:9px;height:9px;border-radius:50%;flex:0 0 auto}
.s-running{background:var(--ok)}.s-exited,.s-dead,.s-created{background:var(--mut)}.s-restarting,.s-paused{background:var(--warn)}
.empty{color:var(--mut);font-size:13px;padding:6px 0}
table{width:100%;border-collapse:collapse;font-size:13px}
td,th{text-align:left;padding:5px 4px;border-top:1px solid var(--line)}
th{color:var(--mut);font-weight:500}td.num{text-align:right;font-variant-numeric:tabular-nums}
/* claude sessions (watch-style browser) */
#chat .wrap{max-width:820px;padding:0;height:100%;display:flex;flex-direction:column}
.clist{flex:1;overflow:auto;padding:12px 16px}
.newbtn{width:100%;padding:12px;border:1px dashed var(--line);background:none;color:var(--acc);border-radius:12px;
  font-size:14px;cursor:pointer;margin-bottom:10px}
.newbtn:hover{border-color:var(--acc)}
.sess{display:flex;align-items:center;gap:10px;padding:12px;border:1px solid var(--line);border-radius:12px;
  margin-bottom:8px;cursor:pointer;background:var(--panel)}
.sess:hover{border-color:var(--acc)}
.sess .t{flex:1;min-width:0}
.sess .ti{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.sess .pv{color:var(--mut);font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.sess .dir{color:var(--mut);font-size:11px}
.s-run{background:var(--ok)}.s-perm{background:var(--warn)}.s-err{background:var(--bad)}
.s-ext{background:#6ea8c9}.s-idle{background:var(--mut)}
.conv{flex:1;display:flex;flex-direction:column;min-height:0}
.convhead{display:flex;align-items:center;gap:10px;padding:10px 14px;border-bottom:1px solid var(--line);background:var(--panel)}
.convhead .ti{flex:1;min-width:0;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.back{background:none;border:0;color:var(--acc);font-size:20px;cursor:pointer;line-height:1}
.statustxt{font-size:12px;color:var(--mut)}
.log{flex:1;overflow:auto;padding:16px;display:flex;flex-direction:column;gap:12px}
.msg{max-width:88%;white-space:pre-wrap;word-wrap:break-word;overflow-wrap:anywhere}
.msg.u{align-self:flex-end;background:var(--acc);color:#fff;padding:10px 14px;border-radius:14px 14px 4px 14px}
.msg.a{align-self:flex-start}
.msg.a .head{font-size:11px;color:var(--mut);margin-bottom:3px;text-transform:uppercase;letter-spacing:.05em}
.msg.t{align-self:flex-start;color:var(--mut);font-size:12px;font-family:ui-monospace,Menlo,Consolas,monospace;
  background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:6px 10px;max-width:92%;max-height:260px;overflow:auto}
.msg.e{align-self:center;color:var(--bad);font-size:13px}
.perm{align-self:stretch;background:var(--panel);border:1px solid var(--warn);border-radius:12px;padding:12px}
.perm .q{font-size:13px;margin-bottom:6px}
.perm pre{background:#1f1e1d;border-radius:8px;padding:8px;font-size:12px;overflow:auto;max-height:160px;margin:6px 0}
.opt{display:block;width:100%;text-align:left;margin:4px 0}
.opt.sel{border-color:var(--acc);background:var(--acc);color:#fff}
.composer{border-top:1px solid var(--line);padding:12px 14px;background:var(--panel);display:flex;gap:8px;align-items:flex-end}
.composer textarea{flex:1;resize:none;max-height:140px;min-height:24px;background:#1f1e1d;color:var(--txt);
  border:1px solid var(--line);border-radius:12px;padding:10px 12px;font:inherit;outline:none}
.composer textarea:focus{border-color:var(--acc)}
.send{background:var(--acc);border:0;color:#fff;border-radius:50%;width:40px;height:40px;font-size:18px;
  cursor:pointer;flex:0 0 auto}
.send:disabled{opacity:.5}
.sheet{position:fixed;inset:0;background:rgba(0,0,0,.5);display:none;align-items:flex-end;justify-content:center;z-index:20}
.sheet.show{display:flex}
.sheet .inner{background:var(--panel);border:1px solid var(--line);border-radius:16px 16px 0 0;width:100%;
  max-width:560px;max-height:82vh;overflow:auto;padding:16px}
@media(min-width:620px){.sheet{align-items:center}.sheet .inner{border-radius:16px}}
.ic.bad{color:var(--bad)}
.clbar{display:flex;gap:10px;align-items:center;padding:10px 16px 4px}
.clbar input{flex:1;min-width:0;background:#1f1e1d;color:var(--txt);border:1px solid var(--line);
  border-radius:10px;padding:8px 12px;font:inherit;outline:none}
.clbar input:focus{border-color:var(--acc)}
.convbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;padding:8px 14px;border-bottom:1px solid var(--line);
  background:var(--panel);font-size:12px;color:var(--mut)}
.convbar label{display:flex;gap:6px;align-items:center}
.convbar select{background:#1f1e1d;color:var(--txt);border:1px solid var(--line);border-radius:8px;padding:4px 6px;font:inherit}
.fbar{display:flex;gap:8px;align-items:center;margin-bottom:12px}
.fbar select{background:#1f1e1d;color:var(--txt);border:1px solid var(--line);border-radius:8px;padding:7px 8px;font:inherit}
.frow{display:flex;align-items:center;gap:10px;padding:10px;border:1px solid var(--line);border-radius:10px;margin-bottom:6px}
.frow .fi{flex:1;min-width:0;cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.frow .fi:hover{color:var(--acc)}
.frow .fsz{color:var(--mut);font-size:12px;font-variant-numeric:tabular-nums}
.nlist{padding:4px 0}
.note{padding:12px;border:1px solid var(--line);border-radius:12px;margin-bottom:8px;cursor:pointer;background:var(--panel)}
.note:hover{border-color:var(--acc)}
.note .nt{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.note .np{color:var(--mut);font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.nedit{display:flex;flex-direction:column;flex:1;min-height:0}
.nedit .convhead{flex-wrap:wrap;border-radius:12px;border:1px solid var(--line)}
.npane{flex:1;min-height:0;display:flex;gap:10px;margin-top:10px}
.npane textarea,.npane .md{flex:1 1 0;min-width:0;min-height:0;height:100%}
.npane textarea{background:#1f1e1d;color:var(--txt);border:1px solid var(--line);
  border-radius:12px;padding:12px;font:14px/1.6 ui-monospace,Menlo,Consolas,monospace;outline:none;resize:none}
.npane textarea:focus{border-color:var(--acc)}
.npane.edit .md{display:none}.npane.prev textarea{display:none}
@media(max-width:820px){.npane.split{flex-direction:column}}
.seg{display:flex;background:#1f1e1d;border-radius:8px;padding:2px}
.seg button{border:0;background:none;color:var(--mut);padding:5px 10px;border-radius:6px;font-size:12px;cursor:pointer}
.seg button.sel{background:var(--panel2);color:var(--txt)}
.md{overflow:auto;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:6px 18px;
  overflow-wrap:anywhere}
.md h1,.md h2,.md h3{margin:.8em 0 .4em;line-height:1.25}.md h1{font-size:1.6em}.md h2{font-size:1.3em}.md h3{font-size:1.1em}
.md code{background:#1f1e1d;border-radius:4px;padding:1px 5px;font:13px ui-monospace,Menlo,Consolas,monospace}
.md pre{background:#1f1e1d;border-radius:8px;padding:10px;overflow:auto}.md pre code{padding:0;background:none}
.md blockquote{margin:.6em 0;padding:2px 12px;border-left:3px solid var(--acc);color:var(--mut)}
.md a{color:var(--acc2)}.md hr{border:0;border-top:1px solid var(--line)}
.md li.task{list-style:none;margin-left:-1.2em}.md table{margin:.6em 0}.md td,.md th{border:1px solid var(--line);padding:4px 8px}
#notes .wrap{max-width:none}
#notes .wrap,#files .wrap{height:100%;display:flex;flex-direction:column;overflow:auto}
#notes .nlist{overflow:auto;width:100%;max-width:860px;margin:0 auto}
.nsearch{width:100%;background:#1f1e1d;color:var(--txt);border:1px solid var(--line);border-radius:10px;
  padding:8px 12px;font:inherit;outline:none;margin-bottom:10px}
.nsearch:focus{border-color:var(--acc)}
/* files: thumbnails, drop zone */
#files .wrap{position:relative}
.fthumb{width:40px;height:40px;object-fit:cover;border-radius:6px;background:#1f1e1d;flex:0 0 auto;cursor:zoom-in}
.ficon{width:40px;text-align:center;flex:0 0 auto;font-size:20px}
.drop{position:absolute;inset:8px;border:2px dashed var(--acc);border-radius:16px;background:rgba(38,38,36,.88);
  display:none;align-items:center;justify-content:center;font-size:18px;color:var(--acc2);z-index:4;pointer-events:none}
.drop.show{display:flex}
/* lightbox */
.lb{position:fixed;inset:0;background:rgba(0,0,0,.82);display:none;flex-direction:column;z-index:30}
.lb.show{display:flex}
.lbbar{display:flex;gap:8px;align-items:center;padding:10px 14px;background:var(--panel);border-bottom:1px solid var(--line)}
.lbbar span{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#lbbody{flex:1;min-height:0;overflow:auto;display:flex;align-items:center;justify-content:center;padding:12px}
#lbbody img{max-width:100%;max-height:100%;object-fit:contain}
#lbbody pre{align-self:stretch;width:100%;margin:0;white-space:pre-wrap;background:#1f1e1d;border-radius:10px;padding:12px;
  font:13px/1.5 ui-monospace,Menlo,Consolas,monospace;color:var(--txt)}
/* claude: attachments + tasks */
.msg.att{align-self:flex-start;max-width:min(88%,520px)}
.attimg{display:block;max-width:100%;max-height:360px;min-width:80px;min-height:60px;border-radius:10px;
  border:1px solid var(--line);background:var(--panel);cursor:zoom-in}
.attcap{font-size:11px;color:var(--mut);margin-top:3px;font-family:ui-monospace,Menlo,Consolas,monospace}
.tsec{font-size:12px;color:var(--mut);text-transform:uppercase;letter-spacing:.05em;margin:12px 0 4px}
.trow{display:flex;gap:10px;align-items:flex-start;padding:9px 0;border-top:1px solid var(--line)}
.trow .t{flex:1;min-width:0}.trow .sub{color:var(--mut);font-size:12px;overflow-wrap:anywhere}
.trow .sdot{margin-top:7px}
.toast{position:fixed;bottom:18px;left:50%;transform:translateX(-50%);background:#1f1e1d;border:1px solid var(--line);
  color:var(--txt);padding:10px 16px;border-radius:10px;font-size:13px;opacity:0;transition:opacity .2s;pointer-events:none;z-index:9}
.toast.show{opacity:1}
</style>
<style id="looks">
/* ---- Looks: the same five themes as the phone/watch apps (design/theme-*.png). Each theme sets
   both naming schemes in use (web UI: --panel/--txt/--mut/--acc/--ok, pen: --card/--fg/--dim/--accent). */
:root[data-look]{--panel2:var(--surf2)}
:root[data-look]{--panel:var(--surf);--card:var(--surf);--txt:var(--text);--fg:var(--text);--mut:var(--mute);--dim:var(--mute);
  --acc:var(--a1);--accent:var(--a1);--acc2:var(--a2);--accent2:var(--a2);--ok:var(--good)}
:root[data-look=basic]{--bg:#121417;--surf:#1b1e23;--surf2:#2a2f36;--line:#2c3138;--text:#eceef1;--mute:#98a0aa;
  --a1:#4c8dff;--a2:#7aa7ff;--good:#3ecf8e;--warn:#f5a524;--bad:#f0605d}
@media (prefers-color-scheme: light){:root[data-look=basic]{--bg:#f5f6f8;--surf:#fff;--surf2:#e6e9ee;--line:#d9dde3;
  --text:#15181c;--mute:#5f6874;--a1:#2f6fe0;--a2:#5a8cf0;--good:#1f9d63;--warn:#c77d00;--bad:#d23f3b}}
:root[data-look=forest]{--bg:#161a13;--surf:#20251b;--surf2:#2a3022;--line:#3d4632;--text:#e6e1cc;--mute:#9b9a80;
  --a1:#a8b86a;--a2:#c9a54e;--good:#8fb35a;--warn:#d9a441;--bad:#c8553d;--deco:#262d20}
:root[data-look=sand]{--bg:#e6dfcb;--surf:#f1ecdd;--surf2:#ddd4bb;--line:#b9ad8a;--text:#2b2a1f;--mute:#6f6a52;
  --a1:#56662b;--a2:#9a4e24;--good:#4f7a2a;--warn:#b07a12;--bad:#a3361f;--deco:#d3c9ab}
:root[data-look=tactical]{--bg:#0a0c09;--surf:#10140e;--surf2:#1c2318;--line:#2d3826;--text:#d6e4c4;--mute:#7c8c6c;
  --a1:#ff8a1f;--a2:#b4e04e;--good:#a5d84a;--warn:#ff8a1f;--bad:#ff4b3a;--deco:#1a2116}
:root[data-look=hightech]{--bg:#070b14;--surf:#111a2d;--surf2:#1a2740;--line:#20345a;--text:#e6f1ff;--mute:#7d93b5;
  --a1:#22d3ee;--a2:#a78bfa;--good:#34d399;--warn:#fbbf24;--bad:#fb7185}
/* backdrops */
:root[data-look=forest] body,:root[data-look=sand] body{background-color:var(--bg);background-attachment:fixed;
  background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='520' height='520' fill='none' stroke='%23888' stroke-opacity='.16' stroke-width='1.2'%3E%3Cellipse cx='380' cy='300' rx='150' ry='90'/%3E%3Cellipse cx='380' cy='300' rx='110' ry='62'/%3E%3Cellipse cx='382' cy='300' rx='70' ry='36'/%3E%3Cellipse cx='384' cy='301' rx='32' ry='14'/%3E%3Cpath d='M-10 110C80 60 150 150 250 100S420 40 530 90'/%3E%3Cpath d='M-10 150C90 100 150 195 260 140S420 85 530 130'/%3E%3Cellipse cx='90' cy='420' rx='90' ry='50'/%3E%3Cellipse cx='90' cy='420' rx='50' ry='26'/%3E%3C/svg%3E")}
:root[data-look=tactical] body{background-color:var(--bg);background-attachment:fixed;
  background-image:repeating-linear-gradient(0deg,rgba(180,224,78,.03) 0 1px,transparent 1px 3px),
  linear-gradient(var(--deco) 1px,transparent 1px),linear-gradient(90deg,var(--deco) 1px,transparent 1px);
  background-size:auto,34px 34px,34px 34px}
:root[data-look=hightech] body{background-color:var(--bg);background-attachment:fixed;
  background-image:radial-gradient(rgba(125,147,181,.22) 1px,transparent 1px),
  radial-gradient(120% 60% at 85% 0%,rgba(34,211,238,.14),transparent 60%),radial-gradient(90% 50% at 0% 100%,rgba(167,139,250,.14),transparent 60%);
  background-size:18px 18px,auto,auto}
/* lettering + shape */
:root[data-look=forest] body,:root[data-look=sand] body{font-family:Bahnschrift,"DIN Alternate","Roboto Condensed",system-ui,sans-serif}
:root[data-look=forest] :is(h1,h2,h3,header,.name,.title,button,.tab,label),:root[data-look=sand] :is(h1,h2,h3,header,.name,.title,button,.tab,label){letter-spacing:.08em}
:root[data-look=tactical] body,:root[data-look=tactical] :is(input,button,textarea,select){font-family:Consolas,"Cascadia Mono","DejaVu Sans Mono",monospace}
:root[data-look=tactical] :is(h1,h2,h3,header,.name,.title,button,.tab,label){letter-spacing:.12em;text-transform:uppercase}
:root[data-look=hightech] body{font-family:"Segoe UI Variable Display","Segoe UI",Inter,system-ui,sans-serif}
:root:is([data-look=forest],[data-look=sand],[data-look=tactical]) *:not(.dot):not(.look-dot){border-radius:2px!important}
:root[data-look=tactical] :is(.card,.panel,section,.box){box-shadow:inset 3px 0 0 var(--a2)}
:root[data-look=hightech] :is(.card,.panel,section,.box,header){box-shadow:0 0 0 1px rgba(34,211,238,.10),0 10px 30px rgba(0,0,0,.35)}
:root[data-look] .tabs{background:var(--surf2)}
:root[data-look=hightech] button.bad{background:transparent;color:var(--bad);border-color:var(--bad)}
:root[data-look=hightech] button:not(.tab):not(.ic):not(.bad){background-image:linear-gradient(90deg,#22d3ee,#a78bfa);color:#04101c;border-color:transparent}
:root[data-look] :is(input,textarea,select){background:var(--surf2);color:var(--text);border-color:var(--line)}
/* the picker */
#look{position:fixed;right:10px;bottom:10px;z-index:99;display:flex;gap:6px;align-items:center;padding:6px 8px;
  background:var(--surf,#222);border:1px solid var(--line,#444);border-radius:20px;font:12px system-ui,sans-serif;color:var(--mute,#aaa);opacity:.85}
#look:hover{opacity:1}
#look .look-dot{width:16px;height:16px;border-radius:50%;cursor:pointer;border:2px solid transparent}
#look .look-dot.sel{border-color:var(--text,#fff)}
</style>
<script>
(function(){var L=["basic","forest","sand","tactical","hightech"],N={basic:"Basic",forest:"Forest",sand:"Sand",tactical:"Tactical",hightech:"High-tech"},
 C={basic:"#4c8dff",forest:"#a8b86a",sand:"#c8b88a",tactical:"#ff8a1f",hightech:"#22d3ee"},cur="basic";
 try{cur=localStorage.getItem("look")||"basic"}catch(e){}
 if(L.indexOf(cur)<0)cur="basic";document.documentElement.setAttribute("data-look",cur);
 addEventListener("DOMContentLoaded",function(){var b=document.createElement("div");b.id="look";b.title="Look";
  b.appendChild(document.createTextNode("Look"));
  L.forEach(function(k){var d=document.createElement("span");d.className="look-dot"+(k==cur?" sel":"");d.title=N[k];d.style.background=C[k];
   d.onclick=function(){cur=k;document.documentElement.setAttribute("data-look",k);try{localStorage.setItem("look",k)}catch(e){}
    b.querySelectorAll(".look-dot").forEach(function(x){x.classList.toggle("sel",x===d)})};b.appendChild(d)});
  document.body.appendChild(b)})})();
</script>
</head>
<body>
<header>
  <div class="logo">&#9881;</div>
  <div class="name" id="srv">Homelab</div>
  <div class="pill"><span class="dot" id="conn"></span><span id="connt">connecting</span></div>
  <div class="spacer"></div>
  <div class="tabs">
    <button class="tab sel" data-v="dash">Control</button>
    <button class="tab" data-v="chat">Claude</button>
    <button class="tab" data-v="files" id="tabfiles">Files</button>
    <button class="tab" data-v="notes" id="tabnotes">Notes</button>
  </div>
  <button class="ic" id="logout">Sign out</button>
</header>
<main>
  <div class="view sel" id="dash"><div class="wrap">
    <div class="grid" id="stats"></div>
    <div class="card"><h3>Power</h3><div class="btns">
      <button class="b" data-pw="sleep">Sleep</button>
      <button class="b" data-pw="restart">Restart</button>
      <button class="b bad" data-pw="shutdown">Shut down</button>
      <button class="b bad" data-pw="agent-stop">Stop agent</button>
    </div><div class="sub">Stop agent ends only the Homelab service; the PC stays on.</div></div>
    <div class="card" id="dkcard"><h3>Containers</h3><div id="dk"></div></div>
    <div class="card" id="svcard"><h3>Services</h3><div id="sv"></div></div>
    <div class="card" id="actcard"><h3>Actions</h3><div id="act"></div></div>
    <div class="card"><h3>Top processes</h3><div id="procs"></div></div>
  </div></div>

  <div class="view" id="chat"><div class="wrap">
    <div class="clbar" id="clbar">
      <input id="csearch" placeholder="Search your chats...">
      <span class="statustxt" id="usage"></span>
    </div>
    <div class="clist" id="clist"></div>
    <div class="conv" id="conv" style="display:none">
      <div class="convhead">
        <button class="back" id="cback">&#8592;</button>
        <div class="ti" id="convti">Session</div>
        <span class="statustxt" id="convst"></span>
        <button class="ic" id="ctasks" style="display:none">Tasks</button>
        <button class="ic" id="cstop" style="display:none">Stop</button>
        <button class="ic" id="cmenu">&#8942;</button>
      </div>
      <div class="convbar" id="convbar">
        <label>Model <select id="selmodel"></select></label>
        <label>Mode <select id="selmode"></select></label>
        <button class="ic" id="cycompact">Compact</button>
        <button class="ic" id="cyrename">Rename</button>
        <button class="ic" id="cyhandoff">Hand off &#8594; new session</button>
        <button class="ic" id="cyreset">Continue on reset: off</button>
        <button class="ic" id="cytasks">Tasks &amp; subagents</button>
      </div>
      <div class="log" id="clog"></div>
      <div class="composer">
        <textarea id="cbox" rows="1" placeholder="Message Claude..."></textarea>
        <button class="send" id="csend">&#8593;</button>
      </div>
    </div>
  </div></div>

  <div class="view" id="files"><div class="wrap">
    <div class="fbar">
      <select id="fshare"></select>
      <span class="statustxt" id="fpath" style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap"></span>
      <button class="ic" id="fup">Up</button>
      <button class="ic" id="fzip" title="Download this folder as a .zip">Zip &#8595;</button>
      <button class="ic" id="fmkdir">New folder</button>
      <label class="ic" style="cursor:pointer">Upload<input type="file" id="ffile" multiple style="display:none"></label>
    </div>
    <div id="flist"></div>
    <div class="drop" id="fdrop">Drop files or folders to upload here</div>
  </div></div>

  <div class="view" id="notes"><div class="wrap">
    <div class="nlist" id="nlist">
      <div style="display:flex;gap:8px"><input class="nsearch" id="nsearch" placeholder="Search notes..."><button class="ic" id="nsync">Sync</button></div>
      <div id="nitems"></div>
    </div>
    <div class="nedit" id="nedit" style="display:none">
      <div class="convhead">
        <button class="back" id="nback">&#8592;</button>
        <input id="ntitle" placeholder="Title" style="flex:1;background:#1f1e1d;color:var(--txt);
          border:1px solid var(--line);border-radius:8px;padding:8px 10px;font:inherit;outline:none">
        <div class="seg" id="nmode"><button data-m="edit">Edit</button><button data-m="split">Split</button><button data-m="prev">Preview</button></div>
        <span class="statustxt" id="nstate"></span>
        <button class="ic" id="nsave">Save</button>
        <button class="ic bad" id="ndelete">Delete</button>
      </div>
      <div class="npane" id="npane">
        <textarea id="nbody" placeholder="Write your note... (Markdown)"></textarea>
        <div class="md" id="nprev"></div>
      </div>
    </div>
  </div></div>
</main>
<div class="sheet" id="newsheet"><div class="inner">
  <h3 style="margin:0 0 10px">New Claude session</h3>
  <div class="statustxt">Pick a project folder:</div>
  <div id="dirlist" style="margin:10px 0"></div>
  <textarea id="nbox" rows="2" placeholder="First message to Claude..." style="width:100%;background:#1f1e1d;
    color:var(--txt);border:1px solid var(--line);border-radius:10px;padding:10px;font:inherit;outline:none"></textarea>
  <div class="btns" style="margin-top:12px;justify-content:flex-end">
    <button class="b" id="ncancel">Cancel</button>
    <button class="b pri" id="nstart">Start</button>
  </div>
</div></div>
<div class="sheet" id="tasksheet"><div class="inner">
  <div style="display:flex;align-items:center;gap:8px"><h3 style="margin:0;flex:1">Tasks &amp; subagents</h3>
    <button class="ic" id="tclose">Close</button></div>
  <div id="tasklist"></div>
</div></div>
<div class="lb" id="lb"><div class="lbbar"><span id="lbti"></span><div class="spacer"></div>
  <button class="ic" id="lbdl" style="display:none">Download</button><button class="ic" id="lbx">Close</button></div>
  <div id="lbbody"></div></div>
<div class="toast" id="toast"></div>
<script>
// Signed-in tab only: the session lives in this tab (sessionStorage), never in a cookie.
const HLS=(()=>{try{return sessionStorage.getItem('hl_s')||''}catch(_){return ''}})();
if(!HLS)location.replace('/');
window.HL = {};
function signedOut(){try{sessionStorage.removeItem('hl_s')}catch(_){}location.replace('/');}
const $=s=>document.querySelector(s), el=(t,c,x)=>{const e=document.createElement(t);if(c)e.className=c;if(x!=null)e.textContent=x;return e;};
function toast(m){const t=$('#toast');t.textContent=m;t.classList.add('show');clearTimeout(t._h);t._h=setTimeout(()=>t.classList.remove('show'),2600);}
async function api(path,opts){
  const o=Object.assign({headers:{}},opts||{});
  o.headers['Authorization']='Bearer '+HLS;
  if(o.body&&!o.headers['content-type'])o.headers['content-type']='application/json';
  const r=await fetch('/ui/api'+path,o);
  if(r.status===401){signedOut();throw new Error('auth');}
  return r;
}
async function jpost(path,body){const r=await api(path,{method:'POST',body:body?JSON.stringify(body):undefined});
  if(!r.ok){let d='';try{d=(await r.json()).detail||'';}catch(_){}toast(d||('Failed ('+r.status+')'));}return r.ok;}
$('#logout').onclick=async()=>{try{await fetch('/ui/logout',{method:'POST',headers:{'Authorization':'Bearer '+HLS}})}catch(_){}signedOut();};
document.querySelectorAll('.tab').forEach(b=>b.onclick=()=>{
  document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('sel',x===b));
  document.querySelectorAll('.view').forEach(v=>v.classList.toggle('sel',v.id===b.dataset.v));
  const v=b.dataset.v;
  if(v==='chat'){if(!openSid)renderList();loadUsage();}
  if(v==='files')loadFileRoots();
  if(v==='notes'){showNote(false);loadNotes();}
});

// ---- formatting ----
const fb=n=>{if(n==null)return '-';const u=['B','KB','MB','GB','TB'];let i=0;n=+n;while(n>=1024&&i<u.length-1){n/=1024;i++;}return n.toFixed(n<10&&i>0?1:0)+' '+u[i];};
function fup(s){s=+s||0;const d=Math.floor(s/86400),h=Math.floor(s%86400/3600),m=Math.floor(s%3600/60);
  return d?d+'d '+h+'h':(h?h+'h '+m+'m':m+'m');}

// ---- shared: cached blob URLs (images through the authenticated proxy), lazy loader, lightbox ----
const blobDone=new Map(),blobWait=new Map();
function blobUrl(path){
  if(blobDone.has(path))return Promise.resolve(blobDone.get(path));
  if(blobWait.has(path))return blobWait.get(path);
  const pr=(async()=>{const r=await api(path);if(!r.ok)throw new Error('HTTP '+r.status);
    const u=URL.createObjectURL(await r.blob());blobDone.set(path,u);return u;})();
  blobWait.set(path,pr);pr.catch(()=>{}).finally(()=>blobWait.delete(path));return pr;
}
const lazyIO=new IntersectionObserver(es=>es.forEach(e=>{if(!e.isIntersecting)return;lazyIO.unobserve(e.target);loadImg(e.target);}),{rootMargin:'300px'});
function loadImg(im){blobUrl(im.dataset.src).then(u=>{im.src=u;}).catch(()=>{const f=el('span',im.dataset.fb||'ficon',im.dataset.ft||'\u{1F5BC}');im.replaceWith(f);});}
function lazyImg(cls,src){const im=el('img',cls);im.dataset.src=src;im.loading='lazy';
  if(blobDone.has(src))im.src=blobDone.get(src);else lazyIO.observe(im);return im;}
function lightbox(title,node,onDownload){
  $('#lbti').textContent=title||'';const b=$('#lbbody');b.innerHTML='';b.appendChild(node);
  const d=$('#lbdl');d.style.display=onDownload?'':'none';d.onclick=onDownload||null;$('#lb').classList.add('show');
}
function closeLb(){$('#lb').classList.remove('show');$('#lbbody').innerHTML='';}
$('#lbx').onclick=closeLb;$('#lb').onclick=e=>{if(e.target.id==='lbbody'||e.target.id==='lb')closeLb();};
document.addEventListener('keydown',e=>{if(e.key==='Escape'){closeLb();$('#tasksheet').classList.remove('show');stopTasks();}});
function saveBlob(blob,name){const u=URL.createObjectURL(blob),a=document.createElement('a');
  a.href=u;a.download=name;document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(u),8000);}
function ago(t){const s=Math.max(0,Math.floor(Date.now()/1000-t));return s<60?s+'s ago':s<3600?Math.floor(s/60)+'m ago':Math.floor(s/3600)+'h ago';}

// ---- tiny, safe Markdown renderer (input is HTML-escaped first; links limited to http/https/mailto) ----
function mdInline(t){
  let s=esc(t);const codes=[];
  s=s.replace(/`([^`]+)`/g,(_,c)=>{codes.push(c);return '\u0001'+(codes.length-1)+'\u0001';});
  s=s.replace(/\[([^\]]+)\]\(((?:https?:\/\/|mailto:)[^)\s"]+)\)/g,'<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  s=s.replace(/(^|[\s(])(https?:\/\/[^\s<"]+[^\s<".,;:!?)])/g,'$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>');
  s=s.replace(/\*\*([^*]+)\*\*/g,'<b>$1</b>').replace(/__([^_]+)__/g,'<b>$1</b>');
  s=s.replace(/(^|[^*\w])\*([^*\s](?:[^*]*[^*\s])?)\*(?!\w)/g,'$1<i>$2</i>').replace(/(^|[^\w])_([^_\s](?:[^_]*[^_\s])?)_(?!\w)/g,'$1<i>$2</i>');
  s=s.replace(/~~([^~]+)~~/g,'<s>$1</s>');
  return s.replace(/\u0001(\d+)\u0001/g,(_,n)=>'<code>'+codes[+n]+'</code>');
}
function md(src){
  const L=(src||'').replace(/\r/g,'').split('\n');let h='',i=0,list=null;
  const close=()=>{if(list){h+='</'+list+'>';list=null;}};
  const isBlock=l=>/^(#{1,6}\s|```|>|\s*[-*+]\s|\s*\d+[.)]\s)/.test(l);
  const cells=r=>r.trim().replace(/^\||\|$/g,'').split('|').map(c=>c.trim());
  while(i<L.length){
    const l=L[i];let m;
    if(/^\s*```/.test(l)){close();const c=[];i++;while(i<L.length&&!/^\s*```/.test(L[i]))c.push(L[i++]);i++;
      h+='<pre><code>'+esc(c.join('\n'))+'</code></pre>';continue;}
    if((m=l.match(/^(#{1,6})\s+(.*)$/))){close();const n=m[1].length;h+='<h'+n+'>'+mdInline(m[2])+'</h'+n+'>';i++;continue;}
    if(/^\s*([-*_])(\s*\1){2,}\s*$/.test(l)){close();h+='<hr>';i++;continue;}
    if((m=l.match(/^\s*[-*+]\s+(.*)$/))){if(list!=='ul'){close();h+='<ul>';list='ul';}
      const cb=m[1].match(/^\[([ xX])\]\s*(.*)$/);
      h+=cb?'<li class="task"><input type="checkbox" disabled'+(cb[1]!==' '?' checked':'')+'> '+mdInline(cb[2])+'</li>':'<li>'+mdInline(m[1])+'</li>';i++;continue;}
    if((m=l.match(/^\s*\d+[.)]\s+(.*)$/))){if(list!=='ol'){close();h+='<ol>';list='ol';}h+='<li>'+mdInline(m[1])+'</li>';i++;continue;}
    if(/^>/.test(l)){close();const q=[];while(i<L.length&&/^>/.test(L[i]))q.push(L[i++].replace(/^>\s?/,''));h+='<blockquote>'+md(q.join('\n'))+'</blockquote>';continue;}
    if(!l.trim()){close();i++;continue;}
    if(l.includes('|')&&i+1<L.length&&/^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/.test(L[i+1])){close();
      h+='<table><tr>'+cells(l).map(c=>'<th>'+mdInline(c)+'</th>').join('')+'</tr>';i+=2;
      while(i<L.length&&L[i].includes('|')&&L[i].trim()){h+='<tr>'+cells(L[i]).map(c=>'<td>'+mdInline(c)+'</td>').join('')+'</tr>';i++;}
      h+='</table>';continue;}
    close();const p=[l];i++;while(i<L.length&&L[i].trim()&&!isBlock(L[i]))p.push(L[i++]);
    h+='<p>'+p.map(mdInline).join('<br>')+'</p>';
  }
  close();return h;
}

// ---- dashboard ----
let cur={e:'',s:0};
function paintStats(o){
  $('#srv').textContent=o.n||'Homelab'; document.title=o.n||'Homelab';
  const h=o.h||{},g=document.createDocumentFragment();
  const card=(k,v,sm,pct)=>{const c=el('div','stat');c.appendChild(el('div','k',k));
    const val=el('div','v');val.innerHTML=v+(sm?' <small>'+sm+'</small>':'');c.appendChild(val);
    if(pct!=null){const b=el('div','bar'),i=el('i');i.style.width=Math.min(100,pct)+'%';
      i.style.background=pct>90?'var(--bad)':pct>75?'var(--warn)':'var(--acc)';b.appendChild(i);c.appendChild(b);}return c;};
  g.appendChild(card('CPU',(h.cpu??'-')+'%',(h.cores?h.cores+' cores':''),h.cpu));
  g.appendChild(card('Memory',(h.mem??'-')+'%',fb(h.memt),h.mem));
  if(h.gpu)g.appendChild(card('GPU',h.gpu.u+'%',h.gpu.t+'&deg;C',h.gpu.u));
  g.appendChild(card('Temp',h.temp!=null?h.temp+'&deg;C':'-',''));
  g.appendChild(card('Uptime',fup(h.up),''));
  (h.disks||[]).forEach(d=>g.appendChild(card('Disk '+d.m,d.p+'%',fb(d.t),d.p)));
  const s=$('#stats');s.innerHTML='';s.appendChild(g);
}
function dkState(st){return 's-'+(st||'').toLowerCase();}
function paintDocker(o){
  const list=(o.k||[]),box=$('#dk');box.innerHTML='';
  $('#dkcard').style.display=(list.length||o.kerr)?'':'none';
  if(o.kerr){box.appendChild(el('div','empty',o.kerr));return;}
  if(!list.length){box.appendChild(el('div','empty','No containers.'));return;}
  list.forEach(c=>{
    const r=el('div','row');r.appendChild(el('span','sdot '+dkState(c.st)));
    const t=el('div','t');t.appendChild(el('div',null,c.n));
    t.appendChild(el('div','sub',(c.s||c.st||'')+(c.ports&&c.ports.length?'  :'+c.ports.join(' :'):'')));r.appendChild(t);
    const bs=el('div','btns');
    [['start','Start'],['restart','Restart'],['stop','Stop']].forEach(([v,lab])=>{
      const b=el('button','b',lab);b.onclick=async()=>{b.disabled=true;await jpost('/docker/'+encodeURIComponent(c.n)+'/'+v);kick();setTimeout(()=>b.disabled=false,800);};
      bs.appendChild(b);});
    r.appendChild(bs);box.appendChild(r);
  });
}
function paintServices(o){
  const list=(o.sv||[]),box=$('#sv');box.innerHTML='';
  $('#svcard').style.display=list.length?'':'none';
  list.forEach(u=>{
    const r=el('div','row');r.appendChild(el('span','sdot '+(u.active==='active'?'s-running':'s-exited')));
    const t=el('div','t');t.appendChild(el('div',null,(u.u||'').replace('.service','')));
    t.appendChild(el('div','sub',(u.active||'')+' / '+(u.sub||'')));r.appendChild(t);
    if(u.mine){const bs=el('div','btns');
      [['start','Start'],['restart','Restart'],['stop','Stop']].forEach(([v,lab])=>{
        const b=el('button','b',lab);b.onclick=async()=>{b.disabled=true;await jpost('/services/'+encodeURIComponent(u.u)+'/'+v);kick();setTimeout(()=>b.disabled=false,800);};bs.appendChild(b);});
      r.appendChild(bs);}
    box.appendChild(r);
  });
}
function paintActions(o){
  const list=(o.act||[]),box=$('#act'),jobs=o.j||[];box.innerHTML='';
  $('#actcard').style.display=list.length?'':'none';
  list.forEach(a=>{
    const r=el('div','row');const t=el('div','t');t.appendChild(el('div',null,a.n));
    const jb=jobs.find(j=>j.n===a.n);
    if(jb)t.appendChild(el('div','sub',jb.done?('done'+(jb.code?' ('+jb.code+')':'')):'running...'));
    r.appendChild(t);
    const b=el('button','b pri','Run');
    b.onclick=async()=>{if(a.confirm&&!confirm('Run "'+a.n+'"?'))return;b.disabled=true;await jpost('/actions/'+a.id);kick();setTimeout(()=>b.disabled=false,800);};
    r.appendChild(b);box.appendChild(r);
  });
}
async function paintProcs(){
  try{const r=await api('/processes');if(!r.ok)return;const p=(await r.json()).p||[];
    const box=$('#procs');if(!p.length){box.innerHTML='<div class="empty">-</div>';return;}
    let h='<table><tr><th>Process</th><th class="num">CPU</th><th class="num">RAM</th><th></th></tr>';
    p.forEach(x=>{h+='<tr><td>'+esc(x.n)+'</td><td class="num">'+x.c+'%</td><td class="num">'+x.m+'%</td>'+
      '<td class="num"><button class="b" data-kill="'+x.pid+'">End</button></td></tr>';});
    box.innerHTML=h+'</table>';
    box.querySelectorAll('[data-kill]').forEach(b=>b.onclick=async()=>{if(confirm('End process '+b.dataset.kill+'?')){await jpost('/processes/'+b.dataset.kill+'/kill');}});
  }catch(_){}
}
const esc=s=>{const d=document.createElement('div');d.textContent=s==null?'':s;return d.innerHTML;};
document.querySelectorAll('[data-pw]').forEach(b=>b.onclick=async()=>{
  const v=b.dataset.pw;
  if(v==='agent-stop'){
    if(!confirm('Stop the Homelab agent only? The PC stays on.'))return;
    if(await jpost('/agent/stop'))toast('Stopping the agent...');
    return;
  }
  if(!confirm((v==='sleep'?'Sleep':v==='restart'?'Restart':'Shut down')+' this PC?'))return;
  if(await jpost('/power/'+v))toast('Sending '+v+'...');
});
function setConn(on){$('#conn').className='dot '+(on?'on':'off');$('#connt').textContent=on?'connected':'offline';}
let kickNow=null;function kick(){if(kickNow)kickNow();}
async function dashLoop(){
  for(;;){
    try{
      const ctl=new AbortController();kickNow=()=>ctl.abort();
      const r=await api('/sync?wait=25&e='+encodeURIComponent(cur.e)+'&s='+cur.s,{signal:ctl.signal});
      kickNow=null;
      if(r.status===204){setConn(true);continue;}
      if(!r.ok){setConn(false);await new Promise(z=>setTimeout(z,2000));continue;}
      const o=await r.json();cur={e:o.e,s:o.s};setConn(true);
      paintStats(o);paintDocker(o);paintServices(o);paintActions(o);paintProcs();
    }catch(e){if(e.name==='AbortError'){continue;}setConn(false);await new Promise(z=>setTimeout(z,2000));}
  }
}

// ---- claude sessions (proxied to the authenticated Claude-watch bridge) ----
let HAS_BRIDGE=false;
const sleep=ms=>new Promise(z=>setTimeout(z,ms));
let sess={}, csync={e:'',s:0}, openSid=null, convSig='', dirs=[], chosenDir='';
function bapi(p,opts){return api('/bridge'+p,opts);}
async function bpost(p,body){const r=await bapi(p,{method:'POST',body:JSON.stringify(body||{})});
  if(!r.ok){let d='';try{d=(await r.json()).detail||''}catch(_){}toast(d||('Failed ('+r.status+')'));}return r.ok;}
function sdotClass(st){return 's-'+({run:'run',perm:'perm',err:'err',ext:'ext'}[st]||'idle');}
function renderList(){
  const box=$('#clist');box.innerHTML='';
  if(!HAS_BRIDGE){box.appendChild(el('div','empty','The Claude bridge is not configured on this server.'));return;}
  const nb=el('button','newbtn','+  New Claude session');nb.onclick=openNew;box.appendChild(nb);
  const items=Object.values(sess).sort((a,b)=>(b.u||0)-(a.u||0));
  if(!items.length){box.appendChild(el('div','empty','No sessions yet - start one above.'));return;}
  items.forEach(s=>{
    const r=el('div','sess');r.appendChild(el('span','sdot '+sdotClass(s.st)));
    const t=el('div','t');t.appendChild(el('div','ti',s.t||'(untitled)'));
    if(s.p)t.appendChild(el('div','pv',s.p));
    t.appendChild(el('div','dir',s.d||''));r.appendChild(t);
    if(s.tk)r.appendChild(el('span','statustxt',s.tk+' task'+(s.tk>1?'s':'')));
    r.onclick=()=>openSession(s.id,s.t);box.appendChild(r);
  });
}
async function syncList(){
  if(!HAS_BRIDGE){renderList();return;}
  for(;;){
    try{
      const r=await bapi('/sync?wait=25&e='+encodeURIComponent(csync.e)+'&s='+csync.s);
      if(r.status===204)continue;
      if(!r.ok){await sleep(2500);continue;}
      const o=await r.json();csync={e:o.e,s:o.s};
      if(o.f)sess={};
      (o.k||[]).forEach(s=>sess[s.id]=s);
      (o.x||[]).forEach(id=>delete sess[id]);
      if(!openSid)renderList();
    }catch(_){await sleep(2500);}
  }
}
function showConv(on){$('#conv').style.display=on?'flex':'none';$('#clist').style.display=on?'none':'block';
  $('#clbar').style.display=on?'none':'flex';}
function attSrc(m,w){return m.r==='pic'?'/bridge/code/'+openSid+'/pic?p='+encodeURIComponent(m.x)+'&w='+w
  :'/bridge/code/'+openSid+'/att/'+m.i+'/'+m.k+'?w='+w;}
function msgEl(m){
  if(m.r==='a'){const w=el('div','msg a');w.appendChild(el('div','head','Claude'));w.appendChild(el('div',null,m.x));return w;}
  if(m.r==='img'||m.r==='pic'){
    const w=el('div','msg att'),im=lazyImg('attimg',attSrc(m,720));im.alt=m.x||'image';
    im.dataset.fb='attcap';im.dataset.ft='\u{1F5BC} '+(m.x||'image')+' (not available)';
    im.onclick=()=>{const big=el('img');big.alt=m.x||'';const src=attSrc(m,1024);
      blobUrl(src).then(u=>big.src=u).catch(()=>toast('Could not load the full image'));
      lightbox(m.x||'Image',big,()=>blobUrl(src).then(u=>fetch(u)).then(r=>r.blob()).then(b=>saveBlob(b,(m.x||'image').split(/[\\/]/).pop().replace(/[^\w.-]/g,'_')||'image')));};
    w.appendChild(im);if(m.r==='pic')w.appendChild(el('div','attcap',m.x));return w;
  }
  if(m.r==='file'){
    const w=el('div','msg att'),b=el('button','b','\u{1F4CE} '+(m.x||'file')+(m.sz?'  ('+fb(m.sz)+')':''));
    b.onclick=async()=>{try{const r=await bapi('/code/'+openSid+'/att/'+m.i+'/'+m.k);
      if(!r.ok){let d='';try{d=(await r.json()).detail||''}catch(_){}toast(d||'Can\'t open this attachment');return;}
      lightbox(m.x||'Attachment',el('pre',null,await r.text()));}catch(_){toast('Can\'t open this attachment');}};
    w.appendChild(b);return w;
  }
  return el('div','msg '+(['u','t','e'].includes(m.r)?m.r:'a'),m.x);
}
function nearBottom(l){return l.scrollHeight-l.scrollTop-l.clientHeight<90;}
function permEl(sid,pm){
  const p=el('div','perm');
  if(pm.k==='q'){
    (pm.qs||[]).forEach(q=>{
      p.appendChild(el('div','q',q.q));
      (q.o||[]).forEach(opt=>{const b=el('button','b opt',opt);
        b.onclick=()=>{const ans={};ans[q.q]=opt;bpost('/code/'+sid+'/perm',{ans});};p.appendChild(b);});
    });
  }else{
    p.appendChild(el('div','q','Claude wants to run: '+(pm.x||'a tool')));
    if(pm.d){const pre=el('pre');pre.textContent=pm.d;p.appendChild(pre);}
    const bs=el('div','btns');
    const a=el('button','b pri','Allow');a.onclick=()=>bpost('/code/'+sid+'/perm',{a:'allow'});
    const al=el('button','b','Always');al.onclick=()=>bpost('/code/'+sid+'/perm',{a:'always'});
    const d=el('button','b bad','Deny');d.onclick=()=>bpost('/code/'+sid+'/perm',{a:'deny'});
    bs.appendChild(a);bs.appendChild(al);bs.appendChild(d);p.appendChild(bs);
  }
  return p;
}
function renderConv(v){
  const last=(v.m||[]).slice(-1)[0];
  const sig=JSON.stringify([(v.m||[]).length,last?last.x.length:0,v.st,v.pm||0]);
  if(sig===convSig)return;convSig=sig;
  const log=$('#clog');const stick=nearBottom(log);log.innerHTML='';
  (v.m||[]).forEach(m=>log.appendChild(msgEl(m)));
  if(v.pm)log.appendChild(permEl(openSid,v.pm));
  const map={run:'working...',perm:'needs you',err:'error',ext:'running in terminal',idle:'ready'};
  $('#convst').textContent=map[v.st]!==undefined?map[v.st]:'';
  $('#cstop').style.display=(v.st==='run'||v.st==='perm')?'':'none';
  const tk=(sess[openSid]||{}).tk||0;$('#ctasks').style.display=tk?'':'none';$('#ctasks').textContent='Tasks ('+tk+')';
  if(stick)log.scrollTop=log.scrollHeight;
}
async function convLoop(sid){
  while(openSid===sid){
    try{const r=await bapi('/code/'+sid+'?tail=200&max=20000');if(r.ok)renderConv(await r.json());}catch(_){}
    await sleep(1200);
  }
}
function openSession(sid,title){
  openSid=sid;convSig='';showConv(true);
  $('#convti').textContent=title||'Session';$('#clog').innerHTML='<div class="empty">Loading...</div>';
  setupConvControls(sid);refreshResetBtn(sid);convLoop(sid);
}
// ---- Claude session controls (model / permission mode / compact / rename) ----
let META=null;
async function loadMeta(){if(META)return META;try{const r=await bapi('/meta');if(r.ok)META=await r.json();}catch(_){}return META;}
async function setupConvControls(sid){
  const m=await loadMeta(),cur=sess[sid]||{},sm=$('#selmodel'),smo=$('#selmode');
  sm.innerHTML='';((m&&m.km)||['']).forEach(x=>{const o=el('option',null,x||'(default)');o.value=x;if((cur.m||'')===x)o.selected=true;sm.appendChild(o);});
  smo.innerHTML='';((m&&m.pm)||['default']).forEach(x=>{const o=el('option',null,x);o.value=x;if((cur.mo||'default')===x)o.selected=true;smo.appendChild(o);});
}
$('#selmodel').onchange=()=>{if(openSid)bpost('/code/'+openSid+'/cfg',{m:$('#selmodel').value});};
$('#selmode').onchange=()=>{if(openSid)bpost('/code/'+openSid+'/cfg',{mode:$('#selmode').value});};
$('#cycompact').onclick=()=>{if(openSid&&confirm('Compact (summarise) this conversation?'))bpost('/code/'+openSid+'/command',{c:'compact'});};
$('#cyrename').onclick=()=>{if(!openSid)return;const t=prompt('New title:');if(t)bpost('/code/'+openSid+'/cfg',{t});};
$('#cmenu').onclick=()=>{const b=$('#convbar');b.style.display=(b.style.display==='none')?'flex':'none';};
$('#cyhandoff').onclick=async()=>{if(!openSid)return;
  if(!confirm('Write a HANDOFF.md and continue in a fresh, clean session?'))return;
  const ok=await bpost('/code/'+openSid+'/command',{c:'handoff',to:'code'});
  if(ok){toast('Handing off to a new session...');openSid=null;showConv(false);renderList();}};
async function refreshResetBtn(sid){
  try{const r=await bapi('/onreset');
    if(!r.ok){$('#cyreset').style.display='none';return;}  // bridge predates this feature
    $('#cyreset').style.display='';const d=await r.json();
    const on=d.on&&d.sid===sid;$('#cyreset').textContent='Continue on reset: '+(on?'ON':'off');
    $('#cyreset').dataset.on=on?'1':'';
  }catch(_){$('#cyreset').style.display='none';}
}
$('#cyreset').onclick=async()=>{if(!openSid)return;
  const on=$('#cyreset').dataset.on==='1';
  const ok=await bpost('/onreset',on?{on:0}:{on:1,sid:openSid,text:'continue'});
  if(ok){toast(on?'Auto-continue off':'Will continue this session when your limit resets');refreshResetBtn(openSid);}};

// ---- background tasks / subagents of the open session ----
let taskTimer=null,taskSid=null;
function stopTasks(){clearInterval(taskTimer);taskTimer=null;taskSid=null;}
function openTasks(){if(!openSid)return;taskSid=openSid;$('#tasklist').innerHTML='<div class="empty">Loading...</div>';
  $('#tasksheet').classList.add('show');loadTasks();clearInterval(taskTimer);taskTimer=setInterval(loadTasks,3000);}
$('#ctasks').onclick=openTasks;$('#cytasks').onclick=openTasks;
$('#tclose').onclick=()=>{$('#tasksheet').classList.remove('show');stopTasks();};
$('#tasksheet').onclick=e=>{if(e.target.id==='tasksheet'){$('#tasksheet').classList.remove('show');stopTasks();}};
async function loadTasks(){
  const sid=taskSid;if(!sid)return;let d=null;
  try{const r=await bapi('/code/'+sid+'/tasks');if(r.ok)d=await r.json();}catch(_){}
  if(sid!==taskSid)return;
  const box=$('#tasklist');box.innerHTML='';
  if(!d){box.appendChild(el('div','empty','Could not load tasks from the bridge.'));return;}
  const live=d.live||[],past=d.past||[];
  box.appendChild(el('div','tsec','Running in this session'));
  if(!live.length)box.appendChild(el('div','empty','No background tasks or subagents right now.'));
  live.forEach(t=>{const r=el('div','trow'),st=String(t.st||'');
    r.appendChild(el('span','sdot '+(st==='running'?'s-run':/fail|err|kill|stop/.test(st)?'s-err':'s-idle')));
    const tt=el('div','t');tt.appendChild(el('div',null,t.d||t.id));
    tt.appendChild(el('div','sub',[st,t.tool?'using '+t.tool:'',t.t?'started '+ago(t.t):''].filter(Boolean).join(' - ')));r.appendChild(tt);
    if(st==='running'){const b=el('button','b bad','Stop');
      b.onclick=async()=>{b.disabled=true;if(await bpost('/code/'+sid+'/tasks/'+encodeURIComponent(t.id)+'/stop'))toast('Stopping task...');loadTasks();};r.appendChild(b);}
    box.appendChild(r);});
  box.appendChild(el('div','tsec','Earlier subagents'));
  if(!past.length)box.appendChild(el('div','empty','None yet.'));
  past.forEach(t=>{const r=el('div','trow');r.appendChild(el('span','sdot s-idle'));const tt=el('div','t');
    tt.appendChild(el('div',null,t.d||t.id));
    tt.appendChild(el('div','sub',(t.n?t.n+' messages':'')+(t.last?' - last: '+t.last:'')));r.appendChild(tt);box.appendChild(r);});
}

// ---- usage / limits chip ----
async function loadUsage(){
  try{const r=await bapi('/usage');if(!r.ok)return;const u=await r.json();
    const ws=Object.values((u.plan&&u.plan.w)||{});let top=null;
    ws.forEach(w=>{if(!top||(w.p||0)>(top.p||0))top=w;});
    let s='';
    if(top&&top.p!=null)s='Limit '+top.p+'% used'+(top.r?' - resets '+freset(top.r):'');
    if(u.api)s+=(s?'  -  ':'')+'$'+u.api+' API this mo';
    $('#usage').textContent=s;
  }catch(_){}
}
function freset(r){const t=typeof r==='number'?r*1000:Date.parse(r);if(!t)return'';
  const d=new Date(t),now=new Date();const sameDay=d.toDateString()===now.toDateString();
  return (sameDay?'':(d.getMonth()+1)+'/'+d.getDate()+' ')+d.toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'});}

// ---- search across chats + code sessions ----
let searchT=null;
$('#csearch').oninput=()=>{clearTimeout(searchT);searchT=setTimeout(runSearch,300);};
async function runSearch(){
  const q=$('#csearch').value.trim();
  if(!q){renderList();return;}
  let d;try{const r=await bapi('/search?q='+encodeURIComponent(q));if(r.ok)d=await r.json();}catch(_){}
  const box=$('#clist');box.innerHTML='';
  const hits=(d&&d.r)||[];
  if(!hits.length){box.appendChild(el('div','empty','No matches.'));return;}
  hits.forEach(h=>{const r=el('div','sess');const t=el('div','t');
    const isCode=(h.k||'').slice(0,2)==='k:';const sid=isCode?h.k.slice(2):'';
    t.appendChild(el('div','ti',(h.t||'(untitled)')+(isCode?'':'  [chat]')));
    if(h.x)t.appendChild(el('div','pv',h.x));r.appendChild(t);
    if(sid)r.onclick=()=>{$('#csearch').value='';openSession(sid,h.t);};
    else r.onclick=()=>toast('Open the Chats tab for this one (coming soon).');
    box.appendChild(r);});
}

// ---- Files (download/upload to the home PC, confined to shared folders) ----
let froots=[],fshare='',fpath='';
async function loadFileRoots(){
  try{const r=await api('/webfiles');if(r.ok)froots=(await r.json()).roots||[];}catch(_){}
  const sel=$('#fshare');sel.innerHTML='';
  froots.forEach(rt=>{const o=el('option',null,rt.name+(rt.writable?'':' (read-only)'));o.value=rt.name;sel.appendChild(o);});
  fshare=froots[0]?froots[0].name:'';fpath='';
  if(fshare)loadFiles();else $('#flist').innerHTML='<div class="empty">No folders shared. Add [[web_files]] to config.toml.</div>';
}
$('#fshare').onchange=()=>{fshare=$('#fshare').value;fpath='';loadFiles();};
$('#fup').onclick=()=>{if(fpath){fpath=fpath.includes('/')?fpath.slice(0,fpath.lastIndexOf('/')):'';loadFiles();}};
let fwritable=false;
const IMG_RE=/\.(png|jpe?g|gif|webp|bmp)$/i;
const q2=(share,path)=>'share='+encodeURIComponent(share)+'&path='+encodeURIComponent(path);
async function loadFiles(){
  $('#fpath').textContent=fshare+'/'+fpath;
  let d;try{const r=await api('/webfiles?'+q2(fshare,fpath));
    if(!r.ok){toast('Cannot open folder');return;}d=await r.json();}catch(_){return;}
  fwritable=!!d.writable;
  const box=$('#flist');box.innerHTML='';
  (d.entries||[]).forEach(e=>{
    const row=el('div','frow'),full=(fpath?fpath+'/':'')+e.n,isImg=!e.dir&&IMG_RE.test(e.n);
    if(isImg){const im=lazyImg('fthumb','/webfiles/thumb?'+q2(fshare,full)+'&w=160&t='+(e.mtime||0));im.alt='';
      im.onclick=()=>previewImage(full,e.n,e.size);row.appendChild(im);}
    else row.appendChild(el('span','ficon',e.dir?'\u{1F4C1}':'\u{1F4C4}'));
    const name=el('div','fi',e.n);
    if(e.dir)name.onclick=()=>{fpath=full;loadFiles();};
    else if(isImg)name.onclick=()=>previewImage(full,e.n,e.size);
    else name.onclick=()=>downloadFile(full,e.n);
    row.appendChild(name);
    if(!e.dir)row.appendChild(el('span','fsz',fb(e.size)));
    if(e.dir){const z=el('button','ic','Zip ↓');z.title='Download this folder as a .zip';
      z.onclick=ev=>{ev.stopPropagation();downloadZip(full,e.n);};row.appendChild(z);}
    if(d.writable&&!e.dir){const del=el('button','ic bad','✕');
      del.onclick=async(ev)=>{ev.stopPropagation();if(confirm('Delete '+e.n+'?')){
        await api('/webfiles?'+q2(fshare,full),{method:'DELETE'});loadFiles();}};
      row.appendChild(del);}
    box.appendChild(row);
  });
  if(!(d.entries||[]).length)box.appendChild(el('div','empty','Empty folder.'+(d.writable?' Drag files here to upload.':'')));
}
function previewImage(path,name,size){
  const dl=()=>downloadFile(path,name);
  if(size>64*1024*1024){dl();return;}
  const im=el('img');im.alt=name;lightbox(name,im,dl);
  blobUrl('/webfiles/download?'+q2(fshare,path)).then(u=>im.src=u).catch(()=>toast('Could not load the image'));
}
async function downloadFile(path,name){
  try{const r=await api('/webfiles/download?'+q2(fshare,path));
    if(!r.ok){let d='';try{d=(await r.json()).detail||''}catch(_){}toast(d||'Download failed');return;}
    saveBlob(await r.blob(),name);
  }catch(_){toast('Download failed');}
}
async function downloadZip(path,name){
  toast('Zipping '+(name||fshare)+'...');
  try{const r=await api('/webfiles/zip?'+q2(fshare,path));
    if(!r.ok){let d='';try{d=(await r.json()).detail||''}catch(_){}toast(d||'Zip failed');return;}
    saveBlob(await r.blob(),(name||fshare||'folder')+'.zip');
  }catch(_){toast('Zip failed');}
}
$('#fzip').onclick=()=>{if(fshare)downloadZip(fpath,fpath?fpath.split('/').pop():fshare);};
async function uploadFiles(list){
  if(!list.length)return;
  if(!fwritable){toast('This folder is read-only');return;}
  let done=0,skipped=0;
  for(const {f,rel} of list){
    if(f.size>75*1024*1024){toast(f.name+': too big (75 MB max)');skipped++;continue;}
    toast('Uploading '+(done+1)+'/'+list.length+': '+f.name);
    const path=(fpath?fpath+'/':'')+rel;
    const r=await api('/webfiles/upload?'+q2(fshare,path),{method:'POST',body:f,headers:{'content-type':'application/octet-stream'}});
    if(!r.ok){let d='';try{d=(await r.json()).detail||''}catch(_){}toast(d||('Upload failed: '+f.name));loadFiles();return;}
    done++;
  }
  toast('Uploaded '+done+' file'+(done===1?'':'s')+(skipped?' ('+skipped+' skipped)':''));loadFiles();
}
$('#ffile').onchange=ev=>{const files=[...ev.target.files].map(f=>({f,rel:f.name}));ev.target.value='';uploadFiles(files);};
// drag & drop (files and whole folders) onto the Files view
async function dropped(dt){
  const ents=[...(dt.items||[])].filter(i=>i.kind==='file').map(i=>i.webkitGetAsEntry?i.webkitGetAsEntry():null);
  const plain=[...(dt.files||[])];
  if(!ents.length||ents.some(x=>!x))return plain.map(f=>({f,rel:f.name}));
  const out=[];
  const walk=async(en,pre)=>{
    if(en.isFile){const f=await new Promise((ok,no)=>en.file(ok,no));out.push({f,rel:pre+f.name});}
    else if(en.isDirectory){const rd=en.createReader();let batch;
      do{batch=await new Promise((ok,no)=>rd.readEntries(ok,no));for(const c of batch)await walk(c,pre+en.name+'/');}while(batch.length);}
  };
  for(const en of ents)await walk(en,'');
  return out;
}
let dragDepth=0;const fview=$('#files'),fdrop=$('#fdrop');
const hasFiles=e=>[...((e.dataTransfer&&e.dataTransfer.types)||[])].includes('Files');
fview.addEventListener('dragenter',e=>{if(!hasFiles(e))return;e.preventDefault();dragDepth++;fdrop.textContent=fwritable?'Drop files or folders to upload to '+fshare+'/'+fpath:'This folder is read-only';fdrop.classList.add('show');});
fview.addEventListener('dragover',e=>{if(!hasFiles(e))return;e.preventDefault();e.dataTransfer.dropEffect=fwritable?'copy':'none';});
fview.addEventListener('dragleave',e=>{if(!hasFiles(e))return;dragDepth=Math.max(0,dragDepth-1);if(!dragDepth)fdrop.classList.remove('show');});
fview.addEventListener('drop',e=>{if(!hasFiles(e))return;e.preventDefault();dragDepth=0;fdrop.classList.remove('show');
  dropped(e.dataTransfer).then(uploadFiles).catch(()=>toast('Could not read the dropped items'));});
window.addEventListener('dragover',e=>{if(hasFiles(e))e.preventDefault();});
window.addEventListener('drop',e=>{if(hasFiles(e))e.preventDefault();});  // never navigate away on a stray drop
$('#fmkdir').onclick=async()=>{const n=prompt('New folder name:');if(!n)return;
  const r=await api('/webfiles/mkdir',{method:'POST',body:JSON.stringify({share:fshare,path:(fpath?fpath+'/':'')+n})});
  if(r.ok)loadFiles();else toast('Could not create folder (is the folder writable?)');};

// ---- Notes (saved on the home PC): Markdown edit / split / preview, search ----
let curNote=null,nDirty=false,nMode=localStorage.getItem('hl_nmode')||(innerWidth>=900?'split':'edit');
function showNote(on){$('#nedit').style.display=on?'flex':'none';$('#nlist').style.display=on?'none':'block';}
function setNMode(m){nMode=m;localStorage.setItem('hl_nmode',m);$('#npane').className='npane '+m;
  document.querySelectorAll('#nmode button').forEach(b=>b.classList.toggle('sel',b.dataset.m===m));
  if(m!=='edit')renderPreview();if(m!=='prev')setTimeout(()=>$('#nbody').focus(),20);}
document.querySelectorAll('#nmode button').forEach(b=>b.onclick=()=>setNMode(b.dataset.m));
function renderPreview(){const t=$('#ntitle').value.trim();$('#nprev').innerHTML=md((t?'# '+t+'\n\n':'')+$('#nbody').value)||'<p class="empty">Nothing to preview yet.</p>';}
let prevT=null,autoT=null;
function noteChanged(){nDirty=true;$('#nstate').textContent='unsaved';
  if(nMode!=='edit'){clearTimeout(prevT);prevT=setTimeout(renderPreview,120);}
  clearTimeout(autoT);autoT=setTimeout(()=>{if(nDirty)saveNote()},1200);}
$('#nbody').addEventListener('input',noteChanged);$('#ntitle').addEventListener('input',noteChanged);
$('#nbody').addEventListener('keydown',e=>{if(e.key==='Tab'){e.preventDefault();document.execCommand('insertText',false,'  ');}});
let nsT=null;$('#nsearch').oninput=()=>{clearTimeout(nsT);nsT=setTimeout(loadNotes,250);};
function hlText(text,q){const f=document.createDocumentFragment();const words=q.toLowerCase().split(/\s+/).filter(Boolean);
  if(!words.length){f.appendChild(document.createTextNode(text));return f;}
  const re=new RegExp('('+words.map(w=>w.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')).join('|')+')','ig');
  text.split(re).forEach((part,i)=>{if(i%2){const m=el('mark',null,part);m.style.cssText='background:var(--acc);color:#fff;border-radius:3px;padding:0 2px';f.appendChild(m);}else f.appendChild(document.createTextNode(part));});
  return f;}
async function loadNotes(){
  const q=$('#nsearch').value.trim();
  let d;try{const r=await api('/notes'+(q?'?q='+encodeURIComponent(q):''));if(r.ok)d=await r.json();}catch(_){}
  const box=$('#nitems');box.innerHTML='';
  if(!q){const nb=el('button','newbtn','+  New note');nb.onclick=()=>openNote(null);box.appendChild(nb);}
  const notes=(d&&d.notes)||[];
  notes.forEach(n=>{const r=el('div','note');const t=el('div','nt');t.appendChild(hlText(n.title,q));r.appendChild(t);
    if(n.preview){const p=el('div','np');p.appendChild(hlText(n.preview,q));r.appendChild(p);}
    const when=n.mtime?new Date(n.mtime*1000).toLocaleString([], {dateStyle:'medium',timeStyle:'short'}):'';
    if(when)r.appendChild(el('div','np',when));
    r.onclick=()=>openNote(n.id);box.appendChild(r);});
  if(!notes.length)box.appendChild(el('div','empty',q?'No notes match "'+q+'".':'No notes yet - make one above.'));
}
async function openNote(id){
  curNote=id;showNote(true);$('#ntitle').value='';$('#nbody').value='';nDirty=false;$('#nstate').textContent='';
  if(id){try{const r=await api('/notes/'+encodeURIComponent(id));if(r.ok){const body=(await r.json()).body||'';
    const nl=body.indexOf('\n');$('#ntitle').value=(nl<0?body:body.slice(0,nl)).replace(/^#+\s*/,'');
    $('#nbody').value=(nl<0?'':body.slice(nl+1).replace(/^\n/,''));}}catch(_){}}
  setNMode(id&&nMode==='prev'?'prev':(nMode==='prev'?'split':nMode));
  setTimeout(()=>(id?$('#nbody'):$('#ntitle')).focus(),50);
}
async function saveNote(){
  const t=$('#ntitle').value.trim(),b=$('#nbody').value;
  if(!t&&!b.trim())return true;  // never save an empty note by itself
  const payload={body:(t?('# '+t+'\n\n'):'')+b};if(curNote)payload.id=curNote;
  const r=await api('/notes',{method:'POST',body:JSON.stringify(payload)});
  if(r.ok){curNote=(await r.json()).id;nDirty=false;$('#nstate').textContent='saved';toast('Saved');return true;}
  toast('Save failed');return false;
}
$('#nsave').onclick=saveNote;
async function syncNotes(){const b=$('#nsync');if(!b||b.disabled)return;b.disabled=true;b.textContent='Syncing…';
  try{if(nDirty&&!await saveNote())return;await loadNotes();toast('Notes up to date');}
  finally{b.disabled=false;b.textContent='Sync';}}
$('#nsync').onclick=syncNotes;
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&document.querySelector('#notes.sel'))loadNotes();});
document.addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='s'&&$('#nedit').style.display==='flex'){e.preventDefault();saveNote();}});
$('#nback').onclick=async()=>{if(nDirty&&confirm('Save your changes first?'))await saveNote();showNote(false);loadNotes();};
$('#ndelete').onclick=async()=>{if(!curNote){showNote(false);return;}
  if(confirm('Delete this note?')){await api('/notes/'+encodeURIComponent(curNote),{method:'DELETE'});nDirty=false;showNote(false);loadNotes();}};
window.addEventListener('beforeunload',e=>{if(nDirty){e.preventDefault();e.returnValue='';}});
$('#cback').onclick=()=>{openSid=null;showConv(false);renderList();};
const cbox=$('#cbox');
cbox.addEventListener('input',()=>{cbox.style.height='auto';cbox.style.height=Math.min(140,cbox.scrollHeight)+'px';});
cbox.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();csend();}});
$('#csend').onclick=csend;
$('#cstop').onclick=()=>{if(openSid)bpost('/code/'+openSid+'/stop');};
async function csend(){const t=cbox.value.trim();if(!t||!openSid)return;
  cbox.value='';cbox.style.height='auto';convSig='';await bpost('/code/'+openSid,{x:t});}
async function openNew(){
  if(!dirs.length){try{const r=await bapi('/dirs');if(r.ok)dirs=(await r.json()).d||[];}catch(_){}}
  const dl=$('#dirlist');dl.innerHTML='';chosenDir=dirs[0]||'';
  dirs.forEach(d=>{const b=el('button','b opt'+(d===chosenDir?' sel':''),d);
    b.onclick=()=>{chosenDir=d;[...dl.children].forEach(c=>c.classList.toggle('sel',c===b));};dl.appendChild(b);});
  if(!dirs.length)dl.appendChild(el('div','empty','No project folders offered by the bridge.'));
  $('#nbox').value='';$('#newsheet').classList.add('show');setTimeout(()=>$('#nbox').focus(),50);
}
$('#ncancel').onclick=()=>$('#newsheet').classList.remove('show');
$('#nstart').onclick=async()=>{
  const t=$('#nbox').value.trim();if(!t){toast('Type a first message.');return;}
  if(!chosenDir){toast('Pick a folder.');return;}
  const r=await bapi('/code',{method:'POST',body:JSON.stringify({x:t,cwd:chosenDir})});
  if(!r.ok){let d='';try{d=(await r.json()).detail||''}catch(_){}toast(d||'Could not start');return;}
  const j=await r.json();$('#newsheet').classList.remove('show');
  openSession(j.id,chosenDir.split(/[\\/]/).pop());
};
(async()=>{  // what this server offers is only told to a signed-in tab
  try{const r=await fetch('/ui/caps',{headers:{'Authorization':'Bearer '+HLS}});
    if(r.status===401)return signedOut();window.HL=await r.json();}catch(_){}
  if(window.HL.account)return location.replace('/ui/account');
  HAS_BRIDGE=!!window.HL.bridge;
  if(window.HL.name){$('#srv').textContent=window.HL.name;document.title=window.HL.name;}
  setConn(false);dashLoop();syncList();if(HAS_BRIDGE)loadUsage();
})();
</script>
</body></html>"""
