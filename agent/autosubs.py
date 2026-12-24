"""Subtitles made by AI for films that have none (owner item 17, 2026-11-13).

For a film in the movie library without Portuguese or English subtitles (and where subtitles.py's download found
nothing), this server:
  1. takes the sound out with ffmpeg (16 kHz mono MP3, ~30 MB for 2 h),
  2. sends it to the faster-whisper server on the gaming PC's GPU (OpenAI-style /v1/audio/transcriptions,
     verbose_json) -> the spoken language + timed segments,
  3. writes "<film>.<lang>.srt" next to the film,
  4. translates it into the other wanted languages with the PC's Ollama (pt = Portuguese from Portugal) ->
     "<film>.en.srt" / "<film>.pt.srt",
  5. asks Jellyfin to refresh its library so the subtitles show up.

When the PC is off the job waits (it is never sent to this server's CPU), unless the owner turned on `cpu_fallback`:
then whisper_run.py transcribes with the "tiny" model on this server (slow, rough, no translation). Optionally the PC is
woken for a job (`wake_pc`). One film at a time; queue + results in autosubs.json. The background pass only picks films
by itself when `enabled` is on; "Make subtitles" on one film always works.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

import jsonfile
from subtitles import missing as missing_langs

HERE = Path(__file__).resolve().parent
WANT = ("en", "pt")
LANG_NAMES = {"en": "English", "pt": "Portuguese (from Portugal, not Brazil)", "es": "Spanish", "fr": "French", "de": "German",
              "it": "Italian", "ja": "Japanese", "ko": "Korean", "zh": "Chinese", "ru": "Russian", "nl": "Dutch"}
WHISPER_NAMES = {"english": "en", "portuguese": "pt", "spanish": "es", "french": "fr", "german": "de", "italian": "it",
                 "japanese": "ja", "korean": "ko", "chinese": "zh", "russian": "ru", "dutch": "nl"}
DEFAULT_WHISPER_MODEL = "Systran/faster-whisper-large-v3"
DEFAULT_TRANSLATE_MODEL = "gemma3:12b"
BATCH = 40
RETRY_DAYS = 7


# ---- SRT

def _ts(s: float) -> str:
    ms = max(0, int(round(float(s) * 1000)))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def to_srt(segments: list[dict[str, Any]]) -> str:
    out, n = [], 0
    for s in segments:
        text = " ".join(str(s.get("text", "")).split())
        if not text:
            continue
        n += 1
        out.append(f"{n}\n{_ts(s['start'])} --> {_ts(max(float(s['end']), float(s['start']) + 0.3))}\n{text}\n")
    return "\n".join(out)


def lang_code(v: str) -> str:
    v = str(v or "").strip().lower()
    return WHISPER_NAMES.get(v, v[:2] if len(v) >= 2 else "")


# ---- the steps (each one can be stood in for by the tests)

def extract_audio(video: Path, out: Path) -> None:
    r = subprocess.run(["nice", "-n", "15", "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000",
                        "-c:a", "libmp3lame", "-b:a", "32k", str(out)], capture_output=True, text=True, timeout=3600, check=False)
    if r.returncode != 0 or not out.is_file() or out.stat().st_size < 1000:
        raise RuntimeError("could not read the film's sound: " + (r.stderr or "ffmpeg failed")[-200:])


def whisper_http(url: str, audio: Path, model: str, timeout: float = 7200) -> dict[str, Any]:
    """Transcribe on the PC's whisper server -> {"language": "en", "segments": [{start, end, text}]}."""
    from integrations import multipart
    body, ctype = multipart({"model": model, "response_format": "verbose_json", "timestamp_granularities[]": "segment"},
                            {"file": (audio.name, audio.read_bytes(), "audio/mpeg")})
    req = urllib.request.Request(url.rstrip("/") + "/v1/audio/transcriptions", data=body, headers={"Content-Type": ctype})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - the paired PC on the LAN
        d = json.loads(r.read(64 * 1024 * 1024))
    segs = [{"start": float(s.get("start", 0)), "end": float(s.get("end", 0)), "text": str(s.get("text", ""))} for s in d.get("segments") or []]
    return {"language": lang_code(d.get("language", "")), "segments": segs}


