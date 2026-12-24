"""The AI workshop (owner, 2026-11-17): set the local AI free on a COPY of the Homelab project and let it keep improving
it - one small change at a time, tested, committed on its own branch - until the owner says stop.

Safety by construction:
  * it only ever touches the copy (WORK, default /fast/ai-workshop/Homelab), on the git branch "ai-workshop";
    the live agent, the real repo and the published apps are never written to;
  * a change is kept only if every changed Python file compiles and the matching tests pass (tests that already
    failed before the change do not count against it); otherwise it is rolled back with git;
  * no network besides the local models, no sudo, no pushing. The owner reviews the branch and merges what he likes.

Each round: PLAN (pick one small improvement from the owner's notes, the roadmap and the history) -> EDIT (the model
returns SEARCH/REPLACE blocks for at most 3 files) -> CHECK (compile + tests) -> COMMIT or ROLL BACK -> short pause.
It paces itself: no AI reachable -> waits 10 min; nothing happened 5 rounds in a row -> waits longer. Never stops by
itself. State: ai-workshop.json next to config.toml.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

import jsonfile

SRC = Path(os.environ.get("HOMELAB_WORKSHOP_SRC", str(Path.home() / "projects/kicad-projects/Homelab-github")))
WORK = Path(os.environ.get("HOMELAB_WORKSHOP_DIR", "/fast/ai-workshop/Homelab"))
BRANCH = "ai-workshop"
PY = str(Path.home() / ".venvs/homelab-agent/bin/python")
MAX_FILE = 40_000          # bigger files are left alone: they do not fit the model's window
MAX_FILES = 3
EXCLUDE = (".git", "build", ".gradle", "node_modules", "__pycache__", ".venv", "_delete-before-shipping")
# never changed by the AI: the workshop itself, security, pairing/crypto, installers and signing
PROTECTED = re.compile(r"(ai_workshop|routes_ai|security|crypto|gate|pairing|tunnel|install|sudo|signing|keystore)", re.I)
REVIEW_MODEL = "qwen3:14b"   # the reviewer: a different model from the coder
MAX_CHANGED_LINES = 80       # bigger diffs are rolled back: small, reviewable steps only

REVIEW_PROMPT = """You are reviewing a change another developer made to the Homelab project.
Task they were given: {title}
The change (git diff):
{diff}

Is this change a real improvement that keeps all existing behaviour (no lost limits, checks, features or error handling;
no pointless churn)? Answer with ONLY one word on the first line: KEEP or DROP, then one short reason."""

PLAN_PROMPT = """You are the lead developer of "Homelab", a self-hosted home server (Python FastAPI agent in agent/) with an
Android phone app (Kotlin + Jetpack Compose in phone/), a Wear OS watch app (watch/) and a desktop app (desktop/).
You improve it one SMALL, SAFE, CONCRETE change at a time: a real bug fix, a missing check, a clearer message, a small
feature, a new test for untested code, documentation. The title names the exact file and function you change.
Never delete features or limits, never touch secrets, signing, installers or network/security code.

Owner's notes (most important first):
{notes}

Recently done (do not repeat):
{done}

Recently failed (try something else):
{failed}

