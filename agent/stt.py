"""Speech to text for voice memos and the voice assistant. Order: a transcription server on the big PC or this server
(OpenAI-style `/v1/audio/transcriptions`: faster-whisper-server, whisper.cpp server, LocalAI), then a command you set
(`[stt] command = "whisper-cli -m /models/ggml-base.bin -nt -f {wav}"`). Off unless the `stt` feature is on."""

from __future__ import annotations

import json
import os
import secrets
import shlex
import subprocess
import tempfile
import urllib.request
from typing import Any

from localai import Disabled, LocalAI, Unavailable


def multipart(fields: dict[str, str], name: str, filename: str, data: bytes, ctype: str = "audio/wav") -> tuple[bytes, str]:
    b = secrets.token_hex(12)
    out = b""
    for k, v in fields.items():
        out += f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    out += f'--{b}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\nContent-Type: {ctype}\r\n\r\n'.encode() + data + b"\r\n"
    return out + f"--{b}--\r\n".encode(), f"multipart/form-data; boundary={b}"


def transcribe(ai: LocalAI, wav: bytes, cfg: dict[str, Any], language: str = "") -> dict[str, str]:
    f = ai.compute.feature("stt")
    if not f["on"]:
        raise Disabled("speech to text is switched off (Settings > Other machines > AI features)")
    if len(wav) < 1000:
        raise ValueError("that recording is empty")
    last = ""
    for label, node in ai.where_now("stt"):
        try:
            body, ctype = multipart({"model": f["model"] or node.get("model", "") or "whisper-1", **({"language": language} if language else {}),
                                     "response_format": "json"}, "file", "audio.wav", wav)
            h = {"Content-Type": ctype, **({"Authorization": "Bearer " + node["api_key"]} if node.get("api_key") else {})}
            with urllib.request.urlopen(urllib.request.Request(node["url"] + "/v1/audio/transcriptions", data=body, headers=h), timeout=180) as r:  # noqa: S310
                return {"text": json.loads(r.read(2_000_000))["text"].strip(), "where": label}
        except Exception as e:  # noqa: BLE001
            last = str(e)
    cmd = str((cfg or {}).get("command", "")).strip()
    if cmd:
        fd, path = tempfile.mkstemp(suffix=".wav")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(wav)
            r = subprocess.run([a.replace("{wav}", path) for a in shlex.split(cmd)], capture_output=True, text=True, timeout=300, check=False)  # noqa: S603
            if r.returncode == 0 and r.stdout.strip():
                return {"text": " ".join(r.stdout.split()), "where": "this server"}
            last = (r.stderr or "the command printed nothing")[-150:]
        except (OSError, subprocess.TimeoutExpired) as e:      # not installed, or stuck: "not reachable" like the rest
            last = str(e)[-150:]
        finally:
            os.unlink(path)
    raise Unavailable("no speech-to-text is reachable" + (f" ({last})" if last else "") + ": run a transcription server on the big PC, or set [stt] command")


# --------------------------------------------------------------------------- status helpers
LANG_WORDS = {"en": "English", "pt": "Portuguese", "pt-PT": "Portuguese (Portugal)", "pt-BR": "Portuguese (Brazil)",
              "es": "Spanish", "fr": "French", "de": "German", "it": "Italian"}


def language_word(code: str) -> str:
    """A friendly name for a speech-to-text language code."""
    c = str(code or "")
    return LANG_WORDS.get(c, c.upper() or "automatic")


def transcript_line(result: dict[str, str]) -> str:
    """One line for a transcription: the text and where it was done."""
    r = result or {}
    text = str(r.get("text") or "").strip()[:90] or "(nothing recognised)"
    return f"{text} - by {str(r.get('where') or 'unknown')}"


def wav_seconds(size: int) -> int:
    """Rough seconds of audio in a 16 kHz 16-bit mono WAV of this byte size."""
    return max(0, int((int(size or 0) - 44) / 32000))


def length_text(seconds: float) -> str:
    """A duration as 'm:ss', for a recording row."""
    s = max(0, int(seconds or 0))
    m, sec = divmod(s, 60)
    return f"{m}:{sec:02d}"


def setup_hint(cfg: dict[str, Any]) -> str:
    """How speech-to-text is set up, in plain words, for a settings card."""
    cmd = str((cfg or {}).get("command", "")).strip()
    return "local command fallback set" if cmd else "transcription server on a machine"
