"""The Homelab TV stick (Zealz GK802 with tools/tvstick, owner request 2026-11-23) as a TV-page device.

The stick runs tools/tvstick/homelab_tv.py: mpv full screen plus a tiny keyed web API on port 8790. The card-making
script writes the same key into tvstick.json here, so there is no pairing step - the server only has to find the
stick's address on the home network (it answers GET /api/hello without a key).

Films are sent as a Jellyfin HLS stream transcoded to H.264 1080p + AAC stereo - the i.MX6 in the stick decodes
H.264 in hardware but not HEVC - and music as AAC. The phone's TV page controls it through /v1/tv/control.
"""

from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import jsonfile
from server_config import CONFIG_PATH

STATE = CONFIG_PATH.parent / "tvstick.json"
PORT = 8790
DEVICE_ID = "stick"


def load() -> dict[str, Any]:
    d = jsonfile.load(STATE, {})
    return d if isinstance(d, dict) else {}


def save(d: dict[str, Any]) -> None:
    jsonfile.save(STATE, d, indent=1)       # holds the box's key: written whole and private, or not at all


def configured() -> bool:
    return bool(load().get("key"))


def _call(url: str, path: str, body: dict[str, Any] | None = None, key: str = "", timeout: float = 4) -> dict[str, Any]:
    req = urllib.request.Request(url.rstrip("/") + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "X-Homelab-Key": key})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - the stick on the home network
        return json.loads(r.read(1 << 20) or b"{}")


def my_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))   # no packet is sent; this only picks the home-network address
        return s.getsockname()[0]
    finally:
        s.close()


def _hello(ip: str, port: int = PORT) -> dict[str, Any] | None:
    try:
        with socket.create_connection((ip, port), timeout=0.6):
            pass
        r = _call(f"http://{ip}:{port}", "/api/hello", timeout=3)
        return {**r, "url": f"http://{ip}:{port}"} if r.get("homelab_tv") else None
    except (OSError, ValueError):
        return None


def scan() -> list[dict[str, Any]]:
    """Every Homelab TV box / stick on this server's /24. `pairing` = new, waiting for its code."""
    net = ipaddress.ip_network(my_ip() + "/24", strict=False)
    with concurrent.futures.ThreadPoolExecutor(64) as ex:
        hits = [r for r in ex.map(_hello, [str(h) for h in net.hosts()]) if r]
    mine = load()
    return [{"id": str(r.get("id") or ""), "name": str(r.get("name") or "TV box")[:60], "url": r["url"],
             "version": str(r.get("version") or ""), "pairing": bool(r.get("pairing")),
             "mine": bool(mine.get("id")) and r.get("id") == mine.get("id")} for r in hits]


def find() -> dict[str, Any]:
    """Look for the paired box (or the older stick) on the home network and remember its address."""
    d = load()
    if not d.get("key"):
        raise ValueError("no TV box is paired yet - pick it on the TV page and type its code")
    hits = [r for r in scan() if not r["pairing"] and (r["mine"] or not d.get("id"))]
    if not hits:
        raise ValueError("the TV box did not answer - is it switched on and on the home Wi-Fi?")
    d["url"] = hits[0]["url"]
    save(d)
    return status()


def pair(url: str, code: str, mint: Any, revoke: Any, servers: list[str], server_name: str = "") -> dict[str, Any]:  # noqa: ANN401
    """Pair a new box with the code it showed on its setup page.

    The code never travels: both sides derive a key from it (PBKDF2), the server proves it has it (HMAC) and sends the
    box its keys sealed with it (AES-GCM). `mint(id, name)` makes the box's own device key (games and saves), and
    `revoke(id)` takes it back when the box refuses."""
    code = "".join(c for c in str(code) if c.isdigit())
    if len(code) != 6:
        raise ValueError("the code is the 6 digits the box showed on its setup page")
    u = urllib.parse.urlsplit(url)
    host = ipaddress.ip_address(u.hostname or "")          # an address from scan(), never a name
    if u.scheme != "http" or not host.is_private or (u.port or 0) < 1:
        raise ValueError("pick the box from the list")
    h = _hello(str(host), int(u.port or PORT))
    if not h:
        raise ValueError("the TV box did not answer - is it switched on?")
    if not h.get("pairing"):
        raise ValueError("that box is already paired")
    iters, box_id = int(h.get("it") or 0), str(h.get("id") or "")
    if not 100_000 <= iters <= 5_000_000 or not re.fullmatch(r"retro-tvbox-[0-9a-f]{6,32}", box_id):
        raise ValueError("that box gave an unexpected answer")
    k = hashlib.pbkdf2_hmac("sha256", code.encode(), base64.b64decode(str(h.get("salt") or "")), iters, 32)
    key, name = secrets.token_urlsafe(32), str(h.get("name") or "TV box")[:60]
    payload = {"key": key, "token": mint(box_id, name), "servers": servers, "server_name": server_name}
    nonce = os.urandom(12)
    sealed = nonce + AESGCM(k).encrypt(nonce, json.dumps(payload).encode(), b"tvbox-pair")
    ok = False
    try:
        r = _call(h["url"], "/api/pair", {"proof": hmac.new(k, b"tvbox-pair-request", hashlib.sha256).hexdigest(),
                                         "box": base64.b64encode(sealed).decode()}, timeout=20)
        raw = base64.b64decode(r["box"])
        ok = json.loads(AESGCM(k).decrypt(raw[:12], raw[12:], b"tvbox-paired")).get("id") == box_id
    except urllib.error.HTTPError as e:
        raise ValueError({403: "wrong code - check the 6 digits", 429: "too many wrong codes - wait ten minutes",
                          409: "that box is already paired"}.get(e.code, "the box refused the pairing")) from None
    except (OSError, KeyError, InvalidTag):
        raise ValueError("the pairing was interrupted - try again") from None
    finally:
        if not ok:
            revoke(box_id)
    if not ok:
        raise ValueError("that box gave an unexpected answer")
    save({"key": key, "id": box_id, "name": name, "url": h["url"]})
    return status()


