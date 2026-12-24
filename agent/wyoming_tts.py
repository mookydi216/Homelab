"""M2 #10 one voice for the assistant: text -> WAV through the Wyoming-Piper container already on this server (port 10200).

Wyoming is JSON lines over TCP: we send {"type":"synthesize","data":{"text","voice":{"name"}}} and read audio-start, then
audio-chunk events (each followed by `payload_length` raw PCM bytes), then audio-stop. Pure protocol code; the route is in
routes_assistant_tools.py (`POST /v1/voice/say`).
"""

from __future__ import annotations

import io
import json
import socket
import wave

DEFAULT_VOICE = "pt_PT-tugão-medium"


def _readline(f: io.BufferedReader) -> dict:
    line = f.readline()
    if not line:
        raise ConnectionError("Piper closed the connection")
    return json.loads(line)


def synthesize(text: str, host: str = "127.0.0.1", port: int = 10200, voice: str = DEFAULT_VOICE, timeout: float = 60) -> bytes:
    """A complete WAV file of `text` spoken by Piper."""
    text = " ".join(str(text).split())[:800]
    if not text:
        raise ValueError("nothing to say")
    pcm, fmt = bytearray(), {"rate": 22050, "width": 2, "channels": 1}
    with socket.create_connection((host, port), timeout=timeout) as s:
        f = s.makefile("rwb")
        f.write((json.dumps({"type": "synthesize", "data": {"text": text, "voice": {"name": voice}}}) + "\n").encode())
        f.flush()
        while True:
            ev = _readline(f)
            data = ev.get("data") or {}
            plen = int(ev.get("payload_length") or 0)
            dlen = int(ev.get("data_length") or 0)
            if dlen:                                    # newer Wyoming versions put the event data in a following block
                data = json.loads(f.read(dlen))
            payload = f.read(plen) if plen else b""
            t = ev.get("type")
            if t == "audio-start":
                fmt = {"rate": int(data.get("rate", 22050)), "width": int(data.get("width", 2)), "channels": int(data.get("channels", 1))}
            elif t == "audio-chunk":
                pcm += payload
            elif t == "audio-stop":
                break
            elif t == "error":
                raise RuntimeError(str(data.get("text") or "Piper error")[:100])
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(fmt["channels"])
        w.setsampwidth(fmt["width"])
        w.setframerate(fmt["rate"])
        w.writeframes(bytes(pcm))
    return out.getvalue()
