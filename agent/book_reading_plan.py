"""AI-assisted reading plan for the phone's TTS book reader (owner request, 2026-11-09, from a
handwritten note): "use a small ai model on pc ... that set up everything for ai reading before
starting it better." Runs once per book, through a local LLM via Ollama (http://127.0.0.1:11434) -
nothing leaves this PC.

Chunks the book's own paragraphs (reusing `reader_pages.py`'s existing epub/txt extraction - the
same blocks the e-ink/web reader already parses) and asks the model, a chunk at a time, which
paragraphs are not really story content (skip) and which are male/female-voiced dialogue. A plan
entry identifies its paragraph by its own leading words, not by index: the phone's on-device
sentence-splitting (a long paragraph becomes several pieces for the page layout) would shift
indices, so the app instead matches each entry against whichever of its own blocks actually starts
with that text (see `BookTts.kt`'s `ReadingPlanner.applyAiPlan`) - no index parity to maintain
between this file's paragraph boundaries and the Kotlin parser's.

`BookTts.kt`'s own heuristic (regex dialogue/gender detection, chapter-title skip list) is the
"stand-alone, no AI" half of the owner's note and needs none of this; this file is the "better"
half, and is skipped entirely - falling back to that heuristic - when Ollama isn't installed/running.
"""

from __future__ import annotations

import http.client
import json
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import jsonfile

DEFAULT_OLLAMA_BASE = "http://127.0.0.1:11434"
DEFAULT_MODEL = "llama3.2:3b"
CHUNK_SIZE = 40  # paragraphs per LLM call - keeps each prompt+reply small on a CPU-only laptop
MAX_JOBS_KEPT = 30

_DELIVERY_KEYS = ("whisper", "angry", "sad", "happy", "tense")
_PLAN_KEYS = ("skip", "male", "female") + _DELIVERY_KEYS

_PROMPT = """You are preparing a read-aloud plan for part of a novel. You will see a numbered list \
of paragraphs from the book. For EACH paragraph that is NOT part of the story itself (a title page, \
a table of contents, a publisher's copyright notice, a dedication, an introduction or preface \
written by someone other than the story's narrator, an index, acknowledgements, an "about the \
author" biography, etc.), put its number in "skip". For EACH paragraph that is a character's spoken \
dialogue where you can tell the speaker's gender from the text or its attribution, put its number in \
"male" or "female". Leave out any paragraph that is ordinary narration, or dialogue whose speaker's \
gender you cannot tell - never guess.

Also, for a paragraph whose words or dialogue tag give a CLEAR delivery cue, put its number in one \
(and only one) of these optional arrays: "whisper" (whispered, softly, murmured, hushed), "angry" \
(shouted, yelled, angrily, snapped), "sad" (cried, tears, sobbed, sadly), "happy" (laughed, smiled, \
cheerfully), "tense" (nervous, tense, anxious, trembled). Leave the delivery arrays empty when there \
is no clear cue - never guess, and ordinary narration is fine with no delivery tag. A paragraph may \
still appear in "male"/"female" and in one delivery array at the same time.

Reply with ONLY compact JSON of the form \
{{"skip": [0, 3], "male": [1], "female": [2], "whisper": [4], "angry": [], "sad": [], "happy": [], "tense": []}} \
using the paragraph numbers given below. The delivery keys may be omitted if none apply. No prose, no markdown.

Paragraphs:
{body}"""


def _ollama_models(base: str) -> list[str]:
    try:
        with urllib.request.urlopen(f"{base}/api/tags", timeout=5) as r:  # noqa: S310 - base is from this server's own config, not user/request input
            return [m.get("name", "") for m in json.loads(r.read()).get("models", [])]
    except (OSError, ValueError):
        return []


def available(base: str = DEFAULT_OLLAMA_BASE) -> bool:
    """Whether Ollama is reachable at all, regardless of which model is installed."""
    return bool(_ollama_models(base))