def whisper_cpu(audio: Path, model: str = "tiny") -> dict[str, Any]:
    """This server's CPU (only with cpu_fallback on): whisper_run.py in its own low-priority process."""
    from whisper_jobs import read_transcript
    fd, out = tempfile.mkstemp(suffix=".jsonl")
    os.close(fd)
    os.unlink(out)
    try:
        r = subprocess.run(["nice", "-n", "19", sys.executable, str(HERE / "whisper_run.py"), str(audio), out, "--model", model,
                            "--langs", ""], capture_output=True, text=True, timeout=6 * 3600, check=False)
        if r.returncode != 0:
            raise RuntimeError("speech to text on this server failed: " + (r.stderr or "")[-200:])
        t = read_transcript(out)
        return {"language": lang_code(t.get("language", "")), "segments": t.get("segments") or []}
    finally:
        if os.path.exists(out):
            os.unlink(out)


def ollama_chat(url: str, model: str, prompt: str, timeout: float = 600) -> str:
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}], "stream": False,
                       "options": {"temperature": 0.2}}).encode()
    req = urllib.request.Request(url.rstrip("/") + "/api/chat", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - the paired PC on the LAN
        return str(json.loads(r.read(8 * 1024 * 1024))["message"]["content"])


def translate(segments: list[dict[str, Any]], src: str, dst: str, chat: Callable[[str], str], batch: int = BATCH) -> list[dict[str, Any]]:
    """Same timings, text translated. Lines go in numbered ("12| text"); a line the model drops keeps the original."""
    out = []
    for i in range(0, len(segments), batch):
        part = segments[i:i + batch]
        lines = "\n".join(f"{n}| {' '.join(str(s['text']).split())}" for n, s in enumerate(part, 1))
        import word_list
        need = word_list.wanted([str(s["text"]) for s in part], dst)   # 2026-12-19: names always written the same way
        prompt = (f"Translate these film subtitle lines from {LANG_NAMES.get(src, src)} to {LANG_NAMES.get(dst, dst)}. "
                  "Keep the same numbering, one line per number, in the form 'N| text'. Keep it short and natural, like real "
                  "subtitles. Answer with the translated lines only.\n" + word_list.rule(need) + "\n" + lines)
        got: dict[int, str] = {}
        try:
            for ln in chat(prompt).splitlines():
                m = re.match(r"\s*(\d+)\s*[|:.)-]\s*(.*)", ln)
                if m and m.group(2).strip():
                    got[int(m.group(1))] = m.group(2).strip()
        except Exception:  # noqa: BLE001 - one failed batch keeps its original lines
            pass
        out += [{**s, "text": word_list.fix(str(s["text"]), got.get(n, s["text"]), need)} for n, s in enumerate(part, 1)]
    return out


def srt_path(video: Path, lang: str) -> Path:
    return video.with_name(f"{video.stem}.{lang}.srt")


def _write_srt(path: Path, segments: list[dict[str, Any]]) -> None:
    jsonfile.write_bytes(path, to_srt(segments).encode("utf-8"))      # whole or not at all: Jellyfin may be reading


def lang_name(code: str) -> str:
    """The full language name for a subtitle code ('en' -> 'English'), for a status line."""
    return LANG_NAMES.get(str(code or "").lower(), str(code or "unknown"))


def srt_line_count(srt: str) -> int:
    """How many subtitle lines are in an SRT (one timestamp line per block)."""
    return sum(1 for ln in str(srt or "").splitlines() if "-->" in ln)


def srt_last_time(srt: str) -> float:
    """The end time of the last subtitle, in seconds (for a 'length' hint)."""
    times = re.findall(r"--> (\d{2}):(\d{2}):(\d{2}),(\d{3})", str(srt or ""))
    if not times:
        return 0.0
    h, m, s, ms = times[-1]
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def film_line(rec: dict[str, Any]) -> str:
    """One-line result for a film's subtitle job, for a status list."""
    state = rec.get("state", "?")
    made = ", ".join(rec.get("made") or [])
    line = f"{state}" + (f": {made}" if made else "")
    if rec.get("error"):
        line += f" ({str(rec['error'])[:80]})"
    return line


def wanted_text(langs: list[str] | tuple[str, ...]) -> str:
    """The wanted subtitle languages as natural text: 'English and Portuguese'."""
    names = [lang_name(x) for x in langs]
    if not names:
        return "none"
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return ", ".join(names[:-1]) + " and " + names[-1]


# ---- the queue

class AutoSubs:
    def __init__(self, state: str | os.PathLike[str], movies: Callable[[], list[Path]], pc: Any,  # noqa: ANN401 - gaming_pc.GamingPC
                 cfg: dict[str, Any] | None = None, fetcher: Any = None, refresh: Callable[[], None] | None = None,  # noqa: ANN401
                 extract: Callable[[Path, Path], None] = extract_audio, stt_pc: Callable[[str, Path, str], dict[str, Any]] = whisper_http,
                 stt_cpu: Callable[[Path], dict[str, Any]] = whisper_cpu, chat: Callable[[str, str, str], str] = ollama_chat) -> None:
        self.path = Path(state)
        self.movies, self.pc, self.fetcher, self.refresh = movies, pc, fetcher, refresh
        self.extract, self.stt_pc, self.stt_cpu, self.chat_fn = extract, stt_pc, stt_cpu, chat
        cfg = cfg or {}
        self.data: dict[str, Any] = {"enabled": False, "wake_pc": False, "cpu_fallback": False, "queue": [], "films": {},
                                     "whisper_model": str(cfg.get("whisper_model", DEFAULT_WHISPER_MODEL)),
                                     "translate_model": str(cfg.get("translate_model", DEFAULT_TRANSLATE_MODEL))}
        stored = jsonfile.load(self.path, {}) or {}
        self.data.update(stored)
        for k in ("enabled", "wake_pc", "cpu_fallback"):  # config.toml [autosubs] can switch these on from the start
            if k in cfg and k not in stored:
                self.data[k] = bool(cfg[k])
        self.running: dict[str, Any] | None = None
        self._lock = threading.Lock()

    def _save(self) -> None:
        jsonfile.save(self.path, self.data, indent=1, private=False)

    def settings(self, d: dict[str, Any] | None = None) -> dict[str, Any]:
        for k in ("enabled", "wake_pc", "cpu_fallback"):
            if d and k in d:
                self.data[k] = bool(d[k])
        for k in ("whisper_model", "translate_model"):
            if d and d.get(k):
                self.data[k] = str(d[k]).strip()[:120]
        if d:
            self._save()
        return {k: self.data[k] for k in ("enabled", "wake_pc", "cpu_fallback", "whisper_model", "translate_model")}

    def add(self, video: Path, front: bool = True) -> int:
        q = [p for p in self.data["queue"] if p != str(video)]
        q.insert(0 if front else len(q), str(video))
        self.data["queue"] = q
        self._save()
        return q.index(str(video))

    def drop(self, video: Path) -> bool:
        if not self._unqueue(str(video)):
            return False
        self._save()
        return True

    def _unqueue(self, film: str) -> bool:
        try:
            self.data["queue"].remove(film)
            return True
        except ValueError:              # another thread was first
            return False

    def candidates(self, now: float | None = None) -> list[Path]:
        """Films the background pass may take: missing pt/en, the download already tried (or switched off), not failed lately."""
        now = now or time.time()
        out = []
        for v in self.movies():
            if not missing_langs(v):
                continue
            rec = self.data["films"].get(str(v), {})
            if rec.get("state") == "done" or now - rec.get("t", 0) < RETRY_DAYS * 86400:
                continue
            if self.fetcher is not None and self.fetcher.enabled and str(v) not in self.fetcher.data.get("films", {}):
                continue  # let the free subtitle download try first
            out.append(v)
        return out

    def next(self) -> Path | None:
        for p in list(self.data["queue"]):
            if Path(p).is_file():
                return Path(p)
            self._unqueue(p)
        if self.data.get("enabled"):
            c = self.candidates()
            return c[0] if c else None
        return None

    def where(self) -> str:
        """'pc' (its whisper answers), 'cpu' (fallback allowed) or '' (wait)."""
        if self.pc is not None and self.pc.whisper_url():
            return "pc"
        if self.pc is not None and self.data.get("wake_pc") and self.pc.cfg.get("mac") and not self.pc.live.get("online"):
            try:
                self.pc.wake()
            except Exception:  # noqa: BLE001
                pass
        return "cpu" if self.data.get("cpu_fallback") else ""

    def _step(self, step: str, **kw: Any) -> None:  # noqa: ANN401
        if self.running is not None:
            self.running.update(step=step, **kw)

    def one(self, video: Path, where: str = "") -> dict[str, Any]:
        where = where or self.where()
        rec: dict[str, Any] = {"t": int(time.time()), "state": "failed", "made": [], "error": "", "where": where}
        if not where:
            return {**rec, "state": "waiting", "error": "the gaming PC is off (its whisper server does not answer)"}
        with self._lock:
            self.running = {"film": str(video), "title": video.stem, "step": "sound", "t": int(time.time()), "where": where}
            tmp: Path | None = None
            try:
                if self.pc is not None and where == "pc":
                    self.pc.mark_used()
                tmp = Path(tempfile.mkdtemp(prefix="autosubs-"))
                audio = tmp / "sound.mp3"
                self.extract(video, audio)
                self._step("listening")
                if where == "pc":
                    tr = self.stt_pc(self.pc.whisper_url() or "", audio, self.data["whisper_model"])
                else:
                    tr = self.stt_cpu(audio)
                segs = tr.get("segments") or []
                if not segs:
                    raise RuntimeError("no speech was heard in this film")
                src = tr.get("language") or "en"
                rec["language"] = src
                have = set(WANT) - set(missing_langs(video))
                if src not in have and not srt_path(video, src).exists():
                    _write_srt(srt_path(video, src), segs)
                    rec["made"].append(src)
                todo = [lang for lang in missing_langs(video) if lang != src]
                ollama = self.pc.ollama_url() if (self.pc is not None and where == "pc") else ""
                for dst in todo:
                    if not ollama:
                        rec["error"] = f"no translation to {dst}: the PC's Ollama does not answer"
                        break
                    self._step("translating", lang=dst)
                    if self.pc is not None:
                        self.pc.mark_used()
                    answers = 0

                    def ask(prompt: str) -> str:
                        nonlocal answers
                        text = self.chat_fn(ollama, self.data["translate_model"], prompt)
                        answers += 1
                        return text
                    out = translate(segs, src, dst, ask)
                    if not answers:            # else the film would get e.g. English lines called Portuguese
                        rec["error"] = f"no translation to {dst}: the PC's Ollama gave no answer"
                        break
                    _write_srt(srt_path(video, dst), out)
                    rec["made"].append(dst)
                rec["state"] = "done" if rec["made"] else "failed"
                if not rec["made"] and not rec["error"]:
                    rec["error"] = "nothing new to write"
                if rec["made"] and self.refresh is not None:
                    self._step("jellyfin")
                    try:
                        self.refresh()
                    except Exception as e:  # noqa: BLE001
                        rec["note"] = f"Jellyfin refresh failed: {e}"[:150]
            except Exception as e:  # noqa: BLE001
                rec["error"] = str(e)[:200]
            finally:
                if tmp is not None:
                    shutil.rmtree(tmp, ignore_errors=True)
                self.running = None
        self.data["films"][str(video)] = rec
        self._unqueue(str(video))
        self._save()
        return rec

    def tick(self) -> dict[str, Any] | None:
        if self.running is not None:
            return None
        v = self.next()
        if v is None:
            return None
        where = self.where()
        if not where:
            return None  # stays queued until the PC is on
        return self.one(v, where)

    def status(self) -> dict[str, Any]:
        recent = sorted(({"film": k, "title": Path(k).stem, **v} for k, v in self.data["films"].items()), key=lambda r: -r.get("t", 0))[:15]
        pc_ready = bool(self.pc is not None and self.pc.live.get("online"))
        return {**self.settings(), "running": self.running, "pc_on": pc_ready,
                "queue": [{"film": p, "title": Path(p).stem} for p in self.data["queue"]], "recent": recent}

    # ------------------------------------------------------------------ status helpers

    def summary(self) -> dict[str, Any]:
        """One status card: queue size, done / failed films, languages made and the running step."""
        films = list(self.data["films"].values())
        made = [lang for f in films for lang in (f.get("made") or [])]
        return {"queued": len(self.data["queue"]), "done": sum(1 for f in films if f.get("state") == "done"),
                "failed": sum(1 for f in films if f.get("state") == "failed"),
                "languages": sorted(set(made)), "running": dict(self.running) if self.running else None,
                "pc_on": bool(self.pc is not None and self.pc.live.get("online"))}

    def film_status(self, video: Path) -> dict[str, Any]:
        """The last subtitle result for one film, or a 'never tried' row."""
        rec = self.data["films"].get(str(video))
        base = {"film": str(video), "title": video.stem}
        if not rec:
            return {**base, "state": "never", "line": "never tried"}
        return {**base, **rec, "line": film_line(rec)}

    def queue_titles(self) -> list[str]:
        """Film titles waiting in the queue, for a watch / notification line."""
        return [Path(p).stem for p in self.data["queue"]]

    def failed_lines(self, limit: int = 5) -> list[str]:
        """Recent failures as one-line results, for a 'needs a look' card."""
        rows = sorted(({"t": v.get("t", 0), **v} for v in self.data["films"].values() if v.get("state") == "failed"),
                      key=lambda r: -r.get("t", 0))[: max(1, int(limit))]
        return [film_line(r) for r in rows]

    def status_line(self) -> str:
        """One-line status for a notification: running step or queue size and PC state."""
        if self.running:
            return f"Subtitles: {self.running.get('step', 'working')} - {self.running.get('title', 'film')}"
        q = len(self.data["queue"])
        pc = "PC on" if (self.pc is not None and self.pc.live.get("online")) else "PC off"
        return f"Subtitles: {q} waiting, {pc}"
