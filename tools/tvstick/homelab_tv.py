#!/usr/bin/env python3
"""Homelab TV receiver - runs ON the TV stick (Zealz GK802, Debian armhf).

The Homelab server sends it something to play; it plays it full screen on the TV with mpv and answers the phone's
pause / seek / volume / stop through the server. Nothing on the stick reaches out to the internet.

  GET  /api/hello                      {name, version, playing}          (no key needed - lets the server find it)
  GET  /api/status                     {playing, title, pos_s, dur_s, paused, volume}
  POST /api/play    {url, title, start_s}
  POST /api/control {command: pause|resume|stop|seek|volume, value}

Every call except /api/hello needs the header  X-Homelab-Key: <key>  (the key in /etc/homelab-tv.json, which the
server wrote onto the card when it made it). Standard library only - no pip on the stick.
"""

from __future__ import annotations

import hmac
import json
import os
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "1.0"
CONF = Path(os.environ.get("HOMELAB_TV_CONF", "/etc/homelab-tv.json"))
SOCK = "/run/homelab-tv/mpv.sock"
cfg = json.loads(CONF.read_text()) if CONF.exists() else {}
KEY = str(cfg.get("key", ""))
NAME = str(cfg.get("name", "TV stick"))
PORT = int(cfg.get("port", 8790))
SERVER = str(cfg.get("server", ""))        # only these addresses may send commands (plus localhost)

# mpv straight on the screen (no desktop): GPU output on the Vivante GPU (etnaviv), H.264 decoded by the i.MX6 VPU
# (coda, v4l2m2m). If the GPU path fails, the plain DRM output still works (software scaling, slower).
MPV_BASE = ["mpv", "--idle=yes", "--force-window=yes", "--fs", "--no-terminal", "--keep-open=no",
            f"--input-ipc-server={SOCK}", "--osd-level=1", "--osd-font-size=40", "--cache=yes",
            "--demuxer-max-bytes=48MiB", "--hwdec=v4l2m2m-copy", "--audio-device=auto"]
OUTPUTS = [["--vo=gpu", "--gpu-context=drm"], ["--vo=drm"]]

_lock = threading.Lock()
_state = {"title": "", "playing": False}
_proc: subprocess.Popen | None = None


def _start_mpv() -> None:
    """Keep one idle mpv on screen; restart it (trying the safer output) if it dies."""
    global _proc
    Path(SOCK).parent.mkdir(parents=True, exist_ok=True)
    for out in OUTPUTS:
        try:
            Path(SOCK).unlink(missing_ok=True)
        except OSError:
            pass
        _proc = subprocess.Popen(MPV_BASE + out, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            if Path(SOCK).exists() or _proc.poll() is not None:
                break
            time.sleep(0.1)
        if _proc.poll() is None:
            _ipc(["show-text", f"Homelab TV · ready ({socket.gethostname()})", 600000])
            return


def _ipc(cmd: list, want: bool = False):
    """One JSON command to mpv. Returns its data when [want]."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(3)
            s.connect(SOCK)
            s.sendall((json.dumps({"command": cmd, "request_id": 7}) + "\n").encode())
            for line in s.makefile("rb"):
                msg = json.loads(line)
                if msg.get("request_id") == 7:          # mpv also sends its events here, sometimes before the answer
                    return msg.get("data") if want else msg.get("error") == "success"
    except (OSError, ValueError):
        pass
    return None


def _watchdog() -> None:
    while True:
        if _proc is None or _proc.poll() is not None:
            _start_mpv()
        time.sleep(3)


def _status() -> dict:
    idle = _ipc(["get_property", "idle-active"], want=True)
    return {"name": NAME, "version": VERSION, "playing": idle is False, "title": _state["title"] if idle is False else "",
            "pos_s": _ipc(["get_property", "time-pos"], want=True), "dur_s": _ipc(["get_property", "duration"], want=True),
            "paused": bool(_ipc(["get_property", "pause"], want=True)), "volume": _ipc(["get_property", "volume"], want=True)}


class H(BaseHTTPRequestHandler):
    server_version = "HomelabTV/" + VERSION

    def log_message(self, *a) -> None:  # noqa: ANN002 - quiet
        pass

    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _allowed(self) -> bool:
        ip = self.client_address[0]
        if SERVER and ip not in (SERVER, "127.0.0.1"):
            return False
        return bool(KEY) and hmac.compare_digest(self.headers.get("X-Homelab-Key", ""), KEY)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(min(n, 65536)) or b"{}")
        except ValueError:
            return {}

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/api/hello":
            return self._send(200, {"homelab_tv": True, "name": NAME, "version": VERSION})
        if not self._allowed():
            return self._send(403, {"error": "wrong key"})
        if self.path == "/api/status":
            return self._send(200, _status())
        self._send(404, {"error": "unknown"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._allowed():
            return self._send(403, {"error": "wrong key"})
        b = self._body()
        with _lock:
            if self.path == "/api/play":
                url = str(b.get("url") or "")
                if not url.startswith(("http://", "https://")):
                    return self._send(400, {"error": "url must be http(s)"})
                _state["title"] = str(b.get("title") or "")[:200]
                start = float(b.get("start_s") or 0)
                opts = f"start={start}" if start > 0 else ""
                ok = _ipc(["loadfile", url, "replace", opts] if opts else ["loadfile", url, "replace"])
                _ipc(["set_property", "pause", False])
                if _state["title"]:
                    _ipc(["show-text", _state["title"], 4000])
                return self._send(200 if ok else 502, {"ok": bool(ok)})
            if self.path == "/api/control":
                c, v = str(b.get("command") or "").lower(), b.get("value")
                ok = {
                    "pause": lambda: _ipc(["set_property", "pause", True]),
                    "resume": lambda: _ipc(["set_property", "pause", False]),
                    "unpause": lambda: _ipc(["set_property", "pause", False]),
                    "playpause": lambda: _ipc(["cycle", "pause"]),
                    "stop": lambda: _ipc(["stop"]) and _ipc(["show-text", "Homelab TV · ready", 600000]),
                    "seek": lambda: _ipc(["seek", float(v or 0), "absolute"]),
                    "volume": lambda: _ipc(["set_property", "volume", max(0, min(130, int(50 if v is None else v)))]),
                    "volumeup": lambda: _ipc(["add", "volume", 5]),
                    "volumedown": lambda: _ipc(["add", "volume", -5]),
                    "mute": lambda: _ipc(["cycle", "mute"]),
                }.get(c, lambda: None)()
                return self._send(200 if ok else 400, {"ok": bool(ok)})
        self._send(404, {"error": "unknown"})


if __name__ == "__main__":
    threading.Thread(target=_watchdog, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
