"""Project digests (owner, 2026-11-16): the local AI - the gaming PC when it is on - reads each of the owner's projects
(README, handoff notes, recent git history, what is in the folder) and writes a short "what it is / where it stands /
what is next" summary. Claude (the Claude Code CLI on this server, the owner's own login) is only called when the
owner asks: it checks a summary against the same material, corrects it and says what was wrong.

The local AI does the heavy lifting (many projects, re-run whenever something changed); Claude supervises.
State: project-digest.json next to config.toml - {prompt, review_prompt, roots, projects: {name: {...}}}.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

import jsonfile

DEFAULT_ROOTS = ["~/projects", "~/projects/kicad-projects"]
# never sent to an AI: key material and its notes
PRIVATE = {"Homelab-signing"}
SKIP = {"node_modules", ".git", "build", ".gradle", "__pycache__", ".venv", "venv", "dist", "out", ".pio", ".idea"}
NOTES = ("README.md", "README.txt", "README", "CLAUDE.md", "HANDOFF.md", "ROADMAP.md", "CHANGELOG.md", "TODO.md", "NOTES.md")
MAX_MATERIAL = 14_000

DEFAULT_PROMPT = (
    "You write a short status card about ONE of the owner's projects for his dashboard. Use only the material below; "
    "if something is not in it, write 'not clear' instead of guessing.\n"
    "Answer in plain English with exactly these four parts:\n"
    "WHAT: one or two sentences - what the project is and what it is for.\n"
    "STATE: where it stands now (working / in progress / stalled), with the date of the last activity.\n"
    "NEXT: up to 5 bullet points - the open work, in the order it should be done.\n"
    "WATCH OUT: anything that looks broken, risky or forgotten (or 'nothing seen').\n"
    "At most 180 words."
)
DEFAULT_REVIEW = (
    "You supervise a small local AI model that wrote the project status card below. Check it against the project "
    "material that follows. Reply with:\n"
    "CORRECTED CARD: the card rewritten so every statement is supported by the material (same four parts: WHAT, STATE, "
    "NEXT, WATCH OUT; at most 200 words).\n"
    "WHAT WAS WRONG: short bullets - each mistake, omission or guess in the local card (or 'nothing').\n"
    "ADVICE: one or two sentences on what the owner should do next on this project.\n"
    "Do not use any tools; answer from the text only."
)


class Digests:
    def __init__(self, path: Path, chat: Callable[[list[dict[str, Any]], int], dict[str, Any]]) -> None:
        """`chat(messages, max_tokens)` -> {"text", "where"} runs the local AI (localai.LocalAI.chat for "projects")."""
        self.path = path
        self.chat = chat
        self.lock = threading.Lock()
        self.job: dict[str, Any] = {"running": False, "done": 0, "total": 0, "current": "", "error": "", "kind": ""}
        try:
            self.state: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.state = {}
        self.state.setdefault("projects", {})

    # ---------------------------------------------------------------- settings
    def _save(self) -> None:
        jsonfile.write(self.path, json.dumps(self.state, indent=1), private=True)

    def settings(self) -> dict[str, Any]:
        return {"prompt": self.state.get("prompt") or DEFAULT_PROMPT, "review_prompt": self.state.get("review_prompt") or DEFAULT_REVIEW,
                "roots": self.roots(), "custom_prompt": bool(self.state.get("prompt")), "custom_review": bool(self.state.get("review_prompt"))}

    def set_settings(self, d: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            for k in ("prompt", "review_prompt"):
                if k in d:
                    v = str(d[k] or "").strip()[:4000]
                    self.state[k] = v   # "" = back to the default
            if "roots" in d and isinstance(d["roots"], list):
                self.state["roots"] = [str(r)[:300] for r in d["roots"] if str(r).strip()][:10]
            self._save()
        return self.settings()

    def roots(self) -> list[str]:
        return list(self.state.get("roots") or DEFAULT_ROOTS)

    # ---------------------------------------------------------------- what is a project
    def find(self) -> dict[str, Path]:
        """Every folder directly inside a root (a root itself is not a project). Name = the folder's name."""
        roots = [Path(os.path.expanduser(r)).resolve() for r in self.roots()]
        out: dict[str, Path] = {}
        for r in roots:
            if not r.is_dir():
                continue
            for d in sorted(r.iterdir()):
                if not d.is_dir() or d.name.startswith((".", "_")) or d.resolve() in roots or d.name in SKIP or d.name in PRIVATE:
                    continue
                out.setdefault(d.name, d)
        return out

    @staticmethod
    def _git(d: Path, *args: str) -> str:
        if not (d / ".git").exists() or not shutil.which("git"):
            return ""
        try:
            return subprocess.run(["git", "-C", str(d), *args], capture_output=True, text=True, timeout=20).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""

    def material(self, d: Path) -> tuple[str, str, float]:
        """(text for the AI, fingerprint, last activity epoch) - notes, git history and a short census of the files."""
        parts: list[str] = [f"PROJECT FOLDER: {d.name}"]
        newest = 0.0
        exts: dict[str, int] = {}
        files = 0
        for dp, dns, fns in os.walk(d):
            dns[:] = [x for x in dns if x not in SKIP and not x.startswith(".")]
            for fn in fns:
                files += 1
                e = fn.rsplit(".", 1)[-1].lower() if "." in fn else "(none)"
                exts[e] = exts.get(e, 0) + 1
                try:
                    newest = max(newest, os.stat(os.path.join(dp, fn)).st_mtime)
                except OSError:
                    pass
            if files > 20_000:
                break
        top = ", ".join(f"{k}:{v}" for k, v in sorted(exts.items(), key=lambda kv: -kv[1])[:12])
        parts.append(f"FILES: {files} ({top}); last file change {time.strftime('%Y-%m-%d', time.localtime(newest)) if newest else 'unknown'}")
        try:
            parts.append("TOP LEVEL: " + ", ".join(sorted(p.name for p in d.iterdir() if not p.name.startswith("."))[:40]))
        except OSError:
            pass
        log = self._git(d, "log", "--date=short", "--pretty=%ad %s", "-15")
        if log:
            parts.append("RECENT COMMITS:\n" + log)
            dirty = self._git(d, "status", "--short")
            parts.append(f"UNCOMMITTED CHANGES: {len(dirty.splitlines())} files")
        for name in NOTES:
            for f in [d / name, d / "docs" / name]:
                if f.is_file():
                    try:
                        parts.append(f"--- {f.relative_to(d)} ---\n" + f.read_text(encoding="utf-8", errors="replace")[:4000])
                    except OSError:
                        pass
        text = "\n\n".join(parts)[:MAX_MATERIAL]
        head = self._git(d, "rev-parse", "HEAD")
        fp = hashlib.sha256(f"{head}|{int(newest)}|{files}".encode()).hexdigest()[:16]
        return text, fp, newest

    # ---------------------------------------------------------------- listing
    def list(self) -> dict[str, Any]:
        found = self.find()
        rows = []
        for name, d in found.items():
            p = self.state["projects"].get(name) or {}
            rows.append({"name": name, "path": str(d), "summary": p.get("summary", ""), "where": p.get("where", ""), "at": p.get("at", 0),
                         "last_activity": p.get("last_activity", 0), "error": p.get("error", ""), "review": p.get("review") or None,
                         "stale": bool(p) and p.get("fingerprint") != p.get("seen_fingerprint")})
        rows.sort(key=lambda r: -(r["last_activity"] or 0))
        return {"projects": rows, "job": dict(self.job), "settings": self.settings()}

    # ---------------------------------------------------------------- local AI pass (heavy lifting)
    def start(self, names: list[str] | None = None, force: bool = False) -> bool:
        with self.lock:
            if self.job["running"]:
                return False
            self.job.update(running=True, done=0, total=0, current="", error="", kind="local")
        threading.Thread(target=self._run, args=(names, force), daemon=True).start()
        return True

    def _run(self, names: list[str] | None, force: bool) -> None:
        try:
            found = self.find()
            todo = [n for n in found if not names or n in names]
            self.job["total"] = len(todo)
            prompt = self.settings()["prompt"]
            for n in todo:
                self.job["current"] = n
                text, fp, newest = self.material(found[n])
                old = self.state["projects"].get(n) or {}
                if not force and old.get("fingerprint") == fp and old.get("summary"):
                    self.job["done"] += 1
                    continue
                row = {**old, "seen_fingerprint": fp, "last_activity": newest}
                try:
                    r = self.chat([{"role": "system", "content": prompt}, {"role": "user", "content": text}], 600)
                    row.update(fingerprint=fp, summary=r["text"], where=r.get("where", ""), at=int(time.time()), error="")
                    if old.get("summary") != r["text"]:
                        row["review"] = None   # a new card: an older Claude check no longer applies
                except Exception as e:  # noqa: BLE001 - the AI may be off: keep the old card, say why
                    row["error"] = str(e)[:300]
                    self.job["error"] = row["error"]
                with self.lock:
                    self.state["projects"][n] = row
                    self._save()
                self.job["done"] += 1
                if self.job["error"] and "no AI is reachable" in self.job["error"]:
                    break   # nothing will answer for the rest either
        finally:
            self.job.update(running=False, current="")

    # ---------------------------------------------------------------- Claude check (supervision, only when asked)
    def review(self, name: str, claude: str | None = None) -> bool:
        found = self.find()
        if name not in found:
            raise KeyError(name)
        with self.lock:
            if self.job["running"]:
                return False
            self.job.update(running=True, done=0, total=1, current=name, error="", kind="claude")
        threading.Thread(target=self._review, args=(name, found[name], claude), daemon=True).start()
        return True

    def _review(self, name: str, d: Path, claude: str | None) -> None:
        try:
            exe = claude or shutil.which("claude") or "/usr/local/bin/claude"
            text, _, _ = self.material(d)
            card = (self.state["projects"].get(name) or {}).get("summary") or "(the local AI has not written a card yet: write one)"
            prompt = f"{self.settings()['review_prompt']}\n\n=== LOCAL AI CARD ===\n{card}\n\n=== PROJECT MATERIAL ===\n{text}"
            work = self.path.parent / "ai-review"
            work.mkdir(exist_ok=True)
            r = subprocess.run([exe, "-p", "--model", "sonnet", "--tools", "", "--no-session-persistence", "--output-format", "text"],
                               input=prompt, capture_output=True, text=True, timeout=600, cwd=work)
            out = (r.stdout or "").strip()
            if r.returncode != 0 or not out:
                raise RuntimeError((r.stderr or out or f"claude exited with {r.returncode}").strip()[-300:])
            with self.lock:
                row = self.state["projects"].setdefault(name, {})
                row["review"] = {"text": out, "at": int(time.time())}
                self._save()
        except Exception as e:  # noqa: BLE001
            self.job["error"] = f"Claude check failed: {e}"[:300]
        finally:
            self.job.update(running=False, current="", done=1)


