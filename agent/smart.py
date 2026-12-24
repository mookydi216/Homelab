"""Shared state for the smart-home / local-AI / integrations features: the compute nodes, saved connections, the MQTT
link, lights, the assistant and the ESP32 voice devices. Imports no routes, so the Gate and the routes can both use it."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import shlex
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

import assistant as assistant_mod
import home as home_mod
import integrations as integrations_mod
import jsonfile
import localai
import mqtt_client
import stt
from compute import Compute
from server_config import CFG, CONFIG_PATH

D = CONFIG_PATH.parent
compute = Compute(D / "compute.json")
integrations = integrations_mod.Integrations(D / "integrations.json")
ai = localai.LocalAI(compute, dict(CFG.get("local_ai") or {}))
_mqtt: dict[str, Any] = {"client": None, "sig": None}
_mqtt_lock = threading.RLock()      # routes and background loops both ask: only one may make the link


def mqtt() -> mqtt_client.Mqtt | None:
    """The MQTT link, started the first time it is needed and restarted when the saved settings change."""
    with _mqtt_lock:
        return _mqtt_link()


def _mqtt_link() -> mqtt_client.Mqtt | None:
    cfg = integrations.get("mqtt")
    if not cfg:
        return None
    sig = json.dumps(cfg, sort_keys=True)
    if _mqtt["sig"] != sig:
        if _mqtt["client"] is not None:
            _mqtt["client"].stop()
        c = mqtt_client.Mqtt(cfg["host"], int(cfg.get("port") or 1883), cfg.get("user", ""), cfg.get("password", ""), bool(cfg.get("tls")),
                             client_id="homelab-" + secrets.token_hex(3))
        _mqtt.update(client=c, sig=sig)
        for f in home.subscriptions():
            c.subscribe(f)
        c.subscribe("zigbee2mqtt/bridge/devices")
        c.subscribe("tele/+/LWT")
        c.start()
    elif _mqtt["client"] is not None:
        for f in home.subscriptions():
            _mqtt["client"].subscribe(f)
    return _mqtt["client"]


def _ha_module(mid: str) -> dict[str, Any] | None:
    import server_app  # noqa: PLC0415 - server_app imports this module
    m = server_app.modules.get_visible(mid, None, is_manager=True)
    return m["config"] if m and m.get("kind") == "homeassistant" else None


home = home_mod.Home(D / "home.json", mqtt, ha_module=_ha_module)
assistant = assistant_mod.Assistant(home, ai)
STT_CFG = dict(CFG.get("stt") or {})
TTS_CFG = dict(CFG.get("tts") or {})


# --------------------------------------------------------------------------- ESP32 / room devices
class VoiceDevices:
    """Devices (an ESP32 with a microphone, a wall panel...) that talk to the assistant on the home network with their own
    key. A key only reaches /lan/voice, only from the local network, and only the assistant behind it."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, dict[str, str]] = jsonfile.load(path, {})

    def _save(self) -> None:
        jsonfile.save(self.path, self.data, indent=None)

    def add(self, name: str) -> tuple[str, str]:
        name = name.strip()[:30]
        if not name:
            raise ValueError("name the device")
        did, key = secrets.token_hex(3), secrets.token_urlsafe(24)
        self.data[did] = {"name": name, "h": hashlib.sha256(key.encode()).hexdigest()}
        self._save()
        return did, key

    def remove(self, did: str) -> bool:
        if self.data.pop(did, None) is None:
            return False
        self._save()
        return True

    def check(self, key: str) -> str | None:
        h = hashlib.sha256(key.encode()).hexdigest()
        for did, d in self.data.items():
            if hmac.compare_digest(d["h"], h):
                return did
        return None

    def public(self) -> list[dict[str, str]]:
        return [{"id": k, "name": v["name"]} for k, v in self.data.items()]


voice_devices = VoiceDevices(D / "voice-devices.json")


def speak(text: str) -> bytes | None:
    """Optional text to speech with a command that writes a WAV (`[tts] command = "piper -m voice.onnx -f {out}"`, text on stdin)."""
    cmd = str(TTS_CFG.get("command", "")).strip()
    if not cmd:
        return None
    fd, out = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    try:
        r = subprocess.run([a.replace("{out}", out) for a in shlex.split(cmd)], input=text.encode(), capture_output=True, timeout=60, check=False)  # noqa: S603
        return Path(out).read_bytes() if r.returncode == 0 and Path(out).stat().st_size > 100 else None
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        Path(out).unlink(missing_ok=True)


def transcribe(wav: bytes) -> dict[str, str]:
    return stt.transcribe(ai, wav, STT_CFG)


def is_lan(scope: dict[str, Any]) -> bool:
    headers = dict(scope.get("headers") or [])
    if b"cf-connecting-ip" in headers or b"cf-ray" in headers:
        return False
    try:
        ip = ipaddress.ip_address((scope.get("client") or ("", 0))[0])
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


class VoiceServer:
    """ASGI side of /lan/voice: plain HTTP on the home network, one key per device (Authorization: Bearer <key>).
      POST /lan/voice/ask    {"text": "..."}      -> {"reply": "..."}
      POST /lan/voice/audio  16-bit WAV body      -> {"text": heard, "reply": "..."}   (add ?tts=1 for a WAV answer if [tts] is set)"""

    def claims(self, path: str) -> bool:
        return path == "/lan/voice" or path.startswith("/lan/voice/")

    async def handle(self, scope: dict[str, Any], receive: Any, send: Any) -> None:  # noqa: ANN401
        import asyncio

        async def reply(status: int, obj: Any = None, raw: bytes | None = None, ctype: str = "application/json") -> None:  # noqa: ANN401
            body = raw if raw is not None else json.dumps(obj).encode()
            await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", ctype.encode()), (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})

        if not is_lan(scope):
            return await reply(403, {"detail": "local network only"})
        headers = {k.decode().lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        auth = headers.get("authorization", "")
        did = voice_devices.check(auth[7:].strip()) if auth[:7].lower() == "bearer " else None
        if did is None:
            return await reply(401, {"detail": "unknown device key"})
        body, more = b"", True
        while more:
            m = await receive()
            body += m.get("body", b"")
            more = m.get("more_body", False)
            if len(body) > 4 * 1024 * 1024:
                return await reply(413, {"detail": "too long"})
        path, q = scope["path"], scope.get("query_string", b"").decode()
        try:
            if path == "/lan/voice/ask" and scope["method"] == "POST":
                text = str(json.loads(body or b"{}").get("text", ""))
                heard = text
            elif path == "/lan/voice/audio" and scope["method"] == "POST":
                heard = (await asyncio.to_thread(transcribe, body))["text"]
            else:
                return await reply(404, {"detail": "not found"})
            r = await asyncio.to_thread(assistant.ask, heard)
            if "tts=1" in q:
                wav = await asyncio.to_thread(speak, r["reply"])
                if wav:
                    return await reply(200, raw=wav, ctype="audio/wav")
            return await reply(200, {"text": heard, "reply": r["reply"]})
        except (ValueError, PermissionError, OSError) as e:
            return await reply(400 if isinstance(e, ValueError) else 503, {"detail": str(e)[:200]})


voice_server = VoiceServer()
