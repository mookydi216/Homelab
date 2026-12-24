"""One queue for speech-to-text on this server (faster-whisper, CPU, int8): voice memos first (they are short), then
audiobooks the owner asked to have transcribed. One job at a time, each in its own process at the lowest priority
(nice 19), so the server stays responsive. A stopped or interrupted audiobook goes on where it ended (the transcript
file keeps every finished segment). The queue survives restarts (whisper-queue.json).

A job = {id, kind: memo|book, audio, out, model, state: queued|running|done|failed|stopped, error, t, progress}.
`on_done(job, transcript)` is called after a job finishes; transcript = {"language", "duration", "segments": [...]}.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

import jsonfile

HERE = Path(__file__).resolve().parent
PRIORITY = {"memo": 0, "book": 10}

# 2026-12-02 (owner X7): speech to text runs on the gaming PC's GPU when its whisper server answers, and on this
# server's CPU when it does not. The PC takes the whole file in one request, so only jobs up to PC_MAX_BYTES go there
# (voice memos, short books); a long audiobook stays local where it can resume after a restart.
PC_MAX_BYTES = 300 * 1024 * 1024
PC_MODELS = {"tiny": "Systran/faster-whisper-tiny", "base": "Systran/faster-whisper-base",
             "small": "Systran/faster-whisper-small", "medium": "Systran/faster-whisper-medium",
             "large": "Systran/faster-whisper-large-v3", "large-v3": "Systran/faster-whisper-large-v3"}


def pc_model_name(model: str) -> str:
    """The model name an OpenAI-style whisper server knows for a short name ('small' -> Systran/faster-whisper-small)."""
    m = str(model or "small").strip()
    return m if "/" in m else PC_MODELS.get(m, f"Systran/faster-whisper-{m}")


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def transcribe_on_pc(url: str, audio: Path, out: Path, model: str, timeout: float = 3600) -> dict[str, Any]:
    """Ask the PC's whisper server (OpenAI-style /v1/audio/transcriptions) for the whole file and write the same
    JSON lines the local runner writes ({language,duration}, then one line per segment, then {"done":true}).
    Raises on any problem so the caller can fall back to this server's CPU."""
    import http.client
    import mimetypes

    pu = urllib.parse.urlparse(url.rstrip("/"))
    if pu.scheme not in ("http", "https") or not pu.hostname:
        raise ValueError(f"bad whisper address {url!r}")
    fields = {"model": pc_model_name(model), "response_format": "verbose_json"}
    boundary = "----homelab" + os.urandom(8).hex()
    ctype = "audio/wav" if audio.suffix.lower() == ".wav" else mimetypes.guess_type(audio.name)[0] or "application/octet-stream"
    head = b""
    for k, v in fields.items():
        head += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
    head += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{audio.name}\"\r\n"
             f"Content-Type: {ctype}\r\n\r\n").encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    size = audio.stat().st_size
    cls = http.client.HTTPSConnection if pu.scheme == "https" else http.client.HTTPConnection
    conn = cls(pu.hostname, pu.port, timeout=10)          # a PC that just went off must not hold the queue for an hour
    try:
        conn.connect()
        conn.sock.settimeout(timeout)
        conn.putrequest("POST", "/v1/audio/transcriptions")
        conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
        conn.putheader("Content-Length", str(len(head) + size + len(tail)))
        conn.endheaders()
        conn.send(head)
        with open(audio, "rb") as fh:                    # streamed: a 300 MB file never sits in memory
            while True:
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                conn.send(chunk)
        conn.send(tail)
        resp = conn.getresponse()
        body = resp.read(64 * 1024 * 1024)
        if resp.status != 200:
            raise RuntimeError(f"the PC's whisper answered {resp.status}: {body[:200].decode('utf-8', 'replace')}")
    finally:
        conn.close()
    data = json.loads(body or b"{}")
    segs = data.get("segments") or []
    rows: list[dict[str, Any]] = [{"language": data.get("language") or "", "duration": round(float(data.get("duration") or 0), 2)}]
    rows += [{"start": round(float(s.get("start") or 0), 2), "end": round(float(s.get("end") or 0), 2),
              "text": str(s.get("text") or "").strip()} for s in segs]
    rows.append({"done": True})
    _write_jsonl(out, rows)
    return {"language": data.get("language") or "", "duration": float(data.get("duration") or 0), "segments": rows[1:-1], "done": True}