# --------------------------------------------------------------------------- status helpers
def digest_state(row: dict[str, Any]) -> str:
    """A plain word for a project's digest state: fresh / stale / no card / error."""
    r = row or {}
    if r.get("error"):
        return "error"
    if not r.get("summary"):
        return "no card"
    return "stale" if r.get("stale") else "fresh"


def digest_line(row: dict[str, Any]) -> str:
    """One line for a project in the digest list: name, state and a summary snippet."""
    r = row or {}
    snip = str(r.get("summary") or "")[:60]
    line = f"{r.get('name', '?')} - {digest_state(r)}"
    return line + (f" - {snip}" if snip else "")


def digest_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for the projects list: counts per digest state."""
    items = rows or []
    counts = {"fresh": 0, "stale": 0, "no card": 0, "error": 0}
    for r in items:
        counts[digest_state(r)] += 1
    return {"projects": len(items), **counts,
            "text": f"{len(items)} project{'s' if len(items) != 1 else ''}, {counts['stale']} stale"}


def job_line(job: dict[str, Any]) -> str:
    """One line for the digest background job: state, progress and any error."""
    j = job or {}
    if j.get("error"):
        return f"failed: {str(j['error'])[:60]}"
    if not j.get("running"):
        return "idle"
    done, total = int(j.get("done") or 0), int(j.get("total") or 0)
    cur = str(j.get("current") or "")[:30]
    return f"{j.get('kind', 'job')} {done}/{total}" + (f" - {cur}" if cur else "")


def by_state(rows: list[dict[str, Any]], state: str) -> list[dict[str, Any]]:
    """Projects in one digest state, for a filtered view."""
    return [r for r in (rows or []) if digest_state(r) == state]
