"""Backup restore simulator: proves the latest backup can really be restored, before you need it.

For each backup plan (restic): check the repository's structure plus a random slice of its data, restore a sample of
files from the newest snapshot into a throw-away folder, compare them with what restic says they should be, and (when
Docker is there) start a small isolated container with that folder mounted read-only and list it, which proves a
fresh instance can come up from the restored data. Nothing leaves the temporary folder, and it is deleted afterwards.

Every restored file is also compared byte for byte (SHA-256) with its source on this server when that source has not
changed since the snapshot (files changed or deleted since are counted, not failed). A backup on a removable drive that
is not plugged in is a warning ("skipped"), not a failure.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

import jsonfile
from backup import Restic

SAMPLE_FILES = 40
SAMPLE_BYTES = 200 * 1024 * 1024


def pick_sample(nodes: list[dict[str, Any]], files: int = SAMPLE_FILES, budget: int = SAMPLE_BYTES, rng: random.Random | None = None) -> list[dict[str, Any]]:
    """Random files from `restic ls --json` nodes, newest-biased little, within a count and a total size."""
    rng = rng or random.Random()
    cand = [n for n in nodes if n.get("type") == "file" and n.get("path")]
    rng.shuffle(cand)
    out, total = [], 0
    for n in cand:
        size = int(n.get("size") or 0)
        if total + size > budget:
            continue
        out.append(n)
        total += size
        if len(out) >= files:
            break
    return out


def simulate(restic: Any, docker: str | None, rng: random.Random | None = None,  # noqa: ANN401
             run: Callable[..., subprocess.CompletedProcess] | None = None) -> dict[str, Any]:
    """`restic` is a backup.Restic. Returns {"ok", "steps": [{"step", "ok", "x"}], "secs", "files", "bytes"}."""
    t0 = time.time()
    steps: list[dict[str, Any]] = []
    res: dict[str, Any] = {"t": int(t0), "ok": False, "steps": steps, "files": 0, "bytes": 0}

    def step(name: str, ok: bool, text: str) -> bool:
        steps.append({"step": name, "ok": ok, "x": text[:300]})
        return ok

    try:
        plan = getattr(restic, "plan", {}).get("id")   # several plans may share one repository
        r = restic.run("snapshots", "--json", "--latest", "1", *(("--tag", f"plan:{plan}") if plan else ()), timeout=300)
        snaps = json.loads(r.stdout or "[]") if r.returncode == 0 else []
        if not step("snapshot", bool(snaps), "newest snapshot found" if snaps else restic._err(r) if r.returncode else "the repository has no snapshots"):
            return _done(res, t0)
        newest = max(snaps, key=lambda s: _ts(s.get("time", "")))   # "--latest 1" gives one per set of folders
        snap = newest.get("short_id") or newest["id"][:8]
        snap_t = _ts(newest.get("time", ""))
        age_h = (time.time() - snap_t) / 3600
        step("age", age_h < 24 * 8, f"snapshot {snap} is {age_h:.0f} h old")
        r = restic.run("check", "--read-data-subset=5%", timeout=3600)
        if not step("integrity", r.returncode == 0, "repository structure and a 5 % slice of data verified" if r.returncode == 0 else restic._err(r)):
            return _done(res, t0)
        r = restic.run("ls", snap, "--json", "--recursive", timeout=900)
        nodes = [json.loads(ln) for ln in r.stdout.splitlines() if ln.startswith("{")] if r.returncode == 0 else []
        sample = pick_sample(nodes, rng=rng)
        if not step("sample", bool(sample), f"{len(sample)} files picked" if sample else "no files in the snapshot to test"):
            return _done(res, t0)
        with tempfile.TemporaryDirectory(prefix="homelab-sim-") as tmp:
            args = ["restore", snap, "--target", tmp]
            for n in sample:
                args += ["--include", Restic.include_pattern(n["path"])]
            r = restic.run(*args, timeout=3600)
            if not step("restore", r.returncode == 0, "sample restored" if r.returncode == 0 else restic._err(r)):
                return _done(res, t0)
            bad, size = [], 0
            for n in sample:
                p = Path(tmp, *[x for x in n["path"].split("/") if x])
                try:
                    got = p.stat().st_size
                except OSError:
                    bad.append(n["path"])
                    continue
                size += got
                if got != int(n.get("size") or 0):
                    bad.append(n["path"])
            res.update(files=len(sample) - len(bad), bytes=size)
            step("compare", not bad, f"all {len(sample)} files match their recorded size" if not bad else f"{len(bad)} file(s) differ or are missing, e.g. {bad[0]}")
            same, changed, differ = 0, 0, []
            for n in sample:
                src = Path(n["path"])
                got = Path(tmp, *[x for x in n["path"].split("/") if x])
                try:
                    st = src.stat()
                except OSError:
                    changed += 1  # deleted since the backup
                    continue
                if st.st_mtime > snap_t + 1 or st.st_size != int(n.get("size") or 0):
                    changed += 1
                    continue
                try:
                    if sha256(src) == sha256(got):
                        same += 1
                    else:
                        differ.append(n["path"])
                except OSError:
                    differ.append(n["path"])
            res.update(checksum_same=same, changed_since=changed)
            step("checksum", not differ, f"{same} file(s) identical to the originals (SHA-256)" + (f", {changed} changed since the backup" if changed else "")
                 if not differ else f"{len(differ)} restored file(s) differ from the unchanged original, e.g. {differ[0]}")
            if docker:
                runner = run or (lambda *a, **k: subprocess.run(a, capture_output=True, text=True, timeout=k.get("timeout", 120), check=False))
                try:
                    os.chmod(tmp, 0o755)
                    c = runner(docker, "run", "--rm", "--network", "none", "--memory", "128m", "--cpus", "0.5", "--pids-limit", "64", "--read-only",
                               "-v", f"{tmp}:/data:ro", "busybox:stable", "sh", "-c", "find /data -type f | wc -l", timeout=180)
                    n = (c.stdout or "").strip()
                    step("container", c.returncode == 0 and n.isdigit() and int(n) > 0,
                         f"a fresh container started and sees {n} restored files" if c.returncode == 0 else (c.stderr or "container failed").strip()[-200:])
                except (OSError, subprocess.TimeoutExpired) as e:
                    step("container", False, f"container test failed: {e}")
            else:
                step("container", True, "skipped (Docker is not installed)")
    except Exception as e:  # noqa: BLE001 - the report must say what broke
        step("error", False, str(e))
    return _done(res, t0)


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def drive_missing(repo: str) -> str:
    """For a backup on a removable drive (/run/media, /media, /mnt): why it can't be reached now, else ""."""
    if not repo.startswith(("/run/media/", "/media/", "/mnt/")):
        return ""
    if Path(repo).is_dir():
        return ""
    parts = Path(repo).parts
    drive = "/".join(parts[:5]) if repo.startswith("/run/media/") else "/".join(parts[:3])
    return f"the drive {Path(drive).name} is not plugged in" if not os.path.ismount(drive) else "the backup folder is not on the drive"


