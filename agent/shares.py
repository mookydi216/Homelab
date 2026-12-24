"""Share links (F3): a time-limited link to download (or upload into) one cloud file or folder, for
people without an account.

`/s/<token>` is served through the tunnel by a small page of its own (like the web UI, it is public on
purpose): only what was shared is reachable - never anything above it, never another account. A link
can have a password (checked here, then a cookie that is an HMAC of the token, never the password),
a download limit, and for folders an "uploads allowed" switch. Expired or used-up links answer 410.
Wrong passwords and request floods are rate-limited per address.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import io
import json
import os
import secrets
import threading
import time
import urllib.parse
import zipfile
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Awaitable, Callable

import jsonfile
import tunnel_guard

Send = Callable[[dict[str, Any]], Awaitable[None]]
PBKDF2_ROUNDS = 200_000
MAX_DAYS = 30
FOREVER = 4102444800  # 2100-01-01: what "never expires" is stored as (a receive link may have it)
ZIP_MAX = 512 * 1024 * 1024
UPLOAD_MAX = 2 * 1024 * 1024 * 1024
DROP_MAX = 512 * 1024 * 1024  # one file through a receive link
SENDER_MAX = 1 << 30          # the most one "sender" (cookie identity) may send in total, and in one file
SENDER_COOKIE_AGE = 365 * 86400
PIECE = 1024 * 1024


class ShareError(ValueError):
    pass


def _hash(password: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ROUNDS).hex()


class Shares:
    """The links, kept in share-links.json beside config.toml."""

    def __init__(self, path: str | os.PathLike[str], protect: Callable[[Path], None] = lambda p: None) -> None:
        self.path = Path(path)
        self.protect = protect
        self._lock = threading.Lock()
        try:
            self.state: dict[str, Any] = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.state = {}
        self.state.setdefault("links", {})
        self.state.setdefault("secret", secrets.token_hex(32))  # signs the "password was right" cookies

    def _save(self) -> None:
        jsonfile.save(self.path, self.state, indent=1, private=False)
        self.protect(self.path)

    def create(self, owner: str, path: str, is_dir: bool, days: int = 7, password: str = "",
               max_downloads: int = 0, upload: bool = False, kind: str = "share", max_bytes: int = 0, sender_cap: int = 0) -> dict[str, Any]:
        """`kind="drop"` is a receive link: others can only send files into the folder `path` (R6). It may never
        expire (`days=0`) and have no limit at all; with `max_downloads` (files) and/or `max_bytes` set, the link
        is BLOCKED once it has taken that much, until a manager unlocks it (`unlock`)."""
        forever = kind == "drop" and int(days) == 0
        if not forever and not 1 <= int(days) <= MAX_DAYS:
            raise ShareError(f"a link lasts 1 to {MAX_DAYS} days" + (" (or never, for a receive link)" if kind == "drop" else ""))
        if kind == "drop":
            is_dir, upload = True, True
        if upload and not is_dir:
            raise ShareError("uploads need a shared folder")
        token = secrets.token_urlsafe(18)
        salt = os.urandom(16)
        link = {"owner": owner, "path": path.strip("/"), "dir": bool(is_dir), "created": int(time.time()),
                "expires": FOREVER if forever else int(time.time() + int(days) * 86400), "forever": forever,
                "max": max(0, int(max_downloads)), "downloads": 0, "max_bytes": max(0, int(max_bytes)), "bytes": 0, "blocked": False,
                "upload": bool(upload), "kind": kind, "salt": salt.hex() if password else "",
                # sender mode (receive links only): each visitor gets a cookie identity with its own total cap (max 1 GB)
                "sender_cap": min(SENDER_MAX, max(0, int(sender_cap))) if kind == "drop" else 0, "senders": {},
                "pw": _hash(password, salt) if password else ""}
        with self._lock:
            self.state["links"][token] = link
            self._gc()
            self._save()
        return {"token": token, **self.public(token)}

    def _gc(self) -> None:
        now = time.time()
        for t in [t for t, link in self.state["links"].items() if link["expires"] < now - 7 * 86400]:
            del self.state["links"][t]

    def public(self, token: str) -> dict[str, Any]:
        link = self.state["links"][token]
        return {"token": token, "owner": link["owner"], "path": link["path"], "dir": link["dir"],
                "expires": link["expires"], "max": link["max"], "downloads": link["downloads"],
                "upload": link["upload"], "kind": link.get("kind", "share"), "password": bool(link["pw"]),
                "forever": bool(link.get("forever")), "max_bytes": link.get("max_bytes", 0), "bytes": link.get("bytes", 0),
                "blocked": bool(link.get("blocked")), "live": self.live(token),
                "sender_cap": link.get("sender_cap", 0), "senders": len(link.get("senders", {}))}

    def list(self, owner: str | None = None) -> list[dict[str, Any]]:
        return sorted((self.public(t) for t, link in list(self.state["links"].items()) if owner is None or link["owner"] == owner),
                      key=lambda s: -s["expires"])

    def revoke(self, token: str, owner: str | None = None) -> bool:
        with self._lock:
            link = self.state["links"].get(token)
            if not link or (owner is not None and link["owner"] != owner):
                return False
            del self.state["links"][token]
            self._save()
            return True

    def get(self, token: str) -> dict[str, Any] | None:
        return self.state["links"].get(token)

    def live(self, token: str) -> bool:
        link = self.state["links"].get(token)
        if not link or link["expires"] <= time.time():
            return False
        if link.get("kind") == "drop":  # a receive link is never "used up": at its limit it is blocked until a manager unlocks it
            return not link.get("blocked")
        return not link["max"] or link["downloads"] < link["max"]

    def check_password(self, token: str, password: str) -> bool:
        link = self.state["links"][token]
        return not link["pw"] or hmac.compare_digest(link["pw"], _hash(password, bytes.fromhex(link["salt"])))

    def cookie(self, token: str) -> str:
        return hmac.new(bytes.fromhex(self.state["secret"]), token.encode(), hashlib.sha256).hexdigest()[:32]

    def counted(self, token: str, size: int = 0) -> bool:
        """Count one file (and its size). True = this one took a receive link to its limit, so it is now blocked."""
        with self._lock:
            link = self.state["links"].get(token)
            if link is None:   # removed while the file was on its way
                return False
            link["downloads"] += 1
            just = False
            if link.get("kind") == "drop":
                link["bytes"] = link.get("bytes", 0) + size
                if not link.get("blocked") and ((link["max"] and link["downloads"] >= link["max"]) or
                                                (link.get("max_bytes") and link["bytes"] >= link["max_bytes"])):
                    link["blocked"] = just = True
            self._save()
            return just

    # -- senders: a visitor of a sender-mode receive link is remembered by a cookie, not by a password
    def sender_cookie(self, token: str, sid: str) -> str:
        return sid + "." + hmac.new(bytes.fromhex(self.state["secret"]), f"{token}/{sid}".encode(), hashlib.sha256).hexdigest()[:24]

    def sender_from_cookie(self, token: str, value: str) -> str:
        sid, _, mac = value.partition(".")
        link = self.state["links"].get(token)
        if link and sid in link.get("senders", {}) and hmac.compare_digest(self.sender_cookie(token, sid), f"{sid}.{mac}"):
            return sid
        return ""

    def sender_new(self, token: str, ip: str, ua: str) -> str:
        with self._lock:
            link = self.state["links"][token]
            sid = secrets.token_hex(6)
            link["senders"][sid] = {"name": "", "first": int(time.time()), "ip": ip, "ua": ua[:80], "bytes": 0, "files": 0, "blocked": False, "log": []}
            if len(link["senders"]) > 500:  # the oldest idle ones go
                for k in sorted(link["senders"], key=lambda k: link["senders"][k]["first"])[:50]:
                    link["senders"].pop(k, None)
            self._save()
            return sid

    def sender(self, token: str, sid: str) -> dict[str, Any] | None:
        return (self.state["links"].get(token) or {}).get("senders", {}).get(sid)

    def sender_set_name(self, token: str, sid: str, name: str) -> None:
        with self._lock:
            s = self.sender(token, sid)
            if s is not None:
                s["name"] = " ".join(name.split())[:40]
                self._save()

    def sender_room(self, token: str, sid: str) -> int:
        link, s = self.state["links"][token], self.sender(token, sid)
        return 0 if s is None or s["blocked"] else max(0, min(SENDER_MAX, link.get("sender_cap") or SENDER_MAX) - s["bytes"])

    def sender_note(self, token: str, sid: str, name: str, size: int, state: str) -> None:
        with self._lock:
            s = self.sender(token, sid)
            if s is None:
                return
            if state != "rejected":
                s["bytes"] += size
                s["files"] += 1
            s["log"] = (s["log"] + [{"name": name[:80], "size": size, "state": state, "t": int(time.time())}])[-30:]
            self._save()

    def senders(self, token: str) -> list[dict[str, Any]]:
        link = self.state["links"].get(token) or {}
        return [{"id": k, **{f: v[f] for f in ("name", "first", "ip", "ua", "bytes", "files", "blocked")}, "log": v["log"][-5:]}
                for k, v in sorted(link.get("senders", {}).items(), key=lambda kv: -kv[1]["first"])]

    def sender_block(self, token: str, sid: str, blocked: bool) -> bool:
        with self._lock:
            s = self.sender(token, sid)
            if s is None:
                return False
            s["blocked"] = bool(blocked)
            self._save()
            return True

    def sender_remove(self, token: str, sid: str) -> bool:
        with self._lock:
            link = self.state["links"].get(token)
            if not link or link["senders"].pop(sid, None) is None:
                return False
            self._save()
            return True

    def block(self, token: str) -> None:
        with self._lock:
            if token in self.state["links"]:
                self.state["links"][token]["blocked"] = True
                self._save()

    def unlock(self, token: str) -> bool:
        """A manager lets a blocked receive link go on: what it counted so far starts again from zero."""
        with self._lock:
            link = self.state["links"].get(token)
            if not link:
                return False
            link["blocked"], link["downloads"], link["bytes"] = False, 0, 0
            self._save()
            return True

    def blocked_alerts(self) -> list[dict[str, str]]:
        """Blocked receive links shaped like the other approval requests (Allow = unlock, Deny = remove the link)."""
        return [{"id": f"access:linkblk:{t[:12]}", "aid": f"linkblk:{t}",
                 "x": f"Receive link for {link['owner']} (/{link['path']}) stopped at {link.get('downloads', 0)} file(s), "
                      f"{_size(link.get('bytes', 0))} - Allow = unlock it, Deny = delete the link"}
                for t, link in list(self.state["links"].items()) if link.get("kind") == "drop" and link.get("blocked") and link["expires"] > time.time()]

    def resolve_block(self, token: str, ok: bool) -> bool:
        link = self.state["links"].get(token)
        if not link or not link.get("blocked"):
            return False
        return self.unlock(token) if ok else self.revoke(token)


class Limiter:
    """At most `n` events per `per` seconds per key."""

    def __init__(self, n: int, per: float) -> None:
        self.n, self.per = n, per
        self.hits: dict[str, deque] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.time()
        if len(self.hits) > 5000:   # addresses that went quiet
            for k in [k for k, seen in self.hits.items() if not seen or seen[-1] < now - self.per]:
                del self.hits[k]
        q = self.hits[key]
        while q and q[0] < now - self.per:
            q.popleft()
        if len(q) >= self.n:
            return False
        q.append(now)
        return True


class ShareServer:
    """The public `/s/<token>` pages and downloads (ASGI)."""

    def __init__(self, shares: Shares, root_of: Callable[[str], Path], *, allowed: Callable[[str], bool] = lambda o: True,
                 room: Callable[[str], int] = lambda o: UPLOAD_MAX,
                 after_upload: Callable[[str, Path], Awaitable[None]] | None = None, prefix: str = "/s",
                 drops: Any = None, on_block: Callable[[str], None] = lambda t: None) -> None:  # noqa: ANN401
        self.on_block = on_block          # a receive link just reached its limit (tell the managers)
        self.shares = shares
        self.root_of = root_of            # account -> its cloud folder
        self.allowed = allowed            # account still exists and may use its cloud
        self.room = room                  # account -> bytes it may still add (raises ShareError when writes are frozen)
        self.after_upload = after_upload  # account, new file -> count usage / virus scan (raises ShareError to refuse)
        self.prefix = prefix
        self.drops = drops                # drops.Drops: scans, sorts and holds what receive links get (R6)
        self.convert: Any = None          # convert_link.LinkConverter: the public converter page (kind "convert")
        self.requests = Limiter(120, 60)
        self.wrong = Limiter(10, 600)

    def claims(self, path: str) -> bool:
        return path.startswith(self.prefix + "/")

    def _target(self, link: dict[str, Any], rel: str = "") -> Path:
        """The file / folder `rel` inside the share - refusing anything outside it."""
        base = (self.root_of(link["owner"]) / link["path"]).resolve()
        p = (base / rel).resolve() if rel else base
        if p != base and base not in p.parents:
            raise ShareError("outside the share")
        if any(part.startswith(".") for part in p.relative_to(base.parent).parts):  # .trash and the like
            raise ShareError("not shared")
        return p

    @staticmethod
    def _files(base: Path) -> list[Path]:
        """The shared files: no hidden ones, and no links (a link could point outside the share)."""
        out = []
        for folder, dirs, names in os.walk(base):   # never goes into linked folders
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for n in names:
                f = Path(folder, n)
                if not n.startswith(".") and not n.endswith(".part") and not f.is_symlink() and f.is_file():
                    out.append(f)
        return sorted(out)

    async def handle(self, scope: dict[str, Any], receive: Any, send: Send) -> None:
        headers = dict(scope.get("headers") or [])
        ip = (headers.get(b"cf-connecting-ip") or (scope.get("client") or ("?",))[0].encode()).decode()
        if not self.requests.allow(ip):
            return await self._page(send, 429, "Slow down", "<p>Too many requests - try again in a minute.</p>")
        parts = scope["path"][len(self.prefix) + 1:].split("/", 2)
        token = parts[0]
        link = self.shares.get(token)
        if link is None or not self.allowed(link["owner"]):
            return await self._page(send, 404, "Link not available", "<p>This link doesn't exist or was removed.</p>")
        paused = link.get("kind") == "drop" and link.get("blocked") and link["expires"] > time.time()
        if not self.shares.live(token) and not paused:  # a paused receive link answers 423 itself, below
            return await self._page(send, 410, "Link not available",
                                    "<p>This link has expired or reached its download limit.</p>")
        method = scope["method"]
        cookies = _cookies(headers.get(b"cookie", b"").decode("ascii", "ignore"))
        ok_cookie = hmac.compare_digest(cookies.get(f"s_{token[:12]}", ""), self.shares.cookie(token))
        if link["pw"] and not ok_cookie:
            if method == "POST" and len(parts) == 1:
                body = await _read(receive, 4096)
                pw = urllib.parse.parse_qs(body.decode(errors="replace")).get("password", [""])[0]
                if not self.wrong.allow(f"{ip}|{token}"):
                    return await self._page(send, 429, "Too many tries", "<p>Too many wrong passwords. Try again later.</p>")
                if await asyncio.to_thread(self.shares.check_password, token, pw):
                    secure = b"https" in headers.get(b"x-forwarded-proto", b"") or b"cf-ray" in headers
                    cookie = (f"s_{token[:12]}={self.shares.cookie(token)}; Path={self.prefix}/{token}; HttpOnly; "
                              f"SameSite=Strict; Max-Age={max(60, link['expires'] - int(time.time()))}" + ("; Secure" if secure else ""))
                    return await self._redirect(send, f"{self.prefix}/{token}", cookie)
                return await self._password_form(send, token, wrong=True)
            return await self._password_form(send, token)
        if link.get("kind") == "convert":  # a converter page: its own small app, nothing of the owner's files
            if self.convert is None:
                return await self._page(send, 503, "Not available", "<p>The converter isn't running on this server.</p>")
            return await self.convert.handle(scope, receive, send, token, "/".join(parts[1:]), link)
        try:
            if link.get("kind") == "drop":  # a receive link: an upload box, nothing to look at or download
                sid = self.shares.sender_from_cookie(token, cookies.get(f"sd_{token[:12]}", "")) if link.get("sender_cap") else ""
                if link.get("sender_cap"):
                    if len(parts) == 1 and method == "GET":
                        cookie = ""
                        if not sid:  # first visit: this browser becomes a sender, remembered by a cookie for a year
                            ua = headers.get(b"user-agent", b"").decode("latin-1", "ignore")
                            sid = self.shares.sender_new(token, ip, ua)
                            secure = b"https" in headers.get(b"x-forwarded-proto", b"") or b"cf-ray" in headers
                            # Lax, not Strict: the link is usually opened from a chat app or e-mail (a cross-site visit); with Strict
                            # the cookie would be missing then and every visit would make a new sender with a fresh cap
                            cookie = (f"sd_{token[:12]}={self.shares.sender_cookie(token, sid)}; Path={self.prefix}/{token}; HttpOnly; "
                                      f"SameSite=Lax; Max-Age={SENDER_COOKIE_AGE}" + ("; Secure" if secure else ""))
                        return await self._drop_page(send, token, link, sid, cookie)
                    if not sid:
                        return await self._text(send, 403, "open the link page first, so this browser can be remembered")
                    if len(parts) == 2 and parts[1] == "me" and method == "GET":
                        return await self._sender_me(send, token, sid)
                    if len(parts) == 2 and parts[1] == "name" and method == "POST":
                        self.shares.sender_set_name(token, sid, (await _read(receive, 512)).decode("utf-8", "replace"))
                        return await self._text(send, 200, "ok")
                if len(parts) == 1 and method == "GET":
                    return await self._drop_page(send, token, link)
                if len(parts) >= 2 and parts[1] == "up" and method == "PUT" and self.drops is not None:
                    return await self._drop_upload(scope, receive, send, token, link, ip,
                                                   urllib.parse.unquote(parts[2] if len(parts) > 2 else ""), sid)
                return await self._page(send, 404, "Not found", "<p>Nothing here.</p>")
            if len(parts) == 1 and method == "GET":
                return await self._index(send, token, link)
            if len(parts) >= 2 and parts[1] == "f" and method == "GET":
                return await self._download(send, token, link, urllib.parse.unquote(parts[2] if len(parts) > 2 else ""),
                                            via_tunnel=tunnel_guard.is_tunnel(scope))
            if len(parts) == 2 and parts[1] == "zip" and method == "GET" and link["dir"]:
                return await self._zip(send, token, link, via_tunnel=tunnel_guard.is_tunnel(scope))
            if len(parts) >= 2 and parts[1] == "up" and method == "PUT" and link["upload"]:
                return await self._upload(scope, receive, send, link, urllib.parse.unquote(parts[2] if len(parts) > 2 else ""))
        except ShareError as e:
            return await self._page(send, 403, "Not allowed", f"<p>{html.escape(str(e))}</p>")
        except FileNotFoundError:
            return await self._page(send, 404, "Not found", "<p>That file isn't in this share any more.</p>")
        return await self._page(send, 404, "Not found", "<p>Nothing here.</p>")

    # ------------------------------------------------------------------ pages
    async def _index(self, send: Send, token: str, link: dict[str, Any]) -> None:
        base = self._target(link)
        if not base.exists():
            raise FileNotFoundError(base)
        left = link["max"] - link["downloads"] if link["max"] else None
        meta = (f"<p class=m>Until {time.strftime('%Y-%m-%d %H:%M', time.localtime(link['expires']))}"
                + (f" · {left} download(s) left" if left is not None else "") + "</p>")
        if not link["dir"]:
            size = base.stat().st_size
            body = (f"{meta}<p><a class=b href='{self.prefix}/{token}/f/'>Download {html.escape(base.name)}</a> "
                    f"<span class=m>{_size(size)}</span></p>")
            return await self._page(send, 200, html.escape(base.name), body)

        def listing() -> list[str]:
            rows = []
            for f in self._files(base)[:2000]:
                rel = f.relative_to(base).as_posix()
                rows.append(f"<li><a href='{self.prefix}/{token}/f/{urllib.parse.quote(rel)}'>{html.escape(rel)}</a>"
                            f" <span class=m>{_size(f.stat().st_size)}</span></li>")
            return rows

        rows = await asyncio.to_thread(listing)
        body = meta + (f"<p><a class=b href='{self.prefix}/{token}/zip'>Download everything (zip)</a></p>" if rows else "")
        body += f"<ul>{''.join(rows) or '<li class=m>Empty folder</li>'}</ul>"
        nonce = ""
        if link["upload"]:
            nonce = secrets.token_urlsafe(12)
            body += (f"<h2>Add files</h2><input type=file id=f multiple> <span id=st class=m></span>"
                     f"<script nonce='{nonce}'>const f=document.getElementById('f'),st=document.getElementById('st');"
                     f"f.onchange=async()=>{{for(const x of f.files){{st.textContent='Sending '+x.name+'…';"
                     f"const r=await fetch('{self.prefix}/{token}/up/'+encodeURIComponent(x.name),{{method:'PUT',body:x}});"
                     f"st.textContent=r.ok?'Sent '+x.name:'Failed: '+(await r.text());}}location.reload();}}</script>")
        return await self._page(send, 200, html.escape(base.name), body, nonce)

    async def _sender_me(self, send: Send, token: str, sid: str) -> None:
        s = self.shares.sender(token, sid) or {}
        body = json.dumps({"name": s.get("name", ""), "blocked": bool(s.get("blocked")), "bytes": s.get("bytes", 0), "files": s.get("files", 0),
                           "left": self.shares.sender_room(token, sid), "log": s.get("log", [])}).encode()
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json"), (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": body})

    async def _drop_page(self, send: Send, token: str, link: dict[str, Any], sid: str = "", cookie: str = "") -> None:
        nonce = secrets.token_urlsafe(12)
        if link.get("blocked"):
            return await self._page(send, 423, "Send files", "<p>This link is paused. The owner has to unlock it before more files can be sent.</p>")
        left = link["max"] - link["downloads"] if link["max"] else None
        until = "" if link.get("forever") else f"Until {time.strftime('%Y-%m-%d %H:%M', time.localtime(link['expires']))}"
        body = (f"<p class=m>{until}"
                + (f"{' · ' if until else ''}room for {left} more file(s)" if left is not None else "") + "</p>"
                "<p>Pick the files to send. Documents, text, pictures, audio and video arrive after a virus check; "
                "anything else has to be approved by the owner first.</p>"
                + ("<p class=m>This browser is remembered for a year. You can send up to " + _size(min(SENDER_MAX, link.get("sender_cap") or SENDER_MAX))
                   + " in total.</p><p><input id=nm placeholder='Your name (optional)' maxlength=40> <span id=left class=m></span></p>" if sid else "")
                + "<input type=file id=f multiple> <div id=st class=m></div>"
                f"<script nonce='{nonce}'>const f=document.getElementById('f'),st=document.getElementById('st');"
                f"f.onchange=async()=>{{st.textContent='';for(const x of f.files){{const d=document.createElement('div');"
                f"d.textContent='Sending '+x.name+'…';st.appendChild(d);"
                f"try{{const r=await fetch('{self.prefix}/{token}/up/'+encodeURIComponent(x.name),{{method:'PUT',body:x}});"
                f"d.textContent=x.name+': '+await r.text();d.className=r.ok?'':'e'}}catch(e){{d.textContent=x.name+': failed';d.className='e'}}}}}}"
                + (f"const nm=document.getElementById('nm'),lf=document.getElementById('left');nm.onchange=()=>fetch('{self.prefix}/{token}/name',{{method:'POST',body:nm.value}});"
                   f"async function me(){{const j=await (await fetch('{self.prefix}/{token}/me')).json();nm.value=nm.value||j.name;"
                   f"lf.textContent=(j.left/1048576).toFixed(0)+' MB left';}}me();f.addEventListener('change',()=>setTimeout(me,1500));" if sid else "")
                + "</script>")
        await self._page(send, 200, "Send files", body, nonce, cookie)

    async def _drop_upload(self, scope: dict[str, Any], receive: Any, send: Send, token: str, link: dict[str, Any],
                           ip: str, name: str, sid: str = "") -> None:
        name = os.path.basename(name.replace("\\", "/")).strip()
        if not name or name.startswith(".") or name.endswith(".part") or len(name) > 160 or "\0" in name:
            raise ShareError("bad file name")
        if link.get("blocked"):
            return await self._text(send, 423, "this link is paused - the owner has to unlock it")
        if not self.shares.live(token):
            return await self._page(send, 410, "Link expired", "<p>This link has expired.</p>")
        limit = min(SENDER_MAX if sid else DROP_MAX, await asyncio.to_thread(self.room, link["owner"]))
        if tunnel_guard.is_tunnel(scope):  # the free tunnel is not for big uploads (nor any video)
            if tunnel_guard.name_refused(name):
                raise ShareError("this kind of file can't be sent through this public link (the owner's tunnel rules)")
            if not tunnel_guard.big_ok():
                limit = min(limit, tunnel_guard.SHARE_UPLOAD_MAX)
        if limit <= 0:
            raise ShareError("there's no space left")
        if sid:  # a sender: their own total cap (and the owner can stop them with a tap)
            room = self.shares.sender_room(token, sid)
            if room <= 0:
                return await self._text(send, 403, "you can't send any more through this link" if (self.shares.sender(token, sid) or {}).get("blocked")
                                        else "you have used all the space this link gives you")
            limit = min(limit, room)
        capped = False
        if link.get("max_bytes"):  # a size limit: this file may only use what is left of it
            left_bytes = link["max_bytes"] - link.get("bytes", 0)
            if left_bytes < limit:
                limit, capped = max(0, left_bytes), True
        tmp = self.drops.incoming_dir(link["owner"]) / (secrets.token_hex(8) + ".part")
        total = 0
        try:
            with open(tmp, "wb") as fh:
                while True:
                    msg = await receive()
                    if msg["type"] == "http.disconnect":
                        raise ShareError("cancelled")
                    chunk = msg.get("body", b"")
                    total += len(chunk)
                    if total > limit:
                        if sid and not capped:
                            raise ShareError("that is more than you may send through this link")
                        if capped:  # over the link's size limit: pause it for the manager
                            self.shares.block(token)
                            self.on_block(token)
                            raise ShareError("this link has reached its size limit and is now paused")
                        raise ShareError("file too big")
                    fh.write(chunk)
                    if not msg.get("more_body"):
                        break
            if total == 0:
                raise ShareError("empty file")
            if self.shares.get(token) is None:
                raise ShareError("this link was removed")
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        res = await self.drops.receive(link["owner"], token, link["path"], name, tmp, ip)
        if sid:
            self.shares.sender_note(token, sid, name, total, res["state"])
        paused = False
        if res["state"] != "rejected":
            paused = self.shares.counted(token, total)  # counts files and bytes received; at the limit the link pauses
            if paused:
                self.on_block(token)
        note = " (this link is now paused until the owner unlocks it)" if paused else ""
        if res["state"] == "stored":
            return await self._text(send, 200, "received" + note)
        if res["state"] == "held":
            return await self._text(send, 202, "received - waiting for the owner to approve it" + note)
        await self._text(send, 422, res["detail"])

    async def _password_form(self, send: Send, token: str, wrong: bool = False) -> None:
        body = ("<p>This link has a password.</p>" + ("<p class=e>That wasn't it.</p>" if wrong else "")
                + f"<form method=post action='{self.prefix}/{token}'><input type=password name=password autofocus>"
                  " <button>Open</button></form>")
        await self._page(send, 401 if wrong else 200, "Password", body)

    async def _download(self, send: Send, token: str, link: dict[str, Any], rel: str, via_tunnel: bool = False) -> None:
        f = self._target(link, rel if link["dir"] else "")
        if not f.is_file():
            raise FileNotFoundError(f)
        if via_tunnel and (tunnel_guard.name_refused(f.name) or (not tunnel_guard.big_ok() and (
                f.stat().st_size > tunnel_guard.ANSWER_MAX))):
            return await self._page(send, 403, "Too big for this link", "<p>Large files, photos and videos can't be downloaded through "
                                    "this public link. Ask the owner to send it another way (home Wi-Fi or Tailscale).</p>")
        if not self.shares.live(token):
            return await self._page(send, 410, "Link used up", "<p>This link has reached its download limit.</p>")
        self.shares.counted(token)
        size = f.stat().st_size
        await send({"type": "http.response.start", "status": 200, "headers": [
            (b"content-type", b"application/octet-stream"), (b"content-length", str(size).encode()),
            (b"content-disposition", ("attachment; filename*=UTF-8''" + urllib.parse.quote(f.name)).encode()),
            (b"x-content-type-options", b"nosniff"), (b"cache-control", b"no-store")]})
        with open(f, "rb") as fh:
            while True:
                chunk = await asyncio.to_thread(fh.read, PIECE)
                await send({"type": "http.response.body", "body": chunk, "more_body": bool(chunk)})
                if not chunk:
                    break

    async def _zip(self, send: Send, token: str, link: dict[str, Any], via_tunnel: bool = False) -> None:
        base = self._target(link)
        files = await asyncio.to_thread(self._files, base)
        total = sum(f.stat().st_size for f in files)
        if via_tunnel and ("archives" not in tunnel_guard.allowed or any(tunnel_guard.name_refused(f.name) for f in files) or (
                not tunnel_guard.big_ok() and total > tunnel_guard.ANSWER_MAX)):
            return await self._page(send, 403, "Too big for this link", "<p>This folder holds photos, videos or large files, which "
                                    "can't be downloaded through this public link.</p>")
        if total > ZIP_MAX:
            return await self._page(send, 413, "Too big", "<p>Too big for one zip - download the files one by one.</p>")
        if not self.shares.live(token):
            return await self._page(send, 410, "Link used up", "<p>This link has reached its download limit.</p>")
        self.shares.counted(token)

        def pack() -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
                for f in files:
                    z.write(f, f.relative_to(base).as_posix())
            return buf.getvalue()

        data = await asyncio.to_thread(pack)   # up to half a GB: far too long to hold everyone else up
        await send({"type": "http.response.start", "status": 200, "headers": [
            (b"content-type", b"application/zip"), (b"content-length", str(len(data)).encode()),
            (b"content-disposition", ("attachment; filename*=UTF-8''" + urllib.parse.quote(base.name + ".zip")).encode())]})
        await send({"type": "http.response.body", "body": data})

    async def _upload(self, scope: dict[str, Any], receive: Any, send: Send, link: dict[str, Any], name: str) -> None:
        name = os.path.basename(name.replace("\\", "/")).strip()
        if not name or name.startswith(".") or name.endswith(".part") or len(name.encode()) > 240 or "\0" in name:
            raise ShareError("bad file name")
        folder = self._target(link)
        limit = min(UPLOAD_MAX, await asyncio.to_thread(self.room, link["owner"]))
        if tunnel_guard.is_tunnel(scope):
            if tunnel_guard.name_refused(name):
                raise ShareError("this kind of file can't be sent through this public link (the owner's tunnel rules)")
            if not tunnel_guard.big_ok():
                limit = min(limit, tunnel_guard.SHARE_UPLOAD_MAX)
        if limit <= 0:
            raise ShareError("there's no space left for uploads")
        tmp = folder / (secrets.token_hex(8) + ".part")   # its own name: two people may send an "IMG_1.jpg" at once
        total = 0
        try:
            with open(tmp, "wb") as fh:
                while True:
                    msg = await receive()
                    if msg["type"] == "http.disconnect":
                        raise ShareError("cancelled")
                    chunk = msg.get("body", b"")
                    total += len(chunk)
                    if total > limit:
                        raise ShareError("file too big for the space left")
                    fh.write(chunk)
                    if not msg.get("more_body"):
                        break
            dst, n = folder / name, 2
            while dst.exists():
                dst = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
                n += 1
            os.replace(tmp, dst)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        if self.after_upload is not None:
            try:
                await self.after_upload(link["owner"], dst)
            except Exception:
                dst.unlink(missing_ok=True)
                raise
        await self._text(send, 200, f"saved as {dst.name}")

    # ------------------------------------------------------------------ plumbing
    async def _page(self, send: Send, status: int, title: str, body: str, nonce: str = "", cookie: str = "") -> None:
        doc = (f"<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
               f"<meta name=robots content=noindex><title>{title}</title><style>{_CSS}</style></head>"
               f"<body><main><h1>{title}</h1>{body}<p class=m>Shared from a Homelab server.</p></main></body></html>")
        script = f"'nonce-{nonce}'" if nonce else "'none'"
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"text/html; charset=utf-8"),
            (b"content-security-policy", f"default-src 'none'; style-src 'unsafe-inline'; script-src {script}; "
                                         f"connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'".encode()),
            (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer"), (b"cache-control", b"no-store"),
            *([(b"set-cookie", cookie.encode())] if cookie else [])]})
        await send({"type": "http.response.body", "body": doc.encode()})

    @staticmethod
    async def _text(send: Send, status: int, text: str) -> None:
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
        await send({"type": "http.response.body", "body": text.encode()})

    @staticmethod
    async def _redirect(send: Send, where: str, cookie: str) -> None:
        await send({"type": "http.response.start", "status": 303,
                    "headers": [(b"location", where.encode()), (b"set-cookie", cookie.encode()), (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": b""})


_CSS = ("body{font-family:system-ui,sans-serif;background:#0f1216;color:#e6e9ee;margin:0}main{max-width:720px;margin:auto;"
        "padding:24px}a{color:#7fd4df}.b{display:inline-block;background:#1f6f78;color:#fff;padding:10px 16px;border-radius:8px;"
        "text-decoration:none}.m{color:#8b95a1;font-size:13px}.e{color:#ff7b86}li{margin:6px 0}input{padding:8px}")


def _cookies(raw: str) -> dict[str, str]:
    out = {}
    for part in raw.split(";"):
        k, _, v = part.strip().partition("=")
        if k:
            out[k] = v
    return out


async def _read(receive: Any, limit: int) -> bytes:
    chunks, size = [], 0
    while True:
        msg = await receive()
        if msg["type"] == "http.disconnect":
            break
        chunks.append(msg.get("body", b""))
        size += len(chunks[-1])
        if size > limit or not msg.get("more_body"):
            break
    return b"".join(chunks)[:limit]


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


# --------------------------------------------------------------------------- status helpers
def kind_word(kind: str) -> str:
    """A friendly word for a link's kind, for a list chip."""
    return {"share": "share link", "drop": "receive link"}.get(str(kind or ""), str(kind or "link"))