Candidate tasks found in the code right now (pick ONE of these unless the owner's notes ask for something else):
{candidates}

Other files you may change (path, size):
{files}

Answer with ONLY a JSON object: {{"title": "...", "why": "...", "files": ["path", ...], "test": "agent/test_....py or empty"}}
"files" = the real paths you will edit (at most 3); a new test file may be listed even if it does not exist yet."""

EDIT_PROMPT = """Make this change to the Homelab project: {title}
Why: {why}

Rules: change only what the task needs; keep the existing style; Python must stay valid; do not add dependencies.
Tests: they live in agent/ next to the code and are run FROM agent/ with pytest, so they import modules directly
("import memos" or "from memos import parse"), never "from agent.memos import ...". Use plain pytest functions and
tmp_path for files; no network, no real config, no sleeping. Only test functions that exist in the file shown.
Answer ONLY with edit blocks, one per change, in exactly this form. The first line is the file's real path as given
below (for example agent/backup.py). The SEARCH text must be copied exactly from the file, enough lines to be unique;
an empty SEARCH with a new path creates that file:

agent/example.py
<<<<<<< SEARCH
exact old lines
=======
new lines
>>>>>>> REPLACE

The files:
{files}"""

BLOCK = re.compile(r"^(?P<path>[\w./-]+)\s*\n<<<<<<< SEARCH\n(?P<old>.*?)\n?=======\n(?P<new>.*?)\n?>>>>>>> REPLACE", re.S | re.M)


def _run(cmd: list[str], cwd: Path, timeout: int = 600, env: dict[str, str] | None = None) -> tuple[int, str]:
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "HOMELAB_FILES_INDEX": "0", **(env or {})})
        return r.returncode, (r.stdout + r.stderr)[-12000:]
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    except OSError as e:
        return 127, str(e)


def _json_in(text: str) -> dict[str, Any] | None:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        return None


class Workshop:
    def __init__(self, state_path: Path, chat: Callable[[list[dict[str, Any]], int], dict[str, Any]]) -> None:
        """`chat(messages, max_tokens)` -> {"text", "where"} - the local AI (localai.LocalAI.chat, feature "workshop")."""
        self.path = state_path
        self.chat = chat
        self.lock = threading.Lock()
        try:
            self.state: dict[str, Any] = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.state = {}
        for k, v in (("running", False), ("round", 0), ("notes", []), ("done", []), ("failed", []), ("events", []),
                     ("pause", 30), ("current", "")):
            self.state.setdefault(k, v)
        self.thread: threading.Thread | None = None
        if self.state["running"]:
            self._spawn()   # it was running before the agent restarted: carry on

    # ---------------------------------------------------------------- state
    def _save(self) -> None:
        with self.lock:
            jsonfile.write(self.path, json.dumps(self.state, indent=1), private=True)

    def event(self, kind: str, text: str) -> None:
        with self.lock:
            self.state["events"] = (self.state["events"] + [{"at": int(time.time()), "kind": kind, "text": text[:1500]}])[-300:]
        self._save()

    def status(self) -> dict[str, Any]:
        commits = ""
        if (WORK / ".git").exists():
            commits = _run(["git", "log", BRANCH, "--date=short", "--pretty=%h|%ad|%s", "-30"], WORK, 30)[1]
        return {"running": self.state["running"], "round": self.state["round"], "current": self.state["current"],
                "notes": self.state["notes"][-20:], "events": self.state["events"][-80:], "pause": self.state["pause"],
                "done": len(self.state["done"]), "failed": len(self.state["failed"]), "work": str(WORK), "branch": BRANCH,
                "commits": [dict(zip(("hash", "date", "title"), c.split("|", 2))) for c in commits.splitlines() if c.count("|") >= 2]}

    # ---------------------------------------------------------------- the copy
    def prepare(self) -> None:
        """First run: a copy of the project (with its history) on the branch ai-workshop, plus the current
        uncommitted work as one snapshot commit. Later runs reuse it."""
        if (WORK / ".git").exists():
            return
        WORK.parent.mkdir(parents=True, exist_ok=True)
        code, out = _run(["git", "clone", "--no-hardlinks", "--quiet", str(SRC), str(WORK)], WORK.parent, 900)
        if code != 0:
            raise RuntimeError("could not copy the project: " + out[-300:])
        _run(["rsync", "-a", "--delete", *sum((["--exclude", e] for e in EXCLUDE), []), f"{SRC}/", f"{WORK}/"], WORK.parent, 900)
        _run(["git", "checkout", "-q", "-b", BRANCH], WORK)
        _run(["git", "-c", "user.name=Homelab AI", "-c", "user.email=ai@homelab.local", "add", "-A"], WORK)
        _run(["git", "-c", "user.name=Homelab AI", "-c", "user.email=ai@homelab.local", "commit", "-q", "-m",
              "Snapshot of the owner's working tree (start of the AI workshop)"], WORK)
        self.event("info", f"Made a copy of the project at {WORK} (branch {BRANCH}). The real project is never touched.")

    def files(self) -> list[tuple[str, int]]:
        out = []
        for top in ("agent", "phone/app/src/main/java/dev/homelab/phone", "watch/app/src/main/java/dev/homelab", "desktop", "docs"):
            d = WORK / top
            if not d.is_dir():
                continue
            for f in sorted(d.glob("*")):
                if f.is_file() and f.suffix in (".py", ".kt", ".md") and f.stat().st_size <= MAX_FILE and not f.name.startswith(".") \
                        and not PROTECTED.search(f.name):
                    out.append((str(f.relative_to(WORK)), f.stat().st_size))
        return out

    # ---------------------------------------------------------------- control
    def start(self) -> bool:
        with self.lock:
            if self.state["running"] and self.thread and self.thread.is_alive():
                return False
            self.state["running"] = True
            # after Stop the old loop may still be busy with its last step: it sees `running` again and carries on.
            # A second loop would work in the same git copy at the same time.
            if not (self.thread and self.thread.is_alive()):
                self._spawn()
        self._save()
        self.event("info", "Started. It keeps going until you press Stop.")
        return True

    def stop(self) -> None:
        with self.lock:
            self.state["running"] = False
        self._save()
        self.event("info", "Stop asked: it finishes the current step and stops.")

    def _spawn(self) -> None:
        self.thread = threading.Thread(target=self._loop, name="ai-workshop", daemon=True)
        self.thread.start()

    def note(self, text: str) -> None:
        with self.lock:
            self.state["notes"] = (self.state["notes"] + [{"at": int(time.time()), "text": text[:2000]}])[-40:]
        self._save()
        self.event("owner", text)

    # ---------------------------------------------------------------- talk
    def talk(self, text: str) -> str:
        """The owner writes in the chat: it becomes a note for the next rounds, and the AI answers about its work."""
        self.note(text)
        st = self.status()
        ctx = (f"You are the AI developer working on a copy of the owner's Homelab project. Running: {st['running']}. "
               f"Round {st['round']}, now: {st['current'] or 'idle'}. Kept changes: {st['done']}, rolled back: {st['failed']}.\n"
               "Your last commits:\n" + "\n".join(f"- {c['title']}" for c in st["commits"][:10]) +
               "\nAnswer the owner briefly. If he asks for something, say how you will do it in the next rounds.")
        try:
            r = self.chat([{"role": "system", "content": ctx}, {"role": "user", "content": text}], 400)
            reply = r["text"]
        except Exception as e:  # noqa: BLE001
            reply = f"(The local AI did not answer: {e}. Your note is saved and will be used when it is back.)"
        self.event("ai", reply)
        return reply

    # ---------------------------------------------------------------- one round
    def _git(self, *a: str) -> tuple[int, str]:
        return _run(["git", "-c", "user.name=Homelab AI", "-c", "user.email=ai@homelab.local", *a], WORK, 120)

    def candidates(self) -> list[str]:
        """Concrete, checkable tasks found in the copy: Python modules with no test file, and TODO/FIXME notes."""
        import random
        out = []
        for f in sorted((WORK / "agent").glob("*.py")):
            n = f.name
            if n.startswith(("test_", "routes_", "_")) or PROTECTED.search(n) or f.stat().st_size > MAX_FILE // 2:
                continue
            if not (WORK / "agent" / f"test_{f.stem}.py").exists():
                out.append(f"Write agent/test_{f.stem}.py: tests for the pure functions in agent/{n} (no network, no real files)")
        code, grep = _run(["grep", "-rnE", "TODO|FIXME", "--include=*.py", "--include=*.kt", "agent", "phone/app/src/main/java", "watch/app/src/main/java"], WORK, 60)
        for line in grep.splitlines()[:200]:
            path = line.split(":", 1)[0]
            if not PROTECTED.search(Path(path).name) and (WORK / path).is_file() and (WORK / path).stat().st_size <= MAX_FILE:
                out.append("Resolve this note: " + line[:200])
        done = " ".join(self.state["done"][-60:] + self.state["failed"][-30:]).lower()
        out = [c for c in out if c.split(":", 1)[0].lower() not in done]
        random.shuffle(out)
        return out[:15]

    def _plan(self) -> dict[str, Any] | None:
        notes = "\n".join(f"- {n['text']}" for n in reversed(self.state["notes"][-10:])) or "- (none: pick something useful yourself)"
        done = "\n".join(f"- {t}" for t in self.state["done"][-25:]) or "- (nothing yet)"
        failed = "\n".join(f"- {t}" for t in self.state["failed"][-10:]) or "- (nothing)"
        fl = self.files()
        files = "\n".join(f"{p} ({s // 1000} KB)" for p, s in fl[:400])
        cands = "\n".join(f"- {c}" for c in self.candidates()) or "- (none found)"
        r = self.chat([{"role": "user", "content": PLAN_PROMPT.format(notes=notes, done=done, failed=failed, candidates=cands, files=files)}], 400)
        plan = _json_in(r["text"])
        if not plan or not plan.get("files"):
            self.event("skip", "The plan was not usable: " + r["text"][:200])
            return None
        allowed = {p for p, _ in fl}
        new_test = lambda p: p.startswith("agent/test_") and p.endswith(".py") and not (WORK / p).exists()  # noqa: E731
        plan["files"] = [p for p in plan["files"] if (p in allowed or new_test(p)) and not PROTECTED.search(Path(p).name)][:MAX_FILES]
        if not plan["files"]:
            self.event("skip", "It picked files it may not change: " + r["text"][:200])
        return plan if plan["files"] else None

    def _apply(self, text: str, plan_files: list[str] | None = None) -> list[str]:
        changed = []
        for m in BLOCK.finditer(text):
            rel = m.group("path").strip().strip("`*")
            # small models copy the example ("path/to/x.py") or drop folders: map to the planned file with that name
            if not (WORK / rel).exists() and plan_files:
                same = [p for p in plan_files if Path(p).name == Path(rel).name]
                if same:
                    rel = same[0]
            f = (WORK / rel).resolve()
            if WORK.resolve() not in f.parents or any(part in EXCLUDE for part in f.parts) or PROTECTED.search(f.name):
                raise ValueError(f"refused path {rel} (protected or outside the copy)")
            old, new = m.group("old"), m.group("new")
            if not f.exists() and Path(rel).name.startswith("test_"):
                old = ""   # a new test file: whatever was in SEARCH, the REPLACE part is the whole file
            if not old.strip():
                if f.exists():
                    raise ValueError(f"{rel} exists: an empty SEARCH only creates new files")
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(new + "\n", encoding="utf-8")
            else:
                body = f.read_text(encoding="utf-8")
                if body.count(old) == 1:
                    f.write_text(body.replace(old, new, 1), encoding="utf-8")
                else:
                    # tolerate trailing spaces and different indentation of the whole block (models often get these wrong)
                    lines, want = body.split("\n"), [l.rstrip() for l in old.strip("\n").split("\n")]
                    key = [l.strip() for l in want]
                    hits = [i for i in range(len(lines) - len(want) + 1) if [l.strip() for l in lines[i:i + len(want)]] == key]
                    if len(hits) != 1:
                        raise ValueError(f"the SEARCH text was not found exactly once in {rel} (copy it exactly from the file)")
                    i = hits[0]
                    pad = lines[i][:len(lines[i]) - len(lines[i].lstrip())]
                    mpad = want[0][:len(want[0]) - len(want[0].lstrip())]
                    fixed = [pad + l[len(mpad):] if l.startswith(mpad) else l for l in new.strip("\n").split("\n")]
                    f.write_text("\n".join(lines[:i] + fixed + lines[i + len(want):]), encoding="utf-8")
            changed.append(rel)
        if not changed:
            raise ValueError("the answer had no edit blocks")
        return sorted(set(changed))

    def _tests(self, changed: list[str], test: str) -> list[str]:
        tests = set()
        if test and (WORK / test).is_file():
            tests.add(test)
        for c in changed:
            p = Path(c)
            if p.suffix == ".py" and p.parent.name == "agent":
                t = p.parent / ("test_" + p.stem.removeprefix("routes_") + ".py")
                for cand in (t, p.parent / ("test_" + p.stem + ".py")):
                    if (WORK / cand).is_file():
                        tests.add(str(cand))
                if p.name.startswith("test_"):
                    tests.add(c)
        return sorted(tests)

    def _check(self, changed: list[str], tests: list[str], baseline: dict[str, int]) -> str:
        for c in changed:
            if c.endswith(".py"):
                code, out = _run([PY, "-m", "py_compile", c], WORK, 60)
                if code != 0:
                    return f"{c} does not compile: {out[-400:]}"
        for t in tests:
            code, out = _run([PY, "-m", "pytest", "-q", "-x", os.path.relpath(t, "agent")], WORK / "agent", 600)
            if code == 5:
                return f"{t} has no tests in it"
            if code != 0 and baseline.get(t, 0) == 0:
                return f"{t} fails: {out[-600:]}"
        return ""

    def round(self) -> None:
        self.prepare()
        with self.lock:
            self.state["round"] += 1
            self.state["current"] = "planning"
        plan = self._plan()
        if not plan:
            self.event("skip", "Could not decide on a task this round.")
            self.state["current"] = ""
            return
        title = str(plan.get("title", "a change"))[:200]
        self.state["current"] = title
        self.event("plan", f"{title} — {plan.get('why', '')} (files: {', '.join(plan['files'])})")
        tests = self._tests(plan["files"], str(plan.get("test") or ""))
        # tests that already fail before the change do not count against it; a test that does not exist yet must pass
        baseline = {t: _run([PY, "-m", "pytest", "-q", "-x", os.path.relpath(t, "agent")], WORK / "agent", 600)[0]
                    for t in tests if (WORK / t).exists()}
        files = "\n\n".join(f"=== {p} ===\n" + ((WORK / p).read_text(encoding="utf-8", errors="replace") if (WORK / p).exists() else "(new file - create it with an empty SEARCH)") for p in plan["files"])
        err = ""
        for attempt in (1, 2):
            prompt = EDIT_PROMPT.format(title=title, why=plan.get("why", ""), files=files)
            if err:
                prompt += f"\n\nYour last answer could not be used: {err}\nTry again."
            r = self.chat([{"role": "user", "content": prompt}], 3000)
            try:
                changed = self._apply(r["text"], plan["files"])
            except Exception as e:  # noqa: BLE001
                err = str(e)
                self._git("checkout", "-q", "--", ".")
                self._git("clean", "-fdq")
                continue
            tests = sorted(set(tests) | set(self._tests(changed, "")))
            err = self._check(changed, tests, baseline)
            if not err:
                # small steps only, then a second opinion from the model before anything is kept
                self._git("add", "-A")
                stat = _run(["git", "diff", "--cached", "--numstat"], WORK, 30)[1]
                lines = sum(int(a) + int(b) for a, b, *_ in (l.split("\t") for l in stat.splitlines() if l and l[0].isdigit()))
                if lines > MAX_CHANGED_LINES:
                    err = f"too big ({lines} changed lines; keep each step under {MAX_CHANGED_LINES})"
                else:
                    diff = _run(["git", "diff", "--cached", "--no-color"], WORK, 30)[1][:12000]
                    # a DIFFERENT model reviews (qwen3), so the coder does not just approve its own work
                    try:
                        verdict = self.chat([{"role": "user", "content": REVIEW_PROMPT.format(title=title, diff=diff)}], 400, REVIEW_MODEL)["text"]
                    except TypeError:
                        verdict = self.chat([{"role": "user", "content": REVIEW_PROMPT.format(title=title, diff=diff)}], 400)["text"]
                    verdict = re.sub(r"<think>.*?</think>", "", verdict, flags=re.S).strip()
                    if not verdict.upper().startswith("KEEP"):
                        err = "the review said: " + verdict[:300]
                self._git("reset", "-q")
            if not err:
                self._git("add", "-A")
                self._git("commit", "-q", "-m", f"AI: {title}\n\n{plan.get('why', '')}\n\nChecked: {', '.join(tests) or 'compiles'}")
                h = _run(["git", "rev-parse", "--short", "HEAD"], WORK, 30)[1].strip()
                self.state["done"] = (self.state["done"] + [title])[-200:]
                self.event("done", f"✓ {title} ({', '.join(changed)}; {('tests ' + ', '.join(tests)) if tests else 'compiles'}) — commit {h}")
                self.state["current"] = ""
                return
            self._git("checkout", "-q", "--", ".")
            self._git("clean", "-fdq")
        self.state["failed"] = (self.state["failed"] + [title])[-100:]
        self.event("fail", f"✗ {title}: rolled back ({err[:500]})")
        self.state["current"] = ""

    def _loop(self) -> None:
        quiet = 0
        while self._goes_on():
            before = len(self.state["done"])
            try:
                self.round()
            except Exception as e:  # noqa: BLE001
                msg = str(e)
                self.event("wait", f"Waiting: {msg[:300]}")
                self.state["current"] = ""
                self._save()
                self._sleep(600 if "reachable" in msg or "answer" in msg else 120)
                continue
            self._save()
            quiet = 0 if len(self.state["done"]) > before else quiet + 1
            self._sleep(int(self.state["pause"]) * (4 if quiet >= 5 else 1))
        self.state["current"] = ""
        self._save()
        self.event("info", "Stopped.")

    def _goes_on(self) -> bool:
        """False ends this loop; decided under the lock, so `start` always knows if a loop is there."""
        with self.lock:
            if not self.state["running"]:
                self.thread = None
            return bool(self.state["running"])

    def _sleep(self, seconds: int) -> None:
        end = time.time() + seconds
        while self.state["running"] and time.time() < end:
            time.sleep(2)

    def diff(self, commit: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{6,40}", commit):
            raise ValueError("bad commit")
        return _run(["git", "show", "--stat", "--patch", "--no-color", commit], WORK, 30)[1][-20000:]
