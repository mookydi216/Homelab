#!/usr/bin/env python3
"""Homelab retro-sync client: runs on the handheld itself (R36H/dArkOS, Retroid/Armada, Steam Deck,
or any Linux-based handheld with python3 + the `cryptography` package). One file, stdlib + one pip
dependency, so it is easy to drop onto an SD card.

Talks to the Homelab agent's encrypted "/x" channel - the exact same AES-256-GCM envelope the pen
and desktop app use (see Homelab-github/agent/secure.py and pen/channel.py) - so nothing here is a
new protocol, just a new device kind ("retro") speaking the existing one.

Usage:
  retro-sync-client.py pair   --lan http://192.168.1.50:8791 --words "apple anchor arrow autumn badge"
  retro-sync-client.py config [--rom-root P] [--save-root P] [--save-glob G [G ...]] [--platform darkos|armada]
                                # set (or, with no flags, print) where ROMs/saves actually live on this
                                # device - dArkOS and EmuDeck/Armada name and place them differently; run once
                                # (install.sh does this for you), not needed every time
  retro-sync-client.py sync                    # pull app/script/config/BIOS updates + sync saves/favorites, fix clock
  retro-sync-client.py roms                    # list the ROM library
  retro-sync-client.py install SYSTEM NAME     # download a rom into the configured rom-root (default ./roms/SYSTEM/NAME)
                                                #   LAN/Tailscale only; resumes a partial download
  retro-sync-client.py upload-roms [--rom-root P] [--exclude SYS ...] [--system SYS]
                                                # push this handheld's own ROM dumps up to the Homelab -
                                                #   LAN/Tailscale only, skips files the server already has
  retro-sync-client.py remove SYSTEM NAME      # delete a locally-installed rom (library keeps the master copy)
  retro-sync-client.py saves-history SLOT      # list earlier kept versions of a save slot
  retro-sync-client.py saves-restore SLOT N    # write an earlier version back to disk (sync it afterward to share it)
  retro-sync-client.py continue                # what's worth picking up right now (the last save synced, by whom, when)
  retro-sync-client.py streaming               # where to point Moonshine/Moonlight for PC streaming
  retro-sync-client.py menu                    # simple on-device text menu (for an EmulationStation "port")
  retro-sync-client.py profile [NAME]          # set/show the default save profile (more than one person sharing this handheld)
  retro-sync-client.py should-sync             # exit 0/1: is this hour worth waking wifi for? (learns your play hours over time)

Config and state live next to this script, in retro-sync-state.json (device id, device key, server
URLs, last-synced save versions, last-known-good clock). Nothing here needs root.
"""
from __future__ import annotations

import argparse
import base64
import fnmatch
import concurrent.futures
import gzip
import hashlib
import hmac
import http.client
import ipaddress
import io
import json
import os
import pwd
import re
import shutil
import tempfile
import subprocess
import tarfile
import sys
import shlex
import signal
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:
    sys.exit("Needs the 'cryptography' package: python3 -m pip install cryptography")

HERE = Path(__file__).resolve().parent
STATE_PATH = HERE / "retro-sync-state.json"
ROMS_DIR = HERE / "roms"
SAVES_GLOB_DEFAULT = ["saves/*.srm", "saves/*.sav", "states/*.state", "states/*/*.state"]
VERSION = 1
PAIR_ITERATIONS = 200_000
# Python's default urllib User-Agent ("Python-urllib/3.x") gets a flat 403 from Cloudflare's bot-fight
# mode / WAF on some custom domains (error code 1010) before the request ever reaches the Homelab
# agent - a browser-shaped one sails through the same rule, so every request sends one.
USER_AGENT = "HomelabRetroSync/1.0"
CLOCK_YEAR_FLOOR = 2026  # if the device thinks it's before this, its clock is definitely wrong (no RTC)


def hkdf_sha256(ikm: bytes, salt: bytes, info: bytes) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()


class Channel:
    def __init__(self, token: str) -> None:
        self.key = hkdf_sha256(token.encode(), b"claude-watch/v1", b"aes-256-gcm")
        self.aead = AESGCM(self.key)

    def seal_request(self, method: str, path: str, body: bytes = b"", device: dict | None = None) -> tuple[bytes, bytes]:
        header: dict[str, Any] = {"m": method, "p": path, "t": int(time.time() * 1000)}
        if device:
            header.update(device)
        data = json.dumps(header).encode() + b"\n" + body
        plain = (b"\x01" + gzip.compress(data, 6)) if len(data) > 300 else (b"\x00" + data)
        nonce = os.urandom(12)
        return nonce, bytes([VERSION]) + nonce + self.aead.encrypt(nonce, plain, b"req")

    def open_response(self, request_nonce: bytes, blob: bytes) -> tuple[int, str, bytes]:
        if len(blob) < 1 + 12 + 16 or blob[0] != VERSION:
            raise ValueError("bad envelope")
        nonce = blob[1:13]
        plain = self.aead.decrypt(nonce, blob[13:], b"resp" + request_nonce)
        data = gzip.decompress(plain[1:]) if plain[0] == 1 else plain[1:]
        line, _, body = data.partition(b"\n")
        head = json.loads(line)
        return int(head.get("s", 500)), str(head.get("ct", "application/json")), body


