"""Backups (F2): chosen folders and the cloud, kept as N versions with restic, restorable from the phone.

restic (BSD-2) runs as a separate program; it encrypts and deduplicates, and writes to a folder (a USB
drive) or to offsite storage (`sftp:`, `s3:`, `b2:`, `rest:` - anything restic takes). A *plan* says
what to back up, where, how many versions to keep and when. Plans live in `backup-plans.json` beside
config.toml (it holds the repository passwords and storage keys, so it is readable by the agent's
account only); `[[backup]]` tables in config.toml add plans that the phone can run but not edit.

Restoring never writes over anything on the PC: a file or folder comes back into a cloud account,
under "Restored <date>/".
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

import jsonfile

IS_WIN = os.name == "nt"
SCHEDULES = ("manual", "daily", "weekly", "hours")
SECRET_ENV = ("AWS_SECRET_ACCESS_KEY", "B2_ACCOUNT_KEY", "AZURE_ACCOUNT_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
              "RESTIC_REST_PASSWORD")
HIDDEN = "•••"  # what the phone gets instead of a storage key
ENV_NAMES = re.compile(r"^(AWS_[A-Z_]+|B2_[A-Z_]+|AZURE_[A-Z_]+|GOOGLE_[A-Z_]+|RESTIC_REST_[A-Z_]+|ST_[A-Z_]+|OS_[A-Z_]+)$")


class BackupError(RuntimeError):
    pass


_LISTED: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}  # (repository, snapshot): when, what is in it


def restic_path(here: Path | None = None) -> str | None:
    found = shutil.which("restic")
    if found:
        return found
    exe = "restic.exe" if IS_WIN else "restic"
    for p in ([here / exe] if here else []) + [Path.home() / ".local/bin" / exe]:
        if p.exists():
            return str(p)
    return None


def due_text(plan: dict[str, Any], last: float, now: float | None = None) -> str:
    """Plain-language next run: 'overdue', 'in 3 h', 'tomorrow' or 'manual' for a status card."""
    nxt = next_due(plan, last, now)
    if nxt is None:
        return "manual"
    now = time.time() if now is None else now
    left = nxt - now
    if left <= 0:
        return "overdue"
    if left < 3600:
        return f"in {max(1, int(left / 60))} min"
    if left < 86400:
        return f"in {int(left / 3600)} h"
    return "tomorrow" if left < 2 * 86400 else f"in {int(left / 86400)} days"


def next_due(plan: dict[str, Any], last: float, now: float | None = None) -> float | None:
    """When the plan should next run after a run at `last` (0 = never), or None for manual plans."""
    now = time.time() if now is None else now
    kind = plan.get("schedule", "manual")
    if kind == "manual":
        return None
    if kind == "hours":
        every = max(1, int(plan.get("hours", 6))) * 3600
        return last + every if last else now
    hour = int(plan.get("hour", 3)) % 24
    t = dt.datetime.fromtimestamp(max(last, now - 8 * 86400) if last else now - 86400)
    cand = t.replace(hour=hour, minute=0, second=0, microsecond=0)
    while cand.timestamp() <= (last or 0) or (kind == "weekly" and cand.weekday() != int(plan.get("weekday", 6)) % 7):
        cand += dt.timedelta(days=1)
    if not last:  # never ran: the next slot from now (or today's, if it passed in the last hour)
        while cand.timestamp() < now - 3600:
            cand += dt.timedelta(days=7 if kind == "weekly" else 1)
    return cand.timestamp()


class Plans:
    """The plans and what happened when they ran."""

    def __init__(self, path: str | os.PathLike[str], fixed: list[dict[str, Any]] | None = None,
                 protect: Callable[[Path], None] = lambda p: None) -> None:
        self.path = Path(path)
        self.protect = protect
        try:
            self.state: dict[str, Any] = json.loads(self.path.read_text())
        except OSError:
            self.state = {}
        except ValueError:
            # the only copy of the repository passwords: keep the damaged file, the next save would write over it
            shutil.copy2(self.path, self.path.with_name(self.path.name + ".broken"))
            self.state = {}
        self.state.setdefault("plans", {})
        self.state.setdefault("runs", {})
        for i, p in enumerate(fixed or []):  # [[backup]] in config.toml
            pid = f"cfg{i}"
            self.state["plans"][pid] = {**self._clean(p, {}), "id": pid, "fixed": True}
        self._lock = threading.Lock()

    def _save(self) -> None:
        jsonfile.save(self.path, {"plans": {k: v for k, v in self.state["plans"].items() if not v.get("fixed")},
                                  "runs": self.state["runs"]}, private=False)
        self.protect(self.path)

    @staticmethod
    def _clean(p: dict[str, Any], old: dict[str, Any]) -> dict[str, Any]:
        name = str(p.get("name", old.get("name", ""))).strip()[:60]
        sources = [str(s).strip() for s in p.get("sources", old.get("sources", [])) if str(s).strip()]
        repo = str(p.get("repo", old.get("repo", ""))).strip()
        password = str(p.get("password", "") or old.get("password", ""))
        kind = str(p.get("schedule", old.get("schedule", "daily")))
        env = {**old.get("env", {}),  # the phone sends hidden values back as it got them: those stay as they were
               **{str(k): str(v) for k, v in dict(p.get("env", {})).items() if v != HIDDEN}}
        if not name or not sources or not repo:
            raise ValueError("a plan needs a name, at least one source and a destination")
        if not password:
            raise ValueError("a plan needs a repository password (it encrypts the backup)")
        if kind not in SCHEDULES:
            raise ValueError("schedule must be manual, daily, weekly or hours")
        if any(not ENV_NAMES.match(k) for k in env):
            raise ValueError("only storage settings (AWS_*, B2_*, AZURE_*, GOOGLE_*, …) can be set")
        for s in sources:
            if not (s == "cloud" or s.startswith("cloud:") or os.path.isabs(s)):
                raise ValueError(f"{s}: give a full path on this PC, or 'cloud' / 'cloud:<account>'")
        return {"name": name, "sources": sources, "repo": repo, "password": password, "env": env,
                "keep": max(1, min(int(p.get("keep", old.get("keep", 7))), 1000)), "schedule": kind,
                "hour": int(p.get("hour", old.get("hour", 3))) % 24, "weekday": int(p.get("weekday", old.get("weekday", 6))) % 7,
                "hours": max(1, min(int(p.get("hours", old.get("hours", 6))), 168))}

    def save_plan(self, p: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            pid = str(p.get("id", "") or secrets.token_hex(4))
            old = self.state["plans"].get(pid, {})
            if old.get("fixed"):
                raise ValueError("this plan is set in config.toml - change it there")
            self.state["plans"][pid] = {**self._clean(p, old), "id": pid}
            self._save()
            return self.state["plans"][pid]

    def remove(self, pid: str) -> bool:
        with self._lock:
            p = self.state["plans"].get(pid)
            if not p or p.get("fixed"):
                return False
            del self.state["plans"][pid]
            self.state["runs"].pop(pid, None)
            self._save()
            return True

    def get(self, pid: str) -> dict[str, Any] | None:
        return self.state["plans"].get(pid)

    def record(self, pid: str, run: dict[str, Any]) -> None:
        with self._lock:
            self.state["runs"][pid] = run
            self._save()

    def public(self) -> list[dict[str, Any]]:
        """The plans for the phone: never the password or storage keys."""
        out = []
        for p in self.state["plans"].values():
            run = self.state["runs"].get(p["id"], {})
            env = {k: (HIDDEN if k in SECRET_ENV or re.search("SECRET|KEY|TOKEN|PASS", k) else v) for k, v in p.get("env", {}).items()}
            out.append({**{k: v for k, v in p.items() if k not in ("password", "env")}, "env": env, "last": run,
                        "next": next_due(p, run.get("ok_t", 0) or run.get("t", 0))})
        return sorted(out, key=lambda p: p["name"].lower())

    def due(self, now: float | None = None) -> list[str]:
        now = time.time() if now is None else now
        out = []
        for pid, p in self.state["plans"].items():
            run = self.state["runs"].get(pid, {})
            nxt = next_due(p, run.get("t", 0), now)
            if nxt is not None and nxt <= now:
                out.append(pid)
        return out

    def needs_attention(self) -> list[dict[str, Any]]:
        """Plans needing the owner's notice: failed, overdue, or never run - with a plain reason each."""
        now, out = time.time(), []
        for p in self.state["plans"].values():
            run = self.state["runs"].get(p["id"], {})
            reason = ""
            if run and run.get("ok") is False:
                reason = "last run failed"
            elif not run:
                reason = "never run"
            else:
                nxt = next_due(p, run.get("t", 0), now)
                if nxt is not None and nxt <= now:
                    reason = "overdue"
            if reason:
                out.append({"id": p["id"], "name": p.get("name", ""), "reason": reason})
        return out

    def failing(self) -> list[dict[str, Any]]:
        """Plans whose last run failed (for an alert / banner), with their name and error."""
        out = []
        for p in self.state["plans"].values():
            run = self.state["runs"].get(p["id"], {})
            if run and run.get("ok") is False:
                out.append({"id": p["id"], "name": p.get("name", ""), "error": str(run.get("error", ""))[:200],
                            "t": run.get("t", 0)})
        return sorted(out, key=lambda x: x["t"], reverse=True)

    def overview(self, now: float | None = None) -> dict[str, Any]:
        """One status card: how many plans there are, which ran OK, which are due or have failed."""
        now = time.time() if now is None else now
        rows = self.public()
        ok = sum(1 for p in rows if (p.get("last") or {}).get("ok"))
        failed = sum(1 for p in rows if (p.get("last") or {}).get("ok") is False)
        never = sum(1 for p in rows if not (p.get("last") or {}))
        due = self.due(now)
        stale = [p["id"] for p in rows if (p.get("last") or {}).get("t") and now - p["last"]["t"] > 2 * 86400]
        return {"plans": len(rows), "ok": ok, "failed": failed, "never": never, "due": len(due),
                "stale": stale, "due_ids": due, "restic": restic_path() is not None}


