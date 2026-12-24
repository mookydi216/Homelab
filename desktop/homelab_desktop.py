#!/usr/bin/env python3
"""Homelab Desktop — the phone app's big sibling for Windows and Linux.

Run it (``run.bat`` / ``run.sh``) and it opens a window (Edge/Chrome "app" mode, or your browser)
served from 127.0.0.1 only, with a random per-run key in the URL so no other page or user on this
computer can drive it. Everything to the homelab goes over the same end-to-end encrypted channel as
the watch and phone (``/x`` + AES-256-GCM from the shared token).

What it does (like the phone): pair with your PC (five words on the home Wi-Fi, or a token), live
status + alerts + power + actions + module tiles, find-my-watch map with "Locate now", your
profile's cloud + gallery (select several: download, convert, stack, delete). Extras only a PC can
do: keep a local FOLDER synced to your cloud, set up SSH from this PC in one click (registers this
PC's key on the server, opens a terminal), remote desktop (RustDesk / RDP), Wake-on-LAN, Moonlight.
A "main" server opens first on launch. The app updates itself from your server (changed files only).

It signs in with its own "desktop" key; manager pages also need the manager login.

Config lives in %APPDATA%\\HomelabDesktop (Windows) or ~/.config/homelab-desktop (Linux).
Needs: Python 3.10+ and ``cryptography`` (run.bat / run.sh install it into a local venv).
"""

from __future__ import annotations

import base64
import concurrent.futures
import gzip
import hashlib
import hmac
import ipaddress
import json
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import vault_desktop  # noqa: E402

IS_WIN = os.name == "nt"
CONF_DIR = Path(os.environ.get("APPDATA", "")) / "HomelabDesktop" if IS_WIN else Path.home() / ".config/homelab-desktop"
CONF = CONF_DIR / "config.json"
KEY = secrets.token_urlsafe(18)          # per-run: the page must present it on every call
CHUNK = 2 * 1024 * 1024

# --------------------------------------------------------------------------- config


def load_conf() -> dict[str, Any]:
    try:
        c = json.loads(CONF.read_text())
    except (OSError, ValueError):
        c = {}
    c.setdefault("device_id", uuid.uuid4().hex)
    c.setdefault("servers", [])
    c.setdefault("folders", [])            # [{server, local, remote, every_min, last, result}]
    c.setdefault("main", "")               # the server that opens first on launch
    c.setdefault("auto_update", True)      # fetch a newer desktop app from the server by itself
    return c


def save_conf(c: dict[str, Any]) -> None:
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONF.with_suffix(".tmp")
    tmp.write_text(json.dumps(c, indent=2))
    if not IS_WIN:
        os.chmod(tmp, 0o600)
    os.replace(tmp, CONF)


CFG = load_conf()
LOCK = threading.RLock()


def server(sid: str) -> dict[str, Any]:
    for s in CFG["servers"]:
        if s["id"] == sid:
            return s
    raise LookupError("unknown server")

# --------------------------------------------------------------------------- the encrypted channel


def _hkdf(ikm: bytes) -> bytes:
    prk = hmac.new(b"claude-watch/v1", ikm, hashlib.sha256).digest()
    return hmac.new(prk, b"aes-256-gcm" + b"\x01", hashlib.sha256).digest()


def fingerprint(token: str) -> str:
    return hmac.new(_hkdf(token.encode()), b"fingerprint", hashlib.sha256).hexdigest()[:12]