def read_transcript(path: str | os.PathLike[str]) -> dict[str, Any]:
    out: dict[str, Any] = {"language": "", "duration": 0.0, "segments": [], "done": False}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if "language" in row:
                    out.update(language=row["language"], duration=row.get("duration", 0.0))
                elif row.get("done"):
                    out["done"] = True
                elif "start" in row:
                    out["segments"].append(row)
    except OSError:
        pass
    return out


class _Progress:
    """Follows a growing transcript, reading only what was added: a 20-hour audiobook's file has many thousand lines."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path, self.pos, self.duration, self.end = path, 0, 0.0, 0.0

    def share(self) -> float:
        try:
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                new = f.read()
        except OSError:
            return 0.0
        new = new[:new.rfind(b"\n") + 1]          # the last line may be half written
        self.pos += len(new)
        for line in new.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            self.duration = float(row.get("duration") or self.duration)
            self.end = float(row.get("end") or self.end)
        return round(min(1.0, self.end / self.duration), 3) if self.duration else 0.0


def available() -> bool:
    """Installed? (Only looked up: the model library itself loads in the job's own process, never in the agent.)"""
    import importlib.util
    return importlib.util.find_spec("faster_whisper") is not None


class Queue:
    def __init__(self, state: str | os.PathLike[str], on_done: Callable[[dict[str, Any], dict[str, Any]], None],
                 threads: int = 2, python: str = sys.executable, runner: list[str] | None = None,
                 pc_whisper: Callable[[], str] | None = None) -> None:
        self.path = Path(state)
        self.on_done = on_done
        self.threads = threads
        # 2026-12-02: `pc_whisper` returns the gaming PC's whisper address when it answers ('' when it does not).
        self.pc_whisper = pc_whisper
        self.cmd = runner or (["nice", "-n", "19"] if os.name != "nt" else []) + [python, str(HERE / "whisper_run.py")]
        self.jobs: list[dict[str, Any]] = [j for j in (jsonfile.load(self.path, []) or []) if isinstance(j, dict)]
        for j in self.jobs:
            if j.get("state") == "running":
                j["state"] = "queued"  # the server restarted mid-job: it resumes
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._current: dict[str, Any] | None = None
        self._thread: threading.Thread | None = None

    def _save(self) -> None:
        keep = [j for j in self.jobs if j["state"] in ("queued", "running")] + \
               sorted((j for j in self.jobs if j["state"] not in ("queued", "running")), key=lambda j: -j.get("t", 0))[:50]
        self.jobs = keep
        jsonfile.save(self.path, self.jobs, indent=1, private=False)

    def add(self, kind: str, jid: str, audio: str, out: str, model: str, **extra: Any) -> dict[str, Any]:
        with self._lock:
            j = next((x for x in self.jobs if x["id"] == jid), None)
            if j and j["state"] in ("queued", "running"):
                return j
            if j:
                self.jobs.remove(j)
            j = {"id": jid, "kind": kind, "audio": audio, "out": out, "model": model, "state": "queued", "error": "", "t": int(time.time()),
                 "progress": 0.0, **extra}
            self.jobs.append(j)
            self._save()
        self._wake.set()
        return j

    def get(self, jid: str) -> dict[str, Any] | None:
        return next((j for j in self.jobs if j["id"] == jid), None)

    def stop(self, jid: str) -> bool:
        with self._lock:
            j = self.get(jid)
            if not j or j["state"] not in ("queued", "running"):
                return False
            j["state"] = "stopped"
            self._save()
            if self._current is j and self._proc is not None:
                self._proc.terminate()
        return True

    def status(self) -> dict[str, Any]:
        cur = self._current
        return {"available": available(), "running": cur["id"] if cur else None,
                "queued": [j["id"] for j in sorted(self.jobs, key=self._order) if j["state"] == "queued"],
                "jobs": [{k: v for k, v in j.items() if k not in ("audio", "out")} for j in self.jobs]}

    @staticmethod
    def _order(j: dict[str, Any]) -> tuple[int, int]:
        return PRIORITY.get(j["kind"], 5), j.get("t", 0)

    def _next(self) -> dict[str, Any] | None:
        with self._lock:
            todo = sorted((j for j in self.jobs if j["state"] == "queued"), key=self._order)
            if not todo:
                return None
            todo[0]["state"] = "running"
            self._current = todo[0]
            self._save()
            return todo[0]

    def run_one(self) -> dict[str, Any] | None:
        j = self._next()
        if j is None:
            return None
        errors = None
        try:
            Path(j["out"]).parent.mkdir(parents=True, exist_ok=True)
            if self._try_pc(j):
                return j
            # A file, not a pipe: nobody reads while the job runs, and a full pipe (download progress bars) stops it for good.
            errors = tempfile.TemporaryFile()
            # 2026-12-03: HuggingFace's Xet transfer stalled a first-time model download for 25 min; plain HTTP downloads fine
            with self._lock:                    # `stop` needs a process to end; stopped before there was one: do not start it
                if j["state"] == "stopped":
                    return j
                self._proc = subprocess.Popen([*self.cmd, j["audio"], j["out"], "--model", j["model"], "--threads", str(self.threads)],
                                              stdout=subprocess.DEVNULL, stderr=errors, env={**os.environ, "HF_HUB_DISABLE_XET": "1"})
            progress = _Progress(j["out"])
            while self._proc.poll() is None:
                time.sleep(2)
                j["progress"] = progress.share() or j["progress"]
            errors.seek(max(0, errors.seek(0, os.SEEK_END) - 300))
            err = errors.read().decode("utf-8", "replace")
            rc = self._proc.returncode
            tr = read_transcript(j["out"])
            with self._lock:
                if j["state"] == "stopped":
                    pass
                elif rc == 0 and tr["done"]:
                    j.update(state="done", progress=1.0, error="")
                else:
                    j.update(state="failed", error=err.strip().splitlines()[-1] if err.strip() else f"exit {rc}")
                self._save()
            if j["state"] == "done":
                try:
                    self.on_done(j, tr)
                except Exception as e:  # noqa: BLE001
                    self._note(j, error=f"after transcribing: {e}"[:200])
        except OSError as e:
            self._note(j, state="failed", error=str(e)[:200])
        finally:
            if errors is not None:
                errors.close()
            self._proc, self._current = None, None
        return j

    def _note(self, j: dict[str, Any], **changes: Any) -> None:
        with self._lock:                        # `_save` replaces the list: unlocked, a job added right then would be lost
            j.update(changes)
            self._save()

    def _try_pc(self, j: dict[str, Any]) -> bool:
        """Transcribe this job on the gaming PC's GPU when its whisper answers. Returns True when it finished the job
        (done or failed); False means "run it here". Never raises: a PC problem falls through to the local runner."""
        if self.pc_whisper is None or j["state"] == "stopped":
            return False
        try:
            audio = Path(j["audio"])
            if not audio.is_file() or audio.stat().st_size > PC_MAX_BYTES or Path(j["out"]).exists():
                return False          # too big, or a transcript to resume (the local runner resumes, a single request cannot)
            url = str(self.pc_whisper() or "")
        except OSError:
            return False
        if not url:
            return False
        try:
            j["where"] = "pc"
            tr = transcribe_on_pc(url, audio, Path(j["out"]), j["model"])
        except Exception as e:  # noqa: BLE001
            j["pc_error"] = str(e)[:200]      # kept for the status card; the local runner gets the job next
            j["where"] = ""
            Path(j["out"]).unlink(missing_ok=True)
            return False
        with self._lock:
            if j["state"] == "stopped":        # stopped while the PC was at it: the transcript stays for a next start
                return True
            j.update(state="done" if tr.get("done") else "failed", progress=1.0, error="")
            self._save()
        try:
            self.on_done(j, tr)
        except Exception as e:  # noqa: BLE001
            self._note(j, error=f"after transcribing: {e}"[:200])
        return True

    def start(self) -> None:
        if self._thread is not None:
            return

        def loop() -> None:
            while True:
                try:
                    idle = self.run_one() is None
                except Exception as e:  # noqa: BLE001 - a full disk must not end speech to text until the next restart
                    print(f"whisper queue: {e}", file=sys.stderr)
                    time.sleep(60)
                    continue
                if idle:
                    self._wake.wait(60)
                    self._wake.clear()

        self._thread = threading.Thread(target=loop, name="whisper", daemon=True)
        self._thread.start()
