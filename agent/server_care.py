"""Looking after the server itself (2026-12-19, owner's picks): how long it takes to start and what is slow, safe mode after
failed starts, regular damage checks of its databases, clean-up of old `.before-` copies."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
STARTS = HERE / "start-times.json"        # the last 60 starts
TRIES = HERE / "start-tries.json"         # starts in a row that never got as far as serving for a while
SAFE_AFTER = 3
HEALTHY_S = 120
KEEP_DAYS = 30
# what safe mode keeps: pairing, status, alerts, files, settings, updates, terminal, containers - enough to look and repair
SAFE_ROUTES = ("routes_manager", "routes_cloud", "routes_storage", "routes_ssh", "routes_terminal", "routes_app_updates", "routes_status",
               "routes_web_ui", "routes_push", "routes_backups", "routes_alerts", "routes_panels", "routes_logs", "routes_files", "routes_vault",
               "routes_services", "routes_care")
SAFE = False
WHY = ""
_steps: list[tuple[str, float]] = []


def _load(p: Path, default: Any) -> Any:  # noqa: ANN401
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return default


def _write(p: Path, data: Any) -> None:  # noqa: ANN401
    t = p.with_name(p.name + ".tmp")
    t.write_text(json.dumps(data))
    os.replace(t, p)


# ------------------------------------------------------------------ safe mode
def starting(force: str = "") -> bool:
    """Called first when the server starts. After SAFE_AFTER starts in a row that did not survive, only the basics load."""
    global SAFE, WHY
    st = _load(TRIES, {})
    n = int(st.get("tries", 0)) + 1
    with contextlib.suppress(OSError):
        _write(TRIES, {**st, "tries": n, "at": time.time()})
    if st.get("ask") or force or n > SAFE_AFTER:
        SAFE, WHY = True, "you asked for it" if st.get("ask") or force else f"the last {n - 1} starts failed" + (f" at {st['step']}" if st.get("step") else "")
        print(f"SAFE MODE: {WHY}. Only the basics are loaded.", flush=True)
    return SAFE


def survived() -> None:
    """The server has been serving for a while: the next start is a normal one."""
    with contextlib.suppress(OSError):
        _write(TRIES, {"tries": 0, "at": time.time()})


def ask_safe(on: bool) -> None:
    _write(TRIES, {**_load(TRIES, {}), "ask": on, "tries": 0})


def routes(names: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(n for n in names if n in SAFE_ROUTES) if SAFE else names


@contextlib.contextmanager
def step(name: str) -> Any:  # noqa: ANN401
    """Times one part of the start, and remembers it by name if the server dies in it."""
    t = time.perf_counter()
    try:
        yield
    except Exception:
        with contextlib.suppress(OSError):
            _write(TRIES, {**_load(TRIES, {}), "step": name})
        raise
    _steps.append((name, time.perf_counter() - t))


# ------------------------------------------------------------------ how long a start takes
def ready() -> dict[str, Any]:
    """The server answers now: write down how long it took since the process began."""
    import psutil
    took = time.time() - psutil.Process().create_time()
    row = {"t": int(time.time()), "s": round(took, 1), "slow": [[n, round(s, 2)] for n, s in sorted(_steps, key=lambda x: -x[1])[:6] if s >= .05], "safe": SAFE}
    with contextlib.suppress(OSError):
        _write(STARTS, (_load(STARTS, []) + [row])[-60:])
    print(f"ready after {took:.1f} s; slowest: " + ", ".join(f"{n} {s:.1f} s" for n, s in row["slow"][:3]), flush=True)
    return row


def starts() -> dict[str, Any]:
    rows = _load(STARTS, [])
    when = lambda t: time.strftime("%d %b %H:%M", time.localtime(t))  # noqa: E731
    last = rows[-1] if rows else {"s": 0, "slow": [], "t": 0}
    usual = sorted(r["s"] for r in rows)[len(rows) // 2] if rows else 0
    return {"last": f"{last['s']} s", "usual": f"{usual} s", "count": len(rows), "seconds": [r["s"] for r in rows], "mode": f"Safe mode: {WHY}" if SAFE else "Normal",
            "slow": [{"name": n.removeprefix("routes_").replace("_", " "), "s": s} for n, s in last["slow"]],
            "rows": [{"when": when(r["t"]), "s": r["s"], "what": ", ".join(f"{n} {s} s" for n, s in r["slow"][:3])} for r in rows[::-1][:15]]}


# ------------------------------------------------------------------ database damage checks
def databases() -> list[Path]:
    out = []
    for p in sorted([*HERE.glob("*.db"), *HERE.glob("*/*.db")]):
        with contextlib.suppress(OSError):
            with open(p, "rb") as f:
                if f.read(16) == b"SQLite format 3\x00":
                    out.append(p)
    return out


def check_db(p: Path, full: bool = False) -> str:
    """"" = whole, else what is wrong. Opened read-only; a busy database is simply looked at next time."""
    try:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=10)
        try:
            rows = [str(r[0]) for r in con.execute("PRAGMA integrity_check(5)" if full else "PRAGMA quick_check(5)")]
        finally:
            con.close()
        return "" if rows == ["ok"] else "; ".join(rows)[:200]
    except sqlite3.OperationalError as e:
        return "" if "locked" in str(e) or "busy" in str(e) else str(e)[:200]
    except sqlite3.DatabaseError as e:
        return str(e)[:200]


def job_databases() -> dict[str, Any]:
    full = time.localtime().tm_wday == 6           # the slower, complete look once a week
    rows = [{"name": p.relative_to(HERE).as_posix(), "mb": round(p.stat().st_size / 1e6, 1), "bad": check_db(p, full)} for p in databases()]
    return {"rows": [{**r, "state": r["bad"] or "fine"} for r in rows], "bad": [r["name"] for r in rows if r["bad"]], "full": full}


# ------------------------------------------------------------------ old safety copies
def old_copies(folder: Path = HERE, now: float | None = None, days: float = KEEP_DAYS) -> list[Path]:
    """`x.py.before-<change>` older than `days`, but never the newest copy of a file."""
    now = now or time.time()
    per: dict[str, list[Path]] = {}
    for p in folder.glob("*.before-*"):
        if p.is_file() and not p.is_symlink():
            per.setdefault(p.name.split(".before-")[0], []).append(p)
    out = []
    for group in per.values():
        group.sort(key=lambda p: p.stat().st_ctime, reverse=True)      # ctime: cp -p keeps the old file's date
        out += [p for p in group[1:] if now - p.stat().st_ctime > days * 86400]
    return sorted(out)


def job_copies() -> dict[str, Any]:
    gone, freed = 0, 0
    for p in old_copies():
        with contextlib.suppress(OSError):
            freed += p.stat().st_size
            p.unlink()
            gone += 1
    left = len(list(HERE.glob("*.before-*")))
    return {"removed": gone, "freed_bytes": freed, "left": left}


# ------------------------------------------------------------------ passwords and keys in code (also used by the git hook)
KEY_RULES = (
    ("a private key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
    ("an AWS key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("a GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})\b")),
    ("an API key", re.compile(r"\b(?:sk-(?:ant-|proj-)?[A-Za-z0-9_-]{24,}|AIza[0-9A-Za-z_-]{35}|xox[abprs]-[A-Za-z0-9-]{12,}|glpat-[A-Za-z0-9_-]{20})\b")),
    ("a Telegram bot token", re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_-]{32,}\b")),
    ("a login token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("a password or key", re.compile(r"""(?i)\b[a-z_.-]{0,30}(?:password|passwd|secret|token|api[_-]?key|private[_-]?key)["']?\s*[:=]\s*["']([^"'\s]{8,})["']""")),
)
KEY_FILES = re.compile(r"(?i)(?:^|/)(?:\.env(?:\.(?!example|sample)[^/]*)?|credentials\.(?:txt|json)|id_(?:rsa|ed25519)|[^/]*-token\.txt|[^/]+\.(?:keystore|jks|p12|pfx|pem))$")
FAKE = re.compile(r"(?i)example|changeme|placeholder|your[_-]|xxx|\*\*\*|<[a-z ]+>|\$\{|\{[a-z_]+\}|test|dummy|fake|hidden|redacted|^(.)\1+$")