def skipped(why: str) -> dict[str, Any]:
    return {"t": int(time.time()), "ok": None, "skipped": True, "warning": why, "steps": [], "summary": f"not run: {why}"}


def summary(res: dict[str, Any]) -> str:
    if res.get("skipped"):
        return f"not run: {res.get('warning', '')}"
    if res.get("ok"):
        same = f", {res['checksum_same']} identical to the originals" if "checksum_same" in res else ""
        return f"passed: {res.get('files', 0)} files restored{same}"
    bad = next((s for s in res.get("steps", []) if not s["ok"]), {"step": "?", "x": ""})
    return f"FAILED at {bad['step']}: {bad['x']}"


def _done(res: dict[str, Any], t0: float) -> dict[str, Any]:
    res["secs"] = int(time.time() - t0)
    res["ok"] = bool(res["steps"]) and all(s["ok"] for s in res["steps"])
    res["summary"] = summary(res)
    return res


def _ts(s: str) -> float:
    try:
        from datetime import datetime
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return time.time()


class Log:
    """Last result per plan, and when the next test is due."""

    def __init__(self, path: str | os.PathLike[str], every_days: float = 7) -> None:
        self.path, self.every = Path(path), every_days * 86400
        self.data: dict[str, dict[str, Any]] = jsonfile.load(self.path, {})

    def record(self, plan: str, result: dict[str, Any]) -> None:
        self.data[plan] = result
        jsonfile.save(self.path, self.data, indent=1, private=False)

    def due(self, plans: list[str], now: float | None = None) -> list[str]:
        now = now or time.time()
        wait = lambda r: 20 * 3600 if r.get("skipped") else self.every  # noqa: E731 - a missing drive is tried again the next day
        return [p for p in plans if now - self.data.get(p, {}).get("t", 0) > wait(self.data.get(p, {}))]

    def alerts(self, now: float | None = None) -> list[dict[str, str]]:
        now = now or time.time()
        out = []
        for plan, r in self.data.items():
            name = r.get("name") or plan
            if r.get("skipped"):
                out.append({"id": f"sim:{plan}:skipped", "level": "warning", "x": f"Restore test of backup “{name}” could not run: {r.get('warning', '')}"})
            elif not r.get("ok"):
                bad = next((s for s in r.get("steps", []) if not s["ok"]), {"step": "?", "x": ""})
                out.append({"id": f"sim:{plan}", "x": f"Restore test of backup “{name}” FAILED at {bad['step']}: {bad['x']}"})
            elif now - r.get("t", 0) < 86400:  # a pass is news for a day
                out.append({"id": f"sim:{plan}:ok:{r.get('t', 0)}", "level": "info", "x": f"Restore test of backup “{name}” passed: {summary(r)[8:]}"})
        return out


# --------------------------------------------------------------------------- status helpers
def sim_word(result: dict[str, Any]) -> str:
    """A plain word for a restore-test result: passed / failed / not run."""
    r = result or {}
    if r.get("skipped"):
        return "not run"
    return "passed" if r.get("ok") else "failed"


def sim_line(result: dict[str, Any]) -> str:
    """One line for a restore test: plan name, result word and its summary."""
    r = result or {}
    name = str(r.get("name") or r.get("plan") or "backup")
    return f"{name} - {sim_word(r)} - {summary(r)}"


def sim_summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for restore tests: passed / failed / skipped counts."""
    rows = results or []
    passed = sum(1 for r in rows if sim_word(r) == "passed")
    failed = sum(1 for r in rows if sim_word(r) == "failed")
    skipped = sum(1 for r in rows if sim_word(r) == "not run")
    return {"total": len(rows), "passed": passed, "failed": failed, "skipped": skipped,
            "text": f"{passed} passed, {failed} failed, {skipped} skipped" if rows else "no restore tests"}


def step_line(step: dict[str, Any]) -> str:
    """One line for a restore-test step: marker, step name and detail."""
    s = step or {}
    return f"{'[ok]' if s.get('ok') else '[X]'} {s.get('step', '?')}" + (f" - {str(s.get('x') or '')[:60]}" if s.get("x") else "")


def result_age(result: dict[str, Any], now: float | None = None) -> str:
    """How long ago a restore test ran, in plain words."""
    t = float((result or {}).get("t") or 0)
    if not t:
        return "never"
    now = time.time() if now is None else now
    days = max(0, int((now - t) / 86400))
    return "today" if days == 0 else f"{days} day{'s' if days != 1 else ''} ago"