class Restic:
    """One plan's repository, driven through the restic program."""

    def __init__(self, binary: str, plan: dict[str, Any], resolve_source: Callable[[str], list[str]]) -> None:
        self.bin = binary
        self.plan = plan
        self.resolve_source = resolve_source  # "cloud" / "cloud:anna" -> folders on disk

    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("RESTIC_", "AWS_", "B2_"))}
        env.update(self.plan.get("env", {}))
        env.update({"RESTIC_REPOSITORY": self.plan["repo"], "RESTIC_PASSWORD": self.plan["password"]})
        return env

    def run(self, *args: str, timeout: float = 600) -> subprocess.CompletedProcess:
        flags = {"creationflags": 0x08000000} if IS_WIN else {}
        return subprocess.run([self.bin, *args], capture_output=True, text=True, env=self._env(), timeout=timeout,
                              check=False, **flags)

    @staticmethod
    def _err(r: subprocess.CompletedProcess) -> str:
        lines = [ln for ln in (r.stderr or r.stdout or "").splitlines() if ln.strip()]
        return (lines[-1] if lines else f"restic exited with {r.returncode}")[:300]

    @staticmethod
    def include_pattern(path: str) -> str:
        """`path` for --include, which reads [ ] * ? as wildcards ("[Group] Show" would match nothing)."""
        if IS_WIN:  # no escape character there; * and ? can't be in a name
            return path.replace("[", "?")
        return re.sub(r"([\\*?\[])", r"\\\1", path)

    def ensure_repo(self) -> None:
        if self.run("cat", "config", timeout=120).returncode == 0:
            return
        r = self.run("init", timeout=300)
        if r.returncode != 0:
            raise BackupError(f"can't open or create the backup destination: {self._err(r)}")

    def backup(self, progress: Callable[[float], None] = lambda f: None,
               extra_paths: tuple[str, ...] = ()) -> dict[str, Any]:
        """Back up the plan's sources, then keep only its newest `keep` versions.

        Owner request 2026-11-21: a generated rebuild-lists.json is included in every snapshot so a fresh
        install knows which manga/books/torrents/movies/series/anime to re-follow. Real sources are still
        required - the manifest alone never counts as a backup.
        """
        self.ensure_repo()
        paths: list[str] = []
        for s in self.plan["sources"]:
            paths += self.resolve_source(s)
        paths = [p for p in paths if os.path.exists(p)]
        if not paths:
            raise BackupError("none of the folders to back up exist")
        paths += [p for p in extra_paths if p and os.path.exists(p)]
        cmd = [self.bin, "backup", "--json", "--tag", "homelab", "--tag", f"plan:{self.plan['id']}",
               "--exclude", ".trash", "--exclude", "*.part", *paths]
        flags = {"creationflags": 0x08000000} if IS_WIN else {}
        summary: dict[str, Any] = {}
        # stderr goes to a file: with a pipe nobody reads, a few hundred unreadable files filled it and restic hung for good
        with tempfile.TemporaryFile("w+", errors="replace") as errors:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errors, text=True, env=self._env(), **flags)
            assert proc.stdout is not None
            with proc.stdout:
                for line in proc.stdout:
                    try:
                        m = json.loads(line)
                    except ValueError:
                        continue
                    if m.get("message_type") == "status":
                        progress(float(m.get("percent_done", 0)))
                    elif m.get("message_type") == "summary":
                        summary = m
            code = proc.wait()
            errors.seek(0)
            err = errors.read()
        if code not in (0, 3) or not summary:  # 3 = some files couldn't be read, the snapshot still exists
            raise BackupError((err.strip().splitlines() or [f"restic exited with {code}"])[-1][:300])
        forget = ("forget", "--tag", f"plan:{self.plan['id']}", "--keep-last", str(self.plan["keep"]), "--prune")
        r = self.run(*forget, timeout=3600)
        if r.returncode != 0:  # a run cut off by a restart leaves its lock behind; "unlock" drops only such dead ones
            self.run("unlock", timeout=300)
            r = self.run(*forget, timeout=3600)
        return {"snapshot": summary.get("snapshot_id", "")[:8], "files": summary.get("total_files_processed", 0),
                "bytes": summary.get("total_bytes_processed", 0), "added": summary.get("data_added", 0),
                "warning": "some files couldn't be read" if code == 3 else "",
                "pruned": r.returncode == 0}

    def snapshots(self) -> list[dict[str, Any]]:
        r = self.run("snapshots", "--json", "--tag", f"plan:{self.plan['id']}", timeout=300)
        if r.returncode != 0:
            raise BackupError(self._err(r))
        snaps = json.loads(r.stdout or "[]") or []
        return sorted(({"id": s.get("short_id") or s["id"][:8], "time": s.get("time", ""), "paths": s.get("paths", []),
                        "files": (s.get("summary") or {}).get("total_files_processed")} for s in snaps),
                      key=lambda s: s["time"], reverse=True)

    def ls(self, snapshot: str, path: str = "") -> list[dict[str, Any]]:
        """What a snapshot holds directly under `path`. "" = where it gets interesting: below the
        folders every backed-up path shares (e.g. /home/anna)."""
        if not re.fullmatch(r"[0-9a-f]{8,64}|latest", snapshot):
            raise BackupError("bad snapshot id")
        nodes = self._nodes(snapshot)
        out = self._children(nodes, path.rstrip("/") or "")
        sources = {self.restic_form(p) for s in self.plan["sources"] for p in self.resolve_source(s)}
        # a single folder above everything backed up (e.g. /home): go in, down to the backed-up folders
        while not path and len(out) == 1 and out[0]["dir"] and out[0]["path"] not in sources:
            below = self._children(nodes, out[0]["path"])
            if not below:
                break
            out = below
        return out

    def _nodes(self, snapshot: str) -> list[dict[str, Any]]:
        """Everything in a snapshot. The last list is kept for a few minutes: the phone opens folder after folder of it."""
        key = (self.plan["repo"], snapshot)
        kept = _LISTED.get(key)
        if kept and time.monotonic() - kept[0] < 600:
            return kept[1]
        r = self.run("ls", "--json", snapshot, timeout=600)
        if r.returncode != 0:
            raise BackupError(self._err(r))
        nodes = []
        for line in r.stdout.splitlines():
            try:
                n = json.loads(line)
            except ValueError:
                continue
            if n.get("struct_type") == "node":
                nodes.append({k: n[k] for k in ("name", "path", "type", "size", "mtime") if k in n})
        _LISTED.clear()
        if snapshot != "latest" and len(nodes) < 300_000:   # "latest" is another one after the next backup
            _LISTED[key] = (time.monotonic(), nodes)
        return nodes

    @staticmethod
    def restic_form(p: str) -> str:
        """A path the way restic lists it: forward slashes, a Windows drive as a folder (/C/Users/…)."""
        p = p.replace("\\", "/").rstrip("/")
        return "/" + p[0] + p[2:] if re.match(r"^[A-Za-z]:", p) else p

    @staticmethod
    def _children(nodes: list[dict[str, Any]], parent: str) -> list[dict[str, Any]]:
        """The entries directly inside `parent` ("" = the snapshot's root)."""
        out = [{"name": n.get("name"), "path": n["path"], "dir": n.get("type") == "dir", "size": n.get("size", 0),
                "mtime": n.get("mtime", "")}
               for n in nodes if n.get("path", "").rsplit("/", 1)[0] == parent]
        return sorted(out, key=lambda e: (not e["dir"], e["name"].lower()))

    def restore(self, snapshot: str, path: str, into: Path) -> Path:
        """Restore one file or folder of a snapshot under `into`, as `into/<name>`."""
        # ".." would step out of the temporary folder, and the move below would take a live file with it
        if not re.fullmatch(r"[0-9a-f]{8,64}|latest", snapshot) or not path.startswith("/") or ".." in path.split("/"):
            raise BackupError("bad snapshot or path")
        with tempfile.TemporaryDirectory(prefix="homelab-restore-") as tmp:
            # --include with the full path works with every restic version (not just 0.17+'s snap:dir)
            r = self.run("restore", snapshot, "--target", tmp, "--include", self.include_pattern(path), timeout=6 * 3600)
            if r.returncode != 0:
                raise BackupError(self._err(r))
            got = Path(tmp, *[p for p in path.split("/") if p])
            if not got.exists():
                raise BackupError("nothing was restored (is the path right?)")
            into.mkdir(parents=True, exist_ok=True)
            dst = into / got.name
            n = 2
            while dst.exists():
                dst = into / f"{got.stem} ({n}){got.suffix}"
                n += 1
            shutil.move(str(got), dst)
            return dst