class AgentError(Exception):
    def __init__(self, code: int, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


def exchange(base: str, token: str, method: str, path: str, body: bytes = b"",
             session: str | None = None, timeout: float = 30.0, ds: str = "") -> tuple[int, str, bytes]:
    """One sealed request (mirror of agent/secure.py). Returns (status, content-type, body)."""
    aead = AESGCM(_hkdf(token.encode()))
    head = {"m": method, "p": path, "t": int(time.time() * 1000), "d": CFG["device_id"],
            "n": platform.node() or "Desktop", "k": "desktop"}
    if session:
        head["ps"] = session
    if ds:
        head["ds"] = ds          # this run's phone/watch-approved desktop session
    data = json.dumps(head).encode() + b"\n" + body
    plain = b"\x01" + gzip.compress(data, 6) if len(data) > 300 else b"\x00" + data
    nonce = os.urandom(12)
    req = urllib.request.Request(base.rstrip("/") + "/x", data=bytes([1]) + nonce + aead.encrypt(nonce, plain, b"req"),
                                 method="POST", headers={"Content-Type": "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            blob = r.read()
    except urllib.error.HTTPError as e:
        raise AgentError(e.code, e.reason or f"HTTP {e.code}") from None
    if len(blob) < 29 or blob[0] != 1:
        raise AgentError(502, "bad reply")
    p = aead.decrypt(blob[1:13], blob[13:], b"resp" + nonce)
    p = gzip.decompress(p[1:]) if p[0] == 1 else p[1:]
    line, _, out = p.partition(b"\n")
    h = json.loads(line)
    return int(h.get("s", 500)), str(h.get("ct", "application/json")), out


def hello(base: str, timeout: float = 1.0) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/lan/hello", timeout=timeout) as r:
            out = json.loads(r.read())
        return out if str(out.get("app", "")).endswith("-watch") else None
    except Exception:  # noqa: BLE001
        return None


_HOME: dict[str, tuple[float, bool]] = {}      # LAN address -> (asked at, answered)


def _at_home(base: str) -> bool:
    """Does the server answer on the home network? Remembered for a moment: a gallery asks for dozens of pictures at once,
    and away from home every one of them would first wait 0.8 s here."""
    at, up = _HOME.get(base, (0.0, False))
    if time.monotonic() - at > 5 or not at:
        up = bool(hello(base, 0.8))
        _HOME[base] = (time.monotonic(), up)
    return up


def call(sid: str, method: str, path: str, body: bytes = b"", session: str | None = None,
         timeout: float = 30.0) -> tuple[int, str, bytes]:
    """Home Wi-Fi first (fast, private), then the tunnel; learns a moved tunnel on the way."""
    s = server(sid)
    bases = [b for b in (s.get("lan"), s.get("url")) if b]
    if not bases:
        raise AgentError(400, "no address saved for this server")
    last: Exception | None = None
    for base in bases:
        lan = base == s.get("lan")
        if lan and not _at_home(base):
            continue                                   # not home: skip straight to the tunnel
        try:
            out = exchange(base, s["token"], method, path, body, session, timeout)
            if lan and time.time() - s.get("tun_checked", 0) > 300:
                s["tun_checked"] = time.time()         # set first, or every picture of a gallery starts its own check
                threading.Thread(target=_refresh_tunnel, args=(sid,), daemon=True).start()
            return out
        except AgentError:
            raise
        except Exception as e:  # noqa: BLE001 - unreachable: try the next route
            last = e
            _HOME.pop(base, None)
            if method != "GET" and not isinstance(e, urllib.error.URLError):
                # it was sent, only the answer is missing: sending it again could do the action twice
                raise AgentError(504, f"{s.get('name', 'server')} did not answer in time; it may still have done it") from None
    raise AgentError(503, f"can't reach {s.get('name', 'server')}: {last or 'not on the home network and no tunnel'}")


def _refresh_tunnel(sid: str) -> None:
    try:
        s = server(sid)
        st, _, b = exchange(s["lan"], s["token"], "GET", "/v1/tunnel", timeout=8)
        url = json.loads(b).get("url", "") if st == 200 else ""
        with LOCK:
            s["tun_checked"] = time.time()
            if url:
                s["url"] = url
            save_conf(CFG)
    except Exception:  # noqa: BLE001
        pass


def jcall(sid: str, method: str, path: str, body: Any = None, session: str | None = None, timeout: float = 30.0) -> Any:
    st, ct, out = call(sid, method, path, b"" if body is None else json.dumps(body).encode(), session, timeout)
    if st >= 400:
        try:
            detail = json.loads(out).get("detail", "")
        except Exception:  # noqa: BLE001
            detail = out[:200].decode(errors="replace")
        raise AgentError(st, detail or f"error {st}")
    return json.loads(out) if out and ct.startswith("application/json") else None

# --------------------------------------------------------------------------- pairing + discovery


def pair_words(base: str, words: str) -> dict[str, Any]:
    info = hello(base, 3)
    if not info or not info.get("salt"):
        raise AgentError(400, "Pairing isn't open on that PC — run its pair command first (agent.py pair).")
    key = hashlib.pbkdf2_hmac("sha256", "-".join(w for w in words.lower().split() if w).encode(),
                              base64.b64decode(info["salt"]), int(info.get("it", 200_000)), 32)
    proof = hmac.new(key, b"pair-request", hashlib.sha256).hexdigest()
    req = urllib.request.Request(base.rstrip("/") + "/lan/pair", data=json.dumps({"proof": proof, "scope": "desktop"}).encode(),  # desktop-only key
                                 method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            box = base64.b64decode(json.loads(r.read())["box"])
    except urllib.error.HTTPError:
        raise AgentError(403, "Those words were wrong or expired.") from None
    sec = json.loads(AESGCM(key).decrypt(box[:12], box[12:], b"pair"))
    return add_server(base, sec["token"], sec.get("name") or info.get("name", ""), sec.get("url", ""),
                      sec.get("mac", ""), sec.get("bc", ""))


def add_server(lan: str, token: str, name: str, url: str = "", mac: str = "", bc: str = "") -> dict[str, Any]:
    s = {"id": fingerprint(token), "name": name or "server", "token": token, "lan": lan.rstrip("/"),
         "url": url, "mac": mac, "bc": bc}
    with LOCK:
        # pairing the same server again must not lose its sync key, tunnel or wake-up address
        old = next((x for x in CFG["servers"] if x["id"] == s["id"]), {})
        s = {**old, **{k: v for k, v in s.items() if v}}
        CFG["servers"] = [x for x in CFG["servers"] if x["id"] != s["id"]] + [s]
        save_conf(CFG)
    return public(s)


def public(s: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in s.items() if k not in ("token", "sync_key")} | {"sync": bool(s.get("sync_key"))}


def scan_lan(port: int = 8791) -> list[dict[str, Any]]:
    """Look for agents on this computer's /24 (a second or two)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
            u.connect(("192.0.2.1", 9))
            me = u.getsockname()[0]
    except OSError:
        return []
    net = ipaddress.ip_network(me + "/24", strict=False)
    found: list[dict[str, Any]] = []

    def probe(ip: str) -> None:
        base = f"http://{ip}:{port}"
        with socket.socket() as t:
            t.settimeout(0.35)
            if t.connect_ex((ip, port)) != 0:
                return
        h = hello(base, 1.5)
        if h:
            found.append({"base": base, "name": h.get("name", ip), "pairing": bool(h.get("salt"))})

    with concurrent.futures.ThreadPoolExecutor(64) as ex:
        list(ex.map(probe, [str(h) for h in net.hosts()]))
    return sorted(found, key=lambda f: f["name"])

# --------------------------------------------------------------------------- profile login (cloud)

SESSIONS: dict[str, dict[str, Any]] = {}   # sid -> {session, name, perms}  (memory only)


def profile_login(sid: str, name: str, password: str) -> dict[str, Any]:
    ch = jcall(sid, "POST", "/v1/profile/challenge", {"name": name})
    key = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(ch["salt"]), int(ch["iterations"]), 32)
    proof = hmac.new(key, b"login" + bytes.fromhex(ch["challenge"]), hashlib.sha256).hexdigest()
    r = jcall(sid, "POST", "/v1/profile/login", {"cid": ch["cid"], "name": name, "proof": proof})
    SESSIONS[sid] = {"session": r["session"], "name": name, "perms": r.get("perms", [])}
    return {"name": name, "perms": r.get("perms", [])}


def session_for(sid: str) -> str | None:
    """The live profile login, else this PC's long-lived sync key (both act as that profile)."""
    if sid in SESSIONS:
        return SESSIONS[sid]["session"]
    return server(sid).get("sync_key")

# --------------------------------------------------------------------------- folder sync (PC extra)

FOLDER_STATUS: dict[int, str] = {}     # id() of the folder's entry -> what it is doing; list places shift when one is removed


def upload_file(sid: str, key: str, local: Path, remote: str, size: int, mtime: float) -> None:
    offset = 0
    with open(local, "rb") as f:
        while True:                            # at least once: an empty file is one empty piece
            f.seek(offset)
            piece = f.read(min(CHUNK, size - offset))
            if not piece and size:
                raise OSError(f"{local} got shorter while uploading")
            q = f"/v1/sync/chunk?path={urllib.parse.quote(remote)}&offset={offset}&total={size}&mtime={int(mtime)}"
            st, _, out = call(sid, "POST", q, piece, key, timeout=120)
            if st >= 400:
                raise AgentError(st, json.loads(out or b"{}").get("detail", f"error {st}"))
            have = int(json.loads(out).get("have", -1))
            if have < 0 or have > offset + len(piece):
                raise OSError("unexpected reply while uploading")
            offset = have                      # == offset+len on success; less = resume from the gap
            if offset >= size:
                return


class NotReady(Exception):
    """The folder sync cannot start yet."""


def start_folder(f: dict[str, Any]) -> None:
    """One run of a folder sync, never two at once; whatever stops it is shown under the folder."""
    with LOCK:
        if id(f) in FOLDER_STATUS:
            return
        FOLDER_STATUS[id(f)] = "Starting…"
    last = int(time.time())
    try:
        res = sync_folder(f)
    except NotReady as e:
        res, last = str(e), f.get("last", 0)       # not a run: look again soon (the disk may be plugged in by then)
    except Exception as e:  # noqa: BLE001
        res = f"Failed: {getattr(e, 'detail', e)}"
    finally:
        FOLDER_STATUS.pop(id(f), None)
    with LOCK:
        if (last, res) != (f.get("last"), f.get("result")):
            f["last"], f["result"] = last, res
            save_conf(CFG)


def sync_folder(f: dict[str, Any]) -> str:
    sid, root = f["server"], Path(f["local"])
    key = server(sid).get("sync_key")
    if not key:
        raise NotReady("Set up sync first (sign in to your profile, then “Use this PC for sync”)")
    if not root.is_dir():
        raise NotReady(f"Folder not found: {root}")
    files = []
    for p in root.rglob("*"):
        rel = p.relative_to(root)
        if any(part.startswith(".") for part in rel.parts) or not p.is_file():
            continue
        try:
            st = p.stat()
        except OSError:                        # deleted since it was listed
            continue
        files.append((p, f"{f['remote'].rstrip('/')}/{rel.as_posix()}", st.st_size, st.st_mtime))
    missing: set[str] = set()
    for b in range(0, len(files), 400):
        items = [{"p": r, "size": s} for _, r, s, _ in files[b:b + 400]]
        missing |= set(jcall(sid, "POST", "/v1/sync/check", {"items": items}, key).get("missing", []))
    todo = [x for x in files if x[1] in missing]
    done = failed = 0
    err = ""
    for n, (p, r, s, m) in enumerate(todo):
        FOLDER_STATUS[id(f)] = f"Uploading {n + 1} of {len(todo)} · {p.name}"
        try:
            upload_file(sid, key, p, r, s, m)
            done += 1
        except AgentError as e:
            err = e.detail
            if e.code in (401, 413, 423, 507):
                break
            failed += 1
        except OSError as e:
            err, failed = str(e), failed + 1
    return (f"Up to date · {len(files)} files" if not todo else f"Uploaded {done} of {len(todo)}") + \
        (f" · {failed} failed" if failed else "") + (f" · {err}" if err else "")


def folder_loop() -> None:
    while True:
        time.sleep(30)
        for f in list(CFG["folders"]):
            every = int(f.get("every_min", 60))
            if every > 0 and time.time() - f.get("last", 0) > every * 60:
                start_folder(f)

# --------------------------------------------------------------------------- PC extras


def ssh_setup(sid: str) -> dict[str, Any]:
    """Make sure this PC has an SSH key and register it on the server (manager only)."""
    keyfile = Path.home() / ".ssh" / "id_ed25519"
    if not keyfile.with_suffix(".pub").exists():
        if not shutil.which("ssh-keygen"):
            raise AgentError(400, "ssh-keygen not found (Windows: Settings → Optional features → OpenSSH Client)")
        keyfile.parent.mkdir(exist_ok=True)
        subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-q", "-f", str(keyfile),
                        "-C", f"{platform.node()}-homelab-desktop"], check=True)
    pub = keyfile.with_suffix(".pub").read_text().strip()
    jcall(sid, "POST", "/v1/manager/ssh/keys", {"name": f"{platform.node()} (desktop)", "key": pub})
    return {"ok": True, "key": pub[:40] + "…"}


def ssh_open(sid: str, user: str) -> None:
    host = urllib.parse.urlparse(server(sid).get("lan", "")).hostname or ""
    target = f"{user}@{host}" if user else host
    if IS_WIN:
        subprocess.Popen(["cmd", "/c", "start", "SSH", "ssh", target])
    else:
        # gnome-terminal / kitty / alacritty take the command after "--" or directly; the rest use -e.
        terms = {"x-terminal-emulator": ["-e"], "gnome-terminal": ["--"], "konsole": ["-e"], "xfce4-terminal": ["-x"],
                 "kitty": [], "alacritty": ["-e"], "xterm": ["-e"]}
        term = next((t for t in terms if shutil.which(t)), None)
        if not term:
            raise AgentError(400, f"no terminal found — run: ssh {target}")
        subprocess.Popen([term, *terms[term], "ssh", target])


def wake(sid: str) -> str:
    s = server(sid)
    mac = bytes(int(x, 16) for x in s.get("mac", "").replace("-", ":").split(":") if x)
    if len(mac) != 6:
        return "No network address saved for this PC (pair it once while it's on)."
    pkt = b"\xff" * 6 + mac * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
        u.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for dest in {s.get("bc") or "255.255.255.255", "255.255.255.255"}:
            for port in (9, 7):
                u.sendto(pkt, (dest, port))
    return "Wake-up sent"


def moonlight() -> str:
    cands = [r"C:\Program Files\Moonlight Game Streaming\Moonlight.exe"] if IS_WIN else ["moonlight", "moonlight-qt"]
    for c in cands:
        exe = c if Path(c).exists() else shutil.which(c)
        if exe:
            subprocess.Popen([exe])
            return "Moonlight opened"
    webbrowser.open("https://moonlight-stream.org/")
    return "Moonlight isn't installed — opened its download page"

def remote_info(sid: str) -> dict[str, Any]:
    """What the server offers (RustDesk id, RDP) and which viewers this PC has."""
    info = jcall(sid, "GET", "/v1/remote/info") or {}
    info["have"] = {"rustdesk": bool(_rustdesk_exe()), "rdp": bool(_rdp_client())}
    return info


def _rustdesk_exe() -> str | None:
    if IS_WIN:
        p = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "RustDesk" / "rustdesk.exe"
        return str(p) if p.exists() else shutil.which("rustdesk")
    return shutil.which("rustdesk")


def _rdp_client() -> list[str] | None:
    if IS_WIN:
        return ["mstsc"]
    for c in (["xfreerdp3"], ["xfreerdp"], ["remmina", "-c"]):
        if shutil.which(c[0]):
            return c
    return None


def remote_open(sid: str, how: str) -> str:
    """Show the server's screen here: RustDesk (by its id, works through the internet) or RDP (home LAN)."""
    s = server(sid)
    host = urllib.parse.urlparse(s.get("lan", "")).hostname or ""
    if how == "rustdesk":
        rid = (jcall(sid, "GET", "/v1/remote/info") or {}).get("rustdesk_id", "")
        exe = _rustdesk_exe()
        if not rid:
            return "RustDesk isn't running on the server (install it there, or use RDP / Moonlight)."
        if not exe:
            webbrowser.open("https://rustdesk.com/")
            return "RustDesk isn't installed on this PC — opened its download page"
        subprocess.Popen([exe, "--connect", rid])
        return f"Opening RustDesk to {rid}"
    if how == "rdp":
        cmd = _rdp_client()
        if not cmd or not host:
            return "No RDP viewer here (Linux: install freerdp or remmina)" if host else "No home address saved for this server"
        if cmd[0] == "mstsc":
            subprocess.Popen(["mstsc", f"/v:{host}"])
        elif cmd[0].startswith("xfreerdp"):
            subprocess.Popen([cmd[0], f"/v:{host}", "/dynamic-resolution"])
        else:
            subprocess.Popen(cmd + [f"rdp://{host}"])
        return f"Opening remote desktop to {host}"
    return "unknown remote desktop type"

# --------------------------------------------------------------------------- self-update from the server

UPDATE: dict[str, Any] = {}


def _local_hash(rel: str) -> str:
    try:
        return hashlib.sha256((HERE / rel).read_bytes()).hexdigest()
    except OSError:
        return ""


def self_update(sid: str, apply: bool) -> dict[str, Any]:
    """Compare this app's files with the newest copy on the server; with `apply`, fetch the changed
    ones (hash-checked) and replace them. Takes effect on the next start (or "Restart now")."""
    try:
        files = (jcall(sid, "GET", "/v1/app/desktop") or {}).get("files", {})
        changed = [rel for rel, meta in files.items() if _local_hash(rel) != meta.get("sha256")]
        UPDATE.update(state="current" if not changed else "available", files=len(changed))
        if not changed or not apply:
            return dict(UPDATE)
        root = HERE.resolve()
        staged: list[tuple[Path, Path]] = []
        for rel in changed:
            dst = (HERE / rel).resolve()
            if root not in dst.parents:
                raise AgentError(400, f"refusing to write outside the app: {rel}")
            data = base64.b64decode((jcall(sid, "GET", "/v1/app/desktop/file?name=" + urllib.parse.quote(rel)) or {})["data"])
            if hashlib.sha256(data).hexdigest() != files[rel]["sha256"]:
                raise AgentError(502, f"{rel} arrived damaged — not updated")
            tmp = dst.with_name(dst.name + ".new")
            tmp.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(data)
            if dst.exists():
                shutil.copymode(dst, tmp)      # run.sh stays startable
            staged.append((tmp, dst))
        for tmp, dst in staged:                # all downloaded and checked: now swap them in
            os.replace(tmp, dst)
        UPDATE.update(state="applied", files=len(staged))
    except Exception as e:  # noqa: BLE001
        UPDATE.update(state="failed", error=str(getattr(e, "detail", e)))
    return dict(UPDATE)


def restart() -> None:
    """Start a fresh copy of the app (it opens its own window) and end this one."""
    subprocess.Popen([sys.executable, str(HERE / "homelab_desktop.py"), *sys.argv[1:]],
                     cwd=str(HERE), start_new_session=not IS_WIN)
    threading.Timer(0.5, lambda: os._exit(0)).start()

# --------------------------------------------------------------------------- passwords (2026-12-19: vault_desktop.py)
VAULTS: dict[str, vault_desktop.Vault] = {}


def vault(sid: str) -> vault_desktop.Vault:
    if sid not in VAULTS:
        server(sid)
        VAULTS[sid] = vault_desktop.Vault(lambda m, p, b=None: jcall(sid, m, p, b))
    return VAULTS[sid]


def _keep_addons(keys: list[str]) -> None:
    with LOCK:
        CFG["addons"] = keys
        save_conf(CFG)


class _Open:
    """The add-on uses the vault of the server that was unlocked last."""

    def __getattr__(self, n: str) -> Any:  # noqa: ANN401
        v = next((v for v in VAULTS.values() if not v.locked()), None)
        if v is None:
            raise vault_desktop.Locked
        return getattr(v, n)


ADDON = vault_desktop.Addon(_Open(), CFG.setdefault("addons", []), _keep_addons)      # type: ignore[arg-type]


def vault_api(what: str, sid: str, b: dict[str, Any]) -> Any:  # noqa: ANN401
    v = vault(sid)
    try:
        if what == "unlock":
            return {"count": v.unlock(str(b.get("pass", "")))}
        if what == "lock":
            v.lock()
            return {"locked": True}
        if what == "list":
            return {"locked": True, "addons": len(ADDON.keys)} if v.locked() else {"rows": [vault_desktop.listed(e) for e in v.rows()], "addons": len(ADDON.keys)}
        if what == "get":
            e = v.get(b["id"])
            return {**e, "now": vault_desktop.code(e), "left": int(e.get("totpPeriod") or 30) - int(time.time()) % int(e.get("totpPeriod") or 30)}
        if what == "save":
            return {"id": v.save(b.get("entry") or {})}
        if what == "remove":
            v.remove(b["id"])
            return {"ok": True}
        if what == "make":
            return {"password": vault_desktop.make_password()}
        if what == "connect":
            return {"code": ADDON.new_code(), "folder": str(HERE / "browser-addon")}
        if what == "disconnect":
            ADDON.keys.clear()
            _keep_addons([])
            return {"ok": True}
    except vault_desktop.Locked:
        return {"locked": True}
    except ValueError as e:
        raise AgentError(400, str(e)) from None
    raise AgentError(404, "unknown")


# --------------------------------------------------------------------------- local web server


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a: Any) -> None:  # quiet
        pass

    def _send(self, code: int, ctype: str, data: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj: Any, code: int = 200) -> None:
        self._send(code, "application/json", json.dumps(obj).encode())

    def _ok(self) -> bool:
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        given = (q.get("k", [""])[0], self.headers.get("X-Key", ""))
        if any(hmac.compare_digest(k.encode(), KEY.encode()) for k in given):
            return True
        self._send(403, "text/plain", b"forbidden")
        return False

    def do_GET(self) -> None:  # noqa: N802
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if u.path in ("/", "/index.html"):
            if not self._ok():
                return
            return self._send(200, "text/html; charset=utf-8", PAGE.replace("__KEY__", KEY).encode())
        if u.path.startswith("/static/"):
            f = (HERE / "static" / Path(u.path).name)
            if f.is_file():
                ct = "text/css" if f.suffix == ".css" else "application/javascript" if f.suffix == ".js" else "image/png"
                return self._send(200, ct, f.read_bytes())
            return self._send(404, "text/plain", b"")
        if not self._ok():
            return
        try:
            if u.path == "/api/raw":     # thumbnails / downloads, streamed through
                sid = q["srv"]
                st, ct, out = call(sid, "GET", q["p"], b"", session_for(sid), 120)
                if st >= 400:
                    return self._send(st, "text/plain", out)
                if q.get("dl"):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    # headers carry Latin-1 only: the real name goes in percent form
                    self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(q.get("name", "file"), safe=""))
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                    return
                return self._send(200, ct, out)
            if u.path == "/api/state":
                return self._json({"servers": [public(s) for s in CFG["servers"]],
                                   "sessions": {k: {"name": v["name"], "perms": v["perms"]} for k, v in SESSIONS.items()},
                                   "folders": [f | {"busy": FOLDER_STATUS.get(id(f), "")} for f in CFG["folders"]],
                                   "main": CFG.get("main", ""), "auto_update": CFG.get("auto_update", True),
                                   "autostart": autostart_on(),
                                   "update": UPDATE,
                                   "host": platform.node(), "os": platform.system()})
            if u.path == "/api/scan":
                return self._json({"found": scan_lan()})
            self._send(404, "text/plain", b"")
        except AgentError as e:
            self._json({"error": e.detail}, e.code if 400 <= e.code < 600 else 500)
        except Exception as e:  # noqa: BLE001
            self._json({"error": str(e)}, 500)

    def _upload(self, q: dict[str, str], size: int) -> None:
        """The body goes to a temporary file first (videos are bigger than the memory), one file per upload."""
        sid = q["srv"]
        CONF_DIR.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="upload-", suffix=".tmp", dir=CONF_DIR)
        tmp = Path(name)
        try:
            with os.fdopen(fd, "wb") as f:      # read all of it even when it is refused, or the page sees a cut line, not the reason
                left = size
                while left > 0:
                    piece = self.rfile.read(min(CHUNK, left))
                    if not piece:
                        raise AgentError(400, "the upload stopped halfway")
                    f.write(piece)
                    left -= len(piece)
            key = session_for(sid)
            if not key:
                raise AgentError(401, "Sign in to a profile first")
            upload_file(sid, key, tmp, q["path"], size, time.time())
        finally:
            tmp.unlink(missing_ok=True)

    def do_POST(self) -> None:  # noqa: N802
        if self.path.startswith("/addon/"):          # the browser add-on has its own key and its own narrow answers
            raw = self.rfile.read(min(20_000, int(self.headers.get("Content-Length", 0) or 0)))
            try:
                b = json.loads(raw or b"{}")
                st, out = ADDON.handle(self.path[7:], b if isinstance(b, dict) else {}, self.headers.get("Origin", ""), self.headers.get("Host", ""), self.headers.get("X-Addon", ""))
            except Exception as e:  # noqa: BLE001
                st, out = 500, {"error": type(e).__name__}
            return self._json(out, st)
        if not self._ok():
            return
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        size = int(self.headers.get("Content-Length", 0) or 0)
        try:
            if u.path == "/api/upload":         # raw file body → resumable chunks into the cloud
                self._upload(q, size)
                return self._json({"ok": True})
            b = json.loads(self.rfile.read(size) or b"{}")
            sid = b.get("srv", "")
            if u.path == "/api/x":              # generic sealed call: {srv, m, p, b, auth}
                sess = session_for(sid) if b.get("auth") else None
                return self._json(jcall(sid, b.get("m", "GET"), b["p"], b.get("b"), sess, float(b.get("t", 30))))
            if u.path == "/api/pair":
                base = b["base"].strip()
                if not base.startswith("http"):
                    base = "http://" + base
                if ":" not in base.split("//", 1)[1]:
                    base += ":8791"
                if b.get("token"):
                    h = hello(base, 3) or {}
                    s = add_server(base, b["token"].strip(), h.get("name", ""))
                    try:
                        _refresh_tunnel(s["id"])
                    except Exception:  # noqa: BLE001
                        pass
                    return self._json(s)
                return self._json(pair_words(base, b["words"]))
            if u.path.startswith("/api/vault/"):
                return self._json(vault_api(u.path[11:], sid, b))
            if u.path == "/api/main":
                with LOCK:
                    CFG["main"] = sid
                    save_conf(CFG)
                return self._json({"ok": True})
            if u.path == "/api/settings":
                with LOCK:
                    if "auto_update" in b:
                        CFG["auto_update"] = bool(b["auto_update"])
                    if "autostart" in b:
                        set_autostart(bool(b["autostart"]))
                    save_conf(CFG)
                return self._json({"ok": True})
            if u.path == "/api/remote/info":
                return self._json(remote_info(sid))
            if u.path == "/api/remote":
                return self._json({"msg": remote_open(sid, str(b.get("how", "")))})
            if u.path == "/api/update":
                return self._json(self_update(sid, bool(b.get("apply"))))
            if u.path == "/api/restart":
                restart()
                return self._json({"ok": True})
            if u.path == "/api/forget":
                with LOCK:
                    CFG["servers"] = [s for s in CFG["servers"] if s["id"] != sid]
                    save_conf(CFG)
                SESSIONS.pop(sid, None)
                VAULTS.pop(sid, None)
                return self._json({"ok": True})
            if u.path == "/api/login":
                return self._json(profile_login(sid, b["name"], b["password"]))
            if u.path == "/api/logout":
                SESSIONS.pop(sid, None)
                return self._json({"ok": True})
            if u.path == "/api/sync/bind":
                if sid not in SESSIONS:
                    raise AgentError(401, "Sign in to a profile first")
                r = jcall(sid, "POST", "/v1/sync/bind", {"device": platform.node()}, SESSIONS[sid]["session"])
                with LOCK:
                    server(sid)["sync_key"] = r["key"]
                    save_conf(CFG)
                return self._json({"ok": True, "profile": r.get("profile")})
            if u.path == "/api/folders/add":
                with LOCK:
                    CFG["folders"].append({"server": sid, "local": b["local"], "remote": b.get("remote") or
                                           f"PC/{platform.node()}/{Path(b['local']).name}", "every_min": int(b.get("every", 60)),
                                           "last": 0, "result": ""})
                    save_conf(CFG)
                return self._json({"ok": True})
            if u.path == "/api/folders/remove":
                with LOCK:
                    CFG["folders"].pop(int(b["i"]))
                    save_conf(CFG)
                return self._json({"ok": True})
            if u.path == "/api/folders/run":
                threading.Thread(target=start_folder, args=(CFG["folders"][int(b["i"])],), daemon=True).start()
                return self._json({"ok": True})
            if u.path == "/api/ssh/setup":
                return self._json(ssh_setup(sid))
            if u.path == "/api/ssh/open":
                ssh_open(sid, b.get("user", ""))
                return self._json({"ok": True})
            if u.path == "/api/wake":
                return self._json({"msg": wake(sid)})
            if u.path == "/api/moonlight":
                return self._json({"msg": moonlight()})
            if u.path == "/api/open":
                # web pages only: never hand file:, ms-settings: or other local schemes to the OS
                if urllib.parse.urlparse(str(b.get("url", ""))).scheme not in ("http", "https"):
                    return self._json({"error": "only web addresses can be opened"}, 400)
                webbrowser.open(b["url"])
                return self._json({"ok": True})
            self._send(404, "text/plain", b"")
        except AgentError as e:
            self._json({"error": e.detail}, e.code if 400 <= e.code < 600 else 500)
        except Exception as e:  # noqa: BLE001
            self._json({"error": f"{type(e).__name__}: {e}"}, 500)