def has_model(model: str, base: str = DEFAULT_OLLAMA_BASE) -> bool:
    names = _ollama_models(base)
    return any(n == model or n.startswith(model + ":") or n.split(":")[0] == model.split(":")[0] for n in names)


def _ask(base: str, model: str, prompt: str, timeout: float = 120) -> dict[str, Any]:
    payload = json.dumps({"model": model, "prompt": prompt, "stream": False, "format": "json",
                          "options": {"temperature": 0.1}}).encode()
    req = urllib.request.Request(f"{base}/api/generate", data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - base is from this server's own config, not user/request input
        out = json.loads(r.read())
    try:
        flagged = json.loads(out.get("response") or "{}")
    except ValueError:
        flagged = None
    return flagged if isinstance(flagged, dict) else {}  # not the JSON we asked for: nothing flagged in this chunk


def _lead(text: str, words: int = 8) -> str:
    return " ".join(text.split()[:words])


def _validated_indices(result: dict[str, Any], limit: int) -> dict[str, list[int]]:
    """Only accept list-of-in-paragraph-range values for the keys we understand.
    Older plans and models that omit the delivery arrays still validate to empty lists, and a
    malformed reply (wrong type, out-of-range index) just drops that one entry instead of
    breaking the whole plan."""
    out: dict[str, list[int]] = {key: [] for key in _PLAN_KEYS}
    for key in _PLAN_KEYS:
        raw = result.get(key)
        if not isinstance(raw, list):
            continue
        for value in raw:
            try:
                idx = int(value)
            except (TypeError, ValueError, OverflowError):
                continue
            if 0 <= idx < limit:
                out[key].append(idx)
    return out


class ReadingPlans:
    """One of these lives on the server (`server_app.py`), like `mesh_hub`/`yt_downloads`."""

    def __init__(self, cache_dir: Path, model: str = DEFAULT_MODEL, base: str = DEFAULT_OLLAMA_BASE) -> None:
        self.cache_dir = cache_dir
        self.model = model
        self.base = base  # usually localhost, but configurable so Ollama can run on another LAN machine
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def _cache_file(self, iid: str) -> Path:
        return self.cache_dir / f"{iid}.json"

    def cached(self, iid: str) -> dict[str, Any] | None:
        try:
            return json.loads(self._cache_file(iid).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def status_for(self, iid: str) -> dict[str, Any]:
        """What the app should show/do for this book: an in-progress job, this book's most recent
        attempt if it failed (so the error reaches the app instead of silently vanishing the moment
        the background thread finishes), a finished plan, or "none" (never tried, or not supported) -
        in which case the app falls back to its own on-device heuristic."""
        with self._lock:
            jobs = [j for j in self._jobs.values() if j["iid"] == iid]
        if jobs:
            latest = next((j for j in jobs if j["status"] in ("queued", "running")), None) or max(jobs, key=lambda j: j["started"])
            if latest["status"] in ("queued", "running", "error"):
                return dict(latest)
        plan = self.cached(iid)
        return {"status": "done", "plan": plan} if plan else {"status": "none"}

    def start(self, iid: str, path: Path, ext: str) -> str:
        job_id = uuid.uuid4().hex[:12]
        job: dict[str, Any] = {"id": job_id, "iid": iid, "status": "queued", "pct": 0.0, "error": "", "started": time.time()}
        with self._lock:
            self._jobs[job_id] = job
            if len(self._jobs) > MAX_JOBS_KEPT:
                for old in sorted(self._jobs, key=lambda k: self._jobs[k]["started"])[:len(self._jobs) - MAX_JOBS_KEPT]:
                    del self._jobs[old]
        threading.Thread(target=self._run, args=(job_id, iid, path, ext), daemon=True).start()
        return job_id

    def _run(self, job_id: str, iid: str, path: Path, ext: str) -> None:
        import reader_pages  # lazy: the pure helpers / status calls don't need the PIL rendering stack
        job = self._jobs[job_id]
        try:
            if ext == "epub":
                blocks = reader_pages.blocks_from_epub(path)
            elif ext == "txt":
                blocks = reader_pages.blocks_from_txt(path)
            else:
                job["status"], job["error"] = "error", f".{ext} isn't supported for an AI reading plan yet (epub/txt only)"
                return
        except Exception as e:  # noqa: BLE001 - a malformed book file must not crash the thread
            job["status"], job["error"] = "error", f"could not read the book: {type(e).__name__}: {e}"
            return
        if not available(self.base):
            job["status"], job["error"] = "error", f"Ollama isn't reachable at {self.base} - install it from ollama.com, then run e.g. 'ollama pull {self.model}'"
            return
        if not has_model(self.model, self.base):
            job["status"], job["error"] = "error", f"Ollama is running but doesn't have the '{self.model}' model - run 'ollama pull {self.model}'"
            return
        job["status"] = "running"
        leads: dict[str, list[str]] = {key: [] for key in _PLAN_KEYS}
        total = max(1, -(-len(blocks) // CHUNK_SIZE))
        for c in range(0, len(blocks), CHUNK_SIZE):
            chunk = blocks[c:c + CHUNK_SIZE]
            numbered = "\n".join(f"{n}. {text}" for n, (_, text) in enumerate(chunk) if text.strip())
            if numbered:
                try:
                    result = _ask(self.base, self.model, _PROMPT.format(body=numbered))
                except (OSError, ValueError, http.client.HTTPException) as e:
                    job["status"], job["error"] = "error", f"the local AI model failed partway through: {type(e).__name__}: {e}"
                    return
                for key, idxs in _validated_indices(result, len(chunk)).items():
                    leads[key].extend(_lead(chunk[idx][1]) for idx in idxs)
            job["pct"] = round(100 * (c // CHUNK_SIZE + 1) / total, 1)
        # "version": 1 stays: extra arrays are additive, so phones with older readers just ignore
        # the delivery keys and keep reading exactly as before.
        plan: dict[str, Any] = {"version": 1, "model": self.model, "made": int(time.time())}
        plan.update(leads)
        try:
            jsonfile.write(self._cache_file(iid), json.dumps(plan, ensure_ascii=False), private=False)
        except OSError as e:
            job["status"], job["error"] = "error", f"could not save the reading plan: {e}"
            return
        job["status"] = "done"
        job["plan"] = plan


def plan_counts(plan: dict[str, Any] | None) -> dict[str, int]:
    """How many paragraphs a plan skips / voices as male / voices as female, for a summary card."""
    p = plan or {}
    return {"skip": len(p.get("skip") or []), "male": len(p.get("male") or []), "female": len(p.get("female") or [])}


def plan_line(plan: dict[str, Any] | None) -> str:
    """One-line plan summary: 'Skip 12, 4 male, 3 female voices (llama3.2:3b)'."""
    c = plan_counts(plan)
    model = (plan or {}).get("model", "")
    return f"Skip {c['skip']}, {c['male']} male, {c['female']} female voices" + (f" ({model})" if model else "")


def job_progress(job: dict[str, Any] | None) -> dict[str, Any]:
    """A plain progress card for a job: status, percent, a word and any error."""
    j = job or {}
    status = str(j.get("status") or "none")
    words = {"none": "Not started", "queued": "Waiting", "running": "Reading", "done": "Ready", "error": "Failed"}
    return {"status": status, "pct": float(j.get("pct") or 0), "word": words.get(status, status.title()),
            "error": str(j.get("error") or "")}


def is_final(status: str | None) -> bool:
    """Whether a job status will not change again ('done' or 'error')."""
    return str(status or "") in ("done", "error")


def plan_changed(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    """Whether two plans differ in what they skip / voice / how they deliver it, ignoring times
    and model metadata. Older plans without delivery arrays compare as empty, so re-running a plan
    with a new reader does not look like a change by itself."""
    return any(list((a or {}).get(k) or []) != list((b or {}).get(k) or []) for k in _PLAN_KEYS)
