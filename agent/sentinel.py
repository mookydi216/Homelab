"""Corrupted-file sentinel: checks cold-storage files against checksums made earlier, to catch bit rot.

A folder you add is first scanned to record each file's size, modification time and SHA-256. Later audits re-read
files (oldest check first, within a time/size budget so the disk is not hammered) and compare:
  * same size and same modification time but a different checksum  -> CORRUPT (silent damage; nobody wrote to the file);
  * different size or time                                          -> changed on purpose: the new checksum becomes the baseline;
  * gone                                                            -> missing.
For every finding `options()` lists what can be done about it: copy back from a mirror or backup copy whose checksum
matches the baseline, restore from a backup plan, or accept the file as it is.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable

CHUNK = 4 * 1024 * 1024


def sha256_file(p: Path, stop: Callable[[], bool] = lambda: False) -> str | None:
    h = hashlib.sha256()
    try:
        with open(p, "rb") as f:
            while chunk := f.read(CHUNK):
                if stop():
                    return None
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def _stamp(p: Path) -> tuple[int, float] | None:
    try:
        st = p.stat()
    except OSError:
        return None
    return st.st_size, st.st_mtime


# Build output / caches: rebuilt or deleted all the time, so they are not "your files" to guard
# (otherwise every app build raised "File missing ... build/tmp/kotlin-classes/..." alerts).
SKIP_DIRS = {"build", "__pycache__", "node_modules", "venv", ".venv", "target", "intermediates", "tmp",
             "cache", ".cache", "obj", "dist-newstyle", "_autosave", "fp-info-cache"}

# 2026-11-22: build outputs under ~/projects are replaced on purpose (APKs, firmware zips, built files).
# They are not owner data; do not raise "File missing" when a build cleans them away. Kept separate from
# SKIP_DIRS so an "apks" or "outputs" folder in Books/Movies is still guarded.
PROJECTS_ROOT = Path.home() / "projects"
GENERATED_DIRS = {"apks", "outputs", "build"}
GENERATED_PAIRS = {("assets", "firmware")}


def _generated_parts(parts: tuple[str, ...]) -> bool:
    """True when these directory parts contain a known generated-output folder."""
    return (any(p in GENERATED_DIRS for p in parts)
            or any(parts[i:i + 2] == pair for pair in GENERATED_PAIRS for i in range(max(0, len(parts) - 1))))


def generated(path: str | Path, is_dir: bool = False) -> bool:
    """True for a build/output path under ~/projects (tests can repoint PROJECTS_ROOT)."""
    try:
        rel = Path(path).relative_to(PROJECTS_ROOT)
    except (ValueError, TypeError):
        return False
    parts = rel.parts if is_dir else rel.parts[:-1]
    return _generated_parts(parts)


def _skip_dir(p: Path) -> bool:
    return (p.name.startswith(".") or p.name in SKIP_DIRS or p.name.endswith("-backups")
            or generated(p, is_dir=True))


def moved_nearby(path: str, size: int, levels: int = 3, fanout: int = 300) -> bool:
    """2026-12-03 (owner screenshot: 122 "missing" notes): a file whose folder was merged or renamed lives on in a nearby folder that the
    audit has not visited yet (so it is not in the tracked table). Look for the same name and size in the old folder's parents and in
    their direct sub-folders (e.g. notes/accounts/me/x.md -> notes/x.md or notes/accounts/me.merged-2026/x.md). Bounded, no tree walk."""
    p = Path(path)
    base = p.parent
    for _ in range(levels):
        base = base.parent
        try:
            if (base / p.name).is_file() and (base / p.name).stat().st_size == size:
                return True
            for i, sub in enumerate(base.iterdir()):
                if i >= fanout:
                    break
                cand = sub / p.name
                if sub.is_dir() and cand != p and cand.is_file() and cand.stat().st_size == size:
                    return True
        except OSError:
            continue
        if str(base) in ("/", str(Path.home())):
            break
    return False


def skipped(path: str | Path, roots: list[Path] | None = None) -> bool:
    """True for a build/cache folder, judged only BELOW its watched root."""
    p = Path(path)
    rel = next((p.relative_to(r) for r in (roots or []) if p.is_relative_to(r)), None)
    parts = rel.parts[:-1] if rel is not None else ()
    # half-written downloads (*.part, *.partial, *.crdownload, *.aria2) are renamed when they finish: never "missing"
    # SQLite's -wal/-shm/-journal files come and go with every connection: they are not owner data either.
    if p.name.endswith((".part", ".partial", ".crdownload", ".aria2", ".tmp",
                        "-wal", "-shm", "-journal")):
        return True
    return (any(part in SKIP_DIRS or part.startswith(".") or part.endswith("-backups") for part in parts)
            or generated(p))


class Sentinel:
    # 2026-11-30 (owner: Home was full of "File missing" for files our own tools had moved or replaced): a callable
    # giving paths that were removed ON PURPOSE (e.g. audiobook chapter files replaced by one joined file).
    intentional: Callable[[], set[str]] | None = None

    def __init__(self, db_path: str | Path, roots: list[str] | None = None) -> None:
        self.db = sqlite3.connect(str(db_path), check_same_thread=False, timeout=30)
        # WAL: the CLI (publish-app etc.) can read while a long scan writes ("database is locked")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS f (path TEXT PRIMARY KEY, size INTEGER, mtime REAL, sha TEXT, first REAL, checked REAL);
            CREATE TABLE IF NOT EXISTS issue (path TEXT PRIMARY KEY, kind TEXT, since REAL, size INTEGER, mtime REAL, sha TEXT, seen TEXT);
            CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);""")
        self.db.commit()
        self.roots = [Path(r) for r in (roots or [])]

    # -- bookkeeping
    def set_roots(self, roots: list[str]) -> None:
        self.roots = [Path(r) for r in roots]

    def _meta(self, k: str, default: str = "") -> str:
        r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return r[0] if r else default

    def _set_meta(self, k: str, v: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, v))
        self.db.commit()

    def status(self) -> dict[str, Any]:
        n, size = self.db.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM f").fetchone()
        oldest = self.db.execute("SELECT MIN(checked) FROM f").fetchone()[0]
        return {"files": n, "bytes": size, "issues": self.db.execute("SELECT COUNT(*) FROM issue").fetchone()[0],
                "last_audit": float(self._meta("last_audit", "0")), "oldest_check": oldest, "roots": [str(r) for r in self.roots]}

    # -- scanning
    def _walk(self):
        """Walk watched roots, following symlinked folders (e.g. cloud -> SafeBox) without looping.

        The owner's file-health roots contain real folders that were later turned into symlinks; a plain
        ``os.walk`` (followlinks=False) then stops at them and flags every previously guarded file as
        "missing" even though it is still there. Track the real path of each ancestor so a symlink back
        to an ancestor is pruned, but a symlink to genuine storage is guarded under its watched path.
        """
        def visit(folder: Path, ancestors: frozenset[Path]):
            try:
                with os.scandir(folder) as entries:
                    children = list(entries)
            except OSError:
                return
            for entry in children:
                if entry.name.startswith("."):
                    continue
                p = Path(entry.path)
                try:
                    is_dir = entry.is_dir(follow_symlinks=True)
                    is_file = entry.is_file(follow_symlinks=True)
                except OSError:
                    continue
                if is_dir and not _skip_dir(p):
                    real = p.resolve()
                    if real not in ancestors:
                        yield from visit(p, ancestors | {real})
                elif is_file:
                    yield p

        for root in self.roots:
            if root.is_dir():
                yield from visit(root, frozenset({root.resolve()}))

    def audit(self, budget_bytes: int = 20 * 1024**3, budget_secs: float = 3600, now: float | None = None) -> dict[str, int]:
        """One pass: add new files, drop forgotten ones, then re-check the least recently checked files within the budget."""
        t0 = time.time()
        now = now or t0
        stats = {"new": 0, "checked": 0, "updated": 0, "corrupt": 0, "missing": 0, "bytes": 0}
        self.reconcile()                       # old warnings that turned out to be moves/on-purpose removals
        known = {r[0] for r in self.db.execute("SELECT path FROM f")}
        seen = set()
        stop = lambda: time.time() - t0 > budget_secs  # noqa: E731
        saved = t0

        def save_now_and_then() -> None:
            """A pass may take an hour: a restart must not lose it all, nor the database stay locked for others."""
            nonlocal saved
            if time.time() - saved > 20:
                self.db.commit()
                saved = time.time()

        for p in self._walk():
            sp = str(p)
            seen.add(sp)
            if sp in known:
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            if stats["bytes"] + st.st_size > budget_bytes or stop():
                continue  # picked up on a later audit
            save_now_and_then()
            sha = sha256_file(p, stop)
            if sha:
                self.db.execute("INSERT INTO f VALUES (?,?,?,?,?,?)", (sp, st.st_size, st.st_mtime, sha, now, now))
                stats["new"] += 1
                stats["bytes"] += st.st_size
        accounted = self._accounted_for(known - seen, seen)
        for sp in known - seen:  # in the manifest but not on disk
            if skipped(sp, self.roots) or sp in accounted:
                # build output tracked before the skip list, a file that moved (same checksum, or same name and size,
                # found elsewhere), or one removed on purpose by our own tools: forget it quietly
                self.db.execute("DELETE FROM f WHERE path=?", (sp,))
                self.db.execute("DELETE FROM issue WHERE path=?", (sp,))
                stats["moved"] = stats.get("moved", 0) + 1
                continue
            if any(Path(sp).is_relative_to(r) for r in self.roots):
                row = self.db.execute("SELECT size, mtime, sha FROM f WHERE path=?", (sp,)).fetchone()
                self.db.execute("INSERT OR REPLACE INTO issue VALUES (?,?,?,?,?,?,?)", (sp, "missing", now, *row, ""))
                stats["missing"] += 1
        self.db.commit()
        rows = self.db.execute("SELECT path, size, mtime, sha FROM f WHERE path IN (SELECT path FROM f ORDER BY checked LIMIT 100000) "
                               "ORDER BY checked").fetchall()
        for sp, size, mtime, sha in rows:
            if stop() or stats["bytes"] >= budget_bytes:
                break
            if sp not in seen:
                continue
            save_now_and_then()
            p = Path(sp)
            try:
                st = p.stat()
            except OSError:
                continue
            cur = sha256_file(p, stop)
            if cur is None:
                continue
            stats["checked"] += 1
            stats["bytes"] += st.st_size
            if cur == sha:
                self.db.execute("UPDATE f SET checked=? WHERE path=?", (now, sp))
                self.db.execute("DELETE FROM issue WHERE path=? AND kind='missing'", (sp,))
            elif st.st_size != size or abs(st.st_mtime - mtime) > 2:
                self.db.execute("UPDATE f SET size=?, mtime=?, sha=?, checked=? WHERE path=?", (st.st_size, st.st_mtime, cur, now, sp))
                self.db.execute("DELETE FROM issue WHERE path=?", (sp,))
                stats["updated"] += 1
            elif _stamp(p) != (st.st_size, st.st_mtime):
                continue   # someone is writing it right now: judge it next time
            else:
                self.db.execute("INSERT OR REPLACE INTO issue VALUES (?,?,?,?,?,?,?)", (sp, "corrupt", now, size, mtime, sha, cur))
                self.db.execute("UPDATE f SET checked=? WHERE path=?", (now, sp))
                stats["corrupt"] += 1
        self.db.commit()
        self._set_meta("last_audit", str(now))
        return stats

    def _accounted_for(self, gone: set[str], present: set[str] | None = None) -> set[str]:
        """Which of these vanished paths are not losses: moved elsewhere (same checksum on an existing tracked file, or
        the same file name and size on disk under the roots) or removed on purpose (`intentional`)."""
        if not gone:
            return set()
        out: set[str] = set()
        try:
            out |= set(gone) & set(self.intentional() if self.intentional else set())
        except Exception:  # noqa: BLE001 - a broken provider never hides real findings; they simply stay
            pass
        rest = [g for g in gone if g not in out]
        if not rest:
            return out
        # a file now in a library ".trash" folder was deleted on purpose with the app's Delete (it can be restored)
        trashed: set[tuple[str, int]] = set()
        for r in self.roots:
            for t in Path(r).glob("**/.trash"):
                for f in t.rglob("*"):
                    try:
                        if f.is_file():
                            trashed.add((f.name, f.stat().st_size))
                    except OSError:
                        continue
        alive: dict[str, str] = {}
        by_name_size: set[tuple[str, int]] = set()
        for path, size, sha in self.db.execute("SELECT path, size, sha FROM f"):
            if path in gone:
                continue
            if present is not None and path not in present and not Path(path).is_file():
                continue
            alive[sha] = path
            by_name_size.add((Path(path).name, int(size)))
        for g in rest:
            row = self.db.execute("SELECT size, sha FROM f WHERE path=?", (g,)).fetchone() or \
                self.db.execute("SELECT size, sha FROM issue WHERE path=?", (g,)).fetchone()
            if not row:
                continue
            if row[1] in alive or (Path(g).name, int(row[0] or 0)) in by_name_size \
                    or (Path(g).name, int(row[0] or 0)) in trashed \
                    or moved_nearby(g, int(row[0] or 0)):
                out.add(g)
        return out

    def reconcile(self) -> int:
        """Drop existing "missing" warnings that turn out to be moves or on-purpose removals."""
        miss = {r[0] for r in self.db.execute("SELECT path FROM issue WHERE kind='missing'")}
        ok = self._accounted_for(miss)
        if ok:
            self.db.executemany("DELETE FROM issue WHERE path=?", [(p,) for p in ok])
            self.db.executemany("DELETE FROM f WHERE path=?", [(p,) for p in ok])
            self.db.commit()
        return len(ok)

    # -- findings
    def issues(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM issue ORDER BY since").fetchall()
        gone = {r[0] for r in rows if skipped(r[0], self.roots)}   # e.g. a finished download's old .part: forget it now
        # A "missing" file that is readable again (a symlink/folder was restored, or a file was moved back)
        # is not damage: drop the warning and its stale baseline so the next audit records the current file.
        back = {r[0] for r in rows if r[1] == "missing" and Path(r[0]).is_file()}
        if gone or back:
            forget = sorted(gone | back)
            self.db.executemany("DELETE FROM issue WHERE path=?", [(g,) for g in forget])
            self.db.executemany("DELETE FROM f WHERE path=?", [(g,) for g in forget])
            self.db.commit()
        return [{"path": p, "kind": k, "since": s, "size": z, "sha": sha, "seen": seen}
                for p, k, s, z, _m, sha, seen in rows if p not in gone and p not in back]

    def options(self, path: str, copies: list[str] | None = None, backups: list[str] | None = None) -> list[dict[str, str]]:
        """What can be done. `copies`: places that might hold a good copy (mirror folders); `backups`: names of backup plans."""
        row = self.db.execute("SELECT sha FROM f WHERE path=?", (path,)).fetchone()
        opts = []
        if row:
            for c in copies or []:
                if Path(c).is_file() and sha256_file(Path(c)) == row[0]:
                    opts.append({"id": "mirror", "x": f"Copy it back from {c} (its checksum matches the original)", "source": c})
        for b in backups or []:
            opts.append({"id": "backup", "x": f"Restore it from the backup plan “{b}” (Backups > Browse > restore), then Verify", "plan": b})
        opts += [{"id": "check", "x": "Check the drive: SMART health, then fsck / chkdsk / btrfs scrub. Repeated damage means the drive or its cable is failing"},
                 {"id": "accept", "x": "Keep this file as it is now (it becomes the new baseline)"},
                 {"id": "forget", "x": "Stop watching this file"}]
        return opts

    def repair_from(self, path: str, source: str) -> None:
        """Replace a damaged file with a copy whose checksum equals the original's. The damaged one is kept as .corrupt."""
        row = self.db.execute("SELECT sha FROM f WHERE path=?", (path,)).fetchone()
        if not row:
            raise ValueError("that file is not watched")
        if sha256_file(Path(source)) != row[0]:
            raise ValueError("that copy does not match the original checksum")
        p = Path(path)
        tmp = p.with_name(p.name + ".tmp")
        try:   # a full disk must not leave the owner with neither file
            shutil.copy2(source, tmp)
            if sha256_file(tmp) != row[0]:
                raise ValueError("the copy did not arrive intact - check the drive")
            if p.exists():
                os.replace(p, p.with_name(p.name + ".corrupt"))
            os.replace(tmp, p)
        finally:
            tmp.unlink(missing_ok=True)
        st = p.stat()
        self.db.execute("UPDATE f SET size=?, mtime=?, checked=? WHERE path=?", (st.st_size, st.st_mtime, time.time(), path))
        self.db.execute("DELETE FROM issue WHERE path=?", (path,))
        self.db.commit()

    def resolve(self, path: str, how: str) -> None:
        if how == "accept":
            p = Path(path)
            sha = sha256_file(p)
            if sha is None:
                raise ValueError("the file cannot be read")
            st = p.stat()
            self.db.execute("UPDATE f SET size=?, mtime=?, sha=?, checked=? WHERE path=?", (st.st_size, st.st_mtime, sha, time.time(), path))
        elif how == "forget":
            self.db.execute("DELETE FROM f WHERE path=?", (path,))
        elif how != "dismiss":
            raise ValueError("unknown choice")
        self.db.execute("DELETE FROM issue WHERE path=?", (path,))
        self.db.commit()

    def clean_missing(self) -> dict[str, int]:
        """Forget only the "missing" warnings (and their baselines); bit-rot warnings stay."""
        paths = [p for (p,) in self.db.execute("SELECT path FROM issue WHERE kind='missing'")]
        self.db.executemany("DELETE FROM issue WHERE path=?", [(p,) for p in paths])
        self.db.executemany("DELETE FROM f WHERE path=?", [(p,) for p in paths if not Path(p).is_file()])
        self.db.commit()
        return {"warnings": len(paths), "forgotten": len(paths)}

    def clean_all(self) -> dict[str, int]:
        """Forget stale warnings in one tap (owner, 2026-11-26): drop every issue, and drop the baseline of
        files that are gone so a moved/deleted file is not re-flagged as "missing" on every later audit.
        Files still on disk keep their baseline — the next audit refreshes it normally. Returns what was removed."""
        warnings = self.db.execute("SELECT COUNT(*) FROM issue").fetchone()[0]
        gone = [p for (p,) in self.db.execute("SELECT path FROM f") if not Path(p).is_file()]
        self.db.execute("DELETE FROM issue")
        if gone:
            self.db.executemany("DELETE FROM f WHERE path=?", [(p,) for p in gone])
        self.db.commit()
        return {"warnings": int(warnings), "forgotten": len(gone)}

    def alerts(self) -> list[dict[str, Any]]:
        out = []
        issues = self.issues()
        missing = [i for i in issues if i["kind"] == "missing"]
        if len(missing) > 5:
            # 2026-11-30: one summary card instead of a screen full of per-file cards
            out.append({"id": "rot:missing-summary",
                        "x": summary_text(missing),
                        "actions": [{"label": "They were deleted on purpose — forget them", "method": "POST",
                                     "path": "/v1/sentinel/clean", "body": {"only": "missing"}}]})
            issues = [i for i in issues if i["kind"] != "missing"]
        for i in issues:
            alert = {"id": f"rot:{i['path'][-60:]}",
                     "x": ("Possible bit rot: " if i["kind"] == "corrupt" else "File missing: ") + i["path"]
                          + " - open Server > File health for options"}
            if i["kind"] == "missing":
                # One tap on the phone: forget this deleted-on-purpose build output (existing manager route).
                alert["actions"] = [{"label": "Deleted on purpose — forget it", "method": "POST",
                                     "path": "/v1/sentinel/resolve", "body": {"path": i["path"], "how": "forget"}}]
            out.append(alert)
        return out[:10]


# --------------------------------------------------------------------------- status helpers

def kind_label(kind: str) -> str:
    """A friendly label for a sentinel issue kind."""
    return {"corrupt": "Possible bit rot", "missing": "File missing"}.get(str(kind), str(kind or "unknown"))


def issue_line(issue: dict[str, Any]) -> str:
    """One issue as a plain line for a status list, with its friendly kind."""
    name = str(issue.get("path") or "?").replace("\\", "/").rsplit("/", 1)[-1]
    return f"{kind_label(issue.get('kind'))}: {name}"


def _size(n: int) -> str:
    for u, d in (("GB", 2**30), ("MB", 2**20), ("KB", 2**10)):
        if n >= d:
            return f"{n / d:.1f} {u}"
    return f"{int(n)} B"


def describe(issue: dict[str, Any], now: float | None = None) -> dict[str, str]:
    """2026-12-02 (owner: "more detail ... and all the files"): one issue in words - name, folder, what is wrong, since when, how big."""
    now = time.time() if now is None else now
    p = Path(str(issue.get("path") or ""))
    since = float(issue.get("since") or 0)
    ago = max(0, int((now - since) / 86400)) if since else 0
    when = (time.strftime("%d %b %Y %H:%M", time.localtime(since)) + (f" ({ago} d ago)" if ago else " (today)")) if since else "unknown"
    what = ("Missing: the file is gone or unreadable (it was here when last checked)" if issue.get("kind") == "missing"
            else "Possible bit rot: the contents changed without the file being edited")
    size = int(issue.get("size") or 0)
    return {"name": p.name or str(p), "folder": str(p.parent), "detail": f"{what} · since {when}" + (f" · was {_size(size)}" if size else "")}


def summary_text(missing: list[dict[str, Any]], now: float | None = None) -> str:
    """The long alert sentence: counts, top folders with sizes, the oldest/newest, and a few example names."""
    now = time.time() if now is None else now
    folders: dict[str, list[int]] = {}
    for i in missing:
        parts = Path(i["path"]).parts
        key = "/".join(parts[3:6]) if len(parts) > 5 else str(Path(i["path"]).parent)
        f = folders.setdefault(key, [0, 0])
        f[0] += 1
        f[1] += int(i.get("size") or 0)
    top = "; ".join(f"{k}: {n} files, {_size(z)}" for k, (n, z) in sorted(folders.items(), key=lambda kv: -kv[1][0])[:4])
    since = sorted(float(i.get("since") or 0) for i in missing if i.get("since"))
    span = (f" Missing since {time.strftime('%d %b', time.localtime(since[0]))}" +
            (f" to {time.strftime('%d %b', time.localtime(since[-1]))}" if since[-1] - since[0] > 86400 else "") + ".") if since else ""
    names = ", ".join(Path(i["path"]).name for i in missing[:3])
    total = sum(int(i.get("size") or 0) for i in missing)
    return (f"{len(missing)} files are missing ({_size(total)} when last seen). Where: {top}.{span} "
            f"Examples: {names}. Tap View to see every file, or forget them if you deleted them on purpose.")


def issues_summary(issues: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts of corruption / missing issues plus a one-liner, for a sentinel card."""
    rows = issues or []
    corrupt = sum(1 for i in rows if i.get("kind") == "corrupt")
    missing = sum(1 for i in rows if i.get("kind") == "missing")
    return {"total": len(rows), "corrupt": corrupt, "missing": missing,
            "text": "no issues" if not rows else f"{corrupt} bit rot, {missing} missing"}


def audit_line(stats: dict[str, int] | None) -> str:
    """One-line result of an audit pass for a notification: checked, new and problems."""
    s = stats or {}
    bits = [f"{s.get('checked', 0)} checked", f"{s.get('new', 0)} new"]
    problem = int(s.get("corrupt", 0)) + int(s.get("missing", 0))
    if problem:
        bits.append(f"{problem} problem{'s' if problem != 1 else ''}")
    return " · ".join(bits)


def status_line(status: dict[str, Any], issues: list[dict[str, Any]] | None = None, now: float | None = None) -> str:
    """One-line sentinel status for a watch glance: files guarded, issues and check age."""
    s = status or {}
    summ = issues_summary(issues or [])
    age = ""
    last = float(s.get("last_audit") or 0)
    if last and now is not None:
        days = max(0, int((now - last) / 86400))
        age = f", audited {days} day{'s' if days != 1 else ''} ago" if days else ", audited today"
    return f"Sentinel: {s.get('files', 0)} files guarded, {summ['text']}{age}"
