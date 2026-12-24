"""Download hold (owner 2026-12-07: "stop all agent downloads and etc until I tell you to resume in a week";
the server runs on the owner's phone 4G for a while).

While `net-hold.json` (beside config.toml) says {"on": true}, the agent does not use the internet for anything heavy:

  * every urllib / requests GET to a PUBLIC address is refused (manga, books, subtitles, metadata, covers, updates,
    feeds ...), except the small messaging / weather hosts in LIGHT_HOSTS;
  * POST/PUT to public hosts stays allowed (AI chat answers, push wake-ups, Telegram, WhatsApp, email are small);
  * subprocesses that download are refused: yt-dlp, aria2c, wget, curl, spotdl, ollama pull, docker pull,
    git clone/fetch/pull, pip install, restic to a remote repository, rclone.
  * home network, Tailscale and this PC itself are never held (phone sync, Jellyfin on Wi-Fi, the WhatsApp gateway).

Refusals raise the usual network errors (urllib.error.URLError / OSError) with a plain reason, so every loop that already
copes with "offline" simply retries later. The hold never ends by itself: only the owner turns it off
(Manager > Network > "Hold downloads", POST /v1/manager/net/hold, or `agent.py net-hold off`).

`install()` patches the libraries once, at agent start (server_app imports this first).
"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

PATH = Path(os.environ.get("HOMELAB_NET_HOLD", Path(__file__).resolve().parent / "net-hold.json"))
LIGHT_HOSTS = ("api.telegram.org", "api.open-meteo.com", "ntfy.sh", "api.anthropic.com", "openrouter.ai",
               "api.openai.com", "generativelanguage.googleapis.com", "web.whatsapp.com", "graph.facebook.com")
# 2026-12-07 (owner: "stop all internet usage until I tell you to resume it"): with {"strict": true} even the light
# hosts and POSTs are refused - only WhatsApp (owner: "WhatsApp traffic is fine") and the home network/Tailscale stay.
STRICT_HOSTS = ("web.whatsapp.com", "whatsapp.net", "whatsapp.com")
HEAVY_CMDS = {"yt-dlp", "yt_dlp", "aria2c", "wget", "curl", "spotdl", "rclone", "gallery-dl"}
REMOTE_REPO = ("sftp:", "s3:", "rest:", "b2:", "rclone:", "azure:", "gs:", "swift:")

_cache: dict[str, Any] = {"t": 0.0, "mtime": None, "state": {"on": False}}
_installed = False


def state() -> dict[str, Any]:
    """{"on": bool, "since": epoch, "note": str} - re-read at most every 2 s (cheap enough for every request)."""
    now = time.monotonic()
    if now - _cache["t"] < 2:
        return _cache["state"]
    _cache["t"] = now
    try:
        m = PATH.stat().st_mtime
    except OSError:
        _cache.update(mtime=None, state={"on": False})
        return _cache["state"]
    if m != _cache["mtime"]:
        try:
            s = json.loads(PATH.read_text())
            _cache["state"] = s if isinstance(s, dict) else {"on": False}
        except (OSError, ValueError):
            _cache["state"] = {"on": True, "note": "net-hold.json unreadable - holding to be safe"}
        _cache["mtime"] = m
    return _cache["state"]


def held() -> bool:
    s = state()
    # 2026-12-07 (app "two-finger hush"): a short hold carries `until` and lifts itself
    until = s.get("until")
    if s.get("on") and until and time.time() > float(until):
        return False
    return bool(s.get("on"))


def set_hold(on: bool, note: str = "", minutes: float = 0, strict: bool | None = None) -> dict[str, Any]:
    if on and minutes > 0 and held() and not state().get("until"):
        return state()   # a longer hold is already on: an hour's hush must not end it early
    s = {"on": bool(on), "since": int(time.time()), "note": str(note)[:200]}
    keep = state().get("strict") if strict is None else strict
    if on and keep:
        s["strict"] = True
    if on and minutes > 0:
        s["until"] = int(time.time() + float(minutes) * 60)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(s))
    os.replace(tmp, PATH)
    _cache["t"] = 0.0
    return s


def reason() -> str:
    s = state()
    since = time.strftime("%d %b", time.localtime(s.get("since") or time.time()))
    what = "all internet use is" if s.get("strict") else "downloads are"
    return f"{what} on hold since {since} (Manager > Network to resume)"


def _local_host(host: str) -> bool:
    host = (host or "").strip("[]").lower()
    if not host or host == "localhost" or host.endswith((".local", ".lan", ".home", ".internal", ".ts.net")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            ip = ipaddress.ip_address(socket.gethostbyname(host))  # cached by the resolver; a name we can't resolve is public
        except OSError:
            return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip in ipaddress.ip_network("100.64.0.0/10")


def allowed(url: str, method: str = "GET") -> bool:
    if not held():
        return True
    host = urllib.parse.urlsplit(url).hostname or ""
    if _local_host(host):
        return True
    if state().get("strict"):
        return any(host == h or host.endswith("." + h) for h in STRICT_HOSTS)
    if any(host == h or host.endswith("." + h) for h in LIGHT_HOSTS):
        return True
    return method.upper() not in ("GET", "HEAD")


def command_allowed(argv: Any) -> bool:  # noqa: ANN401
    if not held():
        return True
    args = [str(a) for a in (argv if isinstance(argv, (list, tuple)) else str(argv).split())]
    if not args:
        return True
    exe = os.path.basename(args[0])
    rest = args[1:]
    if exe in HEAVY_CMDS:
        return False
    if exe in ("python", "python3") and "-m" in rest and rest[rest.index("-m") + 1:][:1] in (["yt_dlp"], ["pip"], ["spotdl"]):
        return False
    first = rest[:1]
    if exe == "ollama" and first == ["pull"] or exe == "docker" and first == ["pull"] or exe in ("pip", "pip3") and first == ["install"]:
        return False
    if exe == "git" and any(a in ("clone", "fetch", "pull") for a in rest[:3]):
        return False
    return not (exe == "restic" and any(a.startswith(REMOTE_REPO) for a in rest))


def install() -> None:
    """Patch urllib, requests and subprocess once. Safe to call twice."""
    global _installed
    if _installed:
        return
    _installed = True

    orig_open = urllib.request.OpenerDirector.open

    def guarded_open(self, fullurl, data=None, timeout=socket._GLOBAL_DEFAULT_TIMEOUT):  # noqa: ANN001, ANN202
        url = fullurl.full_url if isinstance(fullurl, urllib.request.Request) else str(fullurl)
        method = fullurl.get_method() if isinstance(fullurl, urllib.request.Request) else ("POST" if data is not None else "GET")
        if not allowed(url, method):
            raise urllib.error.URLError(reason())
        return orig_open(self, fullurl, data, timeout)

    urllib.request.OpenerDirector.open = guarded_open  # type: ignore[method-assign]

    try:
        import requests

        orig_req = requests.Session.request

        def guarded_req(self, method, url, *a, **kw):  # noqa: ANN001, ANN002, ANN003, ANN202
            if not allowed(str(url), str(method)):
                raise requests.ConnectionError(reason())
            return orig_req(self, method, url, *a, **kw)

        requests.Session.request = guarded_req  # type: ignore[method-assign]
    except ImportError:
        pass

    orig_popen = subprocess.Popen

    class HeldPopen(orig_popen):  # type: ignore[misc, valid-type]
        def __init__(self, args, *a, **kw):  # noqa: ANN001, ANN002, ANN003
            if not command_allowed(args):
                raise OSError(reason())
            super().__init__(args, *a, **kw)

    subprocess.Popen = HeldPopen  # type: ignore[misc]