class AgentError(Exception):
    def __init__(self, code: int, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code


class State:
    def __init__(self) -> None:
        self.data: dict[str, Any] = json.loads(STATE_PATH.read_text()) if STATE_PATH.exists() else {}
        self.data.setdefault("device_id", "retro-" + os.urandom(6).hex())
        self.data.setdefault("device_name", os.uname().nodename if hasattr(os, "uname") else "handheld")
        self.data.setdefault("servers", [])       # tried in order: LAN first, then tunnel
        self.data.setdefault("tunnel_url", "")    # which entry in `servers` is the free tunnel - never used for ROMs
        self.data.setdefault("token", "")
        self.data.setdefault("save_versions", {})  # slot -> last version this device has
        self.data.setdefault("pushed_hashes", {})  # file -> sha256 last installed
        self.data.setdefault("bios_hashes", {})  # file -> sha256 last installed
        self.data.setdefault("last_good_time", 0)
        self.data.setdefault("profile", "")  # multi-save profiles (A): "" = shared, a name = that person's own saves
        self.data.setdefault("active_hours", {})  # smart sync scheduling (O): hour (0-23, local time) -> times a real save was pushed
        self.data.setdefault("last_sync_check", 0)  # last time should-sync ran, so a quiet hour still eventually gets checked
        self.data.setdefault("platform", "")  # "darkos" or "armada" - set once by install.sh, informational only
        self.data.setdefault("rom_root", "")  # where `install`/`remove`/`roms` actually read/write ROMs (dArkOS: beside
        # the emulator's own roms2/<system>/; EmuDeck/Armada: wherever its own library points) - "" = ./roms (this folder)
        self.data.setdefault("save_root", "")  # base dir _sync_saves globs against - "" = this folder (old default)
        self.data.setdefault("save_glob", [])  # patterns relative to save_root - [] = SAVES_GLOB_DEFAULT
        # PC-game saves shared with the Homelab (and from there with Steam on the server/PC), e.g.
        # {"stardewvalley": "/roms/ports/stardewvalley/savedata/Saves"} -> slots "games/stardewvalley/<save>/<file>"
        self.data.setdefault("game_saves", {})
        self._base: dict[str, Any] = json.loads(json.dumps(self.data))   # what this process started from (see save)

    def save(self) -> None:
        """Write only what THIS process changed since it loaded the file, on top of what is on disk now.

        2026-12-18 (owner: "the A B button sometimes goes back to the wrong way"): the app, the watcher and the sync
        timer each hold the whole file for minutes; writing it back whole undid settings changed meanwhile."""
        lock = None
        try:
            import fcntl
            lock = open(STATE_PATH.with_suffix(".lock"), "w")
            fcntl.flock(lock, fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass   # no lock here: the merge below still protects the other settings
        try:
            try:
                disk = json.loads(STATE_PATH.read_text()) if STATE_PATH.exists() else {}
            except (OSError, ValueError):
                disk = None
            mine = json.loads(json.dumps(self.data))
            out = _merge_state(self._base, mine, disk) if isinstance(disk, dict) else mine
            tmp = STATE_PATH.with_suffix(f".{os.getpid()}.tmp")   # its own name: two writers never share one
            with open(tmp, "w") as fh:
                fh.write(json.dumps(out, indent=1))
                fh.flush()
                os.fsync(fh.fileno())        # survives switching the handheld off right after
            os.replace(tmp, STATE_PATH)
            _refresh_state(self.data, out)   # also pick up what the others changed
            self._base = json.loads(json.dumps(out))
        finally:
            if lock is not None:
                lock.close()


_GONE = object()


def _merge_state(base: dict[str, Any], mine: dict[str, Any], disk: dict[str, Any]) -> dict[str, Any]:
    """Three-way merge: a key this process changed (or removed) wins, every other key stays as it is on disk."""
    out = dict(disk)
    for k in {**base, **mine}:
        b, m = base.get(k, _GONE), mine.get(k, _GONE)
        if m is _GONE:
            out.pop(k, None)
        elif b is _GONE or b != m:
            d = disk.get(k)
            out[k] = _merge_state(b if isinstance(b, dict) else {}, m, d) if isinstance(m, dict) and isinstance(d, dict) else m
        elif k not in disk and k not in _STATE_REMOVABLE:
            out[k] = m                       # a default (e.g. the device id) nobody has written yet
    return out


_STATE_REMOVABLE = ("bt_cache",)   # keys a process deletes on purpose: an unchanged old copy must not bring them back


def _refresh_state(live: dict[str, Any], new: dict[str, Any]) -> None:
    """Update in place, so code holding a nested dict (save_versions, ...) keeps working on the live one."""
    for k in [k for k in live if k not in new]:
        del live[k]
    for k, v in new.items():
        if isinstance(v, dict) and isinstance(live.get(k), dict):
            _refresh_state(live[k], v)
        elif live.get(k, _GONE) != v:
            live[k] = v


def rom_root(state: State) -> Path:
    """Where ROMs actually live on this device - set once by `config`/install.sh (dArkOS keeps them
    at e.g. /roms2/<system>/, EmuDeck/Armada under ~/Emulation/roms/<system>/); "./roms" if never set."""
    return Path(state.data["rom_root"]) if state.data.get("rom_root") else ROMS_DIR


def call(state: State, base: str, method: str, path: str, body: bytes = b"", as_device: bool = True) -> Any:
    ch = Channel(state.data["token"])
    device = {"d": state.data["device_id"], "n": state.data["device_name"], "k": "retro"} if as_device else None
    nonce, envelope = ch.seal_request(method, path, body, device)
    req = urllib.request.Request(base.rstrip("/") + "/x", data=envelope, method="POST",
                                 headers={"Content-Type": "application/octet-stream", "User-Agent": USER_AGENT})
    # 2026-12-17: the R36H's Wi-Fi does ~100 KB/s at weak signal - a 2 MB save state needs more than a flat 20 s
    with urllib.request.urlopen(req, timeout=20 + len(envelope) / 20_000) as resp:
        blob = resp.read()
    status, ctype, data = ch.open_response(nonce, blob)
    if status >= 400:
        detail = ""
        try:
            detail = json.loads(data).get("detail", "")
        except Exception:  # noqa: BLE001
            pass
        raise AgentError(status, detail or f"HTTP {status}")
    if ctype.startswith("application/json"):
        return json.loads(data)
    return data


def _learn_lan(state: State, base: str) -> bool:
    """Ask a working server for its CURRENT home-network address (GET /v1/net) and put it first in the list, so a
    server that moved (new PC, new IP) is found again without re-pairing. True = the list changed."""
    try:
        net = call(state, base, "GET", "/v1/net")
    except Exception:  # noqa: BLE001 - older servers have no /v1/net
        return False
    urls = [(net.get("lan") or {}).get("url", ""), (net.get("tailscale") or {}).get("url", "")]
    urls = [u.rstrip("/") for u in urls if u]
    state.data["learned_urls"] = urls  # what the server says it is now (see first_working_server)
    old = list(state.data["servers"])
    for u in reversed(urls):
        if u in state.data["servers"]:
            state.data["servers"].remove(u)
        state.data["servers"].insert(0, u)
    # a home address that is not the server's current one and does not answer is stale (the server moved): drop it,
    # so it never costs a timeout again. Public addresses (the tunnel) stay.
    for u in list(state.data["servers"]):
        if u in urls or not _is_private_server(u):
            continue
        try:
            call(state, u, "GET", "/v1/retro/time")
        except Exception:  # noqa: BLE001
            state.data["servers"].remove(u)
    if state.data["servers"] != old:
        state.save()
        print(f"servers: now {', '.join(state.data['servers'])}")
        return True
    return False


FORCE_REFRESH = False  # `--refresh`: re-learn the server's addresses on this run


def _by_answer(servers: list[str]) -> list[str]:
    """The same servers, those at home that do not even accept a connection last. Away from home every one of them used to
    cost its full timeout, 40 seconds together, before the way through the internet was tried."""
    def answers(url: str) -> bool:
        try:
            u = urllib.parse.urlparse(url)
            with socket.create_connection((u.hostname or "", u.port or (443 if u.scheme == "https" else 80)), timeout=4):
                return True
        except (OSError, ValueError):
            return False
    home = [u for u in servers if _is_private_server(u)]
    if not home or len(servers) == 1:
        return list(servers)
    with concurrent.futures.ThreadPoolExecutor(len(home)) as pool:
        silent = {u for u, ok in zip(home, pool.map(answers, home)) if not ok}
    return [u for u in servers if u not in silent] + [u for u in servers if u in silent]


def first_working_server(state: State) -> str:
    failed_private = False
    for base in _by_answer(state.data["servers"]):
        try:
            call(state, base, "GET", "/v1/retro/time")
            stale = time.time() - float(state.data.get("last_learn", 0)) > 6 * 3600
            learned = state.data.get("learned_urls")
            unknown = learned is None or any(
                _is_private_server(u) and u not in learned for u in state.data["servers"])
            if (FORCE_REFRESH or failed_private or unknown or stale or base == state.data.get("tunnel_url")
                    or not _is_private_server(base)):
                # through the tunnel (home address may have changed), every 6 h, when a home address just failed
                # or one the server never advertised is listed: refresh the address list (adds the server's
                # Tailscale address, drops dead old home addresses)
                state.data["last_learn"] = time.time()
                _learn_lan(state, base)
                state.save()
            return base
        except Exception:  # noqa: BLE001
            failed_private = failed_private or _is_private_server(base)
            continue
    raise AgentError(0, "no configured server answered (wifi down, or servers list is empty/stale)")


def _is_private_server(url: str) -> bool:
    """True only for the home LAN or Tailscale - never a public tunnel address, whatever the pairing
    reply happened to say `tunnel_url` was (that field can be blank right after the agent restarts -
    a real race seen once already - so it is never trusted alone; this checks the address itself).
    Tailscale's own range (100.64.0.0/10, CGNAT) and its MagicDNS hostnames (*.ts.net) count as
    private: they never cross the public tunnel either."""
    try:
        host = urllib.parse.urlparse(url).hostname or ""
    except ValueError:
        return False
    if not host:
        return False
    if host == "localhost" or host.endswith(".local") or host.endswith(".ts.net"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False  # a public hostname (e.g. home.example.com) - never private
    return ip.is_loopback or ip.is_private or ip in ipaddress.ip_network("100.64.0.0/10")


def first_private_server(state: State) -> str:
    """Like `first_working_server`, but never the free tunnel: games only move over the home Wi-Fi
    or Tailscale (the server also refuses ROM upload/download over the tunnel outright - see
    secure.py `_call_app` - this is belt and suspenders, not the only check). Used by
    `install`/`upload-roms` so a client can't bypass that rule just by being away from home with a
    tunnel entry still in its servers list."""
    tunnel = state.data.get("tunnel_url", "")
    for base in state.data["servers"]:
        if base == tunnel or not _is_private_server(base):
            continue
        try:
            call(state, base, "GET", "/v1/retro/time")
            return base
        except Exception:  # noqa: BLE001
            continue
    # none of the home addresses answered: maybe the server moved - ask it (through any server) and try once more
    for base in list(state.data["servers"]):
        try:
            call(state, base, "GET", "/v1/retro/time")
        except Exception:  # noqa: BLE001
            continue
        if _learn_lan(state, base):
            return first_private_server(state)
        break
    sys.exit("Games only transfer on your home network")


# ----------------------------------------------------------------------------- clock (no RTC)


def fix_clock_offline(state: State) -> None:
    """No network needed: if the clock looks impossible (before CLOCK_YEAR_FLOOR - a fresh boot
    with no RTC), jump to the last known-good time saved on a previous sync. Good enough for the
    should-sync hour check (O); fix_clock() below still corrects it exactly once there's network."""
    now = time.time()
    if now < (CLOCK_YEAR_FLOOR - 1970) * 365.25 * 86400 and state.data["last_good_time"] > now:
        _set_system_clock(state.data["last_good_time"])


def fix_clock(state: State, base: str) -> None:
    """R36H-class boards have no battery-backed RTC: time resets to the firmware build date (or
    1970) on every power cycle. Two layers: (1) if the current clock looks impossible, jump to the
    last known-good time we saved on a previous sync, so it's at least not wildly wrong before we
    even have network; (2) once connected, set it exactly from the server's clock."""
    fix_clock_offline(state)
    try:
        epoch_ms = call(state, base, "GET", "/v1/retro/time")["epoch_ms"]
        _set_system_clock(epoch_ms / 1000)
        state.data["last_good_time"] = int(epoch_ms / 1000)
    except Exception as e:  # noqa: BLE001
        print(f"  clock: could not reach server to correct time ({e})")


def _set_system_clock(epoch_seconds: float) -> None:
    try:
        r = subprocess.run(["date", "-s", f"@{int(epoch_seconds)}"], check=False, capture_output=True)
        if r.returncode != 0 and os.geteuid() != 0:
            # 2026-12-17: as user `ark` this never worked (no RTC fix at all); install.sh adds a sudoers rule for it
            subprocess.run(["sudo", "-n", "/usr/local/bin/homelab-setclock", str(int(epoch_seconds))], check=False,
                           capture_output=True)
    except OSError:
        pass


# ----------------------------------------------------------------------------- pairing


def cmd_pair(args: argparse.Namespace) -> None:
    state = State()
    hello_req = urllib.request.Request(args.lan.rstrip("/") + "/lan/hello", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(hello_req, timeout=5) as resp:
        info = json.loads(resp.read())
    salt = base64.b64decode(info["salt"])
    iters = int(info.get("it", PAIR_ITERATIONS))
    normalized = "-".join(w for w in args.words.lower().split() if w)
    key = hashlib.pbkdf2_hmac("sha256", normalized.encode(), salt, iters, 32)
    proof = hmac.new(key, b"pair-request", hashlib.sha256).hexdigest()
    device_id = state.data["device_id"]
    body = json.dumps({"proof": proof, "device": {"k": "retro", "d": device_id, "n": state.data["device_name"]}}).encode()
    req = urllib.request.Request(args.lan.rstrip("/") + "/lan/pair", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            reply = json.loads(resp.read())
    except urllib.error.HTTPError:
        sys.exit("Pairing failed: those words were wrong or have expired. Run pairing on the server again.")
    box = base64.b64decode(reply["box"])
    secret = json.loads(AESGCM(key).decrypt(box[:12], box[12:], b"pair"))
    state.data["token"] = secret["token"]
    state.data["servers"] = _server_list(args.lan, secret.get("url", ""), secret.get("ts", ""))
    state.data["tunnel_url"] = (secret.get("url", "") or "").rstrip("/")
    state.save()
    print(f"Paired as device {device_id}. Servers: {state.data['servers']}")


def _server_list(*urls: str) -> list[str]:
    """Dedupe, in the order given (LAN first - cheapest/fastest when you're home); empty/blank
    entries (e.g. no Tailscale configured) are dropped."""
    out: list[str] = []
    for u in urls:
        u = (u or "").rstrip("/")
        if u and u not in out:
            out.append(u)
    return out


def cmd_pair_password(args: argparse.Namespace) -> None:
    """Pair using just this PC's address and its web password - no spoken pairing words, no
    physical access to the PC needed. Reuses the exact same challenge/proof/approval flow the
    browser sign-in uses (webui_server.py's /ui/challenge, /ui/device/pair, /ui/login/wait): if the
    agent has manager approval on, approve it on your phone/watch like any other sign-in."""
    state = State()
    server = args.server.rstrip("/")
    body = json.dumps({"account": args.user}).encode()
    req = urllib.request.Request(server + "/ui/challenge", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            ch = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        sys.exit(f"could not start pairing: HTTP {e.code} - check the server address")
    salt, iterations, label = bytes.fromhex(ch["salt"]), int(ch["it"]), str(ch["label"])
    challenge = bytes.fromhex(ch["challenge"])
    key = hashlib.pbkdf2_hmac("sha256", args.password.encode(), salt, iterations, 32)
    proof = hmac.new(key, label.encode() + challenge, hashlib.sha256).hexdigest()
    device_id = state.data["device_id"]
    body = json.dumps({"cid": ch["cid"], "proof": proof,
                       "device": {"k": "retro", "d": device_id, "n": state.data["device_name"]}}).encode()
    req = urllib.request.Request(server + "/ui/device/pair", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            reply = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read()).get("detail", "")
        except Exception:  # noqa: BLE001
            detail = ""
        sys.exit(f"pairing failed: {detail or f'HTTP {e.code}'}")
    if "pending" in reply:
        print(f"Approve this on your phone/watch (code {reply['code']})...")
        reply = _wait_for_approval(server, reply["pending"])
    if "token" not in reply:
        sys.exit("pairing failed: no token in the server's reply")
    state.data["token"] = reply["token"]
    state.data["servers"] = _server_list(server, reply.get("url", ""), reply.get("ts", ""))
    state.data["tunnel_url"] = (reply.get("url", "") or "").rstrip("/")
    state.save()
    print(f"Paired as device {device_id}. Servers: {state.data['servers']}")


def _wait_for_approval(server: str, rid: str) -> dict[str, Any]:
    while True:
        req = urllib.request.Request(server + "/ui/login/wait", data=json.dumps({"rid": rid}).encode(),
                                     method="POST", headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                reply = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read()).get("detail", "")
            except Exception:  # noqa: BLE001
                detail = ""
            sys.exit(f"pairing failed: {detail or f'HTTP {e.code}'}")
        if reply.get("waiting"):
            continue
        return reply


# ----------------------------------------------------------------------------- sync


def cmd_sync(args: argparse.Namespace) -> None:
    state = State()
    if not state.data["token"]:
        sys.exit("Not paired yet - run: retro-sync-client.py pair --lan http://<pc-ip>:8791 --words \"...\"")
    try:
        base = first_working_server(state)
    except AgentError as e:
        print(f"sync: {e}")
        return
    if state.data.get("sync_net") == "home" and not _is_private_server(base):   # sync choices: home network only
        print("sync: away from home - waiting for home Wi-Fi (Sync choices › Network)")
        return
    profile = args.profile if args.profile is not None else state.data.get("profile", "")
    save_root = Path(args.save_root or state.data.get("save_root") or HERE)
    save_glob = args.save_glob or state.data.get("save_glob") or SAVES_GLOB_DEFAULT
    fix_clock(state, base)
    saves_only = getattr(args, "saves_only", False)
    steps = 3 if saves_only else 8
    _progress(0, steps, "steps", "app updates")
    if not saves_only:
        _sync_pushed(state, base)
        _progress(1, steps, "steps", "BIOS files")
        _sync_bios(state, base)
        _progress(2, steps, "steps", "saves")
    _sync_saves(state, base, save_root, save_glob, profile)
    _sync_saves(state, base, HERE, ["favorites.json"])  # favorites/playlists stay shared, not per-profile
    _progress(steps - 5 if not saves_only else 1, steps, "steps", "game saves")
    detect_game_saves(state)
    for game, folder in (state.data.get("game_saves") or {}).items():
        if Path(folder).is_dir():  # e.g. Stardew Valley: each save is a folder of files; Undertale: loose files
            _sync_saves(state, base, Path(folder), GAME_SAVE_GLOBS.get(game, ["*", "*/*", "*/*/*"]), f"games/{game}")
    state.data["last_sync"] = time.time()
    state.save()
    if not saves_only:
        _progress(4, steps, "steps", "downloads in line")
        _sync_queue(state)
        _progress(5, steps, "steps", "play time + screenshots")
        _report(state, base)
        try:
            _send_screenshots(state, base)
        except Exception:  # noqa: BLE001 - never fails a sync
            pass
        state.save()   # the play time / screenshots it just sent
        _progress(6, steps, "steps", "PortMaster ports")
        _auto_ports(state)
        if startup_fits():
            try:
                startup_sync(state, base)
            except Exception:  # noqa: BLE001 - an older server has none
                pass
        _progress(7, steps, "steps", "settings backup")
        if time.time() - float(state.data.get("last_backup", 0)) > 7 * 86400:  # weekly settings backup
            try:
                cmd_backup(args)
            except (Exception, SystemExit) as e:  # noqa: BLE001 - never fails a sync
                print(f"  backup: skipped ({e})")
    print("sync: done" + (f" (profile: {profile})" if profile else ""))


# This app's own files, when they show up pushed from the server, are installed for real (over the
# live copy right here), not just stashed in pushed/ - that's what makes "update over Wi-Fi" actually
# update the app instead of just downloading a copy nothing uses. Everything else pushed (remaps,
# RetroArch configs, other scripts) still only ever lands in pushed/, same as before.
SELF_UPDATE_FILES = {"retro-sync-client.py", "retro-gui.py", "retro-tui.py", "retro-sync.sh", "install.sh",
                     "homelab-retro.gptk",
                     "install-claude-code.sh"}


def update_check(state: State, base: str) -> list[str]:
    """Which of this app's own files have a newer copy on the Homelab (nothing is downloaded)."""
    manifest = call(state, base, "GET", "/v1/retro/pushed/manifest")["files"]
    had = state.data.get("pushed_hashes") or {}
    mine = {rel: _sha_file(HERE / rel) for rel in SELF_UPDATE_FILES}
    todo = sorted(rel for rel, meta in manifest.items() if rel in SELF_UPDATE_FILES
                  and meta.get("sha256") not in (had.get(rel), mine.get(rel)))
    if quickpanel_fits() and "quickpanel.tgz" in manifest and manifest["quickpanel.tgz"].get("sha256") != had.get("quickpanel.tgz"):
        todo.append("quick panel")
    return todo


def _sha_file(p: Path) -> str:
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return ""


def cmd_update(args: argparse.Namespace) -> None:
    """2026-12-18 (owner: "an update button ... over the tunnel or the Homelab"): fetch only this app's updates, from
    whichever way the Homelab answers (home Wi-Fi, Tailscale or the tunnel) - small files, so the tunnel is fine."""
    st = State()
    base = first_working_server(st)
    if args.check:
        print(json.dumps({"available": update_check(st, base), "via": base}))
        return
    todo = update_check(st, base)
    if not todo:
        print("Homelab Retro is up to date")
        return
    st.data.setdefault("pushed_hashes", {})
    os.environ["RETRO_REEXEC"] = "1"   # the GUI restarts itself; no re-exec of this command
    _sync_pushed(st, base)
    st.save()
    print("updated: " + ", ".join(todo))
    restarted = False
    try:   # the save watcher runs the old code until it restarts
        restarted = subprocess.run(["systemctl", "--user", "restart", "homelab-retro-watch"], capture_output=True,
                                   timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        pass
    if not restarted and shutil.which("pkill"):   # dArkOS: the watcher is started by cron, not systemd
        try:
            if subprocess.run(["pkill", "-f", "retro-sync-client.py watch"], capture_output=True, timeout=10).returncode == 0:
                with open(HERE / "retro-watch.log", "ab") as log:
                    subprocess.Popen([sys.executable, str(HERE / "retro-sync-client.py"), "watch"], cwd=HERE, stdout=log,
                                     stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
        except (OSError, subprocess.SubprocessError):
            pass


def _unpack_quickpanel(data: bytes) -> None:
    """Into pushed/quickpanel, where the panel's own updater and the Install button look. Plain files only."""
    new, dest = HERE / "pushed" / "quickpanel.new", HERE / "pushed" / "quickpanel"
    shutil.rmtree(new, ignore_errors=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar:
            parts = Path(m.name).parts
            if not m.isfile() or parts[:1] != ("quickpanel",) or ".." in parts or Path(m.name).is_absolute():
                if m.isdir():
                    continue
                raise ValueError(f"unexpected entry {m.name[:60]}")
            src, out = tar.extractfile(m), new.joinpath(*parts[1:])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(src.read() if src else b"")
    if not (new / "SHA256SUMS").exists():
        raise ValueError("incomplete")
    shutil.rmtree(dest, ignore_errors=True)
    os.replace(new, dest)


def _sync_pushed(state: State, base: str) -> None:
    manifest = call(state, base, "GET", "/v1/retro/pushed/manifest")["files"]
    had = state.data["pushed_hashes"]
    changed = 0
    self_updated: list[str] = []
    for rel, meta in manifest.items():
        if had.get(rel) == meta["sha256"] or (rel == "quickpanel.tgz" and not quickpanel_fits()):
            continue
        data = call(state, base, "GET", f"/v1/retro/pushed/file?name={_q(rel)}")
        # 2026-12-17: updates also come through the slow tunnel - a cut-off or damaged copy must never replace
        # a working file (the app could no longer update itself): check the hash, check Python compiles, then swap.
        if hashlib.sha256(data).hexdigest() != meta["sha256"]:
            print(f"  pushed: {rel} arrived damaged - kept the old one, will retry next sync")
            continue
        if rel.endswith(".py"):
            try:
                compile(data, rel, "exec")
            except SyntaxError as e:
                print(f"  pushed: {rel} doesn't run ({e.msg}) - kept the old one")
                continue
        if rel == "quickpanel.tgz":
            try:
                _unpack_quickpanel(data)
            except (OSError, tarfile.TarError, ValueError) as e:
                print(f"  pushed: the quick panel could not be unpacked ({e}) - will retry next sync")
                continue
            had[rel] = meta["sha256"]
            changed += 1
            continue
        dest = HERE / "pushed" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        if rel.startswith("retroarch/"):
            _install_retroarch_file(rel, data)
        if rel in SELF_UPDATE_FILES:
            live = HERE / rel
            tmp = live.with_name(live.name + ".new")
            tmp.write_bytes(data)
            mode = live.stat().st_mode if live.exists() else 0o644
            if rel.endswith((".sh",)) or rel == "retro-sync-client.py":
                mode |= 0o111  # keep it executable
            tmp.chmod(mode & 0o7777)
            os.replace(tmp, live)  # atomic: a power-off mid-update leaves the old or the new file, never half
            self_updated.append(rel)
        had[rel] = meta["sha256"]
        changed += 1
    if changed:
        print(f"  pushed: updated {changed} file(s)")
    if self_updated:
        print(f"  pushed: updated this app itself ({', '.join(self_updated)})")
        if "retro-sync-client.py" in self_updated and not os.environ.get("RETRO_REEXEC"):
            state.save()
            print("  pushed: restarting with the new version")
            os.environ["RETRO_REEXEC"] = "1"   # once only
            os.execv(sys.executable, [sys.executable, str(HERE / "retro-sync-client.py"), *sys.argv[1:]])


def _sync_bios(state: State, base: str) -> None:
    manifest = call(state, base, "GET", "/v1/retro/bios/manifest")["files"]
    had = state.data["bios_hashes"]
    changed = 0
    for rel, meta in manifest.items():
        if had.get(rel) == meta["sha256"]:
            continue
        offset, chunk, out = 0, 1024 * 1024, bytearray()
        while True:
            data = call(state, base, "GET", f"/v1/retro/bios/download?name={_q(rel)}&offset={offset}&length={chunk}")
            if not data:
                break
            out.extend(data)
            offset += len(data)
            if len(data) < chunk:
                break
        dest = HERE / "bios" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(bytes(out))
        had[rel] = meta["sha256"]
        changed += 1
    if changed:
        print(f"  bios: updated {changed} file(s)")


BATTERY_EXTS = (".srm", ".sav")
ROM_EXTS_SKIP = {".srm", ".sav", ".state", ".png", ".txt", ".xml", ".cfg", ".json", ".log", ".conflict"}
_TAGS = re.compile(r"\([^)]*\)|\[[^]]*\]")
_STOP = {"the", "a", "version", "edition", "rev", "v1", "v1.0", "v1.1"}


def norm_title(stem: str) -> str:
    """2026-12-17 (retro idea 5): the same game under another file name - "Pokemon - Emerald Version (USA, Europe)" and
    "Pokemon Emerald (U)" both become "pokemon emerald". Region / revision tags, punctuation and filler words go."""
    s = _TAGS.sub(" ", stem.lower()).replace("&", " and ")
    words = [w for w in re.split(r"[^a-z0-9]+", s) if w and w not in _STOP]
    return " ".join(words)


def _local_twin(root: Path, rel: str, ext_pref: str) -> str | None:
    """Where a server save belongs on this device when its exact name is not here: a ROM in the same folder with the
    same normalised title, and this device's battery-save extension (.srm <-> .sav are the same bytes, idea 6)."""
    p = Path(rel)
    folder = root / p.parent
    if not folder.is_dir():
        return None
    want = norm_title(p.stem.split(".state")[0])
    ext = p.suffix.lower()
    new_ext = ext_pref if ext in BATTERY_EXTS and ext_pref in BATTERY_EXTS else p.suffix
    if ".state" in p.name:
        return None   # save states belong to one exact emulator build: never moved between names
    for f in folder.iterdir():
        if f.is_file() and f.suffix.lower() not in ROM_EXTS_SKIP and norm_title(f.stem) == want:
            return (p.parent / (f.stem + new_ext)).as_posix()
    if new_ext != p.suffix and (root / p.with_suffix(new_ext)).exists():
        return p.with_suffix(new_ext).as_posix()
    return None


def _sync_saves(state: State, base: str, root: Path, globs: list[str], profile: str = "") -> None:
    """The slot id is the file's full path relative to `root` (e.g. "saves/snes_game.srm") - push
    and pull always agree on exactly where it lives, so nothing has to guess an extension back.

    `profile`: more than one person sharing a handheld/library (A) each get their own save
    namespace - slots become "<profile>/<path>" and a profile's sync only ever pulls its own
    slots, never someone else's. No profile (the default) keeps today's single shared namespace."""
    manifest = call(state, base, "GET", "/v1/retro/saves/manifest")["slots"]
    known = state.data["save_versions"]
    prefix = f"{profile}/" if profile else ""
    # a PC game's save can be a whole folder (Stardew Valley): the wider patterns find the files inside it
    local_files = {prefix + f.relative_to(root).as_posix(): f for pat in globs for f in root.glob(pat) if f.is_file()}
    # 2026-12-17 (owner: sync choices): which systems, and whether save states travel too. Never applies to the
    # favourites pass or PC-game saves (their globs are not the save globs).
    choose = globs == (state.data.get("save_glob") or SAVES_GLOB_DEFAULT)
    systems = set(state.data.get("sync_systems") or []) if choose else set()
    no_states = choose and state.data.get("sync_states") is False

    def wanted(slot: str) -> bool:
        rel = slot[len(prefix):] if prefix and slot.startswith(prefix) else slot
        if no_states and (".state" in rel or rel.startswith("states/")):
            return False
        if systems:
            parts = rel.split("/")
            sysname = parts[0] if parts[0] not in ("saves", "states") or len(parts) < 3 else parts[1]
            return sysname in systems or parts[0] in ("saves", "states") and len(parts) < 3
        return True
    local_files = {k: v for k, v in local_files.items() if wanted(k)}

    # push anything local that changed since our last known version (new game, new save). Compared
    # by content hash, not mtime: two real saves written within the same wall-clock second are
    # indistinguishable by mtime (whole seconds), and a cheap handheld's clock can't be trusted
    # anyway - matches this project's own save-ordering rule of never relying on device time.
    alias: dict[str, str] = state.data.setdefault("save_alias", {})   # local slot -> the server's slot (ideas 5, 6)
    for slot, path in local_files.items():
        data = path.read_bytes()
        local_sha = hashlib.sha256(data).hexdigest()
        slot = alias.get(slot, slot)
        if known.get(slot, {}).get("pushed_sha256") == local_sha:
            continue
        meta = call(state, base, "POST", f"/v1/retro/saves/put?slot={urllib.parse.quote(slot)}", data)
        known[slot] = {"version": meta["version"], "pushed_sha256": local_sha}
        _record_active_hour(state)  # a real local save change = the device was actually being used (O)

    # pull anything the server has that's newer than what we last pulled - but only within this
    # profile's own namespace, so one person's saves never land on another's device
    for slot, meta in manifest.items():
        if profile and not slot.startswith(prefix):
            continue
        if not any(fnmatch.fnmatch(slot[len(prefix):], g) for g in globs):
            continue  # 2026-12-17: e.g. backup/<device>/config.tar.gz or games/... must not be pulled into save_root
        if not wanted(slot):
            continue
        have = known.get(slot, {})
        if have.get("version", -1) >= meta["version"]:
            continue
        rel = slot[len(prefix):] if profile else slot
        local_rel = next((k[len(prefix):] if profile else k for k, v in alias.items() if v == slot), None)
        if local_rel is None and not (root / rel).exists():
            local_rel = _local_twin(root, rel, state.data.get("save_ext", ".srm"))
            if local_rel and local_rel != rel:
                alias[prefix + local_rel] = slot
                print(f"  saves: {Path(rel).name} -> {Path(local_rel).name} (same game here)")
        dest = root / (local_rel or rel)
        if dest.exists() and have.get("version") is not None:
            # we have a local copy we know a version of, but it isn't the server's newest: if we
            # also pushed a local change since then (its hash changed) that would've been pushed
            # above already - so getting here means someone else moved ahead of us. Keep a backup.
            backup = dest.with_suffix(dest.suffix + f".conflict-{int(time.time())}")
            shutil.copy2(dest, backup)
            print(f"  saves: kept a conflict backup at {backup.name}")
            # 2026-12-17 (retro idea 8): the app shows these and lets the owner pick which one wins - unless the
            # owner chose "newest wins" (sync choices): then the newer one simply stays, the backup is still kept
            if state.data.get("conflict_rule") != "newest":
                state.data.setdefault("conflicts", []).append({"slot": slot, "file": str(dest), "backup": str(backup),
                                                               "at": int(time.time()), "from": meta.get("updated_by_label") or ""})
        data = call(state, base, "GET", f"/v1/retro/saves/get?slot={urllib.parse.quote(slot)}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        known[slot] = {"version": meta["version"], "pushed_sha256": hashlib.sha256(data).hexdigest()}
        if meta.get("updated_by") != state.data["device_id"]:
            # (C) someone else's save just landed here - this is the "continue on..." moment
            print(f"  saves: Continue \"{dest.name}\" - updated from {meta.get('updated_by_label') or 'another device'}")
    if globs != ["favorites.json"]:  # the favorites pass is not "saves" - don't print the line twice
        print(f"  saves: {len(manifest)} slot(s) on the server, {len(local_files)} local file(s) checked")


# ----------------------------------------------------------------------------- smart sync scheduling (O)
# retro-sync.sh calls `should-sync` BEFORE waking wifi: the actual power saving is skipping the
# wifi-up entirely during hours that have never seen a real save, not just skipping the network
# call. Needs real history before it gets picky, and always lets a long-quiet device catch up.

MIN_ACTIVE_SAMPLES = 10
QUIET_RECHECK_AFTER = 2 * 3600


def _record_active_hour(state: State) -> None:
    hour = str(time.localtime().tm_hour)
    hours = state.data["active_hours"]
    hours[hour] = hours.get(hour, 0) + 1


def cmd_should_sync(_args: argparse.Namespace) -> None:
    """Exit 0 (and print why) if this is worth waking wifi for; exit 1 to skip this cycle."""
    state = State()
    fix_clock_offline(state)  # a wrong post-boot clock would make the hour check meaningless
    hours = state.data["active_hours"]
    total = sum(hours.values())
    now = time.time()
    since_check = now - state.data["last_sync_check"]
    state.data["last_sync_check"] = now
    state.save()
    if total < MIN_ACTIVE_SAMPLES:
        print("yes - not enough history yet to be picky")
        sys.exit(0)
    hour = str(time.localtime().tm_hour)
    this_hour = hours.get(hour, 0)
    if this_hour == 0 and since_check < QUIET_RECHECK_AFTER:
        print(f"no - hour {hour} has never had a real save pushed (busiest hour: {max(hours.values())})")
        sys.exit(1)
    print(f"yes - hour {hour} has {this_hour} save(s) historically, or it's been a while since the last check")
    sys.exit(0)


# ----------------------------------------------------------------------------- ROM library


def cmd_roms(_args: argparse.Namespace) -> None:
    state = State()
    base = first_working_server(state)
    root = rom_root(state)
    for r in call(state, base, "GET", "/v1/retro/roms")["roms"]:
        have = "*" if (root / r["system"] / r["name"]).exists() else " "
        print(f"[{have}] {r['system']}/{r['name']}  ({r['size']} bytes)")


# LAN/Tailscale only now, so a much bigger chunk than the old 1 MB is fine - but every chunk still
# goes through the same AES-GCM envelope as everything else (nonce + gzip framing + GCM tag + the
# JSON header line on top of the raw bytes), and the agent's encrypted channel refuses any envelope
# over secure.MAX_BODY (4 MiB). A chunk of exactly 4 MiB (or anything within ~1 KB of it) pushes the
# sealed envelope over that line and the server rejects it outright - seen for real with 8-MB-class
# roms that always failed at exactly 4 MiB chunks while 3.5 MiB chunks of the same file worked.
# 3 MiB leaves comfortable headroom for that overhead in every case.
ROM_CHUNK_LAN = 3 * 1024 * 1024
ROM_PARALLEL = 4          # pieces in flight at once on a game download (2026-12-18)


BUNDLE_FILE_MAX = 1024 * 1024        # files up to 1 MB travel in bundles
BUNDLE_BYTES = 4 * 1024 * 1024
BUNDLE_FILES = 400


def _fetch_bundles(state: State, base: str, route: str, extra: dict[str, Any], files: list[dict[str, Any]],
                   dest_of: Callable[[str], Path], on_bytes: Callable[[int, str], None]) -> list[dict[str, Any]]:
    """2026-12-18 (owner: "make the download way faster"): small files many at a time (one gzip'd tar per request)
    instead of one round trip each. Returns the files it did NOT get (big ones, or all of them on an older server)."""
    import io
    import tarfile
    small = [f for f in files if f["size"] <= BUNDLE_FILE_MAX]
    rest = [f for f in files if f["size"] > BUNDLE_FILE_MAX]
    wanted = {f["path"]: f for f in small}
    i = 0
    while i < len(small):
        batch, size = [], 0
        while i < len(small) and len(batch) < BUNDLE_FILES and (not batch or size + small[i]["size"] <= BUNDLE_BYTES):
            batch.append(small[i]["path"])
            size += small[i]["size"]
            i += 1
        try:
            blob = call(state, base, "POST", route, json.dumps({**extra, "paths": batch}).encode())
        except AgentError as e:
            if e.code in (404, 405):        # an older Homelab: one file at a time
                return rest + small[i - len(batch):]
            raise
        got = set()
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            for m in tar:
                if not m.isfile() or m.name not in wanted or m.name in got:
                    continue
                out = dest_of(m.name)
                out.parent.mkdir(parents=True, exist_ok=True)
                part = out.with_name(out.name + ".part")
                src = tar.extractfile(m)
                assert src is not None
                part.write_bytes(src.read())
                os.replace(part, out)
                if out.suffix in (".sh", ".x86_64") or m.mode & 0o111:
                    out.chmod(out.stat().st_mode | 0o755)
                got.add(m.name)
                on_bytes(m.size, m.name)
        missing = [p for p in batch if p not in got]
        if missing:   # the server stopped the bundle early (size cap): ask for those again
            small[i:i] = [wanted[p] for p in missing]
    return rest


def _progress(done: float, total: float, unit: str = "", label: str = "") -> None:
    """2026-12-18 (owner: "add a progress bar so I know it is doing something"): a machine-readable line the app turns
    into a progress bar. Only printed when the app asked for it (HOMELAB_PROGRESS=1), so logs and the terminal stay clean."""
    if os.environ.get("HOMELAB_PROGRESS") == "1":
        print(f"@progress {int(done)} {int(total)} {unit} {label}".rstrip(), flush=True)


def _q(s: str) -> str:
    """Query-string-encode a path/filename. ROM names routinely contain &, #, %, +, ?, spaces -
    anything not escaped would be truncated or misparsed by the server (or by this same script's
    own urllib.request, which does not encode query strings for you)."""
    return urllib.parse.quote(s, safe="")


def cmd_install(args: argparse.Namespace) -> None:
    state = State()
    base = getattr(args, "_base", "") or first_private_server(state)
    if not getattr(args, "_base", ""):  # a plain `install` gets the same space/battery checks and stay-awake
        sizes = _rom_sizes(state, base)
        args._base = base
        if not _install_one(state, base, args.system, args.name, sizes.get((args.system, args.name), 0)):
            sys.exit(1)
        return
    # args.name may itself contain "/" (a file inside a folder-based game, e.g. a ports/ScummVM
    # tree) - Path(...) treats "/" as a separator the same way on every platform this runs on, so
    # the nested destination is created exactly as named, no special-casing needed.
    dest = rom_root(state) / args.system / args.name
    want = int(getattr(args, "_size", 0) or 0)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    offset = part.stat().st_size if part.exists() else 0
    t_start, start_offset = time.time(), offset
    if offset:
        print(f"resuming from {offset} bytes")
    # 2026-12-18 (owner: "make the game downloads to the R6 way faster"): up to ROM_PARALLEL pieces are in flight at once
    # (the mesh Wi-Fi has ~150 ms round trips; one piece at a time left the link idle most of the time). Pieces are still
    # written strictly in order, so the .part stays contiguous and a stop resumes exactly where it was. Each piece is
    # retried a few times on its own before the download gives up (the .part is kept either way).
    import concurrent.futures as cf

    def piece(at: int) -> bytes:
        url = f"/v1/retro/roms/download?system={_q(args.system)}&name={_q(args.name)}&offset={at}&length={ROM_CHUNK_LAN}"
        for attempt in range(4):
            try:
                return call(state, base, "GET", url)
            except AgentError:
                raise
            except Exception:  # noqa: BLE001 - a dropped connection: wait a moment, ask again
                if attempt == 3:
                    raise
                time.sleep(3 * (attempt + 1))
        return b""
    jobs = 1 if want and want - offset <= ROM_CHUNK_LAN else ROM_PARALLEL   # size unknown: a short piece marks the end
    try:
        with part.open("r+b" if offset else "wb") as fh, cf.ThreadPoolExecutor(jobs) as ex:
            fh.seek(offset)
            ask = offset
            window: list[Any] = []
            while True:
                while len(window) < jobs and (not want or ask < want or not window):
                    window.append(ex.submit(piece, ask))
                    ask += ROM_CHUNK_LAN
                data = window.pop(0).result()
                if not data:
                    break
                fh.write(data)
                offset += len(data)
                _progress(offset, want, "bytes", args.name.rsplit("/", 1)[-1])
                if len(data) < ROM_CHUNK_LAN or (want and offset >= want):
                    break
            for f in window:
                f.cancel()
            fh.truncate(offset)
    except BaseException:
        print(f"install interrupted at {offset} bytes - the partial file was kept ({part.name}); run install again to resume")
        raise
    part.replace(dest)
    if dest.suffix == ".sh":
        # a Ports-style launcher needs +x to run at all - a plain write (and the server's own
        # storage) drops it, same reason _sync_pushed restores it on self-update files.
        try:
            dest.chmod(dest.stat().st_mode | 0o111)
        except OSError:
            pass
    took = time.time() - t_start
    if offset > 20_000_000 and took > 1:     # Q7: remember the real speed for the next battery estimate
        state.data["last_dl_mbps"] = round((offset - start_offset) / 1e6 / took, 2)
        state.save()
    print(f"installed {dest} ({offset} bytes)")


def _call_retrying(state: State, base: str, method: str, path: str, body: bytes = b"", tries: int = 3) -> Any:
    """Like `call`, but a transient failure (network hiccup, timeout, a 5xx) gets a couple of
    retries with backoff before giving up - a multi-GB upload-roms run shouldn't abort over one
    dropped packet. A real refusal (AgentError 4xx: bad extension, bad path, ...) is never retried -
    retrying would just get the same answer, and the caller needs to treat it as permanent."""
    last: Exception = AgentError(0, "no attempt made")
    for attempt in range(tries):
        try:
            return call(state, base, method, path, body)
        except AgentError as e:
            if 400 <= e.code < 500:
                raise
            last = e
        except Exception as e:  # noqa: BLE001 - urllib/socket errors have no common base class
            last = e
        if attempt < tries - 1:
            time.sleep(2 * (attempt + 1))
    raise last


def _wait_for_server(state: State, base: str, max_wait: float = 600) -> bool:
    """Polls the server until it answers again (an agent restart takes ~1 min, a busy disk can
    stall it longer). True once it answers, False after `max_wait` seconds."""
    deadline = time.monotonic() + max_wait
    delay = 5.0
    while True:
        try:
            call(state, base, "GET", "/v1/retro/time")
            return True
        except AgentError as e:
            if 400 <= e.code < 500:
                return True  # it answered - just not happily; let the real request decide
        except Exception:  # noqa: BLE001
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(delay)
        delay = min(delay * 1.5, 30.0)


def cmd_upload_roms(args: argparse.Namespace) -> None:
    """Push this handheld's own ROM dumps up to the Homelab library - LAN/Tailscale only (see
    `first_private_server`). Skips files the server already has at that exact relative path (keyed
    on the path, not just a basename - two different games can share a file name in different
    subfolders, e.g. ports/<gameA>/data.dat and ports/<gameB>/data.dat) and resumes a partial
    upload from the size the server reports back for THAT key - never from a local guess, which
    could otherwise splice two unrelated files together if they happened to share a declared size."""
    state = State()
    base = first_private_server(state)
    root = Path(args.rom_root) if args.rom_root else rom_root(state)
    have = {(r["system"], r["name"]): r["size"] for r in call(state, base, "GET", "/v1/retro/roms")["roms"]}
    exclude = {s.lower() for s in (args.exclude or [])}
    only = args.system.lower() if args.system else None
    files = []  # (system, relpath-under-system, Path) - relpath keeps any nested subfolders intact
    for f in sorted(root.rglob("*")):
        if f.is_symlink() or not f.is_file():
            continue
        try:
            rel = f.relative_to(root).as_posix()
        except ValueError:
            continue
        if "/" not in rel:
            continue  # must be under a system/ subfolder
        system, relpath = rel.split("/", 1)
        if system.lower() in exclude or (only and system.lower() != only):
            continue
        files.append((system, relpath, f))
    total_bytes = sum(f.stat().st_size for _, _, f in files)
    try:
        free = call(state, base, "GET", "/v1/retro/roms")["free_bytes"]
        print(f"{len(files)} local file(s), {total_bytes / 2**30:.1f} GB to check; {free / 2**30:.1f} GB free on the server's drive")
    except Exception:  # noqa: BLE001
        pass
    pushed = skipped = failed = 0
    retry_later = []  # files that hit a transient error even after waiting - get one more pass at the end

    def upload_one(system: str, relpath: str, f: Path) -> None:
        size = f.stat().st_size
        try:
            server_have = call(state, base, "GET", f"/v1/retro/roms/upload/status?system={_q(system)}&name={_q(relpath)}")["have"]
        except Exception:  # noqa: BLE001
            server_have = 0
        offset = server_have if 0 <= server_have <= size else 0
        if size == 0:
            # an empty file needs one request to exist at all - the normal while-loop below
            # never runs for it (offset < size is false from the start), and it must never be
            # reported as "uploaded" without the server actually having been told about it.
            _call_retrying(state, base, "POST", f"/v1/retro/roms/upload?system={_q(system)}&name={_q(relpath)}&offset=0&total=0", b"")
            return
        with f.open("rb") as fh:
            fh.seek(offset)
            while offset < size:
                data = fh.read(ROM_CHUNK_LAN)
                if not data:
                    break
                reply = _call_retrying(state, base, "POST",
                            f"/v1/retro/roms/upload?system={_q(system)}&name={_q(relpath)}&offset={offset}&total={size}", data)
                offset = reply["have"]
                fh.seek(offset)

    def attempt(system: str, relpath: str, f: Path, final: bool) -> bool | None:
        """True = uploaded, False = permanent refusal, None = still failing on a transient error.
        A transient failure (timeout, connection refused - e.g. the server restarting) waits for the
        server to answer again and retries THIS file, instead of racing through the next files and
        failing them all in the same outage window (pass 1 on 2026-11-15 lost 27 files that way)."""
        for round_ in range(3):
            try:
                upload_one(system, relpath, f)
                return True
            except AgentError as e:
                if 400 <= e.code < 500:
                    # a real, permanent refusal (e.g. "not a recognised rom extension") - one bad file
                    # must never abort the whole run; report it and move on to the next one.
                    print(f"  skipped {system}/{relpath}: {e}")
                    return False
                err: Exception = e
            except Exception as e:  # noqa: BLE001 - out of retries on a transient error
                err = e
            print(f"  {system}/{relpath}: {err} - waiting for the server...")
            if not _wait_for_server(state, base):
                break
        if final:
            print(f"  skipped {system}/{relpath} after retries: {err}")
        return None

    for system, relpath, f in files:
        if have.get((system, relpath)) == f.stat().st_size:
            skipped += 1
            continue  # the server already has exactly this file at this path
        r = attempt(system, relpath, f, final=False)
        if r is None:
            retry_later.append((system, relpath, f))
        elif r is False:
            failed += 1
        else:
            pushed += 1
            print(f"  uploaded {system}/{relpath} ({f.stat().st_size} bytes)")
    if retry_later:
        print(f"second pass over {len(retry_later)} file(s) that hit network errors...")
        _wait_for_server(state, base)
        for system, relpath, f in retry_later:
            r = attempt(system, relpath, f, final=True)
            if r:
                pushed += 1
                print(f"  uploaded {system}/{relpath} ({f.stat().st_size} bytes)")
            else:
                failed += 1
    print(f"upload-roms: done ({pushed} file(s) pushed, {skipped} already on the server, {failed} skipped/failed)")


def cmd_upload_bios(args: argparse.Namespace) -> None:
    """Send this handheld's BIOS files to the Homelab (home network only). `--dir` = the BIOS folder; files keep
    their sub-folder (e.g. psx/scph1001.bin). Skips files the server already has with the same size."""
    state = State()
    base = first_private_server(state)
    root = Path(args.dir)
    try:
        files = call(state, base, "GET", "/v1/retro/bios/manifest").get("files", {})
        have = {k: (v or {}).get("size", -1) for k, v in files.items()} if isinstance(files, dict) else {}
    except Exception:  # noqa: BLE001
        have = {}
    sent = skipped = 0
    for f in sorted(root.rglob("*")):
        if not f.is_file() or f.is_symlink() or f.name.startswith("."):
            continue
        rel = f.relative_to(root).as_posix()
        name = (args.system + "/" + rel) if args.system and "/" not in rel else rel
        size = f.stat().st_size
        if have.get(name) == size:
            skipped += 1
            continue
        try:
            offset = 0
            with f.open("rb") as fh:
                while True:
                    data = fh.read(ROM_CHUNK_LAN)
                    reply = _call_retrying(state, base, "POST", f"/v1/retro/bios/upload?name={_q(name)}&offset={offset}&total={size}", data)
                    offset = int(reply.get("have", offset + len(data)))
                    if offset >= size or not data:
                        break
                    fh.seek(offset)  # resume from what the server really has
            sent += 1
            print(f"  bios {name} ({size} bytes)")
        except Exception as e:  # noqa: BLE001
            print(f"  skipped {name}: {e}")
    print(f"upload-bios: done ({sent} sent, {skipped} already there)")


def cmd_remove(args: argparse.Namespace) -> None:
    dest = rom_root(State()) / args.system / args.name
    if dest.exists():
        dest.unlink()
        print(f"removed {dest} (still in the Homelab library - 'install' gets it back any time)")
    else:
        print("not installed locally")


# ----------------------------------------------------------------------------- multi-save profiles (A)


def cmd_config(args: argparse.Namespace) -> None:
    """Where ROMs/saves really live on this device - dArkOS and EmuDeck/Armada each have their own
    folder convention, so install.sh sets this once per device instead of guessing every call."""
    state = State()
    changed = False
    if args.rom_root is not None:
        state.data["rom_root"] = args.rom_root
        changed = True
    if args.save_root is not None:
        state.data["save_root"] = args.save_root
        changed = True
    if args.save_glob is not None:
        state.data["save_glob"] = args.save_glob
        changed = True
    if args.platform is not None:
        state.data["platform"] = args.platform
        changed = True
    if changed:
        state.save()
        print("config saved.")
    print(f"  platform:   {state.data['platform'] or '(not set)'}")
    print(f"  rom_root:   {state.data['rom_root'] or f'(not set - using {ROMS_DIR})'}")
    print(f"  save_root:  {state.data['save_root'] or '(not set - using this folder)'}")
    print(f"  save_glob:  {state.data['save_glob'] or SAVES_GLOB_DEFAULT}")


def cmd_game_save(args: argparse.Namespace) -> None:
    """Share a PC game's save folder with the Homelab (e.g. Stardew Valley from PortMaster with Steam)."""
    state = State()
    if args.remove:
        state.data["game_saves"].pop(args.game, None)
    elif args.folder:
        state.data["game_saves"][args.game] = str(Path(args.folder).resolve())
    state.save()
    print("game saves:", json.dumps(state.data["game_saves"], indent=1) if state.data["game_saves"] else "none")


def cmd_profile(args: argparse.Namespace) -> None:
    """More than one person sharing this handheld (or this device ID across several real devices)
    can each keep their own save namespace. With no name, prints the current default; with a name,
    sets it so every future `sync` uses it without needing --profile each time."""
    state = State()
    if args.name is None:
        print(f"current profile: {state.data['profile'] or '(shared - no profile set)'}")
        return
    state.data["profile"] = args.name.strip()
    state.save()
    print(f"profile set to: {state.data['profile'] or '(shared)'}")


# ----------------------------------------------------------------------------- PC streaming


# ----------------------------------------------------------------------------- continue-on handoff (C)


def cmd_continue(_args: argparse.Namespace) -> None:
    """What's worth picking up on this device right now, without needing a fresh sync first."""
    state = State()
    base = first_working_server(state)
    latest = call(state, base, "GET", "/v1/retro/saves/latest")
    if not latest:
        print("Nothing has synced yet.")
        return
    age = int(time.time()) - int(latest.get("updated_ts", 0))
    ago = f"{age // 60}m ago" if age < 3600 else f"{age // 3600}h ago" if age < 86400 else f"{age // 86400}d ago"
    print(f"Continue: {latest['slot']} - v{latest['version']}, by {latest.get('updated_by_label') or 'unknown'}, {ago}")
    if latest.get("updated_by") == state.data["device_id"]:
        print("(that was this device's own last save)")


def cmd_streaming(_args: argparse.Namespace) -> None:
    state = State()
    base = first_working_server(state)
    info = call(state, base, "GET", "/v1/retro/streaming")
    print(json.dumps(info, indent=2))
    if not info["enabled"]:
        print("Sunshine isn't installed/enabled on the Homelab PC.")
        return
    host = info["tailscale_host"] or info["lan_host"]
    print(f"\nPoint Moonshine/Moonlight at: {host}")
    if not info["tailscale_host"]:
        print("(no Tailscale host configured - this only works on the home network, not away from home;"
              " the Homelab tunnel carries this API but not Sunshine's raw video stream)")


# ----------------------------------------------------------------------------- save history


def cmd_saves_history(args: argparse.Namespace) -> None:
    state = State()
    base = first_working_server(state)
    versions = call(state, base, "GET", f"/v1/retro/saves/history?slot={args.slot}")["versions"]
    if not versions:
        print("no earlier versions kept for that slot")
        return
    for v in versions:
        print(f"  v{v}")


def cmd_saves_restore(args: argparse.Namespace) -> None:
    """Pull an earlier version of a save slot down to a local path - does NOT push it back as a new
    version on its own; run `sync` afterward if you want other devices to pick it up too."""
    state = State()
    base = first_working_server(state)
    data = call(state, base, "GET", f"/v1/retro/saves/get_version?slot={args.slot}&version={args.version}")
    dest = Path(args.out) if args.out else Path(args.slot)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    print(f"restored {args.slot} v{args.version} -> {dest}")


# ----------------------------------------------------------------------------- on-device menu
# A plain numbered-prompt text UI (works over any terminal EmulationStation's "Ports" launch a
# script in, no `dialog`/`whiptail` dependency) - meant to be the thing a "Homelab Retro" icon in
# the ES menu runs, so there's something to tap without a keyboard or SSH.


def _menu_pick(prompt: str, choices: list[str]) -> int | None:
    for i, c in enumerate(choices, 1):
        print(f"  {i}) {c}")
    print("  0) back")
    raw = input(f"{prompt}: ").strip()
    if not raw.isdigit():
        return None
    n = int(raw)
    return n if 1 <= n <= len(choices) else None


def _menu_sync(_state: State) -> None:
    cmd_sync(argparse.Namespace(save_root=None, save_glob=None, profile=None))


def _menu_browse(state: State) -> None:
    try:
        base = first_working_server(state)
        roms = call(state, base, "GET", "/v1/retro/roms")["roms"]
    except AgentError as e:
        print(f"  could not reach the server: {e}")
        return
    if not roms:
        print("  the library is empty")
        return
    systems = sorted({r["system"] for r in roms})
    root = rom_root(state)
    while True:
        print("\nSystems:")
        pick = _menu_pick("pick a system", systems)
        if pick is None:
            return
        system = systems[pick - 1]
        names = [r["name"] for r in roms if r["system"] == system]
        print(f"\n{system}:")
        pick = _menu_pick("pick a game to install (already-installed ones show *)", [
            f"{'*' if (root / system / n).exists() else ' '} {n}" for n in names])
        if pick is None:
            continue
        name = names[pick - 1]
        if (root / system / name).exists():
            if input(f"  {name} is already installed - remove it instead? [y/N]: ").strip().lower() == "y":
                cmd_remove(argparse.Namespace(system=system, name=name))
        else:
            try:
                cmd_install(argparse.Namespace(system=system, name=name))
            except AgentError as e:
                print(f"  install failed: {e}")


def _menu_streaming(state: State) -> None:
    try:
        cmd_streaming(argparse.Namespace())
    except AgentError as e:
        print(f"  could not reach the server: {e}")
    input("\npress enter to continue")
    _ = state


def _menu_pair(state: State) -> None:
    server = input("Homelab server address (e.g. https://your-tunnel.trycloudflare.com): ").strip()
    password = input("Homelab web password: ").strip()
    user = input("web sign-in name [admin]: ").strip() or "admin"
    if not server or not password:
        print("  cancelled")
        return
    try:
        cmd_pair_password(argparse.Namespace(server=server, password=password, user=user))
    except SystemExit as e:
        print(f"  {e}")
        return
    state.data.update(State().data)  # pick up what pairing just saved to disk


def cmd_menu(_args: argparse.Namespace) -> None:
    state = State()
    actions = [("Pair with this server", _menu_pair),
               ("Sync now (saves, scripts/configs, clock)", _menu_sync),
               ("What can I continue?", lambda _s: cmd_continue(argparse.Namespace())),
               ("Browse / install / remove ROMs", _menu_browse),
               ("PC streaming info", _menu_streaming)]
    while True:
        print("\n=== Homelab Retro ===")
        if not state.data["token"]:
            print("  (not paired yet - pick 'Pair with this server' below)")
        pick = _menu_pick("choose", [label for label, _ in actions])
        if pick is None:
            print("bye")
            return
        try:
            actions[pick - 1][1](state)
        except AgentError as e:
            print(f"  error: {e}")


# ----------------------------------------------------------------------------- 2026-12-17 owner picks
# Send-to-handheld queue (1), 8-digit pairing (2), sync when a game closes / after wake (3, 20), free-space check (5),
# battery-aware transfers (6), stay awake during transfers (7), RetroArch settings pushed from the server (10),
# full config backup + restore (owner: "saving the RetroArch settings and hot keys ... for a full restore"), and a
# status line for the app screens.

LOW_BATTERY = 20          # % below which games are not downloaded/uploaded unless charging (saves always go)
SPACE_MARGIN = 512 << 20  # never fill the card past this
BACKUP_MAX = 3_500_000    # one request is at most 4 MB through the agent
EMULATORS = {"retroarch", "retroarch32", "ppsspp", "ppssppsdl", "ppssppgo", "drastic", "mupen64plus", "flycast",
             "dosbox", "dosbox-pure", "scummvm", "yabasanshiro", "amiberry", "hypseus", "openbor", "box86", "box64",
             "gmloader", "love", "pico8_64", "pico8", "solarus-run", "duckstation-nogui", "melonds"}


def battery() -> tuple[int | None, bool]:
    """(percent or None when there is no battery, charging)."""
    for d in Path("/sys/class/power_supply").glob("*"):
        try:
            if (d / "type").read_text().strip() != "Battery":
                continue
            pct = int((d / "capacity").read_text().strip())
            status = (d / "status").read_text().strip().lower()
            return pct, status in ("charging", "full")
        except (OSError, ValueError):
            continue
    return None, False


def battery_ok_for_transfers() -> tuple[bool, str]:
    if os.environ.get("HOMELAB_BATTERY_OVERRIDE") == "1":   # 2026-12-18 (Q7): the owner pressed "Download anyway"
        return True, ""
    pct, charging = battery()
    if pct is None or charging or pct >= LOW_BATTERY:
        return True, ""
    return False, f"battery {pct}% (below {LOW_BATTERY}%, not charging) - games wait, saves still sync"


def free_bytes(path: Path) -> int:
    p = path
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p).free


class KeepAwake:
    """Stops the handheld from sleeping while a game moves (idea 7). Uses the root-owned helper install.sh puts in
    /usr/local/bin (sudoers allows only that exact program), else systemd-inhibit as this user, else nothing."""

    def __enter__(self) -> "KeepAwake":
        self.proc = None
        for argv in (["sudo", "-n", "/usr/local/bin/homelab-keepawake", "7200"],
                     ["systemd-inhibit", "--what=sleep:idle", "--who=homelab-retro", "--why=moving a game",
                      "--mode=block", "sleep", "7200"]):
            try:
                proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                continue
            time.sleep(0.4)
            if proc.poll() is None:
                self.proc = proc
                break
        return self

    def __exit__(self, *exc: object) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            # the sudo'd helper's child is killed by its own trap; give it a moment
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def _install_one(state: State, base: str, system: str, name: str, size: int = 0) -> bool:
    """Download one game (resumable). False (with a printed reason) when space or battery say no."""
    dest = rom_root(state) / system / name
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    need = max(0, size - have)
    if size and free_bytes(dest.parent) - need < SPACE_MARGIN:
        print(f"not enough space for {name}: needs {need / 1e6:.0f} MB, {free_bytes(dest.parent) / 1e6:.0f} MB free"
              f" (keeps {SPACE_MARGIN >> 20} MB spare). Remove a game you've finished and try again.")
        return False
    ok, why = battery_ok_for_transfers()
    if not ok:
        print(f"waiting: {why}")
        return False
    with KeepAwake():
        cmd_install(argparse.Namespace(system=system, name=name, _base=base, _size=size))
    return True


def _rom_sizes(state: State, base: str) -> dict[tuple[str, str], int]:
    try:
        return {(r["system"], r["name"]): int(r.get("size") or 0) for r in call(state, base, "GET", "/v1/retro/roms")["roms"]}
    except Exception:  # noqa: BLE001
        return {}


def _sync_queue(state: State) -> None:
    """Games sent to this handheld from the phone or the server page (idea 1): home Wi-Fi/Tailscale only."""
    tunnel = state.data.get("tunnel_url", "")
    base = next((b for b in state.data["servers"] if b != tunnel and _is_private_server(b)), "")
    try:
        items = call(state, base, "GET", "/v1/retro/queue")["items"] if base else []
    except Exception:  # noqa: BLE001
        items = []
    if not base or not items:
        if items:
            print(f"  queue: {len(items)} game(s) waiting for home Wi-Fi")
        return
    sizes = _rom_sizes(state, base)
    for it in items:
        system, rom = it["system"], it["rom"]
        if (rom_root(state) / system / rom).exists() or _install_one(state, base, system, rom, sizes.get((system, rom), 0)):
            call(state, base, "POST", "/v1/retro/queue/done", json.dumps({"system": system, "rom": rom}).encode())
            print(f"  queue: {system}/{rom} is on this handheld")
        else:
            break


# --- RetroArch settings pushed from the server (idea 10): pushed/retroarch/<path> -> the RetroArch config folder
def retroarch_dirs() -> list[Path]:
    home = Path.home()
    cands = [home / ".config/retroarch", home / ".config/retroarch32", Path("/storage/emulated/0/RetroArch"),
             Path("/sdcard/RetroArch")]
    return [d for d in cands if (d / "retroarch.cfg").exists() or (d / "config").is_dir()]


def _install_retroarch_file(rel: str, data: bytes) -> None:
    sub = rel.split("/", 1)[1] if "/" in rel else ""
    if not sub or ".." in Path(sub).parts or sub.endswith("retroarch.cfg"):
        return  # the main retroarch.cfg is never replaced from the server (it holds this device's own paths)
    for d in retroarch_dirs():
        dest = d / sub
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() and not dest.with_name(dest.name + ".before-homelab").exists():
            shutil.copy2(dest, dest.with_name(dest.name + ".before-homelab"))
        tmp = dest.with_name(dest.name + ".new")
        tmp.write_bytes(data)
        os.replace(tmp, dest)
    print(f"  pushed: RetroArch setting {sub} installed")


# --- full config backup / restore (owner: RetroArch settings, hotkeys, core options, remaps, dArkOS settings)
BACKUP_PATHS = [".config/retroarch/retroarch.cfg", ".config/retroarch/retroarch-core-options.cfg",
                ".config/retroarch/config", ".config/retroarch/remaps", ".config/retroarch/playlists",
                ".config/retroarch32/retroarch.cfg", ".config/retroarch32/retroarch-core-options.cfg",
                ".config/retroarch32/config", ".config/retroarch32/remaps",
                ".emulationstation/es_settings.cfg", ".emulationstation/es_input.cfg",
                ".emulationstation/collections", ".emulationstation/custom_systems",
                ".config/ppsspp/PSP/SYSTEM", ".config/mupen64plus/mupen64plus.cfg", ".config/dosbox",
                ".config/scummvm/scummvm.ini", ".config/flycast", ".config/drastic", ".asoundrc"]
BACKUP_SKIP_DIRS = {"shaders", "cores", "system", "thumbnails", "assets", "overlays", "database", "downloads",
                    "logs", "cache", "screenshots", "saves", "states"}


def _backup_slot(state: State) -> str:
    return f"backup/{state.data['device_id']}/config.tar.gz"


def make_config_backup(home: Path | None = None) -> tuple[bytes, list[str]]:
    import io
    import tarfile
    home = home or Path.home()
    buf, names = io.BytesIO(), []
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=9) as tar:
        for rel in BACKUP_PATHS:
            src = home / rel
            files = [src] if src.is_file() else sorted(f for f in src.rglob("*") if f.is_file()) if src.is_dir() else []
            for f in files:
                parts = f.relative_to(home).parts
                if any(p in BACKUP_SKIP_DIRS for p in parts[:-1]) or f.stat().st_size > 1_000_000 \
                        or f.name.startswith("retro-sync-state"):
                    continue
                tar.add(f, arcname=f.relative_to(home).as_posix(), recursive=False)
                names.append(f.relative_to(home).as_posix())
    return buf.getvalue(), names


def cmd_backup(_args: argparse.Namespace) -> None:
    state = State()
    base = first_working_server(state)
    data, names = make_config_backup()
    if not names:
        print("backup: no settings files found on this device")
        return
    if len(data) > BACKUP_MAX:
        sys.exit(f"backup: {len(data) / 1e6:.1f} MB is too big for one upload - tell Claude which folder grew")
    meta = call(state, base, "POST", f"/v1/retro/saves/put?slot={_q(_backup_slot(state))}", data)
    state.data["last_backup"] = time.time()
    state.save()
    print(f"backup: {len(names)} settings files saved on the Homelab (version {meta['version']}, {len(data) // 1024} KB)")


def cmd_restore_backup(args: argparse.Namespace) -> None:
    """Put every settings file back. The files it replaces go into one local undo archive first."""
    import io
    import tarfile
    state = State()
    base = first_working_server(state)
    slot = args.slot or _backup_slot(state)
    path = (f"/v1/retro/saves/get_version?slot={_q(slot)}&version={args.version}" if args.version
            else f"/v1/retro/saves/get?slot={_q(slot)}")
    data = call(state, base, "GET", path)
    home = Path.home()
    undo = HERE / f"restore-undo-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        members = [m for m in tar.getmembers()
                   if m.isfile() and not m.name.startswith("/") and ".." not in Path(m.name).parts]
        with tarfile.open(undo, "w:gz") as u:
            for m in members:
                if (home / m.name).is_file():
                    u.add(home / m.name, arcname=m.name)
        for m in members:
            dest = home / m.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            src = tar.extractfile(m)
            if src is None:
                continue
            tmp = dest.with_name(dest.name + ".new")
            tmp.write_bytes(src.read())
            os.replace(tmp, dest)
    print(f"restore: {len(members)} settings files put back; the old ones are in {undo.name}."
          " Restart EmulationStation (or the handheld) to use them.")


# --- discovery + 8-digit code pairing (idea 2)
def _local_ip() -> str:
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))  # no packet is sent; it just picks the Wi-Fi interface
        return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


def discover(port: int = 8791, timeout: float = 0.7) -> list[dict[str, Any]]:
    """Homelab servers on this Wi-Fi (asks every address of the /24 for /lan/hello, 64 at a time)."""
    from concurrent.futures import ThreadPoolExecutor
    ip = _local_ip()
    if not ip:
        return []
    net = ".".join(ip.split(".")[:3])

    def hello(host: str) -> dict[str, Any] | None:
        url = f"http://{host}:{port}"
        try:
            with urllib.request.urlopen(url + "/lan/hello", timeout=timeout) as r:
                d = json.loads(r.read())
            return {"url": url, "name": d.get("app") or "Homelab", "pairing": bool(d.get("salt"))} if d.get("fp") else None
        except Exception:  # noqa: BLE001
            return None

    with ThreadPoolExecutor(64) as ex:
        found = [r for r in ex.map(hello, [f"{net}.{i}" for i in range(1, 255)]) if r]
    return found


# --- PC games on the handheld (PortMaster ports): found by what their save folder holds, so the port's own folder
# name doesn't matter. Same ids and layout as the server's pc_game_saves.GAMES, so the PC's copy and the port share it.
# games that keep their saves next to the program: only these files are saves, the rest of the folder is the game
GAME_SAVE_GLOBS = {"blacksouls": ["Save*.rvdata2"]}
PORT_SAVE_SIGNS = {
    "stardewvalley": ("Saves", lambda d: any((s / "SaveGameInfo").is_file() for s in d.iterdir() if s.is_dir())),
    "terraria": ("Terraria", lambda d: (d / "Players").is_dir() and any((d / "Players").glob("*.plr"))),
    "celeste": ("Saves", lambda d: any(d.glob("*.celeste"))),
    "undertale": ("UNDERTALE", lambda d: (d / "undertale.ini").is_file() or (d / "file0").is_file()),
    "deltarune": ("DELTARUNE", lambda d: any(d.glob("filech*"))),
    "balatro": ("Balatro", lambda d: (d / "settings.jkr").is_file()),
}

# Games whose save FOLDER name varies between ports, found instead by a distinctive save FILE anywhere
# under the ports tree; the folder HOLDING that file becomes the slot. 2026-12-22 (owner: "sync the save
# files to each other ... games like Celeste and The Binding of Isaac"). The id matches the server's
# pc_game_saves.GAMES, so the handheld port and the desktop copy share one slot namespace.
PORT_SAVE_FILE_SIGNS = {
    "isaac": "persistentgamedata*.dat",   # The Binding of Isaac: Rebirth (tboirebirth port)
}


def detect_game_saves(state: State) -> list[str]:
    """Register PortMaster ports' save folders that aren't known yet (game id -> folder). Never replaces a choice."""
    known = state.data.setdefault("game_saves", {})
    added = []
    roots = [p for p in (Path("/roms/ports"), Path("/roms2/ports"), Path("/storage/roms/ports"), Path.home() / ".local/share")
             if p.is_dir()]
    for game, (dirname, sign) in PORT_SAVE_SIGNS.items():
        if game in known:
            continue
        for root in roots:
            hit = None
            for d in root.glob(f"**/{dirname}"):
                if len(d.relative_to(root).parts) > 6 or not d.is_dir():
                    continue
                try:
                    if sign(d):
                        hit = d
                        break
                except OSError:
                    continue
            if hit:
                known[game] = str(hit)
                added.append(game)
                print(f"  games: found {game} saves in {hit} - they sync with the Homelab now")
                break
    for game, pat in PORT_SAVE_FILE_SIGNS.items():
        if game in known:
            continue
        for root in roots:
            hit = None
            for f in root.glob(f"**/{pat}"):
                if len(f.relative_to(root).parts) > 7 or not f.is_file():
                    continue
                hit = f.parent
                break
            if hit:
                known[game] = str(hit)
                added.append(game)
                print(f"  games: found {game} saves in {hit} - they sync with the Homelab now")
                break
    if added:
        state.save()
    return added


def _report(state: State, base: str) -> None:
    """Battery, free space and app version for the phone's Handhelds page (idea 18). Never fails a sync."""
    try:
        pct, charging = battery()
        usage = shutil.disk_usage(rom_root(state)) if rom_root(state).exists() else None
        app = hashlib.sha256((HERE / "retro-sync-client.py").read_bytes()).hexdigest()[:10]
        body = {"battery": pct if pct is not None else -1, "charging": charging, "free": usage.free if usage else 0,
                "total": usage.total if usage else 0, "app": app, "platform": state.data.get("platform") or "",
                "clock_ok": time.time() > (CLOCK_YEAR_FLOOR - 1970) * 365.25 * 86400}
        try:
            body.update(report_extra(state))   # 2026-12-17: Wi-Fi, temperature, health, profile for the phone
        except Exception:  # noqa: BLE001
            pass
        call(state, base, "POST", "/v1/retro/report", json.dumps(body).encode())
        unsent = state.data.get("playtime_unsent") or {}
        if unsent:
            call(state, base, "POST", "/v1/retro/playtime", json.dumps({"minutes": unsent}).encode())
            state.data["playtime_unsent"] = {}
    except Exception:  # noqa: BLE001 - an older server has no /v1/retro/report
        pass


def cmd_conflicts(_args: argparse.Namespace) -> None:
    """JSON list of save conflicts waiting for a choice (the app's Saves tab)."""
    state = State()
    live = [c for c in state.data.get("conflicts", []) if Path(c.get("backup", "")).exists()]
    state.data["conflicts"] = live
    state.save()
    print(json.dumps(live))


def cmd_resolve(args: argparse.Namespace) -> None:
    """keep `local` (this device's older copy becomes the newest everywhere) or `server` (the newer one stays)."""
    state = State()
    conflicts = state.data.get("conflicts", [])
    c = next((x for x in conflicts if x["slot"] == args.slot), None)
    if c is None:
        sys.exit("no such conflict")
    backup, dest = Path(c["backup"]), Path(c["file"])
    if args.keep == "local":
        data = backup.read_bytes()
        base = first_working_server(state)
        meta = call(state, base, "POST", f"/v1/retro/saves/put?slot={urllib.parse.quote(c['slot'])}", data)
        shutil.copy2(dest, dest.with_suffix(dest.suffix + f".replaced-{int(time.time())}"))   # never lose a save
        dest.write_bytes(data)
        state.data["save_versions"][c["slot"]] = {"version": meta["version"], "pushed_sha256": hashlib.sha256(data).hexdigest()}
        print(f"kept this device's save (now version {meta['version']} everywhere)")
    else:
        print("kept the newer save from " + (c.get("from") or "the other device"))
    backup.unlink(missing_ok=True)
    state.data["conflicts"] = [x for x in conflicts if x is not c]
    state.save()


# ----------------------------------------------------------------------------- check-up (2026-12-17, ideas 11, 12, 14)
BIOS_DIRS = (Path("/roms/bios"), Path("/roms2/bios"), Path.home() / "bios")
NOT_SYSTEMS = {"bios", "ports", "tools", "bgmusic", "videos", "themes", "homelab-retro", "screenshots", "backup", "images"}


def _local_roms(root: Path) -> dict[str, list[Path]]:
    out: dict[str, list[Path]] = {}
    if not root.is_dir():
        return out
    for d in root.iterdir():
        if d.is_dir() and d.name.lower() not in NOT_SYSTEMS and not d.name.startswith("."):
            out[d.name] = [f for f in d.iterdir() if f.is_file() and f.suffix.lower() not in ROM_EXTS_SKIP
                           and not f.name.startswith(".") and not f.name.endswith(".part")
                           and not re.search(r"\.(conflict|replaced|before)-|\.bak$|\.before-restore$|\.state\d*$", f.name)]
    return out


def cmd_checkup(_args: argparse.Namespace) -> None:
    """One JSON answer for the app's "Check this handheld": BIOS files (the server's list of what each system needs vs
    what is here), games only on this handheld (not backed up), and games that could go to free space."""
    state = State()
    base = first_working_server(state)
    root = rom_root(state)
    local = _local_roms(root)
    bios_here = {f.name.lower() for d in BIOS_DIRS if d.is_dir() for f in d.rglob("*") if f.is_file()}
    bios = []
    for sys_row in call(state, base, "GET", "/v1/retro/bios/status").get("systems", []):
        if sys_row.get("system") not in local and sys_row.get("id") not in local:
            continue
        for b in sys_row.get("files") or sys_row.get("rows") or []:
            name = str(b.get("file") or b.get("name") or "")
            bios.append({"system": sys_row.get("system") or sys_row.get("id"), "name": name, "note": b.get("note", ""),
                         "need": b.get("need"), "server": b.get("state"), "here": name.lower() in bios_here})
    only_here, space = [], []
    played = state.data.get("playtime", {})
    cut = time.time() - 90 * 86400
    for system, files in local.items():
        try:
            r = call(state, base, "GET", f"/v1/retro/games?system={_q(system)}&limit=5000")
            on_server = {g.get("rom") or g.get("name") for g in (r.get("games") or r.get("items") or [])}
        except AgentError:
            on_server = set()
        for f in files:
            if f.name not in on_server:
                only_here.append({"system": system, "name": f.name, "size": f.stat().st_size})
                continue
            # (14) safe to remove: on the server, not opened in 90 days, no save written in 90 days
            saves = [x for x in f.parent.glob(glob_escape(f.stem) + ".*") if x.suffix.lower() in (".srm", ".sav", ".state")]
            last = max([f.stat().st_atime] + [x.stat().st_mtime for x in saves])
            if last < cut and f"{system}/{f.name}" not in played:
                space.append({"system": system, "name": f.name, "size": f.stat().st_size})
    space.sort(key=lambda x: -x["size"])
    print(json.dumps({"bios": bios, "only_here": only_here, "space": space[:60], "free": free_bytes(root)}))


def glob_escape(s: str) -> str:
    return re.sub(r"([*?\[])", r"[\1]", s)


# ----------------------------------------------------------------------------- box art in the game menus (idea 13)
def cmd_gamelist_art(args: argparse.Namespace) -> None:
    """EmulationStation shows box art from each system's gamelist.xml (<image>./images/<rom>.png</image>). Art comes
    from the Homelab (which fetches it from libretro); gamelist.xml is backed up once (.bak) and only <image> is added."""
    import xml.etree.ElementTree as ET
    state = State()
    base = first_working_server(state)
    root = rom_root(state)
    added = 0
    for system, files in _local_roms(root).items():
        if args.system and system != args.system:
            continue
        gl = root / system / "gamelist.xml"
        try:
            tree = ET.parse(gl) if gl.exists() else ET.ElementTree(ET.Element("gameList"))
        except ET.ParseError:
            print(f"  {system}: gamelist.xml unreadable, left alone")
            continue
        top = tree.getroot()
        games = {g.findtext("path", ""): g for g in top.findall("game")}
        changed = False
        for f in files:
            rel = f"./{f.name}"
            g = games.get(rel)
            if g is not None and (g.findtext("image") or "").strip():
                continue
            img = root / system / "images" / (f.stem + ".jpg")
            if not img.exists():
                try:
                    data = call(state, base, "GET", f"/v1/retro/art?system={_q(system)}&rom={_q(f.name)}&wait=8")
                except AgentError:
                    continue
                if not isinstance(data, (bytes, bytearray)) or data[:2] != b"\xff\xd8":
                    continue
                img.parent.mkdir(exist_ok=True)
                img.write_bytes(data)
            if g is None:
                g = ET.SubElement(top, "game")
                ET.SubElement(g, "path").text = rel
                ET.SubElement(g, "name").text = re.sub(r"\s*[(\[].*$", "", f.stem) or f.stem
            el = g.find("image")
            if el is None:
                el = ET.SubElement(g, "image")
            el.text = f"./images/{img.name}"
            changed, added = True, added + 1
        if changed:
            if gl.exists() and not gl.with_suffix(".xml.bak").exists():
                shutil.copy2(gl, gl.with_suffix(".xml.bak"))
            tree.write(gl, encoding="utf-8", xml_declaration=True)
    print(f"box art: added to {added} game(s) - restart EmulationStation to see it")


# ----------------------------------------------------------------------------- PortMaster ports (idea 16)
def ports_dir() -> Path:
    for d in (Path("/roms/ports"), Path("/roms2/ports"), Path.home() / "ports"):
        if d.is_dir():
            return d
    return Path("/roms/ports")


def portmaster_home() -> Path | None:
    """Where this handheld's PortMaster lives (it keeps runtimes like mono in <here>/libs)."""
    for d in (Path("/roms/ports/PortMaster"), Path("/roms2/ports/PortMaster"), Path("/opt/system/Tools/PortMaster"),
              Path("/roms/tools/PortMaster"), Path("/roms2/tools/PortMaster"), Path.home() / ".local/share/PortMaster",
              Path("/userdata/roms/ports/PortMaster")):
        if (d / "PortMaster.sh").exists() or (d / "pugwash").exists() or (d / "libs").is_dir():
            return d
    return None


def _pm_dest(dest_root: Path, rel: str) -> Path:
    """Staged "PortMaster/libs/x.squashfs" goes to the real PortMaster's libs; everything else under the ports folder."""
    if rel.startswith("PortMaster/"):
        home = portmaster_home()
        if home is not None:
            return home / rel[len("PortMaster/"):]
    return dest_root / rel


def _port_name(path: str) -> str:
    top = path.split("/", 1)[0]
    return top[:-3] if top.lower().endswith(".sh") else top


def cmd_portmaster(args: argparse.Namespace) -> None:
    """Copy the ports staged on the Homelab (Games/Retro/portmaster/ports) to this handheld's Ports. Only new or
    changed files; nothing here is ever deleted. Home Wi-Fi / Tailscale only (they are games).
    2026-12-18 (I7): `--list` prints the ports (name, size, here); `--only NAME` copies just that port."""
    state = State()
    base = first_private_server(state)
    files = call(state, base, "GET", "/v1/retro/portmaster/files")["files"]
    dest_root = ports_dir()
    # a port is a launcher script (Name.sh) + its folder (often a different, short name): read each launcher to see which
    # folder it uses, so the pair is listed - and copied - as one game
    folders = {f["path"].split("/", 1)[0] for f in files if "/" in f["path"]}
    owner: dict[str, str] = {}
    starters: dict[str, str] = {}
    for f in files:
        if "/" not in f["path"] and f["path"].lower().endswith(".sh"):
            try:
                txt = call(state, base, "GET", f"/v1/retro/portmaster/file?path={_q(f['path'])}&offset=0&length=65536")
                txt = txt.decode(errors="replace") if isinstance(txt, bytes) else str(txt)
            except Exception:  # noqa: BLE001
                continue
            starters[_port_name(f["path"]).lower()] = txt
            used = [d for d in folders if d != "PortMaster" and (f"/{d}" in txt or f"{d}/" in txt)]
            for d in used:
                owner.setdefault(d, _port_name(f["path"]))

    def group(path: str) -> str:
        return owner.get(path.split("/", 1)[0], _port_name(path))
    if getattr(args, "list", False):
        ports: dict[str, dict[str, Any]] = {}
        for f in files:
            n = group(f["path"])
            d = ports.setdefault(n, {"name": n, "size": 0, "files": 0, "here": 0})
            d["size"] += int(f["size"])
            d["files"] += 1
            dst = _pm_dest(dest_root, f["path"])
            d["here"] += int(dst.exists() and dst.stat().st_size == f["size"])
        print(json.dumps(sorted(ports.values(), key=lambda d: d["name"].lower())))
        return
    only = {o.lower() for o in (getattr(args, "only", None) or [])}
    if only:
        text = "".join(t for n, t in starters.items() if n in only)   # names the runtime it needs (mono, godot, ...)
        files = [f for f in files if group(f["path"]).lower() in only
                 or (f["path"].startswith("PortMaster/libs/") and text and Path(f["path"]).stem in text)]
        if not files:
            sys.exit("no such port on the Homelab")
    need = [f for f in files if not (_pm_dest(dest_root, f["path"]).exists() and _pm_dest(dest_root, f["path"]).stat().st_size == f["size"])]
    total = sum(f["size"] for f in need)
    if total + SPACE_MARGIN > free_bytes(dest_root.parent if dest_root.parent.exists() else Path("/")):
        sys.exit(f"not enough room for {total / 1e9:.1f} GB of ports")
    got = 0
    _progress(0, total, "bytes", f"{len(need)} files")
    n_done, n_all = 0, len(need)

    def counted(n: int, _name: str) -> None:
        nonlocal got, n_done
        got += n
        n_done += 1
        _progress(got, total, "bytes", f"file {n_done} of {n_all}")
    with KeepAwake():
        need = _fetch_bundles(state, base, "/v1/retro/portmaster/bundle", {}, need, lambda p: _pm_dest(dest_root, p), counted)
        for i, f in enumerate(need, 1):
            dest = _pm_dest(dest_root, f["path"])
            dest.parent.mkdir(parents=True, exist_ok=True)
            part = dest.with_name(dest.name + ".part")
            off = 0
            with part.open("wb") as fh:
                while True:
                    data = call(state, base, "GET", f"/v1/retro/portmaster/file?path={_q(f['path'])}&offset={off}&length={ROM_CHUNK_LAN}")
                    fh.write(data)
                    off += len(data)
                    got += len(data)
                    _progress(got, total, "bytes", f"file {n_done + i} of {n_all}")
                    if len(data) < ROM_CHUNK_LAN:
                        break
            os.replace(part, dest)
            if dest.suffix == ".sh":
                dest.chmod(0o755)
            print(f"  [{i}/{len(need)}] {f['path']}", flush=True)
    print(f"ports: {n_all} file(s) copied, {len(files) - n_all} already here")


# ----------------------------------------------------------------------------- PC games (2026-12-18)
# Owner: "a section for PC games, for downloading and playing through Steam on the R6, or adding with PortMaster files
# on the R36H automatically". A handheld with Steam (Retroid R6, Armada: ARM Proton/FEX) plays the Steam copy - Steam
# installs it from the owner's own library - or copies a Homelab-only game and adds it to Steam as a non-Steam game.
# A handheld without Steam (R36H) gets the PortMaster port the Homelab prepares; new ports copy by themselves on sync.
def has_steam() -> bool:
    return shutil.which("steam") is not None


def steam_library_dirs() -> list[Path]:
    roots = [Path.home() / ".local/share/Steam", Path.home() / ".steam/steam"]
    out: list[Path] = []
    for r in roots:
        vdf = r / "steamapps/libraryfolders.vdf"
        for m in re.finditer(r'"path"\s+"([^"]+)"', _read(vdf)):
            out.append(Path(m.group(1)))
        out.append(r)
    seen, uniq = set(), []
    for d in out:
        k = str(d.resolve()) if d.exists() else str(d)
        if k not in seen and (d / "steamapps").is_dir():
            seen.add(k)
            uniq.append(d)
    return uniq


def steam_installed() -> dict[int, str]:
    """{appid: name} of every Steam game installed here (fully downloaded)."""
    out: dict[int, str] = {}
    for lib in steam_library_dirs():
        for acf in (lib / "steamapps").glob("appmanifest_*.acf"):
            t = _read(acf)
            m_id, m_name = re.search(r'"appid"\s+"(\d+)"', t), re.search(r'"name"\s+"([^"]+)"', t)
            flags = re.search(r'"StateFlags"\s+"(\d+)"', t)
            if m_id and m_name and (not flags or int(flags.group(1)) & 4):
                out[int(m_id.group(1))] = m_name.group(1)
    return out


def steam_open(url: str) -> bool:
    """steam://... in the running Steam client (starts Steam if it isn't running)."""
    try:
        subprocess.Popen(["steam", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


def pc_games_dir(state: State) -> Path:
    """Where copied PC games go: next to the ROMs on the card (lots of room), else ~/Games/PC."""
    r = rom_root(state)
    for base in (r.parent.parent if r.parent.name == "Emulation" else r.parent, Path.home()):
        if base.is_dir() and os.access(base, os.W_OK):
            return base / "Games" / "PC"
    return Path.home() / "Games" / "PC"


def pc_list(state: State) -> list[dict[str, Any]]:
    base = first_working_server(state)
    rows = call(state, base, "GET", "/v1/retro/pc-games").get("games") or []
    steam = has_steam()
    inst = steam_installed() if steam else {}
    local = pc_games_dir(state)
    ports = ports_dir()
    for r in rows:
        r["steam_here"] = bool(r.get("appid")) and int(r["appid"]) in inst
        d = local / r["folder"] if r.get("folder") else None
        r["copied"] = bool(d) and (d / COPIED_MARK).exists()   # only a copy that finished (a stopped one can be continued)
        r["port_here"] = bool(r.get("port")) and any(ports.glob(Path(r["port"]).stem.split(".")[0] + "*")) if ports.is_dir() else False
    if steam:   # Steam games installed here that the Homelab doesn't list: still playable from this tab
        known = {int(r.get("appid") or 0) for r in rows}
        for aid, name in sorted(inst.items(), key=lambda kv: kv[1].lower()):
            if aid not in known and not re.search(r"Proton|Steam Linux Runtime|Steamworks|FEX|Redistributable", name):
                rows.append({"id": f"steam-{aid}", "title": name, "status": "ready", "appid": aid, "steam_here": True,
                             "header": f"https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{aid}/header.jpg",
                             "only_here": True})
    return rows


# 2026-12-24: the PC page of Homelab Home. The quick panel's Homelab plugin prints this for it.
PC_WORK = Path("/dev/shm/homelab-pc.json")   # what `pc take` is doing now: {id, pid, step, percent}
MOONLIGHT = {"id": "moonlight", "port": "moonlightnew.zip", "items": ["Moonlight New.sh", "moonlightnew"]}


def _port_here(items: list[str]) -> str:
    """The start script of a port that is on this console, or ""."""
    d = ports_dir()
    sh = next((i for i in items if i.lower().endswith(".sh")), "")
    return str(d / sh) if sh and (d / sh).is_file() and all((d / i).exists() for i in items) else ""


def pc_work() -> dict[str, Any]:
    try:
        w = json.loads(PC_WORK.read_text())
        os.kill(int(w["pid"]), 0)
        return w
    except PermissionError:
        return w
    except (OSError, ValueError, KeyError):
        return {}


def pc_library(state: State, base: str, gid: str = "") -> list[dict[str, Any]]:
    """The PC's Steam games and the Homelab's downloads, with what this console already has."""
    rows = call(state, base, "GET", "/v1/retro/pc-library" + (f"?id={_q(gid)}" if gid else ""))["games"]
    for r in rows:
        r["here"] = _port_here(r.get("items") or [])
    return rows


def pc_picture(state: State, base: str, appid: int, kind: str, dest: Path) -> bool:
    data = call(state, base, "GET", f"/v1/retro/pc-library/picture?appid={int(appid)}&kind={kind}")
    if not isinstance(data, bytes) or not data.startswith(b"\xff\xd8"):
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(f".{os.getpid()}")
    part.write_bytes(data)
    part.replace(dest)
    return True


def _pc_take(state: State, gid: str) -> None:
    """Has the Homelab prepare a game's port, waits for it and copies it here."""
    if pc_work():
        sys.exit("another game is being prepared, try again after it")

    def step(text: str, percent: int = -1) -> None:
        t = PC_WORK.with_suffix(".new")
        t.write_text(json.dumps({"id": gid, "pid": os.getpid(), "step": text, "percent": percent}))
        t.replace(PC_WORK)
    base = first_private_server(state)
    try:
        step("Asking the Homelab")
        if gid == MOONLIGHT["id"]:
            items = MOONLIGHT["items"]

            def ask() -> dict[str, Any]:
                rows = call(state, base, "GET", "/v1/retro/portmaster/catalog?q=moonlightnew")["ports"]
                r = next((x for x in rows if x["port"] == MOONLIGHT["port"]), {})
                return {"state": "ready"} if r.get("staged") else r.get("job") or {}
            if ask().get("state") != "ready":
                call(state, base, "POST", "/v1/retro/portmaster/get", json.dumps({"port": MOONLIGHT["port"]}).encode())
        else:
            row = next(iter(pc_library(state, base, gid)), None)
            if row is None:
                sys.exit("that game is not on the Homelab any more")
            items = row["items"]

            def ask() -> dict[str, Any]:
                r = next(iter(pc_library(state, base, gid)), {})
                return {"state": "ready"} if r.get("staged") else r.get("job") or {}
            job = call(state, base, "POST", "/v1/retro/pc-library/take", json.dumps({"id": gid}).encode())
            if job.get("state") == "error":
                sys.exit(str(job.get("why") or "the Homelab could not prepare it"))
        end = time.time() + 3 * 3600
        while (job := ask()).get("state") != "ready":
            if job.get("state") in ("error", "waiting"):
                sys.exit(str(job.get("why") or "the Homelab could not prepare it"))
            if time.time() > end:
                sys.exit("the Homelab took too long")
            s = str(job.get("step") or "preparing")
            step(s[0].upper() + s[1:])
            time.sleep(4)
        step("Copying to this console", 0)
        shown = globals()["_progress"]

        def progress(done: float, total: float, unit: str = "", label: str = "") -> None:
            step("Copying to this console", int(done * 100 / total) if total else 0)
            shown(done, total, unit, label)
        globals()["_progress"] = progress
        names = [i[:-3] if i.lower().endswith(".sh") else i for i in items]
        cmd_portmaster(argparse.Namespace(only=names))
        if not _port_here(items):
            sys.exit("not all of it arrived, try again")
        print("it is in Ports now")
    finally:
        PC_WORK.unlink(missing_ok=True)


def _main_program(folder: Path, name: str = "") -> Path | None:
    """The game's own program: a Linux launcher if there is one, else the .exe that best fits (its name, then how near
    the top it is, then size) - never an installer, crash reporter or helper."""
    bad = re.compile(r"unins|setup|install|crash|redist|launcher_?helper|ue4prereq|dotnet|elevate|notification_helper", re.I)
    for pat in ("*.sh", "*.x86_64"):
        c = [p for p in folder.glob(pat) if not bad.search(p.name)]
        if c:
            return c[0]

    def norm(t: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", t.lower())
    want = norm(name or folder.name)
    best: tuple[tuple[int, int, int], Path] | None = None
    for p in folder.rglob("*"):
        rel = p.relative_to(folder)
        if p.suffix.lower() != ".exe" or len(rel.parts) > 7 or bad.search(p.name) or not p.is_file() \
                or any(re.search(r"redist|crack", d, re.I) for d in rel.parts[:-1]):
            continue
        n = norm(p.stem)
        score = (0 if n and want and (n in want or want in n) else 1, len(rel.parts), -p.stat().st_size)
        if best is None or score < best[0]:
            best = (score, p)
    return best[1] if best else None


# 2026-12-18 (owner: "unpack and then add it when I download to the R6"): the R6's 7-Zip has no RAR support, its
# libarchive does (.rar, .zip, .7z). Only plain files inside the game's folder are written; nothing is run.
PC_ARCHIVES = (".rar", ".zip", ".7z")
UNPACKED_MARK = ".homelab-unpacked.json"
COPIED_MARK = ".homelab-copied"   # every file arrived


def _archive_sets(folder: Path) -> list[list[Path]]:
    """The archives at the top of a game's folder, the parts of a multi-part one together and in order."""
    sets: dict[str, list[Path]] = {}
    for f in folder.iterdir():
        if f.is_file() and f.suffix.lower() in PC_ARCHIVES:
            sets.setdefault(re.sub(r"\.part\d+(?=\.rar$)", "", f.name, flags=re.I).lower(), []).append(f)

    def part(f: Path) -> int:
        m = re.search(r"\.part(\d+)\.rar$", f.name, re.I)
        return int(m.group(1)) if m else 0
    return [sorted(v, key=part) for _, v in sorted(sets.items())]


def _unpack(files: list[Path], dest: Path, label: str = "unpacking") -> int:
    import ctypes
    import ctypes.util
    la = ctypes.CDLL(ctypes.util.find_library("archive") or "libarchive.so.13")
    vp = ctypes.c_void_p
    for fn, res, argt in (("archive_read_new", vp, []), ("archive_read_support_filter_all", ctypes.c_int, [vp]),
                          ("archive_read_support_format_all", ctypes.c_int, [vp]),
                          ("archive_read_open_filenames", ctypes.c_int, [vp, ctypes.POINTER(ctypes.c_char_p), ctypes.c_size_t]),
                          ("archive_read_next_header", ctypes.c_int, [vp, ctypes.POINTER(vp)]),
                          ("archive_entry_pathname_utf8", ctypes.c_char_p, [vp]), ("archive_entry_pathname", ctypes.c_char_p, [vp]),
                          ("archive_entry_filetype", ctypes.c_uint, [vp]), ("archive_entry_hardlink", ctypes.c_char_p, [vp]),
                          ("archive_read_data", ctypes.c_ssize_t, [vp, vp, ctypes.c_size_t]),
                          ("archive_filter_bytes", ctypes.c_int64, [vp, ctypes.c_int]),
                          ("archive_error_string", ctypes.c_char_p, [vp]), ("archive_read_free", ctypes.c_int, [vp])):
        f = getattr(la, fn)
        f.restype, f.argtypes = res, argt
    ar = la.archive_read_new()

    def err() -> RuntimeError:
        return RuntimeError(f"could not unpack {files[0].name}: {(la.archive_error_string(ar) or b'unknown error').decode(errors='replace')}")
    total, n, root, buf = sum(f.stat().st_size for f in files), 0, dest.resolve(), ctypes.create_string_buffer(1 << 20)
    try:
        la.archive_read_support_filter_all(ar)
        la.archive_read_support_format_all(ar)
        names = (ctypes.c_char_p * (len(files) + 1))(*[os.fsencode(f) for f in files], None)
        if la.archive_read_open_filenames(ar, names, 1 << 20) != 0:
            raise err()
        ent = vp()
        while True:
            r = la.archive_read_next_header(ar, ctypes.byref(ent))
            if r == 1:
                return n
            if r < -20:      # -20 is only a warning
                raise err()
            raw = la.archive_entry_pathname_utf8(ent) or la.archive_entry_pathname(ent) or b""
            rel = raw.decode("utf-8", "replace").replace("\\", "/")
            if la.archive_entry_filetype(ent) != 0o100000 or la.archive_entry_hardlink(ent):
                continue     # folders are made as needed; links are never written
            out = (dest / rel).resolve()
            if not rel or root not in out.parents:
                raise RuntimeError(f"refused path in {files[0].name}: {rel}")
            out.parent.mkdir(parents=True, exist_ok=True)
            with open(out, "wb") as fh:
                while True:
                    got = la.archive_read_data(ar, buf, len(buf))
                    if got < 0:
                        raise err()
                    if got == 0:
                        break
                    if free_bytes(dest) < SPACE_MARGIN:
                        raise RuntimeError("the card is almost full - stopped unpacking")
                    fh.write(memoryview(buf)[:got])
            n += 1
            _progress(min(la.archive_filter_bytes(ar, -1), total), total, "bytes", label)
    finally:
        la.archive_read_free(ar)


def unpack_game(dest: Path) -> None:
    """Unpack the archives of a copied game into its folder, then drop them. Each goes to its own temporary folder first,
    so a broken archive never leaves half a game behind; with several (e.g. an installer and a ready-to-play copy) the
    one with a program that can start is used."""
    sets = _archive_sets(dest)
    if not sets or _main_program(dest):
        return
    tmp, problems = dest / ".unpacking", []
    for files in sorted(sets, key=lambda fs: (not re.search(r"v?\d+\.\d+", fs[0].name), fs[0].name)):
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        print(f"  unpacking {files[0].name}", flush=True)
        try:
            n = _unpack(files, tmp)
            if not _main_program(tmp, dest.name):
                problems.append(f"{files[0].name} has no game program that can start (an installer?)")
                continue
            for c in list(tmp.iterdir()):
                if (dest / c.name).exists():
                    raise RuntimeError(f"{c.name} is already in the game's folder")
                os.replace(c, dest / c.name)
            done = [{"path": f.name, "size": f.stat().st_size} for fs in sets for f in fs]
            (dest / UNPACKED_MARK).write_text(json.dumps(done))   # "update" doesn't fetch these again
            for fs in sets:
                for f in fs:
                    f.unlink()
            print(f"  unpacked {n} files", flush=True)
            return
        except RuntimeError as e:
            problems.append(str(e))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    sys.exit("; ".join(problems))


def _steam_js(code: str) -> Any:
    """Run one line in the local Steam client's own page (its debug port, open on Armada, only reachable from this
    device). Steam's "Browse" window doesn't open on ARM, but its internal "add shortcut" call works."""
    import http.client
    import struct
    pages = json.loads(urllib.request.urlopen("http://127.0.0.1:8080/json", timeout=5).read())
    ws = next(p["webSocketDebuggerUrl"] for p in pages if p.get("title") == "SharedJSContext")
    path = urllib.parse.urlsplit(ws).path
    sock = socket.create_connection(("127.0.0.1", 8080), timeout=25)
    try:
        sock.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:8080\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        rd = sock.makefile("rb")
        if b" 101 " not in rd.readline():
            raise http.client.HTTPException("Steam refused the connection")
        while rd.readline().strip():
            pass
        body = json.dumps({"id": 1, "method": "Runtime.evaluate",
                           "params": {"expression": code, "awaitPromise": True, "returnByValue": True}}).encode()
        mask = os.urandom(4)
        size = bytes([0x80 | len(body)]) if len(body) < 126 else b"\xfe" + struct.pack(">H", len(body))
        sock.sendall(b"\x81" + size + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(body)))
        msg = b""
        while True:
            h = rd.read(2)
            if len(h) < 2:
                raise ConnectionError("Steam closed the connection")
            n = h[1] & 127
            n = struct.unpack(">H", rd.read(2))[0] if n == 126 else struct.unpack(">Q", rd.read(8))[0] if n == 127 else n
            data = rd.read(n)
            if h[0] & 15 not in (0, 1):
                continue
            msg += data
            if h[0] & 128:
                r, msg = json.loads(msg), b""
                if r.get("id") == 1:
                    res = r.get("result") or {}
                    if r.get("error") or res.get("exceptionDetails"):
                        raise RuntimeError(str(r.get("error") or res["exceptionDetails"])[:300])
                    return (res.get("result") or {}).get("value")
    finally:
        sock.close()


def in_steam(program: Path) -> bool:
    """Is this program in Steam's list of non-Steam games (shortcuts.vdf)?"""
    root = Path.home() / ".local/share/Steam/userdata"
    return any(str(program).encode() in f.read_bytes() for f in root.glob("*/config/shortcuts.vdf"))


def _proton_name() -> str:
    """The Proton this handheld already uses most (an ARM one on an ARM handheld)."""
    t = _read(Path.home() / ".local/share/Steam/config/config.vdf")
    i = t.find('"CompatToolMapping"')
    used = re.findall(r'"name"\s+"(proton[^"]*)"', t[i:i + 60000]) if i >= 0 else []
    if os.uname().machine == "aarch64":
        used = [u for u in used if "arm64" in u] or ["proton_11-arm64"]
    return max(sorted(set(used)), key=used.count) if used else "proton_experimental"


def add_to_steam(name: str, program: Path) -> str:
    """Add a non-Steam game and make sure Steam really saved it. A Windows .exe gets Proton set too. "" = it worked."""
    if in_steam(program):
        return ""
    if program.suffix.lower() != ".exe":
        program.chmod(program.stat().st_mode | 0o111)
    proton = _proton_name() if program.suffix.lower() == ".exe" else ""
    q = json.dumps
    why = ""
    for _ in range(2):
        try:
            _steam_js("(async()=>{const A=SteamClient.Apps;"
                      f"const id=await A.AddShortcut({q(name)},{q(str(program))},{q(str(program.parent))},'');"
                      f"A.SetShortcutName(id,{q(name)});A.SetShortcutExe(id,{q(q(str(program), ensure_ascii=False))});"
                      f"A.SetShortcutStartDir(id,{q(q(str(program.parent), ensure_ascii=False))});"
                      + (f"await new Promise(r=>setTimeout(r,1500));A.SpecifyCompatTool(id,{q(proton)});" if proton else "")
                      + "return id})()")
            why = ""
            break
        except (OSError, StopIteration, ValueError, RuntimeError) as e:
            why = f"Steam isn't ready ({type(e).__name__}: {e})"
            if not subprocess.run(["pgrep", "-x", "steam"], capture_output=True, check=False).stdout:
                steam_open("steam://open/main")   # start it once, then try again
                time.sleep(40)
            else:
                break
    for _ in range(20):
        if in_steam(program):
            return ""
        time.sleep(1)
    return why or "Steam didn't save it"


def finish_pc_game(name: str, dest: Path) -> None:
    """Unpack if needed, find the program, add it to Steam - and say what really happened."""
    unpack_game(dest)
    prog = _main_program(dest, name)
    if not prog:
        sys.exit(f"it is in {dest}, but there is no game program to add to Steam")
    why = add_to_steam(name, prog)
    if why:
        sys.exit(f"{prog.name} is ready, but not added to Steam: {why}")
    print(f"{name} is in Steam now (Library › Non-Steam)", flush=True)


def cmd_pc(args: argparse.Namespace) -> None:
    """pc list | take ID | play APPID | install APPID | get FOLDER | add FOLDER | add-file PROGRAM | port FOLDER"""
    st = State()
    a, x = args.action, args.arg or ""
    if a == "list":
        print(json.dumps(pc_list(st)))
    elif a == "take":
        _pc_take(st, x)
    elif a in ("play", "install", "store"):
        if not x.isdigit():
            sys.exit("which Steam app id?")
        url = {"play": "steam://rungameid/", "install": "steam://install/", "store": "steam://store/"}[a] + x
        print(("opened in Steam: " if steam_open(url) else "Steam isn't available: ") + url)
    elif a == "add":
        dest = pc_games_dir(st) / x
        if not x or dest.parent != pc_games_dir(st) or not dest.is_dir():
            sys.exit("that game isn't on this handheld")
        with KeepAwake():
            finish_pc_game(x, dest)
    elif a == "add-file":     # right click in the file manager, instead of Steam's Browse button
        prog = Path(x).expanduser().resolve()
        if not x or not prog.is_file():
            sys.exit("which program?")
        why = add_to_steam(prog.stem, prog)
        print(f"{prog.stem} is in Steam now" if not why else f"not added: {why}")
        if why:
            sys.exit(1)
    elif a == "port":
        base = first_working_server(st)
        r = call(st, base, "POST", "/v1/retro/pc-games/port", json.dumps({"folder": x}).encode())
        print("the Homelab is preparing the port - it copies here on the next sync" if r is not None else "asked")
    elif a == "get":
        base = first_private_server(st)
        files = call(st, base, "GET", f"/v1/retro/pcgame/files?folder={_q(x)}")["files"]
        dest = pc_games_dir(st) / x
        mark = dest / UNPACKED_MARK
        try:
            had = {(m["path"], m["size"]) for m in json.loads(mark.read_text())} if mark.exists() else set()
        except (OSError, ValueError, KeyError):
            had = set()
        files = [f for f in files if (f["path"], f["size"]) not in had]   # unpacked here already
        need = [f for f in files if not ((dest / f["path"]).exists() and (dest / f["path"]).stat().st_size == f["size"])]
        total = sum(f["size"] for f in need)
        dest.mkdir(parents=True, exist_ok=True)
        if need:
            (dest / COPIED_MARK).unlink(missing_ok=True)
        if total + SPACE_MARGIN > free_bytes(dest):
            sys.exit(f"not enough room: {total / 1e9:.1f} GB needed, {free_bytes(dest) / 1e9:.1f} GB free")
        done = 0
        n_all = len(need)

        def counted(n: int, _name: str) -> None:
            nonlocal done
            done += n
            _progress(done, total, "bytes", "small files")

        def safe_dest(rel: str) -> Path:
            out = (dest / rel).resolve()
            if dest.resolve() not in out.parents:
                raise ValueError(f"refused path {rel}")
            return out
        with KeepAwake():
            need = _fetch_bundles(st, base, "/v1/retro/pcgame/bundle", {"folder": x}, need, safe_dest, counted)
            print(f"  {n_all - len(need)} small files copied in bundles", flush=True)
            for i, f in enumerate(need, 1):
                out = (dest / f["path"]).resolve()
                if dest.resolve() not in out.parents:
                    continue
                out.parent.mkdir(parents=True, exist_ok=True)
                part = out.with_name(out.name + ".part")
                off = part.stat().st_size if part.exists() else 0   # carry on where a stopped copy left off
                if off > f["size"]:
                    off = 0
                with part.open("ab" if off else "wb") as fh:
                    while off < f["size"] or f["size"] == 0:
                        data = call(st, base, "GET", f"/v1/retro/pcgame/file?folder={_q(x)}&path={_q(f['path'])}"
                                                     f"&offset={off}&length={ROM_CHUNK_LAN}")
                        fh.write(data)
                        off += len(data)
                        _progress(done + off, total, "bytes", f"file {i} of {len(need)}")
                        if len(data) < ROM_CHUNK_LAN:
                            break
                os.replace(part, out)
                done += f["size"]
                if i % 25 == 0 or i == len(need):
                    print(f"  {i}/{len(need)} files · {done / 2**30:.1f} of {total / 2**30:.1f} GB", flush=True)
        missing = [f["path"] for f in files if not (dest / f["path"]).is_file() or (dest / f["path"]).stat().st_size != f["size"]]
        if missing:
            sys.exit(f"{len(missing)} file(s) didn't arrive (e.g. {missing[0]}) - copy again to continue")
        (dest / COPIED_MARK).touch()
        if has_steam():
            with KeepAwake():
                finish_pc_game(x, dest)
        else:
            print(f"copied to {dest}")
    else:
        sys.exit("pc list | play APPID | install APPID | get FOLDER | add FOLDER | add-file PROGRAM | port FOLDER")


def _auto_ports(state: State) -> None:
    """On a handheld without Steam, ports the Homelab prepared copy by themselves on a home-Wi-Fi sync (Sync choices)."""
    if has_steam() or state.data.get("auto_ports") is False:
        return
    try:
        base = first_private_server(state)
        files = call(state, base, "GET", "/v1/retro/portmaster/files")["files"]
        root = ports_dir()
        if any(not (_pm_dest(root, f["path"]).exists() and _pm_dest(root, f["path"]).stat().st_size == f["size"]) for f in files):
            print("  ports: new PC game ports from the Homelab - copying")
            cmd_portmaster(argparse.Namespace())
    except (Exception, SystemExit) as e:  # noqa: BLE001 - never fails a sync (e.g. away from home)
        print(f"  ports: skipped ({e})")


# ----------------------------------------------------------------------------- screenshots to the phone (idea 19)
SHOT_DIRS = (Path("/roms/screenshots"), Path.home() / ".config/retroarch/screenshots", Path.home() / ".config/retroarch32/screenshots",
             # 2026-12-18 (N10): the R6 (Armada) - RetroArch flatpak, DuckStation and Steam's own screenshots
             Path.home() / ".var/app/org.libretro.RetroArch/config/retroarch/screenshots",
             Path.home() / ".local/share/duckstation/screenshots")


def _shot_dirs() -> list[Path]:
    steam = Path.home() / ".local/share/Steam/userdata"
    extra = list(steam.glob("*/760/remote/*/screenshots")) if steam.is_dir() else []
    return [d for d in (*SHOT_DIRS, *extra) if d.is_dir()]


def _send_screenshots(state: State, base: str) -> None:
    """The newest screenshots (RetroArch hotkey) go to the Homelab, so the phone shows what is on the handheld."""
    sent: dict[str, str] = state.data.setdefault("shots_sent", {})
    shots = sorted((f for d in _shot_dirs() for f in (*d.glob("*.png"), *d.glob("*.jpg")) if f.stat().st_size < 3_000_000),
                   key=lambda f: f.stat().st_mtime)[-20:]
    for f in shots:
        key = f"{f.stat().st_mtime:.0f}"
        if sent.get(f.name) == key:
            continue
        try:
            call(state, base, "POST", f"/v1/retro/saves/put?slot={_q('shots/' + state.data['device_id'] + '/' + f.name)}", f.read_bytes())
            sent[f.name] = key
        except AgentError:
            break
    for k in list(sent)[:-50]:
        sent.pop(k, None)


def cmd_discover(_args: argparse.Namespace) -> None:
    found = discover()
    print(json.dumps(found))


def cmd_pair_code(args: argparse.Namespace) -> None:
    lan = args.lan
    if not lan or lan == "auto":
        found = discover()
        if not found:
            sys.exit("No Homelab found on this Wi-Fi. Is the handheld on the same network as the server?")
        lan = next((f["url"] for f in found if f["pairing"]), found[0]["url"])
    code = "".join(ch for ch in args.code if ch.isdigit())
    if not 6 <= len(code) <= 8:
        sys.exit("The code is 6 to 8 digits.")
    cmd_pair(argparse.Namespace(lan=lan, words=code))


# --- status for the app screens
def quickpanel_fits() -> bool:
    """dArkOS / ArkOS on a 64 bit handheld."""
    return Path("/opt/system").is_dir() and Path("/home/ark").is_dir() and os.uname().machine == "aarch64"


def quickpanel_state() -> str:
    """"" = not for this handheld (or its files are not here), else "installed" / "available"."""
    if not quickpanel_fits():
        return ""
    if Path("/etc/systemd/system/quickpanel.service").exists() and Path("/home/ark/quickpanel/qp").exists():
        return "installed"
    return "available" if quickpanel_files() else ""


def quickpanel_files() -> Path | None:
    here = Path(__file__).resolve().parent
    return next((d for d in (here / "quickpanel", here / "pushed" / "quickpanel") if (d / "SHA256SUMS").exists()), None)


# ---- the quick panel's settings. It keeps them in one small text file (name=value) and looks at it every few seconds,
# so this app can read and change them, and the look of both stays the same.
PANEL_CONF = Path("/home/ark/.config/quickpanel/conf")
PANEL_BIN = Path("/home/ark/quickpanel/qp")
TEXT_SIZES = ("normal", "large", "larger")


def panel_conf() -> dict[str, str]:
    try:
        return dict(ln.split("=", 1) for ln in PANEL_CONF.read_text(errors="replace").splitlines() if "=" in ln)
    except OSError:
        return {}


def panel_put(**values: Any) -> bool:
    """Change some of its settings, keep the others."""
    now = panel_conf()
    new = {**now, **{k: str(v) for k, v in values.items()}}
    if new == now:
        return True
    try:
        PANEL_CONF.parent.mkdir(parents=True, exist_ok=True)
        tmp = PANEL_CONF.with_name("conf.app")
        tmp.write_text("".join(f"{k}={v}\n" for k, v in new.items()))
        tmp.replace(PANEL_CONF)
        return True
    except OSError:
        return False


def look_sync(state: State) -> bool:
    """Theme, highlight colour and text size are the same here and in the quick panel. What was changed last wins; if both
    changed, the panel does. True = something changed here."""
    if quickpanel_state() != "installed":
        return False
    panel = panel_conf()
    if panel.get("same") == "0":
        return False
    size = str(state.data.get("text_size") or "")
    mine = {"theme": str(state.data.get("theme") or ""), "accent": str(state.data.get("accent") or ""),
            "text": str(TEXT_SIZES.index(size)) if size in TEXT_SIZES else ""}
    seen = dict(state.data.get("panel_look") or {})
    changed, send = False, {}
    for k, here in mine.items():
        there = panel.get(k, "")
        if there and there != seen.get(k, "") and there != here:
            if k == "text":
                state.data["text_size"] = TEXT_SIZES[int(there)] if there in ("0", "1", "2") else "normal"
            else:
                state.data[k] = there
            seen[k], changed = there, True
        elif here and here != there:
            send[k] = seen[k] = here
        elif here:
            seen[k] = here
    if send and not panel_put(**send):
        return changed
    if seen != (state.data.get("panel_look") or {}):
        state.data["panel_look"] = seen
        state.save()
    return changed


HOME_APP = Path("/home/ark/quickpanel/home/install.sh")   # comes with the quick panel


def homeapp_state() -> str:
    """The menu "Homelab Home": "" = not for this handheld, else "installed" / "available"."""
    if quickpanel_state() != "installed" or not HOME_APP.exists():
        return ""
    there = Path("/etc/systemd/system/emulationstation.service.d/homelab-home.conf").exists()
    return "installed" if there and Path("/home/ark/homelab-home/emulationstation").exists() else "available"


def cmd_homeapp(args: argparse.Namespace) -> None:
    if args.what == "status" or not homeapp_state():
        print(homeapp_state() or "install the quick panel first")
        return
    r = subprocess.run(["sudo", "-n", "sh", str(HOME_APP), *(["remove"] if args.what == "remove" else [])],
                       capture_output=True, text=True, timeout=120)
    if r.returncode:
        sys.exit(((r.stdout + r.stderr).strip().splitlines() or ["it did not work"])[-1][:200])
    print("The console's own menu is back" if args.what == "remove" else "Homelab Home installed")


def cmd_quickpanel(args: argparse.Namespace) -> None:
    if args.what == "status":
        print(quickpanel_state() or "not for this handheld")
        return
    src = Path("/home/ark/quickpanel") if args.what == "remove" else quickpanel_files()
    if not quickpanel_state() or src is None or not (src / "install.sh").exists():
        sys.exit("The quick panel's files are not on this handheld. Update Homelab Retro first.")
    # its installer restarts the console's menu; it moves itself out of the menu's way first
    r = subprocess.run(["sudo", "-n", "sh", str(src / "install.sh"), *(["remove"] if args.what == "remove" else [])],
                       capture_output=True, text=True, timeout=120)
    if r.returncode:
        sys.exit(((r.stdout + r.stderr).strip().splitlines() or ["it did not work"])[-1][:200])
    print("Quick panel removed" if args.what == "remove" else "Quick panel installed: press Start + X")


# ----------------------------------------------------------------------------- startup picture (dArkOS)
# The boot program shows /boot/logo.bmp before anything else runs. It only knows the exact kind of file that is there, so a new
# picture keeps the old file's header and size and changes nothing but the pixels. The console's own picture stays beside it.
LOGO, LOGO_FIRST = Path("/boot/logo.bmp"), Path("/boot/logo-original.bmp")
STARTUP_DIR = HERE / "startup"
_LOGO_WRITE = """set -e; cd "$2"; rm -f logo.new
if [ ! -s logo-original.bmp ]; then cp logo.bmp logo.new; sync; cmp logo.bmp logo.new; mv logo.new logo-original.bmp; fi
cp "$1" logo.new; sync; cmp "$1" logo.new; mv -f logo.new logo.bmp; sync"""


def _logo_shape(data: bytes) -> tuple[int, int, int]:
    """(where the pixels start, width, height) of a plain 24-bit picture stored bottom-up; ValueError for anything else."""
    if len(data) < 54 or data[:2] != b"BM":
        raise ValueError("not a BMP")
    start, (w, h) = int.from_bytes(data[10:14], "little"), (int.from_bytes(data[i:i + 4], "little", signed=True) for i in (18, 22))
    bits, packed = int.from_bytes(data[28:30], "little"), int.from_bytes(data[30:34], "little")
    if bits != 24 or packed or not (w >= h > 100 and w <= 4096) or len(data) < start + ((w * 3 + 3) & ~3) * h:
        raise ValueError("a kind of startup picture this app does not know")
    return start, w, h


def startup_fits() -> bool:
    try:
        _logo_shape((LOGO_FIRST if LOGO_FIRST.exists() else LOGO).read_bytes())
        return Path("/opt/system").is_dir()
    except (OSError, ValueError):
        return False


def _startup_bmp(pid: str) -> bytes:
    """The picture as this console's startup file: fills the screen, the middle stays when the shape differs."""
    os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
    import pygame
    base = (LOGO_FIRST if LOGO_FIRST.exists() else LOGO).read_bytes()
    start, w, h = _logo_shape(base)
    pic = pygame.image.load(str(STARTUP_DIR / f"{pid}.jpg"))
    pic = pygame.Surface.convert_alpha(pic) if pygame.display.get_surface() else pic
    iw, ih = pic.get_size()
    k = max(w / iw, h / ih)
    full = pygame.Surface((iw, ih), 0, 24)
    full.blit(pic, (0, 0))
    big = pygame.transform.smoothscale(full, (max(w, round(iw * k)), max(h, round(ih * k))))
    x, y = (big.get_width() - w) // 2, (big.get_height() - h) // 2
    rgb = pygame.image.tostring(big.subsurface((x, y, w, h)), "RGB")
    row = (w * 3 + 3) & ~3
    out = bytearray(base)
    for line in range(h):
        src = rgb[line * w * 3:(line + 1) * w * 3]
        at = start + (h - 1 - line) * row
        px = bytearray(w * 3)
        px[0::3], px[1::3], px[2::3] = src[2::3], src[1::3], src[0::3]
        out[at:at + w * 3] = px
    return bytes(out)


def _startup_write(data: bytes) -> None:
    if data == LOGO.read_bytes():
        return
    with tempfile.NamedTemporaryFile(suffix=".bmp") as f:
        f.write(data)
        f.flush()
        r = subprocess.run(["sudo", "-n", "sh", "-c", _LOGO_WRITE, "sh", f.name, str(LOGO.parent)], capture_output=True, text=True, timeout=60)
    if r.returncode or LOGO.read_bytes() != data:
        raise RuntimeError((r.stderr.strip().splitlines() or ["the startup picture could not be written"])[-1][:160])


def startup_pictures() -> list[dict[str, Any]]:
    """The ones on this console, in the phone's order."""
    try:
        rows = json.loads((STARTUP_DIR / "list.json").read_text())
    except (OSError, ValueError):
        return []
    return [r for r in rows if (STARTUP_DIR / f"{r['id']}.jpg").exists()]


def startup_sync(state: State, base: str = "") -> int:
    """Fetch new pictures, drop the ones removed on the phone. Returns how many there are."""
    base = base or first_working_server(state)
    rows = [r for r in call(state, base, "GET", "/v1/retro/startup")["pictures"] if re.fullmatch(r"[0-9a-f]{16}", str(r.get("id")))]
    STARTUP_DIR.mkdir(exist_ok=True)
    for r in rows:
        f = STARTUP_DIR / f"{r['id']}.jpg"
        if not f.exists():
            data = call(state, base, "GET", f"/v1/retro/startup/picture?id={r['id']}")
            if hashlib.sha256(data).hexdigest()[:16] != r["id"]:
                raise ValueError("a picture arrived damaged")
            f.with_suffix(".part").write_bytes(data)
            os.replace(f.with_suffix(".part"), f)
    keep = {r["id"] for r in rows}
    for f in STARTUP_DIR.glob("*.jpg"):
        if f.stem not in keep:
            f.unlink(missing_ok=True)
    tmp = STARTUP_DIR / "list.part"
    tmp.write_text(json.dumps([{"id": r["id"], "name": str(r.get("name") or "Picture")[:40]} for r in rows]))
    os.replace(tmp, STARTUP_DIR / "list.json")
    return len(rows)


def startup_draw(state: State) -> str:
    """Random: another one of the ticked pictures for the next start. Returns its name, "" when none is ticked."""
    out = set(state.data.get("startup_out") or [])
    rows = [r for r in startup_pictures() if r["id"] not in out]
    if not rows:
        return ""
    other = [r for r in rows if r["id"] != state.data.get("startup_pick")] or rows
    r = other[int.from_bytes(os.urandom(4), "little") % len(other)]
    _startup_write(_startup_bmp(r["id"]))
    state.data["startup_pick"] = r["id"]
    state.save()
    return r["name"]


def _startup_boot() -> None:
    """Once per start: the picture for the next one."""
    st, now = State(), _read(Path("/proc/sys/kernel/random/boot_id"))
    if st.data.get("startup_mode") != "random" or st.data.get("startup_boot") == now:
        return
    st.data["startup_boot"] = now
    st.save()
    startup_draw(st)


def cmd_startup(args: argparse.Namespace) -> None:
    state = State()
    if not startup_fits():
        sys.exit("The startup picture can't be changed on this handheld.")
    try:
        if args.what == "sync":
            n = startup_sync(state)
            print(f"{n} picture{'' if n == 1 else 's'}")
        elif args.what == "original":
            if LOGO_FIRST.exists():
                _startup_write(LOGO_FIRST.read_bytes())
            state.data["startup_mode"] = "original"
            state.save()
            print("The original startup picture is back")
        elif args.what == "use":
            row = next((r for r in startup_pictures() if r["id"] == args.id), None)
            if row is None:
                sys.exit("That picture is not on this handheld.")
            _startup_write(_startup_bmp(row["id"]))
            state.data.update(startup_mode="one", startup_pick=row["id"])
            state.save()
            print(f"{row['name']}: shown from the next start")
        elif args.what == "random":
            state.data["startup_mode"] = "random"
            state.save()
            print("A random one of the ticked pictures at every start" if startup_draw(state) else "Tick at least one picture")
        else:
            print(json.dumps({"mode": state.data.get("startup_mode") or "original", "pick": state.data.get("startup_pick"),
                              "out": state.data.get("startup_out") or [], "pictures": startup_pictures()}))
    except (AgentError, OSError, ValueError, RuntimeError, ImportError, subprocess.TimeoutExpired) as e:
        sys.exit(f"It did not work: {e}")


def cmd_status(_args: argparse.Namespace) -> None:
    state = State()
    out: dict[str, Any] = {"paired": bool(state.data.get("token")), "device": state.data.get("device_name"),
                           "platform": state.data.get("platform"), "last_sync": state.data.get("last_sync", 0),
                           "last_backup": state.data.get("last_backup", 0), "server": "", "via": "", "queue": 0,
                           "conflicts": [c for c in state.data.get("conflicts", []) if Path(c.get("backup", "")).exists()]}
    pct, charging = battery()
    out.update(battery=pct, charging=charging, free=free_bytes(rom_root(state)))
    try:   # 2026-12-17 round 2: Wi-Fi bars, time left, temperature, the sleep timer on the app's screens
        w = wifi_info()
        out.update(wifi=w.get("signal"), ssid=w.get("ssid") or "", time_left=battery_more(state).get("time_left_min"),
                   temp=temp_c(), sleep_at=state.data.get("sleep_at") or 0, profile=profile_now())
    except Exception:  # noqa: BLE001
        pass
    try:
        out["auto_sync"] = "retro-sync.sh" in subprocess.run(["crontab", "-l"], capture_output=True, text=True).stdout
    except OSError:
        out["auto_sync"] = False
    if out["paired"]:
        try:
            base = first_working_server(state)
            out["server"] = base
            out["via"] = "home" if _is_private_server(base) else "tunnel"
            qi = call(state, base, "GET", "/v1/retro/queue")["items"]
            out["queue"] = len(qi)
            out["queue_items"] = [{"system": i.get("system"), "rom": i.get("rom")} for i in qi[:6]]   # Q4: box art
        except Exception as e:  # noqa: BLE001
            out["error"] = str(e)[:120]
            try:
                out["unsent"] = unsent_saves(state)   # idea 9: what waits for the Homelab to be back
            except Exception:  # noqa: BLE001
                pass
    print(json.dumps(out))


# --- sync when a game closes, and right after waking up (ideas 3 + 20)
def _running_emulators() -> set[str]:
    names = set()
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                comm = (d / "comm").read_text(errors="replace").strip().lower()
            except OSError:
                continue
            if comm in EMULATORS or comm.startswith("retroarch"):
                names.add(comm)
    return names


def _playing_rom(root: Path) -> str | None:
    """The game an emulator has open: the first argument of its command line that is a file under the ROM folder."""
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            comm = (d / "comm").read_text(errors="replace").strip().lower()
            if not (comm in EMULATORS or comm.startswith("retroarch")):
                continue
            args = (d / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        for a in args[1:]:
            try:
                f = Path(a.decode("utf-8", "replace"))
                if f.is_file() and root in f.resolve().parents:
                    return f.resolve().relative_to(root.resolve()).as_posix()
            except (OSError, ValueError):
                continue
    return None


def cmd_watch(args: argparse.Namespace) -> None:
    """Runs in the background (cron @reboot): a quick saves-only sync a few seconds after the last emulator closes,
    and one right after the handheld wakes from sleep (the wall clock jumps ahead of the monotonic one)."""
    fix_clock_offline(State())  # started at boot: the clock is back at the firmware date until the first sync
    was_playing = False
    last_wall, last_mono = time.time(), time.monotonic()
    root = rom_root(State())
    game, started = None, 0.0   # 2026-12-17 (retro idea 9): play time per game, counted on the monotonic clock
    try:
        extras = watch_extras()   # 2026-12-17 round 2: sleep timer, low battery, phone remote, quick menu
    except Exception as e:  # noqa: BLE001 - the save watcher must run even if these can't
        print(f"extras off: {e}", flush=True)
        extras = None
    while True:
        time.sleep(args.every)
        if extras is not None:
            try:
                extras()
            except Exception as e:  # noqa: BLE001
                print(f"extras: {e}", flush=True)
        wall, mono = time.time(), time.monotonic()
        slept = (wall - last_wall) - (mono - last_mono) > 60
        last_wall, last_mono = wall, mono
        playing = bool(_running_emulators())
        if playing and game is None:
            game, started = _playing_rom(root), mono
        elif not playing and game is not None:
            minutes = (mono - started) / 60
            if minutes >= 1:
                st = State()
                pt = st.data.setdefault("playtime", {})
                pt[game] = round(pt.get(game, 0) + minutes, 1)
                st.data.setdefault("playtime_unsent", {})[game] = round(st.data["playtime_unsent"].get(game, 0) + minutes, 1)
                st.save()
            game = None
        reason = "game closed" if (was_playing and not playing) else "woke up" if (slept and not playing) else ""
        was_playing = playing
        if reason:
            time.sleep(4)  # let the emulator finish writing the save
            print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {reason}: syncing saves", flush=True)
            subprocess.run([sys.executable, str(HERE / "retro-sync-client.py"), "sync", "--saves-only"], check=False)


# ----------------------------------------------------------------------------- 2026-12-17 owner picks, round 2
# Wi-Fi tools, power & screen, performance profile, phone remote, sync choices, controls help, favourites & recents,
# quick menu (hold Select), sleep timer, Bluetooth, game notes, offline queue, device health.
# Anything that needs root goes through ONE small helper, /usr/local/bin/homelab-devctl (install.sh), which accepts a
# fixed list of settings and nothing else; sudoers allows only that exact program. Every helper call is optional: on a
# handheld without it the app says so instead of failing.

DEVCTL = next((p for p in ("/usr/local/bin/homelab-devctl", "/etc/homelab-retro/homelab-devctl") if Path(p).exists()),
              "/usr/local/bin/homelab-devctl")   # /etc on read-only Armada
RA_PORT = 55355            # RetroArch network commands (network_cmd_enable) - localhost only
PROFILES = {"saver": ("Battery saver", "powersave"), "balanced": ("Balanced", "schedutil"),
            "performance": ("Performance", "performance")}


def _run(argv: list[str], timeout: float = 20) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)


def devctl(*args: str) -> tuple[bool, str]:
    """The root helper, without a password (sudoers allows only it). (ok, message)."""
    if not Path(DEVCTL).exists():
        return False, "this handheld needs the device helper once: run install.sh again (asks for the password once)"
    code, out = _run(["sudo", "-n", DEVCTL, *args])
    return code == 0, out or ("done" if code == 0 else f"failed ({code})")


def _read(p: Path, default: str = "") -> str:
    try:
        return p.read_text(errors="replace").strip()
    except OSError:
        return default


# ---- Wi-Fi
def wifi_iface() -> str:
    for d in sorted(Path("/sys/class/net").glob("*")):
        if (d / "wireless").is_dir() or (d / "phy80211").exists():
            return d.name
    return ""


def wifi_info() -> dict[str, Any]:
    """Network name, signal (dBm and %), channel, link speed, power save - everything readable without root."""
    iface = wifi_iface()
    out: dict[str, Any] = {"iface": iface}
    if not iface:
        return out
    for line in _read(Path("/proc/net/wireless")).splitlines()[2:]:
        parts = line.split()
        if parts and parts[0].rstrip(":") == iface and len(parts) > 3:
            try:
                dbm = float(parts[3].rstrip("."))
                out["dbm"] = int(dbm if dbm < 0 else dbm - 256)
            except ValueError:
                pass
    if "dbm" in out:
        out["signal"] = max(0, min(100, 2 * (out["dbm"] + 100)))
    code, link = _run(["iw", "dev", iface, "link"], 5)
    if code == 0:
        for ln in link.splitlines():
            ln = ln.strip()
            if ln.startswith("SSID:"):
                out["ssid"] = ln[5:].strip()
            elif ln.startswith("Connected to"):
                out["bssid"] = ln.split()[2]
            elif ln.startswith("freq:"):
                try:
                    f = int(float(ln.split()[1]))
                    out["freq"] = f
                    out["channel"] = (f - 2407) // 5 if f < 3000 else (f - 5000) // 5
                except (ValueError, IndexError):
                    pass
            elif ln.startswith("tx bitrate:"):
                out["bitrate"] = ln.split(":", 1)[1].strip().split(" MBit")[0] + " Mbit/s"
    code, ps = _run(["iw", "dev", iface, "get", "power_save"], 5)
    if code == 0 and ":" in ps:
        out["powersave"] = ps.split(":", 1)[1].strip()
    code, info = _run(["iw", "dev", iface, "info"], 5)
    if code == 0 and "txpower " in info:
        out["txpower"] = info.split("txpower ", 1)[1].split("\n")[0].strip()
    if "ssid" not in out:
        code, ssid = _run(["iwgetid", "-r"], 5)
        if code == 0 and ssid:
            out["ssid"] = ssid
    return out


def wifi_nodes(ssid: str) -> list[dict[str, Any]]:
    """The access points (mesh nodes) of this network, strongest first - for "stick to the nearest node"."""
    code, out = _run(["nmcli", "-t", "-f", "SSID,BSSID,SIGNAL,CHAN", "dev", "wifi", "list", "--rescan", "yes"], 25)
    rows = []
    if code == 0:
        for ln in out.splitlines():
            p = ln.replace("\\:", "\x00").split(":")
            if len(p) >= 4 and p[0] == ssid:
                rows.append({"bssid": p[1].replace("\x00", ":"), "signal": int(p[2] or 0), "channel": p[3]})
    return sorted(rows, key=lambda r: -r["signal"])


WIFI_STRENGTH = ("full", "medium", "low")


def wifi_settings(state: State) -> dict[str, Any]:
    """The chosen strength, sleep and "off while you play". The quick panel keeps them where it is installed."""
    d, p = state.data, panel_conf()
    if PANEL_BIN.exists():
        tx = p.get("wifitx", "0")
        return {"strength": WIFI_STRENGTH[int(tx)] if tx in ("0", "1", "2") else "full", "sleep": p.get("wifips"),
                "game": p.get("wifigame") == "1", "panel": True}
    return {"strength": d.get("wifi_strength") or "full", "sleep": {"on": "1", "off": "0"}.get(d.get("wifi_powersave") or ""),
            "game": False, "panel": False}


def wifi_apply(state: State) -> None:
    """After connecting and at the start. Sleep stays off unless it was chosen: steadier on these USB Wi-Fi chips."""
    here = PANEL_BIN.exists()   # it looks after what was chosen in it
    if not Path(DEVCTL).exists():
        return
    if not (here and "wifips" in panel_conf()):
        devctl("wifi-powersave", "off" if here else state.data.get("wifi_powersave") or "off")
    if not here and state.data.get("wifi_strength") in ("medium", "low"):
        devctl("wifi-strength", state.data["wifi_strength"])


# 2026-12-18 (owner: "a way to connect to the internet through the Homelab Retro app instead of the built-in Wi-Fi app,
# as it isn't that good"): scan, connect (password typed in the app, passed on stdin - never on a command line), reconnect,
# forget. NetworkManager (nmcli) directly; dArkOS needs root for it, which its own tools get with `sudo` (passwordless
# when NetworkManager refuses (not the logged-in screen's user, or a system with root-only Wi-Fi), the same request goes
# through the device helper (install.sh: `homelab-devctl wifi-connect|wifi-forget`, password on stdin there too).
def _refused(out: str) -> bool:
    return any(w in out.lower() for w in ("not authorized", "insufficient privileges", "permission denied", "not allowed"))


def _sh(argv: list[str], stdin: str | None = None, timeout: float = 45) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)


def _nmcli(args: list[str], stdin: str | None = None, timeout: float = 45, helper: list[str] | None = None) -> tuple[int, str]:
    code, out = _sh(["nmcli", *args], stdin, timeout)
    if code != 0 and _refused(out) and helper and Path(DEVCTL).exists():
        code, out = _sh(["sudo", "-n", DEVCTL, *helper], stdin, timeout)
    return code, out


def wifi_saved() -> list[str]:
    code, out = _nmcli(["-t", "-f", "NAME,TYPE", "connection", "show"], timeout=15)
    return [ln.rsplit(":", 1)[0].replace("\\:", ":") for ln in out.splitlines()
            if code == 0 and ln.endswith(":802-11-wireless")]


def wifi_scan() -> list[dict[str, Any]]:
    """Networks in range, one row per name (its strongest node), strongest first; saved/connected marked."""
    code, out = _nmcli(["-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY,CHAN", "dev", "wifi", "list", "--rescan", "yes"], timeout=30)
    saved = set(wifi_saved())
    best: dict[str, dict[str, Any]] = {}
    for ln in out.splitlines() if code == 0 else []:
        p = ln.replace("\\:", "\x00").split(":")
        if len(p) < 5 or not p[1]:
            continue
        ssid = p[1].replace("\x00", ":")
        row = {"ssid": ssid, "signal": int(p[2] or 0), "secure": bool(p[3] and p[3] != "--"), "channel": p[4],
               "band": "5 GHz" if p[4].isdigit() and int(p[4]) > 14 else "2.4 GHz", "connected": p[0] == "*",
               "saved": ssid in saved}
        old = best.get(ssid)
        if not old or row["signal"] > old["signal"] or row["connected"]:
            if old and old["connected"]:
                row["connected"] = True
            best[ssid] = row
    return sorted(best.values(), key=lambda r: (not r["connected"], -r["signal"]))


def cmd_wifi(args: argparse.Namespace) -> None:
    a, ssid = args.action, (args.ssid or "")
    if a == "scan":
        print(json.dumps(wifi_scan()))
        return
    if not ssid:
        sys.exit("which network?")
    if a == "forget":
        code, out = _nmcli(["connection", "delete", "id", ssid], helper=["wifi-forget", ssid])
        print("forgot " + ssid if code == 0 else out)
        sys.exit(0 if code == 0 else 1)
    if a != "connect":
        sys.exit("wifi scan | connect SSID | forget SSID")
    password = sys.stdin.read().rstrip("\r\n") if not sys.stdin.isatty() else ""
    print(f"connecting to {ssid}…", flush=True)
    saved = ssid in wifi_saved()
    # what is in range now: after some minutes NetworkManager only remembers the network it is on
    rows = wifi_scan()
    here = next((r for r in rows if r["ssid"] == ssid), None) or next((r for r in wifi_scan() if r["ssid"] == ssid), None)
    before = next((r["ssid"] for r in rows if r["connected"] and r["ssid"] != ssid), "")
    if not here and not saved:
        sys.exit("couldn't connect: that network isn't in range now")
    if password and here and here["secure"] and len(password) < 8 and len(password) != 5:   # 5: an old WEP key
        sys.exit("couldn't connect: a Wi-Fi password has at least 8 characters")
    code, out = 1, ""
    for go in range(3):       # small Wi-Fi chips often need a second or third try
        if password:
            if ssid in wifi_saved():      # a new password for a saved network: start clean
                _nmcli(["connection", "delete", "id", ssid])
            code, out = _nmcli(["--ask", "dev", "wifi", "connect", ssid], stdin=password + "\n", timeout=60,
                               helper=["wifi-connect", ssid, "new"])
        elif saved:
            code, out = _nmcli(["connection", "up", "id", ssid], timeout=60, helper=["wifi-connect", ssid])
        else:
            code, out = _nmcli(["dev", "wifi", "connect", ssid], timeout=60, helper=["wifi-connect", ssid])
        if code == 0 or _refused(out) or not here:
            break
        if go < 2:
            print("trying again…", flush=True)
            time.sleep(1)
            wifi_scan()
    if code != 0 and not saved:   # otherwise the wrong password stays and is tried again and again
        _nmcli(["connection", "delete", "id", ssid], helper=["wifi-forget", ssid])
    if code != 0 and before:
        _nmcli(["connection", "up", "id", before], timeout=40, helper=["wifi-connect", before])
    if code != 0 and _refused(out):
        sys.exit("couldn't connect: this handheld needs the updated device helper once - run install.sh again")
    if code != 0:
        low = out.lower()
        if "secrets were required" in low or "802.1x" in low or "psk" in low:
            msg = "the password was refused - or the signal is too weak for the login to finish (move closer and try again)"
        elif "ip conf" in low or "ip address" in low:
            msg = "it connected, but the router gave no address"
        elif not here or "no network with ssid" in low:
            msg = "that network isn't in range any more"
        else:
            msg = out.splitlines()[-1] if out else f"failed ({code})"
        sys.exit("couldn't connect: " + msg)
    wifi_apply(State())
    w = wifi_info()
    print(f"connected to {ssid}" + (f" · signal {w['signal']} %" if w.get("signal") is not None else ""))


def speedtest(state: State, base: str, kb: int = 1024) -> dict[str, Any]:
    """Down and up speed to the Homelab itself (what game downloads and save syncs really get)."""
    t = time.monotonic()
    call(state, base, "GET", "/v1/retro/time")
    ping = (time.monotonic() - t) * 1000
    t = time.monotonic()
    data = call(state, base, "GET", f"/v1/retro/speedtest?kb={kb}")
    down = len(data) * 8 / max(0.001, time.monotonic() - t) / 1e6
    t = time.monotonic()
    call(state, base, "POST", "/v1/retro/speedtest", os.urandom(256 * 1024))
    up = 256 * 1024 * 8 / max(0.001, time.monotonic() - t) / 1e6
    return {"ms": round(ping), "down_mbps": round(down, 2), "up_mbps": round(up, 2), "via": base}


# ---- power, screen, sound
def battery_more(state: State | None = None) -> dict[str, Any]:
    """Time left (from the kernel, else from how fast the % fell lately) and battery wear."""
    out: dict[str, Any] = {}
    for d in Path("/sys/class/power_supply").glob("*"):
        if _read(d / "type") != "Battery":
            continue
        full, design = _read(d / "charge_full") or _read(d / "energy_full"), _read(d / "charge_full_design") or _read(d / "energy_full_design")
        try:
            if full and design and int(design) > 0:
                out["wear"] = round(int(full) / int(design), 2)
        except ValueError:
            pass
        now, cur = _read(d / "charge_now"), _read(d / "current_now")
        try:
            if now and cur and int(cur) > 0 and _read(d / "status").lower() == "discharging":
                out["time_left_min"] = int(int(now) / int(cur) * 60)
        except ValueError:
            pass
        break
    if "time_left_min" not in out and state is not None:
        pts = state.data.get("bat_samples") or []
        if len(pts) >= 2 and pts[-1][1] < pts[0][1]:
            rate = (pts[0][1] - pts[-1][1]) / max(1, pts[-1][0] - pts[0][0])   # % per second
            out["time_left_min"] = int(pts[-1][1] / rate / 60)
    return out


def temp_c() -> float | None:
    vals = []
    for z in Path("/sys/class/thermal").glob("thermal_zone*"):
        try:
            v = int(_read(z / "temp") or "0")
            if v > 0:
                vals.append(v / 1000 if v > 1000 else v)
        except ValueError:
            continue
    return round(max(vals), 1) if vals else None


def governor() -> tuple[str, list[str]]:
    base = Path("/sys/devices/system/cpu/cpufreq/policy0")
    if not base.is_dir():
        base = Path("/sys/devices/system/cpu/cpu0/cpufreq")
    return _read(base / "scaling_governor"), _read(base / "scaling_available_governors").split()


def profile_now() -> str:
    g, _ = governor()
    for k, (_, gov) in PROFILES.items():
        if g == gov or (k == "balanced" and g in ("ondemand", "interactive", "conservative")):
            return k
    return g or "unknown"


def set_profile(name: str) -> tuple[bool, str]:
    if name not in PROFILES:
        return False, "unknown profile"
    cur, avail = governor()
    gov = PROFILES[name][1]
    if avail and gov not in avail:
        gov = next((g for g in ("schedutil", "ondemand", "interactive") if g in avail), cur) if name == "balanced" else gov
    ok, msg = devctl("governor", gov)
    if ok:
        st = State()
        st.data["perf_profile"] = name
        st.save()
        if quickpanel_state() == "installed":   # its processor limit means the same thing
            panel_put(cpu=0 if name == "saver" else 3)
    return ok, msg


def brightness() -> int | None:
    for d in Path("/sys/class/backlight").glob("*"):
        try:
            return round(int(_read(d / "brightness")) * 100 / max(1, int(_read(d / "max_brightness") or "1")))
        except ValueError:
            continue
    return None


def _mixer_control() -> str:
    code, out = _run(["amixer", "scontrols"], 5)
    names = [ln.split("'")[1] for ln in out.splitlines() if "'" in ln] if code == 0 else []
    for want in ("Master", "Playback", "Speaker", "PCM", "DAC"):
        if want in names:
            return want
    return names[0] if names else ""


def volume() -> int | None:
    ctl = _mixer_control()
    if not ctl:
        return None
    code, out = _run(["amixer", "get", ctl], 5)
    m = re.search(r"\[(\d+)%\]", out) if code == 0 else None
    return int(m.group(1)) if m else None


def set_volume(pct: int) -> bool:
    ctl = _mixer_control()
    return bool(ctl) and _run(["amixer", "-q", "set", ctl, f"{max(0, min(100, pct))}%"], 5)[0] == 0


def set_brightness(pct: int) -> tuple[bool, str]:
    return devctl("brightness", str(max(5, min(100, pct))))


# ---- RetroArch network commands (save state, pause, on-screen messages) - the quick menu and the sleep timer
def ra_cmd(cmd: str) -> bool:
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(cmd.encode(), ("127.0.0.1", RA_PORT))
        return True
    except OSError:
        return False


def ra_commands_on() -> bool:
    """Network commands must be on in RetroArch (they only listen on this handheld). Turned on once, with a backup."""
    changed = False
    for d in retroarch_dirs():
        cfg = d / "retroarch.cfg"
        text = _read(cfg)
        if not text:
            continue
        if 'network_cmd_enable = "true"' in text:
            continue
        bak = cfg.with_name("retroarch.cfg.before-homelab-cmd")
        if not bak.exists():
            shutil.copy2(cfg, bak)
        lines = [ln for ln in text.splitlines() if not ln.startswith(("network_cmd_enable", "network_cmd_port"))]
        lines += ['network_cmd_enable = "true"', f'network_cmd_port = "{RA_PORT}"']
        cfg.write_text("\n".join(lines) + "\n")
        changed = True
    return changed


def ra_setting(key: str) -> str:
    for d in retroarch_dirs():
        for ln in _read(d / "retroarch.cfg").splitlines():
            if ln.startswith(key + " ") or ln.startswith(key + "="):
                return ln.split("=", 1)[1].strip().strip('"')
    return ""


def ra_set(key: str, value: str) -> int:
    """Change one retroarch.cfg line (first time: a .before-homelab copy). Returns how many configs changed."""
    n = 0
    for d in retroarch_dirs():
        cfg = d / "retroarch.cfg"
        text = _read(cfg)
        if not text:
            continue
        bak = cfg.with_name("retroarch.cfg.before-homelab")
        if not bak.exists():
            shutil.copy2(cfg, bak)
        lines = [ln for ln in text.splitlines() if not (ln.startswith(key + " ") or ln.startswith(key + "="))]
        lines.append(f'{key} = "{value}"')
        cfg.write_text("\n".join(lines) + "\n")
        n += 1
    return n


# ---- controls help (hotkeys as button names, from RetroArch's own config + the pad's autoconfig)
HOTKEYS = [("input_enable_hotkey_btn", "Hotkey"), ("input_menu_toggle_btn", "RetroArch menu"),
           ("input_save_state_btn", "Save state"), ("input_load_state_btn", "Load state"),
           ("input_toggle_fast_forward_btn", "Fast-forward"), ("input_exit_emulator_btn", "Quit the game"),
           ("input_screenshot_btn", "Screenshot"), ("input_state_slot_increase_btn", "Next state slot"),
           ("input_state_slot_decrease_btn", "Previous state slot"), ("input_rewind_btn", "Rewind"),
           ("input_pause_toggle_btn", "Pause")]
PAD_NAMES = {"a": "A", "b": "B", "x": "X", "y": "Y", "l": "L1", "r": "R1", "l2": "L2", "r2": "R2", "l3": "L3",
             "r3": "R3", "start": "Start", "select": "Select", "up": "Up", "down": "Down", "left": "Left", "right": "Right"}


def hotkey_guide() -> list[str]:
    names: dict[str, str] = {}
    for d in retroarch_dirs():
        for f in sorted((d / "autoconfig").rglob("*.cfg")) if (d / "autoconfig").is_dir() else []:
            for ln in _read(f).splitlines():
                m = re.match(r'input_(\w+?)_btn\s*=\s*"?(\d+)"?', ln)
                if m and m.group(1) in PAD_NAMES:
                    names.setdefault(m.group(2), PAD_NAMES[m.group(1)])
    lines = []
    hot = ra_setting("input_enable_hotkey_btn")
    hk = names.get(hot, f"button {hot}") if hot and hot not in ("nul", "-1") else ""
    for key, label in HOTKEYS[1:]:
        v = ra_setting(key)
        if v and v not in ("nul", "-1"):
            lines.append(f"{label}: {hk + ' + ' if hk else ''}{names.get(v, 'button ' + v)}")
    if not lines:   # no RetroArch hotkeys set: the firmware's usual ones
        lines = ["Quit the game: Select + Start", "RetroArch menu: Select + X", "Save state: Select + R1",
                 "Load state: Select + L1", "Fast-forward: Select + R2", "Screenshot: Select + L2 (if set)"]
    return lines


# ---- Bluetooth (gamepads, earbuds)
def bt(*args: str, timeout: float = 15) -> tuple[bool, str]:
    code, out = _run(["bluetoothctl", *args], timeout)
    if code == 127 or (code != 0 and "not available" in out.lower()):
        return devctl("bt", *args)
    return code == 0, out


def bt_devices() -> list[dict[str, Any]]:
    ok, out = bt("devices")
    rows = []
    for ln in out.splitlines() if ok else []:
        p = ln.split(" ", 2)
        if len(p) >= 2 and p[0] == "Device":
            _, info = bt("info", p[1], timeout=6)
            rows.append({"mac": p[1], "name": p[2] if len(p) > 2 else p[1], "paired": "Paired: yes" in info,
                         "connected": "Connected: yes" in info,
                         "audio": any(k in info for k in ("Icon: audio", "UUID: Audio Sink", "UUID: Headset"))})
    return rows


# ---- start a game from the app (2026-12-18, owner picks Q6 "resume last game" and N2 "netplay between the handhelds")
ES_SYSTEMS = (Path.home() / ".emulationstation/es_systems.cfg", Path("/etc/emulationstation/es_systems.cfg"),
              Path.home() / "ES-DE/custom_systems/es_systems.xml")
CORE_GUESS = {"nes": ["fceumm", "nestopia", "mesen"], "snes": ["snes9x", "snes9x2010", "bsnes"], "gb": ["gambatte", "mgba"],
              "gbc": ["gambatte", "mgba"], "gba": ["mgba", "gpsp", "vba_next"], "megadrive": ["genesis_plus_gx", "picodrive"],
              "genesis": ["genesis_plus_gx", "picodrive"], "mastersystem": ["genesis_plus_gx", "picodrive"],
              "gamegear": ["genesis_plus_gx"], "segacd": ["genesis_plus_gx"], "psx": ["swanstation", "pcsx_rearmed", "beetle_psx"],
              "n64": ["mupen64plus_next", "parallel_n64"], "nds": ["melonds", "desmume"], "psp": ["ppsspp"],
              "pcengine": ["mednafen_pce_fast"], "atari2600": ["stella"], "arcade": ["fbneo", "mame2003_plus"],
              "fbneo": ["fbneo"], "mame": ["mame2003_plus", "mame2010"], "neogeo": ["fbneo"], "ngp": ["mednafen_ngp"],
              "ngpc": ["mednafen_ngp"], "wonderswan": ["mednafen_wswan"], "wonderswancolor": ["mednafen_wswan"],
              "virtualboy": ["mednafen_vb"], "lynx": ["handy"], "dreamcast": ["flycast"], "saturn": ["yabasanshiro", "mednafen_saturn"]}


def _es_command(system: str) -> tuple[str, dict[str, str]]:
    import xml.etree.ElementTree as ET
    for f in ES_SYSTEMS:
        try:
            root = ET.parse(f).getroot()
        except (OSError, ET.ParseError):
            continue
        for sy in root.iter("system"):
            if (sy.findtext("name") or "").strip() == system:
                cmd = (sy.findtext("command") or "").strip()
                emu = sy.find("emulators/emulator")
                core = emu.find("cores/core") if emu is not None else None
                return cmd, {"%EMULATOR%": emu.get("name", "") if emu is not None else "",
                             "%CORE%": (core.text or "").strip() if core is not None else "",
                             "%GOVERNOR%": (sy.findtext("governor") or "performance").strip()}
    return "", {}


def _retroarch_fallback(system: str, rom: Path) -> str:
    if shutil.which("retroarch"):
        exe, cores = "retroarch", [Path.home() / ".config/retroarch/cores", Path("/usr/lib/libretro"),
                                   Path("/usr/lib/x86_64-linux-gnu/libretro")]
    elif shutil.which("flatpak") and (Path.home() / ".var/app/org.libretro.RetroArch").is_dir():
        exe, cores = "flatpak run org.libretro.RetroArch", [Path.home() / ".var/app/org.libretro.RetroArch/config/retroarch/cores"]
    else:
        return ""
    for name in CORE_GUESS.get(system, []):
        for d in cores:
            so = d / f"{name}_libretro.so"
            if so.exists():
                return f"{exe} -L {shlex.quote(str(so))} {shlex.quote(str(rom))}"
    return ""


def launch_command(state: State, system: str, rom_name: str, netplay: str = "") -> str:
    """The shell command that starts this game the way the game menu would; "" when this handheld's setup can't be
    read. netplay: "" | "host" | "join:<ip>" - RetroArch's own netplay (-H / -C), same game + core on both sides."""
    rom = rom_root(state) / system / rom_name
    if not rom.exists():
        return ""
    cmd, subs = _es_command(system)
    if cmd:
        cmd = cmd.replace("%ROM%", shlex.quote(str(rom))).replace("%ROM_RAW%", str(rom)) \
                 .replace("%BASENAME%", shlex.quote(rom.stem))
        for k, v in subs.items():
            cmd = cmd.replace(k, v)
        if "%" in cmd.replace("%%", ""):
            cmd = ""          # placeholders this app can't fill (ES-DE's %EMULATOR_...%): use RetroArch directly
    if not cmd:
        cmd = _retroarch_fallback(system, rom)
    if cmd and netplay:
        if "retroarch" not in cmd.lower():
            return ""
        flag = "-H" if netplay == "host" else f"-C {shlex.quote(netplay.split(':', 1)[1])}"
        cmd = re.sub(r"(retroarch\S*(?: run org\.libretro\.RetroArch)?)", r"\1 " + flag.replace("\\", "\\\\"), cmd, count=1,
                     flags=re.I)
    return cmd


def lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.0.1", 9))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return ""


def bt_powered() -> bool:
    return "Powered: yes" in bt("show", timeout=6)[1]


# ---- health and the offline queue
def sd_errors() -> int:
    code, out = _run(["dmesg"], 10)
    if code != 0:
        return -1
    return sum(1 for ln in out.splitlines() if "mmc" in ln.lower() and re.search(r"error|timeout|i/o|crc", ln, re.I))


def read_only_mounts() -> list[str]:
    bad = []
    for ln in _read(Path("/proc/mounts")).splitlines():
        p = ln.split()
        # an image-based OS (Armada: composefs/overlay) keeps / read-only on purpose - only a card or data
        # partition that went read-only (filesystem errors) is a problem
        if p[0] in ("composefs", "overlay") or p[2] in ("composefs", "overlay", "squashfs", "erofs"):
            continue
        if len(p) > 3 and (p[1] in ("/", "/roms", "/roms2", "/storage", str(Path.home())) or p[1].startswith("/run/media/")) \
                and p[3].split(",")[0] == "ro":
            bad.append(p[1])
    return bad


def unsent_saves(state: State) -> int:
    """Saves changed here since they last went up (what waits while the Homelab can't be reached)."""
    root = Path(state.data.get("save_root") or HERE)
    globs = state.data.get("save_glob") or SAVES_GLOB_DEFAULT
    known = state.data.get("save_versions") or {}
    alias = state.data.get("save_alias") or {}
    prefix = f"{state.data.get('profile')}/" if state.data.get("profile") else ""
    n = 0
    for pat in globs:
        for f in root.glob(pat):
            slot = alias.get(prefix + f.relative_to(root).as_posix(), prefix + f.relative_to(root).as_posix())
            try:
                if f.stat().st_size > 64 << 20:
                    continue
                if known.get(slot, {}).get("pushed_sha256") != hashlib.sha256(f.read_bytes()).hexdigest():
                    n += 1
            except OSError:
                continue
    return n


def device_info(state: State, full: bool = False) -> dict[str, Any]:
    pct, charging = battery()
    w = wifi_info()
    info: dict[str, Any] = {"battery": pct, "charging": charging, **battery_more(state), "temp_c": temp_c(),
                            "governor": governor()[0], "profile": profile_now(), "brightness": brightness(),
                            "volume": volume(), "wifi": w, "uptime_h": round(float(_read(Path("/proc/uptime"), "0").split()[0]) / 3600, 1),
                            "sleep_at": state.data.get("sleep_at") or 0, "theme": state.data.get("theme") or "orbit"}
    if full:
        info["sd_errors"] = sd_errors()
        info["read_only"] = read_only_mounts()
        info["unsent_saves"] = unsent_saves(state)
        info["bt_on"] = bt_powered()
        # 2026-12-18 (E2): paired devices for the Home headphones button; cached 5 min (bluetoothctl info is slow)
        cache = state.data.get("bt_cache") or {}
        if info["bt_on"] and time.time() - float(cache.get("at") or 0) > 300:
            try:
                cache = {"at": time.time(), "devices": [d for d in bt_devices() if d.get("paired")][:8]}
                state.data["bt_cache"] = cache
                state.save()
            except Exception:  # noqa: BLE001
                pass
        info["bt_devices"] = cache.get("devices") or [] if info["bt_on"] else []
        try:
            u = shutil.disk_usage(rom_root(state))
            info["free"], info["total"] = u.free, u.total
        except OSError:
            pass
    warn = []
    if info.get("wear") and info["wear"] < 0.7:
        warn.append(f"battery holds {int(info['wear'] * 100)} % of its first charge")
    if (info.get("temp_c") or 0) >= 70:
        warn.append(f"hot: {info['temp_c']} °C")
    if full and info.get("sd_errors", 0) > 0:
        warn.append(f"{info['sd_errors']} SD card errors since boot - back up and consider a new card")
    if full and info.get("read_only"):
        warn.append("the card went read-only: " + ", ".join(info["read_only"]))
    if full and info.get("free") is not None and info["free"] < 1 << 30:
        warn.append("less than 1 GB free")
    if pct is not None and pct <= 15 and not charging:
        warn.append(f"battery {pct} %")
    info["warnings"] = warn
    return info


def report_extra(state: State) -> dict[str, Any]:
    """The flat fields /v1/retro/report keeps (only numbers/text/flags)."""
    i = device_info(state, full=True)
    w = i.get("wifi") or {}
    out = {"time_left_min": i.get("time_left_min"), "wifi_ssid": w.get("ssid"), "wifi_signal": w.get("signal"),
           "wifi_dbm": w.get("dbm"), "wifi_channel": w.get("channel"), "wifi_bitrate": w.get("bitrate"),
           "wifi_powersave": w.get("powersave"), "temp_c": i.get("temp_c"), "battery_wear": i.get("wear"),
           "sd_errors": i.get("sd_errors"), "governor": i.get("profile"), "brightness": i.get("brightness"),
           "volume": i.get("volume"), "bt_on": i.get("bt_on"), "uptime_h": i.get("uptime_h"),
           "unsent_saves": i.get("unsent_saves"), "warnings": " | ".join(i.get("warnings") or []),
           "theme": i.get("theme"), "accent": str(state.data.get("accent") or "0"), "sleep_at": i.get("sleep_at")}
    return {k: v for k, v in out.items() if v is not None}


# ---- favourites + game notes
FAV_PATH = HERE / "favorites.json"   # synced like a save (shared by every handheld)


def favorites() -> dict[str, Any]:
    try:
        d = json.loads(FAV_PATH.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def toggle_favorite(game: str) -> bool:
    d = favorites()
    if game in d:
        d.pop(game)
        on = False
    else:
        d[game] = int(time.time())
        on = True
    FAV_PATH.write_text(json.dumps(d, indent=1))
    return on


# ---- control from the phone: SSH that comes in through the Homelab (at home, or through its tunnel)
# While it is on, the watcher keeps one request open at the server and starts an sshd of its own for each phone that calls:
# it runs as this user, accepts only that phone's key, and talks through a pipe, so nothing listens on the network.
SHELL_DIR = Path.home() / ".local" / "share" / "homelab-shell"
SHELL_KEY = re.compile(r"(ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) [A-Za-z0-9+/=]{40,1500}")
SHELL_MAX = 4      # as many as the server allows
_shells: list[threading.Thread] = []


def sshd_path() -> str:
    return shutil.which("sshd") or next((p for p in ("/usr/sbin/sshd", "/usr/bin/sshd", "/usr/local/sbin/sshd") if os.path.exists(p)), "")


class _Kept:
    """The sealed channel over one connection that stays open: every key press would otherwise wait for a new one."""

    def __init__(self, st: State, base: str) -> None:
        self.ch = Channel(st.data["token"])
        self.who = {"d": st.data["device_id"], "n": st.data["device_name"], "k": "retro"}
        u = urllib.parse.urlparse(base)
        kind = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        self.con, self.path = kind(u.hostname or "", u.port, timeout=75), u.path.rstrip("/") + "/x"

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        nonce, box = self.ch.seal_request(method, path, json.dumps(body).encode() if body is not None else b"", self.who)
        try:
            self.con.request("POST", self.path, box, {"Content-Type": "application/octet-stream", "User-Agent": USER_AGENT})
            blob = self.con.getresponse().read()
            status, _, data = self.ch.open_response(nonce, blob)
        except Exception:
            self.con.close()              # the next call opens a new one
            raise
        if status >= 400:
            raise AgentError(status, data.decode(errors="replace")[:200])
        return json.loads(data)

    def again(self, *a: Any) -> Any:  # noqa: ANN401
        """The same request until it arrives; a short gap in the Wi-Fi does not end the session."""
        for n in range(8):
            try:
                return self.call(*a)
            except AgentError as e:
                if e.code < 500 or n == 7:
                    raise
            except Exception:  # noqa: BLE001
                if n == 7:
                    raise
            time.sleep(min(8, 0.5 * 2 ** n))
        return None


def _shell_files(key: str) -> tuple[Path, Path]:
    SHELL_DIR.mkdir(parents=True, exist_ok=True)
    SHELL_DIR.chmod(0o700)
    host = SHELL_DIR / "host"
    if not host.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ecdsa", "-N", "", "-f", str(host)], check=True, timeout=60)
    name = os.urandom(6).hex()
    keys, conf = SHELL_DIR / f"{name}.keys", SHELL_DIR / f"{name}.conf"
    keys.write_text(key + "\n")
    conf.write_text(f"HostKey {host}\nAuthorizedKeysFile {keys}\nStrictModes no\nUsePAM no\nPidFile none\n"
                    "PubkeyAuthentication yes\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n"
                    "AllowTcpForwarding no\nAllowAgentForwarding no\nX11Forwarding no\nPrintLastLog no\n")
    for f in (keys, conf):
        f.chmod(0o600)
    return keys, conf


def _shell_session(st: State, base: str, sid: str, key: str) -> None:
    keys, conf = _shell_files(key)
    proc = subprocess.Popen([sshd_path(), "-i", "-f", str(conf)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, start_new_session=True)

    def stop() -> None:
        try:                              # sshd's helper as well: it would keep the pipe open
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass

    def typed() -> None:
        line, ack = _Kept(st, base), 0
        try:
            while proc.poll() is None:
                r = line.again("GET", f"/v1/retro/shell/{sid}/recv?ack={ack}")
                data = base64.b64decode(r["d"])[ack - r["at"]:]
                if data:
                    proc.stdin.write(data)
                    proc.stdin.flush()
                    ack += len(data)
                elif r["eof"]:
                    break
        except Exception:  # noqa: BLE001 - the phone left, or the network did
            pass
        finally:
            stop()

    t = threading.Thread(target=typed, daemon=True)
    t.start()
    try:
        _say("Your phone is connected to this handheld")
        line, at, data = _Kept(st, base), 0, b"x"
        while data:
            data = os.read(proc.stdout.fileno(), 32 << 10)
            end, rest = at + len(data), data
            while rest or not data:
                at = line.again("POST", f"/v1/retro/shell/{sid}/send",
                                {"at": at, "d": base64.b64encode(rest).decode(), "eof": not data})["got"]
                rest = data[len(data) - (end - at):] if at < end else b""
                if not data:
                    break
    except Exception:  # noqa: BLE001
        pass
    finally:
        stop()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        for f in (keys, conf):
            f.unlink(missing_ok=True)


def _shell_wait() -> None:
    """Runs as long as the setting is on."""
    user, fails = pwd.getpwuid(os.geteuid()).pw_name, 0
    for f in SHELL_DIR.glob("*.*"):       # left by a power cut
        f.unlink(missing_ok=True)
    line, base = None, ""
    while True:
        st = State()
        if not st.data.get("phone_control") or not st.data.get("token"):
            return
        try:
            if line is None:
                base = first_working_server(st)
                line = _Kept(st, base)
            calls = line.call("GET", f"/v1/retro/shell/wait?user={user}")["calls"]
            fails = 0
        except (Exception, SystemExit):  # noqa: BLE001 - away from the Wi-Fi, or an older server
            line, fails = None, fails + 1
            time.sleep(min(120, 5 * 2 ** min(fails, 5)))
            continue
        for c in calls:
            _shells[:] = [t for t in _shells if t.is_alive()]
            sid, key = str(c.get("sid")), str(c.get("key"))
            if len(_shells) < SHELL_MAX and re.fullmatch(r"[0-9a-f]{8,64}", sid) and SHELL_KEY.fullmatch(key):
                t = threading.Thread(target=_shell_session, args=(st, base, sid, key), daemon=True)
                _shells.append(t)
                t.start()


def set_phone_control(st: State, on: bool) -> tuple[bool, str]:
    if on and not sshd_path():
        return False, "this system has no SSH program (openssh-server)"
    if on and not st.data.get("token"):
        return False, "pair with your Homelab first"
    st.data["phone_control"] = on
    st.save()
    if not on:
        try:
            call(st, first_working_server(st), "POST", "/v1/retro/shell/off", b"{}")
        except (Exception, SystemExit):  # noqa: BLE001 - the watcher stops asking either way
            pass
    return True, "on: open it in the phone app, under Handhelds" if on else "off"


# ---- commands
def cmd_device(args: argparse.Namespace) -> None:
    print(json.dumps(device_info(State(), full=args.full)))


def cmd_speedtest(_args: argparse.Namespace) -> None:
    st = State()
    print(json.dumps(speedtest(st, first_working_server(st))))


def cmd_set(args: argparse.Namespace) -> None:
    """One device setting: profile NAME | brightness N | volume N | wifi-powersave on/off |
    wifi-strength full/medium/low | wifi-game on/off | phone-control on/off | node BSSID/off |
    deadzone N | sleep MINUTES/off | theme NAME | sync-states on/off | conflict ask/newest | net any/home |
    systems all/SYS,SYS"""
    st = State()
    k, v = args.key, args.value
    ok, msg = True, "saved"
    if k == "profile":
        ok, msg = set_profile(v)
    elif k == "brightness":
        ok, msg = set_brightness(int(v))
    elif k == "volume":
        ok = set_volume(int(v))
        msg = f"volume {v} %"
    elif k == "wifi-powersave":
        v = "on" if v == "on" else "off"
        ok, msg = ((panel_put(wifips=int(v == "on")), "saved, in use within a few seconds") if PANEL_BIN.exists()
                   else devctl("wifi-powersave", v))
        if ok:
            st.data["wifi_powersave"] = v
    elif k == "wifi-strength":
        if v not in WIFI_STRENGTH:
            sys.exit("wifi-strength full | medium | low")
        ok, msg = ((panel_put(wifitx=WIFI_STRENGTH.index(v)), "saved, in use within a few seconds") if PANEL_BIN.exists()
                   else devctl("wifi-strength", v))
        if ok:
            st.data["wifi_strength"] = v
    elif k == "wifi-game":
        ok = PANEL_BIN.exists() and panel_put(wifigame=int(v == "on"))
        msg = "saved" if ok else "this needs the quick panel"
    elif k == "node":
        ok, msg = devctl("bssid", v)
        if ok:
            st.data["wifi_node"] = "" if v == "off" else v
    elif k == "deadzone":
        n = ra_set("input_analog_deadzone", f"{max(0, min(50, int(v))) / 100:.2f}")
        ok, msg = n > 0, "takes effect at the next game start" if n else "no RetroArch config found"
    elif k == "sleep":
        if v == "off":
            st.data["sleep_at"] = 0
            msg = "sleep timer off"
        else:
            ra_commands_on()
            st.data["sleep_at"] = int(time.time() + int(v) * 60)
            msg = f"saves, syncs and turns off at {time.strftime('%H:%M', time.localtime(st.data['sleep_at']))}"
    elif k == "theme":
        st.data["theme"] = v
        look_sync(st)
    elif k == "accent":
        st.data["accent"] = v
        look_sync(st)
    elif k == "phone-control":
        ok, msg = set_phone_control(st, v == "on")
    elif k == "quick-menu":
        st.data["quick_menu"] = v == "on"
        if v == "on":
            ra_commands_on()
    elif k == "sync-states":
        st.data["sync_states"] = v == "on"
    elif k == "conflict":
        st.data["conflict_rule"] = "newest" if v == "newest" else "ask"
    elif k == "net":
        st.data["sync_net"] = "home" if v == "home" else "any"
    elif k == "auto-ports":
        st.data["auto_ports"] = v == "on"
    elif k == "systems":
        st.data["sync_systems"] = [] if v == "all" else [s for s in v.split(",") if s]
    else:
        ok, msg = False, "unknown setting"
    st.save()
    print(msg)
    if not ok:
        sys.exit(1)


def cmd_bt(args: argparse.Namespace) -> None:
    a = args.action
    if a == "list":
        print(json.dumps({"on": bt_powered(), "devices": bt_devices()}))
        return
    if a == "scan":
        bt("power", "on")
        _, out = bt("--timeout", "12", "scan", "on", timeout=20)
        found = []
        for ln in out.splitlines():
            m = re.search(r"Device (([0-9A-F]{2}:){5}[0-9A-F]{2}) (.+)$", ln, re.I)
            if m and not re.fullmatch(r"([0-9A-F]{2}-){5}[0-9A-F]{2}", m.group(3), re.I):
                found.append({"mac": m.group(1), "name": m.group(3)})
        print(json.dumps(list({d["mac"]: d for d in found}.values())))
        return
    mac = args.mac or ""
    if a in ("pair", "connect", "remove", "disconnect") and not re.fullmatch(r"([0-9A-F]{2}:){5}[0-9A-F]{2}", mac, re.I):
        sys.exit("which device?")
    if a == "pair":
        for step in (["pairable", "on"], ["pair", mac], ["trust", mac], ["connect", mac]):
            ok, out = bt(*step, timeout=25)
            print(" ".join(step[:1]) + ": " + (out.splitlines()[-1] if out else ("ok" if ok else "failed")))
    elif a in ("connect", "remove", "disconnect"):
        ok, out = bt(a, mac, timeout=20)
        print(out.splitlines()[-1] if out else ("ok" if ok else "failed"))
        st = State()
        st.data.pop("bt_cache", None)     # the Home headphones button shows the new state right away
        st.save()
    elif a in ("on", "off"):
        ok, out = bt("power", a)
        print(f"Bluetooth {a}" if ok else out)


def cmd_notes(args: argparse.Namespace) -> None:
    st = State()
    base = first_working_server(st)
    if args.text is None:
        print(json.dumps(call(st, base, "GET", "/v1/retro/notes").get("notes", {}).get(args.game) or {}))
    else:
        call(st, base, "POST", "/v1/retro/notes", json.dumps({"game": args.game, "text": args.text}).encode())
        print("note saved" if args.text.strip() else "note removed")


def cmd_fav(args: argparse.Namespace) -> None:
    print("favourite" if toggle_favorite(args.game) else "not a favourite any more")


# ---- the watcher's extra duties: sleep timer, low battery, phone remote, the quick menu, boot settings
def _say(msg: str) -> None:
    if _running_emulators():
        ra_cmd(f"SHOW_MSG {msg}")


def _sleep_now(why: str) -> None:
    """Save the game, close it, sync, power off (sleep timer)."""
    if _running_emulators():
        ra_cmd("SAVE_STATE")
        time.sleep(3)
        ra_cmd("QUIT")
        for _ in range(20):
            if not _running_emulators():
                break
            time.sleep(1)
    subprocess.run([sys.executable, str(HERE / "retro-sync-client.py"), "sync", "--saves-only"], check=False, timeout=600)
    print(f"[{time.strftime('%H:%M:%S')}] {why}: powering off", flush=True)
    devctl("poweroff")


def _apply_boot_settings() -> None:
    st = State()
    prof = st.data.get("perf_profile")
    if prof in PROFILES:
        set_profile(prof)
    if st.data.get("wifi_powersave") or st.data.get("wifi_strength"):
        wifi_apply(st)


def _remote_check(st: State) -> None:
    """Commands from the phone (Handhelds › this handheld). Never raises."""
    try:
        base = first_working_server(st)
        items = call(st, base, "GET", "/v1/retro/remote").get("items") or []
    except Exception:  # noqa: BLE001
        return
    for it in items:
        a, arg, text = it.get("action"), str(it.get("arg") or ""), ""
        try:
            if a == "sync":
                p = subprocess.run([sys.executable, str(HERE / "retro-sync-client.py"), "sync"], capture_output=True,
                                   text=True, timeout=1800)
                text = (p.stdout + p.stderr)[-3000:]
            elif a == "update":
                p = subprocess.run([sys.executable, str(HERE / "retro-sync-client.py"), "update"], capture_output=True,
                                   text=True, timeout=600)
                text = (p.stdout + p.stderr)[-3000:]
            elif a == "upload_roms":   # owner: "download all the retro games from the Retroid to the PC"
                p = subprocess.run([sys.executable, str(HERE / "retro-sync-client.py"), "upload-roms"], capture_output=True,
                                   text=True, timeout=6 * 3600)
                text = (p.stdout + p.stderr)[-3000:]
            elif a == "logs":
                text = "\n".join(f"== {n}\n" + "\n".join(_read(HERE / n).splitlines()[-120:])
                                 for n in ("retro-watch.log", "retro-sync.log"))
            elif a == "speedtest":
                text = json.dumps(speedtest(st, base))
            elif a == "health":
                text = json.dumps(device_info(st, full=True))
            elif a == "sleep_timer":
                st.data["sleep_at"] = int(time.time() + max(1, int(arg or "30")) * 60)
                st.save()
                ra_commands_on()
                text = f"turns off at {time.strftime('%H:%M', time.localtime(st.data['sleep_at']))}"
            elif a == "cancel_sleep":
                st.data["sleep_at"] = 0
                st.save()
                text = "sleep timer off"
            elif a == "look":   # "<theme> <highlight colour>", picked on the phone
                theme, accent = arg.split()
                st.data.update(theme=theme, accent=accent)
                st.save()
                look_sync(st)
                text = "the new look is on"
            elif a == "restart":
                call(st, base, "POST", "/v1/retro/remote/result", json.dumps({"action": a, "text": "restarting the app's watcher"}).encode())
                subprocess.run(["pkill", "-f", "retro-gui.py"], check=False)
                os.execv(sys.executable, [sys.executable, str(HERE / "retro-sync-client.py"), "watch"])
            call(st, base, "POST", "/v1/retro/remote/result", json.dumps({"action": a, "text": text}).encode())
        except Exception as e:  # noqa: BLE001
            try:
                call(st, base, "POST", "/v1/retro/remote/result", json.dumps({"action": a, "text": f"failed: {e}"}).encode())
            except Exception:  # noqa: BLE001
                pass


class QuickMenu:
    """Hold Select for 2 s in a game: the game pauses and shows battery, Wi-Fi and the time; then within 5 s
    Up = save state + sync · Down = sleep in 30 min (again: off) · Left/Right = brightness · L1/R1 = volume.
    Any other button (or 5 s) resumes the game. Reads the pads directly (/dev/input), never grabs them."""
    SELECT, L1, R1 = 314, 310, 311
    DPAD = {544: "up", 545: "down", 546: "left", 547: "right"}

    def __init__(self) -> None:
        import struct
        self.fmt = "llHHi"
        self.size = struct.calcsize(self.fmt)
        self.fds: list[int] = []
        for ev in sorted(Path("/dev/input").glob("event*")):
            caps = _read(Path("/sys/class/input") / ev.name / "device/capabilities/key")
            if not caps:
                continue
            try:
                bits = int("".join(w.rjust(16, "0") for w in caps.split()), 16)
            except ValueError:
                continue
            if bits >> self.SELECT & 1:
                try:
                    self.fds.append(os.open(str(ev), os.O_RDONLY | os.O_NONBLOCK))
                except OSError:
                    continue
        self.sel_down = 0.0
        self.open_until = 0.0

    def _events(self) -> list[tuple[int, int, int]]:
        import struct
        out = []
        for fd in self.fds:
            while True:
                try:
                    data = os.read(fd, self.size * 32)
                except BlockingIOError:
                    break
                except OSError:
                    break
                if not data:
                    break
                for i in range(0, len(data) - self.size + 1, self.size):
                    _, _, typ, code, val = struct.unpack(self.fmt, data[i:i + self.size])
                    out.append((typ, code, val))
        return out

    def tick(self) -> None:
        if not self.fds or not State().data.get("quick_menu", True):
            return
        now = time.monotonic()
        for typ, code, val in self._events():
            act = ""
            if typ == 1 and code == self.SELECT:
                self.sel_down = now if val == 1 else 0.0
                continue
            if typ == 1 and val == 1:
                act = self.DPAD.get(code) or {self.L1: "l1", self.R1: "r1"}.get(code, "other")
            elif typ == 3 and code in (16, 17) and val != 0:   # D-pad as a hat
                act = {(16, -1): "left", (16, 1): "right", (17, -1): "up", (17, 1): "down"}.get((code, 1 if val > 0 else -1), "")
            if act and now < self.open_until:
                self._do(act)
        if self.sel_down and now - self.sel_down >= 2 and now >= self.open_until and _running_emulators():
            self.sel_down = 0.0
            self.open_until = now + 5
            pct, ch = battery()
            w = wifi_info()
            ra_cmd("PAUSE_TOGGLE")
            ra_cmd(f"SHOW_MSG {time.strftime('%H:%M')} · battery {pct}%{' charging' if ch else ''} · Wi-Fi {w.get('signal', '?')}% · "
                   "Up save+sync · Down sleep 30 min · Left/Right light · L1/R1 sound")
        elif self.open_until and now >= self.open_until:
            self.open_until = 0.0
            ra_cmd("PAUSE_TOGGLE")

    def _do(self, act: str) -> None:
        self.open_until = 0.0
        ra_cmd("PAUSE_TOGGLE")
        if act == "up":
            ra_cmd("SAVE_STATE")
            ra_cmd("SHOW_MSG Saved - syncing in the background")
            time.sleep(2)
            subprocess.Popen([sys.executable, str(HERE / "retro-sync-client.py"), "sync", "--saves-only"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif act == "down":
            st = State()
            if st.data.get("sleep_at"):
                st.data["sleep_at"] = 0
                ra_cmd("SHOW_MSG Sleep timer off")
            else:
                st.data["sleep_at"] = int(time.time() + 1800)
                ra_cmd(f"SHOW_MSG Saves, syncs and turns off at {time.strftime('%H:%M', time.localtime(st.data['sleep_at']))}")
            st.save()
        elif act in ("left", "right"):
            b = (brightness() or 50) + (10 if act == "right" else -10)
            set_brightness(b)
            ra_cmd(f"SHOW_MSG Brightness {max(5, min(100, b))}%")
        elif act in ("l1", "r1"):
            v = (volume() or 50) + (10 if act == "r1" else -10)
            set_volume(v)
            ra_cmd(f"SHOW_MSG Volume {max(0, min(100, v))}%")


def watch_extras() -> Any:  # noqa: ANN401
    """Called by `watch` every few seconds; keeps its own timers."""
    _apply_boot_settings()
    try:
        _startup_boot()
    except Exception as e:  # noqa: BLE001 - never stops the watcher
        print(f"startup picture: {e}", flush=True)
    qm = QuickMenu()
    t = {"remote": 0.0, "bat": 0.0, "warned": 100}
    waiter: threading.Thread | None = None

    def tick() -> None:
        nonlocal waiter
        now = time.time()
        qm.tick()
        st = State()
        if st.data.get("phone_control") and not (waiter and waiter.is_alive()):
            waiter = threading.Thread(target=_shell_wait, daemon=True)
            waiter.start()
        sleep_at = int(st.data.get("sleep_at") or 0)
        if sleep_at:
            if now >= sleep_at:
                st.data["sleep_at"] = 0
                st.save()
                _sleep_now("sleep timer")
                return
            if 55 <= sleep_at - now < 65:
                _say("Sleep timer: saving and turning off in 1 minute")
        if now - t["bat"] > 60:
            t["bat"] = now
            pct, charging = battery()
            if pct is not None:
                if charging:
                    st.data["bat_samples"] = []
                    t["warned"] = 100
                else:
                    pts = (st.data.get("bat_samples") or [])[-11:]
                    if not pts or now - pts[-1][0] >= 300:
                        st.data["bat_samples"] = pts + [[int(now), pct]]
                        st.save()
                    if pct <= 15 and t["warned"] > 15:
                        t["warned"] = 15
                        _say(f"Battery {pct}% - plug in soon")
                    if pct <= 5 and t["warned"] > 5:
                        t["warned"] = 5
                        ra_cmd("SAVE_STATE")
                        _say(f"Battery {pct}% - game saved")
        if now - t["remote"] > 120 and st.data.get("token"):
            t["remote"] = now
            _remote_check(st)
    return tick


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    pp = sub.add_parser("pair"); pp.add_argument("--lan", required=True); pp.add_argument("--words", required=True)
    pp.set_defaults(func=cmd_pair)

    ppw = sub.add_parser("pair-password", help="pair with just the server address + its web password")
    ppw.add_argument("--server", required=True, help="e.g. https://your-tunnel.trycloudflare.com or http://192.168.1.50:8791")
    ppw.add_argument("--password", required=True)
    ppw.add_argument("--user", default="admin", help="the PC's web sign-in name (default: admin)")
    ppw.set_defaults(func=cmd_pair_password)

    cp = sub.add_parser("config", help="set (or print) where ROMs/saves really live on this device")
    cp.add_argument("--rom-root"); cp.add_argument("--save-root"); cp.add_argument("--save-glob", nargs="*")
    cp.add_argument("--platform", choices=["darkos", "armada"])
    cp.set_defaults(func=cmd_config)

    sp = sub.add_parser("sync"); sp.add_argument("--save-root"); sp.add_argument("--save-glob", nargs="*")
    sp.add_argument("--refresh", action="store_true", help="re-learn the server's current addresses now")
    sp.add_argument("--profile", default=None, help="sync this person's saves only (default: the saved profile, or shared)")
    sp.add_argument("--saves-only", action="store_true", help="just the saves (used when a game closes)")
    sp.set_defaults(func=cmd_sync)

    sub.add_parser("roms").set_defaults(func=cmd_roms)

    ip = sub.add_parser("install"); ip.add_argument("system"); ip.add_argument("name")
    ip.set_defaults(func=cmd_install)

    urp = sub.add_parser("upload-roms", help="push this handheld's own ROM dumps up to the Homelab (LAN/Tailscale only)")
    urp.add_argument("--rom-root", help="where to read ROMs from (default: the configured rom_root)")
    urp.add_argument("--exclude", action="append", help="skip this system (repeatable), e.g. --exclude psx")
    urp.add_argument("--system", help="upload only this system")
    urp.set_defaults(func=cmd_upload_roms)

    ubp = sub.add_parser("upload-bios", help="send BIOS files to the Homelab (home network only)")
    ubp.add_argument("--dir", required=True, help="the BIOS folder, e.g. /run/media/<you>/<card>/Emulation/bios")
    ubp.add_argument("--system", default="", help="put top-level files under this system folder (e.g. psx)")
    ubp.set_defaults(func=cmd_upload_bios)

    rp = sub.add_parser("remove"); rp.add_argument("system"); rp.add_argument("name")
    rp.set_defaults(func=cmd_remove)

    sub.add_parser("streaming").set_defaults(func=cmd_streaming)

    sub.add_parser("continue").set_defaults(func=cmd_continue)

    shp = sub.add_parser("saves-history"); shp.add_argument("slot")
    shp.set_defaults(func=cmd_saves_history)

    srp = sub.add_parser("saves-restore"); srp.add_argument("slot"); srp.add_argument("version", type=int)
    srp.add_argument("--out", help="where to write it (default: ./<slot>)")
    srp.set_defaults(func=cmd_saves_restore)

    sub.add_parser("menu").set_defaults(func=cmd_menu)

    pcp = sub.add_parser("pair-code", help="pair with the 8-digit code (agent.py pair --code, or the phone)")
    pcp.add_argument("--code", required=True); pcp.add_argument("--lan", default="auto")
    pcp.set_defaults(func=cmd_pair_code)
    sub.add_parser("discover", help="list Homelab servers on this Wi-Fi (JSON)").set_defaults(func=cmd_discover)
    sub.add_parser("conflicts", help="save conflicts waiting for a choice (JSON)").set_defaults(func=cmd_conflicts)
    sub.add_parser("checkup", help="BIOS, games only here, games that could go (JSON)").set_defaults(func=cmd_checkup)
    ga = sub.add_parser("gamelist-art", help="box art into EmulationStation's game lists")
    ga.add_argument("--system", default="")
    ga.set_defaults(func=cmd_gamelist_art)
    pmp = sub.add_parser("portmaster", help="copy the ports staged on the Homelab (--list, --only NAME)")
    pmp.add_argument("--list", action="store_true"); pmp.add_argument("--only", action="append")
    pmp.set_defaults(func=cmd_portmaster)
    upp = sub.add_parser("update", help="update this app from the Homelab (any connection, tunnel too)")
    upp.add_argument("--check", action="store_true"); upp.set_defaults(func=cmd_update)
    pcp = sub.add_parser("pc", help="PC games: list | play APPID | install APPID | get FOLDER | port FOLDER")
    pcp.add_argument("action"); pcp.add_argument("arg", nargs="?"); pcp.set_defaults(func=cmd_pc)
    r = sub.add_parser("resolve", help="settle one save conflict")
    r.add_argument("slot")
    r.add_argument("keep", choices=["local", "server"])
    r.set_defaults(func=cmd_resolve)
    hap = sub.add_parser("homeapp", help="Homelab Home in place of the console's menu: status | install | remove")
    hap.add_argument("what", choices=["status", "install", "remove"], nargs="?", default="status")
    hap.set_defaults(func=cmd_homeapp)
    qpp = sub.add_parser("quickpanel", help="the panel over games (Start + X) on dArkOS: status | install | remove")
    qpp.add_argument("what", nargs="?", default="status", choices=["status", "install", "remove"])
    qpp.set_defaults(func=cmd_quickpanel)
    stp = sub.add_parser("startup", help="the startup picture on dArkOS: show | sync | use ID | random | original")
    stp.add_argument("what", nargs="?", default="show", choices=["show", "sync", "use", "random", "original"])
    stp.add_argument("id", nargs="?", default="")
    stp.set_defaults(func=cmd_startup)
    sub.add_parser("status", help="one JSON line for the app screens").set_defaults(func=cmd_status)
    dvp = sub.add_parser("device", help="battery, Wi-Fi, temperature, profile... as JSON"); dvp.add_argument("--full", action="store_true")
    dvp.set_defaults(func=cmd_device)
    sub.add_parser("speedtest", help="down/up speed to the Homelab (JSON)").set_defaults(func=cmd_speedtest)
    stp = sub.add_parser("set", help="one device setting (see cmd_set)"); stp.add_argument("key"); stp.add_argument("value")
    stp.set_defaults(func=cmd_set)
    btp = sub.add_parser("bt", help="Bluetooth: list | scan | pair MAC | connect MAC | disconnect MAC | remove MAC | on | off")
    btp.add_argument("action"); btp.add_argument("mac", nargs="?"); btp.set_defaults(func=cmd_bt)
    wfp = sub.add_parser("wifi", help="Wi-Fi: scan | connect SSID (password on stdin) | forget SSID")
    wfp.add_argument("action"); wfp.add_argument("ssid", nargs="?"); wfp.set_defaults(func=cmd_wifi)
    ntp = sub.add_parser("notes", help="a game's note: notes GAME [TEXT]"); ntp.add_argument("game"); ntp.add_argument("text", nargs="?")
    ntp.set_defaults(func=cmd_notes)
    fvp = sub.add_parser("fav", help="toggle a favourite: fav SYSTEM/ROM"); fvp.add_argument("game"); fvp.set_defaults(func=cmd_fav)
    sub.add_parser("backup", help="save this device's RetroArch/EmulationStation settings on the Homelab").set_defaults(func=cmd_backup)
    rbp = sub.add_parser("restore-backup", help="put the saved settings back (newest, or --version N)")
    rbp.add_argument("--version", type=int, default=0); rbp.add_argument("--slot", default="")
    rbp.set_defaults(func=cmd_restore_backup)
    wp = sub.add_parser("watch", help="background: sync saves when a game closes and after waking up")
    wp.add_argument("--every", type=float, default=5)
    wp.set_defaults(func=cmd_watch)

    sub.add_parser("should-sync").set_defaults(func=cmd_should_sync)

    gsp = sub.add_parser("game-save", help="share a PC game's save folder (e.g. stardewvalley /path/to/Saves)")
    gsp.add_argument("game"); gsp.add_argument("folder", nargs="?", default="")
    gsp.add_argument("--remove", action="store_true")
    gsp.set_defaults(func=cmd_game_save)

    prp = sub.add_parser("profile"); prp.add_argument("name", nargs="?", default=None,
        help="set the default profile for sync (omit to just show the current one)")
    prp.set_defaults(func=cmd_profile)

    args = p.parse_args()
    if getattr(args, "refresh", False):
        global FORCE_REFRESH
        FORCE_REFRESH = True
    try:
        args.func(args)
    except AgentError as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