def _autostart_file() -> Path | None:
    """Where "start with this computer" puts its launcher: the user's Startup folder (Windows) or
    ~/.config/autostart (Linux desktops)."""
    if IS_WIN:
        appdata = os.environ.get("APPDATA")
        return Path(appdata, r"Microsoft\Windows\Start Menu\Programs\Startup", "Homelab Desktop.cmd") if appdata else None
    if platform.system() == "Linux":
        return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config", "autostart", "homelab-desktop.desktop")
    return None


def autostart_on() -> bool:
    f = _autostart_file()
    return bool(f and f.exists())


def set_autostart(on: bool) -> None:
    f = _autostart_file()
    if f is None:
        raise ValueError("starting with the computer is only set up on Windows and Linux")
    if not on:
        f.unlink(missing_ok=True)
        return
    f.parent.mkdir(parents=True, exist_ok=True)
    if IS_WIN:
        f.write_text(f'@echo off\r\nstart "Homelab Desktop" /min cmd /c "{HERE / "run.bat"}"\r\n', encoding="utf-8")
    else:
        f.write_text("[Desktop Entry]\nType=Application\nName=Homelab Desktop\n"
                     f"Exec=bash \"{HERE / 'run.sh'}\"\nX-GNOME-Autostart-enabled=true\nTerminal=false\n", encoding="utf-8")