def status() -> dict[str, Any]:
    d = load()
    out = {"configured": bool(d.get("key")), "name": d.get("name") or "TV stick", "url": d.get("url") or "", "online": False}
    if d.get("url") and d.get("key"):
        try:
            out.update(_call(d["url"], "/api/status", key=d["key"]), online=True)
        except (OSError, ValueError):
            pass
    return out


def device_row() -> dict[str, Any] | None:
    """The stick as a TV-page device (same shape as the Jellyfin sessions)."""
    if not configured():
        return None
    st = status()
    return {"id": DEVICE_ID, "name": st["name"], "client": "Homelab TV stick", "kind": "tv", "online": st["online"],
            "playing": st.get("title") or None}


def _jellyfin_base() -> tuple[str, str]:
    from smart import integrations
    c = integrations.get("jellyfin") or {}
    url, key = str(c.get("url") or ""), str(c.get("api_key") or "")
    if not url or not key:
        raise ValueError("Jellyfin is not connected yet (Server > Integrations)")
    u = urllib.parse.urlsplit(url)
    host = u.hostname or ""
    if host in ("localhost", "127.0.0.1", "::1", "jellyfin"):   # the stick needs the server's home-network address
        host = my_ip()
    return f"{u.scheme}://{host}:{u.port or 8096}", key


def stream_url(item: str, music: bool = False) -> str:
    base, key = _jellyfin_base()
    sess = secrets.token_hex(8)
    if music:
        q = {"api_key": key, "Container": "mp3,aac,m4a,flac", "AudioCodec": "aac", "MaxStreamingBitrate": 320000,
             "TranscodingContainer": "ts", "TranscodingProtocol": "http", "DeviceId": "homelab-tvstick", "PlaySessionId": sess}
        return f"{base}/Audio/{item}/universal?" + urllib.parse.urlencode(q)
    q = {"api_key": key, "MediaSourceId": item, "VideoCodec": "h264", "AudioCodec": "aac", "MaxStreamingBitrate": 8_000_000,
         "MaxWidth": 1920, "MaxHeight": 1080, "TranscodingMaxAudioChannels": 2, "SegmentContainer": "ts",
         "DeviceId": "homelab-tvstick", "PlaySessionId": sess}
    return f"{base}/Videos/{item}/master.m3u8?" + urllib.parse.urlencode(q)


def _need() -> dict[str, Any]:
    d = load()
    if not d.get("url") or (d.get("id") and not _is_mine(d)):      # new, or the router gave the box another address
        find()
        d = load()
    return d


def _is_mine(d: dict[str, Any]) -> bool:
    try:
        return _call(d["url"], "/api/hello", timeout=3).get("id") == d["id"]
    except (OSError, ValueError):
        return False


def play(item: str, title: str = "", start_s: int = 0, music: bool = False) -> dict[str, Any]:
    d = _need()
    return _call(d["url"], "/api/play", {"url": stream_url(item, music), "title": title, "start_s": start_s}, d["key"], timeout=10)


# 2026-11-30: the phone's TV remote sends Jellyfin navigation names. The stick is a plain player (mpv, no menus), so
# they get player meanings: arrows left/right = back/forward 10 s, up/down = volume, OK = play/pause, Back/Home = stop.
_REMOTE = {"moveup": "volumeup", "movedown": "volumedown", "select": "playpause", "back": "stop", "gohome": "stop",
           "togglecontextmenu": "playpause", "toggleosdmenu": "playpause"}


def remote_command(command: str, pos_s: float | None) -> tuple[str, Any]:
    """Pure: (stick command, value) for one remote key; seeks are absolute on the stick."""
    c = command.lower()
    if c in ("moveleft", "moveright"):
        return "seek", max(0.0, float(pos_s or 0) + (10 if c == "moveright" else -10))
    return _REMOTE.get(c, c), None


def control(command: str, value: Any = None) -> dict[str, Any]:  # noqa: ANN401
    d = _need()
    c = command.lower()
    if c in ("moveleft", "moveright"):
        # not knowing the place is an error: a guess of 0 would throw the film back to its start
        pos = float(_call(d["url"], "/api/status", key=d["key"]).get("pos_s") or 0)
        c, value = remote_command(c, pos)
    elif c in _REMOTE:
        c, value = remote_command(c, None)
    else:
        c = {"unpause": "resume", "play": "resume", "setvolume": "volume"}.get(c, c)
    return _call(d["url"], "/api/control", {"command": c, "value": value}, d["key"])