class Runner:
    """Runs plans one at a time in the background and remembers how it went."""

    def __init__(self, plans: Plans, binary: Callable[[], str | None],
                 resolve_source: Callable[[str], list[str]], on_change: Callable[[], None] = lambda: None,
                 manifest: Callable[[], str] = lambda: "") -> None:
        self.plans = plans
        self.binary = binary
        self.resolve_source = resolve_source
        self.on_change = on_change
        self.manifest = manifest  # returns the path of the freshly written rebuild-lists.json, or ""
        self.running: dict[str, dict[str, Any]] = {}  # plan id -> {"progress", "t"}
        self.jobs: dict[str, dict[str, Any]] = {}     # restore jobs
        self._one = threading.Lock()

    def restic(self, pid: str) -> Restic:
        p = self.plans.get(pid)
        if p is None:
            raise KeyError(pid)
        b = self.binary()
        if not b:
            raise BackupError("backups need restic on the server (the installer can add it)")
        return Restic(b, p, self.resolve_source)

    def start(self, pid: str) -> bool:
        """Run a plan now (in the background). False if it is already running."""
        r = self.restic(pid)
        job = {"progress": 0.0, "t": time.time()}
        if self.running.setdefault(pid, job) is not job:
            return False

        def go() -> None:
            t0 = time.time()
            with self._one:  # one restic at a time: they would fight over the disk and the network
                try:
                    try:
                        manifest_path = self.manifest()
                    except Exception:  # noqa: BLE001 - a failed list must not cancel the real backup
                        manifest_path = ""
                    res = r.backup(lambda f: self.running[pid].update(progress=round(f, 3)),
                                   extra_paths=(manifest_path,))
                    self.plans.record(pid, {"t": int(t0), "ok": True, "ok_t": int(t0), "secs": int(time.time() - t0), **res})
                except Exception as e:  # noqa: BLE001 - reported on the phone and as an alert
                    prev = self.plans.state["runs"].get(pid, {})
                    self.plans.record(pid, {"t": int(t0), "ok": False, "ok_t": prev.get("ok_t", 0), "error": str(e)[:300]})
                finally:
                    self.running.pop(pid, None)
                    self.on_change()

        threading.Thread(target=go, daemon=True, name=f"backup-{pid}").start()
        return True

    def run_due(self) -> list[str]:
        started = []
        for pid in self.plans.due():
            try:
                if self.start(pid):
                    started.append(pid)
            except (BackupError, KeyError):
                pass
        return started

    def restore(self, pid: str, snapshot: str, path: str, into: Path, done: Callable[[Path], str]) -> str:
        r = self.restic(pid)
        jid = secrets.token_hex(5)
        job = {"id": jid, "state": "running", "dst": "", "error": ""}
        self.jobs[jid] = job

        def go() -> None:
            try:
                job["dst"] = done(r.restore(snapshot, path, into))
                job["state"] = "done"
            except Exception as e:  # noqa: BLE001
                job.update(state="failed", error=str(e)[:300])

        threading.Thread(target=go, daemon=True, name=f"restore-{jid}").start()
        return jid

    def alerts(self) -> list[dict[str, str]]:
        """A plan whose last run failed, or that hasn't succeeded for twice its interval."""
        out = []
        now = time.time()
        for p in self.plans.public():
            run = p.get("last") or {}
            if run and not run.get("ok"):
                out.append({"id": f"backup:{p['id']}", "x": f"Backup '{p['name']}' failed: {run.get('error', '')}"})
                continue
            if p["schedule"] == "manual" or not run.get("ok_t"):
                continue
            every = {"daily": 86400, "weekly": 7 * 86400}.get(p["schedule"], p.get("hours", 6) * 3600)
            if now - run["ok_t"] > 2 * every + 3600:
                out.append({"id": f"backup:{p['id']}:old", "x": f"Backup '{p['name']}' hasn't run since "
                            + dt.datetime.fromtimestamp(run['ok_t']).strftime("%Y-%m-%d %H:%M")})
        return out