def open_window(url: str) -> None:
    """A clean app window (Edge/Chrome --app) when we can find one, else the default browser."""
    cands = []
    if IS_WIN:
        pf = [os.environ.get(k, "") for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
        cands = [str(Path(p) / s) for p in pf if p for s in (r"Microsoft\Edge\Application\msedge.exe",
                                                               r"Google\Chrome\Application\chrome.exe")]
    else:
        cands = [shutil.which(c) or "" for c in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                                                  "microsoft-edge", "microsoft-edge-stable", "brave-browser")]
    for c in cands:
        if c and Path(c).exists():
            subprocess.Popen([c, f"--app={url}", "--window-size=1200,820"])
            return
    webbrowser.open(url)


def main() -> None:
    port = int(os.environ.get("HOMELAB_DESKTOP_PORT", "0"))
    httpd = None
    for p in ([port] if port else [*vault_desktop.PORTS, 0]):     # the browser add-on looks on the fixed ones
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", p), Handler)
            break
        except OSError:
            continue
    if httpd is None:
        raise SystemExit(f"port {port} is taken")
    url = f"http://127.0.0.1:{httpd.server_address[1]}/?k={KEY}"
    threading.Thread(target=folder_loop, daemon=True).start()
    print(f"Homelab Desktop: {url}\n(Close this window to quit.)", flush=True)
    if "--no-window" not in sys.argv:
        open_window(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


PAGE = (HERE / "page.html").read_text(encoding="utf-8") if (HERE / "page.html").exists() else "page.html missing"

if __name__ == "__main__":
    main()