def find_keys(name: str, text: str) -> list[str]:
    """["line 12: a GitHub token"] - never the secret itself."""
    out = ["the file itself is a key or password file"] if KEY_FILES.search(name) else []
    for n, ln in enumerate(text.splitlines(), 1):
        if "keys-ok" in ln or len(ln) > 5000:
            continue
        for what, rule in KEY_RULES:
            m = rule.search(ln)
            if not m:
                continue
            v = m[1] if m.groups() else ""
            # a plain word or a name in the code ("password = 'new-password'") is not a secret: those mix kinds of characters
            if v and (FAKE.search(v) or not (re.search(r"\d", v) and re.search(r"[A-Za-z]", v))):
                continue
            out.append(f"line {n}: looks like {what}")
            break
    return out


def hook(repo: str = ".") -> int:
    """The git pre-commit check: looks only at what is about to be committed."""
    import subprocess
    git = lambda *a: subprocess.run(["git", "-C", repo, *a], capture_output=True).stdout  # noqa: E731
    bad = 0
    for f in git("diff", "--cached", "--name-only", "--diff-filter=ACM", "-z").decode(errors="replace").split("\0"):
        if not f:
            continue
        body = git("show", f":{f}")
        added = {int(m[1]) + i for m in re.finditer(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", git("diff", "--cached", "-U0", "--", f).decode(errors="replace"), re.M) for i in range(int(m[2] or 1))}
        for x in find_keys(f, "" if b"\0" in body[:8000] else body.decode(errors="replace")):
            ln = re.match(r"line (\d+)", x)
            if ln and int(ln[1]) not in added:
                continue
            bad += 1
            print(f"  {f}: {x}", file=sys.stderr)
    if bad:
        print(f"\nNot committed: {bad} possible password(s) or key(s) above.\nTake them out, or add the comment  keys-ok  to a line that is safe.", file=sys.stderr)
    return 1 if bad else 0


def alerts() -> list[dict[str, str]]:
    import upkeep
    out = []
    if SAFE:
        out.append({"id": "safe-mode", "x": f"The server runs in safe mode: {WHY}. Only the basics work. Server > Server care."})
    for n in (upkeep._state.get("databases") or {}).get("bad") or []:
        out.append({"id": f"db:{n}", "x": f"The database {n} is damaged. Server > Server care shows what is wrong."})
    return out


if __name__ == "__main__" and sys.argv[1:2] == ["hook"]:
    sys.exit(hook(sys.argv[2] if len(sys.argv) > 2 else "."))
