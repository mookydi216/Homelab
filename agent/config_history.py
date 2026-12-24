"""I4: a time machine for config files. A git repo OUTSIDE the project (default ~/homelab-config-history) holds a copy of
each watched config; `snapshot()` commits only when something changed. Secrets (token/password/key/secret lines) are
replaced by [hidden] in the copies, so the history can be browsed and shown without leaking them. `restore_text()` returns an old
version for the owner to apply - it never overwrites a live file by itself. Tests: test_config_history.py.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

_SECRET = r"[\w.-]*(?:token|password|passwd|secret|api[_-]?key|private[_-]?key|account[_-]?key)[\w.-]*[\"']?\s*[=:]\s*"
_SECRET_LINE = re.compile(rf"(?im)^(\s*[\"']?{_SECRET}).+$")
_SECRET_INLINE = re.compile(rf"(?i)([{{,]\s*[\"']?{_SECRET})(\"[^\"\n]*\"|'[^'\n]*'|[^\s,}}]+)")   # env = { AWS_SECRET_ACCESS_KEY = "..." }


def hide_secrets(text: str) -> str:
    return _SECRET_INLINE.sub(r"\1[hidden]", _SECRET_LINE.sub(r"\1[hidden]", text))


def _git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), "-c", "user.name=homelab", "-c", "user.email=homelab@localhost", *args],
                       capture_output=True, text=True, check=False)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300])
    return r.stdout


def init(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    repo.chmod(0o700)
    if not (repo / ".git").exists():
        _git(repo, "init", "-q")


def _name(p: Path) -> str:
    return re.sub(r"[^\w.-]+", "_", str(p).strip("/"))


def snapshot(repo: Path, paths: list[Path], message: str = "") -> list[str]:
    """Copy each existing file (secrets hidden) into the repo and commit if anything changed. Returns the names that changed."""
    init(repo)
    for p in paths:
        if p.is_file() and p.stat().st_size < 2_000_000:
            (repo / _name(p)).write_text(hide_secrets(p.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
    changed = [ln[3:] for ln in _git(repo, "status", "--porcelain").splitlines() if ln.strip()]
    if changed:
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", message or "config snapshot: " + ", ".join(changed[:5]))
    return changed


def history(repo: Path, path: Path, limit: int = 30) -> list[dict[str, str]]:
    out = _git(repo, "log", f"-{int(limit)}", "--format=%h|%ct|%s", "--", _name(path)).splitlines()
    return [{"rev": a, "time": b, "message": c} for a, b, c in (ln.split("|", 2) for ln in out if ln.count("|") >= 2)]


def restore_text(repo: Path, path: Path, rev: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{4,40}", rev):
        raise ValueError("bad revision")
    return _git(repo, "show", f"{rev}:{_name(path)}")


def diff_text(repo: Path, path: Path, rev: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{4,40}", rev):
        raise ValueError("bad revision")
    return _git(repo, "diff", rev, "--", _name(path))
