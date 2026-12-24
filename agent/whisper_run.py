"""One speech-to-text job, run as its own low-priority process by whisper_jobs.py (so it can be stopped at once and its
memory goes back when it ends):

  python whisper_run.py <audio> <out.jsonl> [--model small] [--langs pt,en] [--threads 2]

Writes JSON lines to <out.jsonl>: first {"language", "duration"}, then one {"start", "end", "text"} per segment, flushed as
it goes. When <out.jsonl> already has segments, it goes on from the end of the last one (a resumed audiobook).
The language is detected; when it is not one of --langs, the most likely of those is used instead.
Audio is decoded by ffmpeg in 10-minute pieces (16 kHz mono), so a 20-hour audiobook never sits in memory whole.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

RATE = 16000
CHUNK = 600  # seconds of audio decoded and transcribed at a time


def probe_duration(path: str) -> float:
    try:
        r = subprocess.run(["ffprobe", "-v", "quiet", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                           capture_output=True, text=True, timeout=60, check=False)
        return float(r.stdout.strip() or 0)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0.0


def readable(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return bool(f.read(1))
    except OSError:
        return False


def decode(path: str, start: float, secs: float) -> "Any":  # noqa: F821
    """`secs` seconds of audio from `start`, as 16 kHz mono float32 (numpy)."""
    import numpy as np

    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "quiet", "-ss", f"{start:.2f}", "-t", f"{secs:.2f}", "-i", path, "-vn",
                        "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"], capture_output=True, timeout=max(120, secs), check=False)
    return np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("out")
    ap.add_argument("--model", default="small")
    ap.add_argument("--langs", default="pt,en")
    ap.add_argument("--threads", type=int, default=2)
    a = ap.parse_args(argv)
    from faster_whisper import WhisperModel  # type: ignore

    start, header = 0.0, None
    if os.path.exists(a.out):
        with open(a.out, encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if "language" in row:
                    header = row
                elif "end" in row:
                    start = max(start, float(row["end"]))
    langs = [x.strip() for x in a.langs.split(",") if x.strip()]
    duration = (header or {}).get("duration") or probe_duration(a.audio)
    model = WhisperModel(a.model, device="cpu", compute_type="int8", cpu_threads=max(1, a.threads))
    language = (header or {}).get("language")
    with open(a.out, "a", encoding="utf-8") as f:
        pos = start
        while duration <= 0 or pos < duration - 0.5:
            audio = decode(a.audio, pos, CHUNK)
            if audio.size < 1600:  # under 0.1 s left
                if not readable(a.audio):     # the drive went away: failed, so a next start goes on from here
                    raise SystemExit(f"cannot read {os.path.basename(a.audio)} any more")
                break
            segments, info = model.transcribe(audio, language=language, vad_filter=True, beam_size=1)
            if language is None:
                language = info.language
                if langs and language not in langs:
                    probs = dict(info.all_language_probs or [])
                    language = max(langs, key=lambda x: probs.get(x, 0.0))
                    segments, info = model.transcribe(audio, language=language, vad_filter=True, beam_size=1)
                if header is None:
                    f.write(json.dumps({"language": language, "duration": round(float(duration or 0), 2)}) + "\n")
                    f.flush()
                    header = {"language": language}
            for s in segments:
                f.write(json.dumps({"start": round(pos + s.start, 2), "end": round(pos + s.end, 2), "text": s.text.strip()},
                                   ensure_ascii=False) + "\n")
                f.flush()
            pos += audio.size / RATE
            if duration <= 0 and audio.size < CHUNK * RATE * 0.99:
                break
        if header is None:  # nothing to hear at all
            f.write(json.dumps({"language": language or (langs[0] if langs else ""), "duration": round(float(duration or 0), 2)}) + "\n")
        f.write(json.dumps({"done": True}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