def expires_text(link: dict[str, Any], now: float | None = None) -> str:
    """Plain language for a link's expiry: 'never', 'expired' or 'expires in N days'."""
    l = link or {}
    if l.get("forever"):
        return "never expires"
    exp = float(l.get("expires") or 0)
    if not exp:
        return "no expiry"
    now = time.time() if now is None else now
    if exp <= now:
        return "expired"
    days = max(1, round((exp - now) / 86400))
    return f"expires in {days} day{'s' if days != 1 else ''}"


def uses_text(link: dict[str, Any]) -> str:
    """Plain language for a link's download / byte usage against its limit."""
    l = link or {}
    mx, used = int(l.get("max") or 0), int(l.get("downloads") or 0)
    mb, byts = int(l.get("max_bytes") or 0), int(l.get("bytes") or 0)
    bits = []
    if mx:
        bits.append(f"{used} of {mx} downloads")
    elif byts:
        bits.append(f"{used} downloads")
    if mb:
        bits.append(f"{_size(byts)} of {_size(mb)}")
    if l.get("blocked"):
        bits.append("blocked")
    return " · ".join(bits) if bits else (f"{used} downloads" if used else "no limit")


def link_line(link: dict[str, Any], now: float | None = None) -> str:
    """One line for a share / receive link: kind, path, state and uses."""
    l = link or {}
    state = "live" if l.get("live", True) else "expired"
    bit = [kind_word(l.get("kind")), str(l.get("path") or "/"), state]
    if l.get("password"):
        bit.append("password")
    bit.append(uses_text(l))
    return f"{bit[0]} to {bit[1]} - {bit[2]} - " + " · ".join(bit[3:])


def links_summary(links: list[dict[str, Any]], now: float | None = None) -> dict[str, Any]:
    """A status card for the links list: live / blocked / password-protected counts."""
    rows = links or []
    live = sum(1 for l in rows if l.get("live", True))
    return {"total": len(rows), "live": live, "expired": len(rows) - live,
            "blocked": sum(1 for l in rows if l.get("blocked")),
            "password": sum(1 for l in rows if l.get("password")),
            "text": f"{live} of {len(rows)} link{'s' if len(rows) != 1 else ''} live"}
