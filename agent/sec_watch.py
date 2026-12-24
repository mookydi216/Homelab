"""Activity log, bad-token throttle and new-pairing alerts (owner picks 2026-12-09, Ideas VI 19 + 20).

* Activity log (20): every request that CHANGES something (POST/PUT/PATCH/DELETE) from any device is written to
  audit/YYYY-MM.jsonl as {t, m, p, dev, who, ip, s}, each line carrying the SHA-256 of the line before it, so a
  deleted or edited line breaks the chain (`verify()`). Progress pings and other chatter are left out. The assistant's
  own audit (/v1/assistant/audit) stays as it is; this one covers people and devices.
* Bad-token throttle (19): wrong-password blocking already exists per device (security.py, I4). A plain request with a
  wrong bearer token had no limit: an address with 20 wrong tokens in 10 minutes is refused for 30 minutes.
* Pairing alerts (19): a device enrolled in the last 24 h shows as an alert ("New device paired: ...").
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

DIR = Path(__file__).with_name("audit")
QUIET = ("/progress", "/heartbeat", "/contact", "/presence", "/push/", "/played", "/v1/sync", "/v1/hub",
         "/v1/clipboard/peek", "/v1/location", "/v1/watch/", "/v1/find/ping")
_lock = threading.Lock()
_last_hash = ""


def _file(t: float) -> Path:
    return DIR / (time.strftime("%Y-%m", time.localtime(t)) + ".jsonl")


def _tail_hash() -> str:
    """The hash of the newest line on disk (continues the chain across restarts and months)."""
    files = sorted(DIR.glob("*.jsonl"))
    for f in reversed(files):
        try:
            with f.open("rb") as fh:
                fh.seek(0, 2)
                size = fh.tell()
                fh.seek(max(0, size - 4096))
                lines = fh.read().splitlines()
            if lines:
                return hashlib.sha256(lines[-1]).hexdigest()
        except OSError:
            continue
    return ""


def quiet(method: str, path: str) -> bool:
    if method in ("GET", "HEAD", "OPTIONS") or path == "/x":   # /x = the envelope; what is inside is logged by itself
        return True
    # what a manager does is always logged: an account or device name in the path may look like chatter
    return not path.startswith("/v1/manager/") and any(q in path for q in QUIET)


def record(method: str, path: str, status: int, device: str = "", who: str = "", ip: str = "",
           now: float | None = None) -> dict[str, Any] | None:
    global _last_hash
    if quiet(method, path):
        return None
    t = now or time.time()
    with _lock:
        if not _last_hash:
            _last_hash = _tail_hash()
        row = {"t": round(t, 1), "m": method, "p": path[:200], "s": int(status), "dev": device[:40], "who": who[:60],
               "ip": ip[:45], "prev": _last_hash[:16]}
        line = json.dumps(row, separators=(",", ":"), ensure_ascii=False).encode()
        DIR.mkdir(exist_ok=True)
        with _file(t).open("ab") as fh:
            fh.write(line + b"\n")
        _last_hash = hashlib.sha256(line).hexdigest()
    return row


def read(days: float = 7, q: str = "", limit: int = 500, now: float | None = None) -> list[dict[str, Any]]:
    cut = (now or time.time()) - days * 86400
    out: list[dict[str, Any]] = []
    for f in sorted(DIR.glob("*.jsonl"), reverse=True)[:3]:
        try:
            lines = f.read_text(errors="replace").splitlines()
        except OSError:
            continue
        for ln in reversed(lines):
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if r.get("t", 0) < cut:
                break
            if q and q.lower() not in (r.get("p", "") + " " + r.get("who", "") + " " + r.get("dev", "")).lower():
                continue
            out.append(r)
            if len(out) >= limit:
                return out
    return out


def verify() -> dict[str, Any]:
    """Walk the whole chain: {ok, lines, broken_at: "file:line" | ""}."""
    prev, n = "", 0
    for f in sorted(DIR.glob("*.jsonl")):
        for i, ln in enumerate(f.read_bytes().splitlines(), 1):
            try:
                r = json.loads(ln)
            except ValueError:
                return {"ok": False, "lines": n, "broken_at": f"{f.name}:{i}"}
            if prev and r.get("prev") != prev[:16]:
                return {"ok": False, "lines": n, "broken_at": f"{f.name}:{i}"}
            prev, n = hashlib.sha256(ln).hexdigest(), n + 1
    return {"ok": True, "lines": n, "broken_at": ""}


# ------------------------------------------------------------------ bad-token throttle
class Throttle:
    def __init__(self, limit: int = 20, window_s: float = 600, block_s: float = 1800) -> None:
        self.limit, self.window, self.block_s = limit, window_s, block_s
        self.fails: dict[str, deque[float]] = {}
        self.blocked_until: dict[str, float] = {}

    def blocked(self, ip: str, now: float | None = None) -> bool:
        return self.blocked_until.get(ip, 0) > (now or time.time())

    def fail(self, ip: str, now: float | None = None) -> bool:
        """Count one wrong token; True when this address is now blocked."""
        t = now or time.time()
        d = self.fails.setdefault(ip, deque())
        d.append(t)
        while d and d[0] < t - self.window:
            d.popleft()
        if len(d) >= self.limit:
            self.blocked_until[ip] = t + self.block_s
            del self.fails[ip]
            print(f"sec-watch: {ip} blocked for {int(self.block_s // 60)} min after {self.limit} wrong tokens", flush=True)
            return True
        return False

    def alerts(self, now: float | None = None) -> list[dict[str, str]]:
        t = now or time.time()
        return [{"id": f"badtoken:{ip}", "x": f"{ip} sent {self.limit} wrong passwords in {int(self.window // 60)} min "
                 f"and is refused until {time.strftime('%H:%M', time.localtime(u))}"}
                for ip, u in list(self.blocked_until.items()) if u > t]


THROTTLE = Throttle()


def pairing_alerts(security: Any, now: float | None = None) -> list[dict[str, str]]:  # noqa: ANN401
    t = now or time.time()
    out = []
    for did, d in list((security.state.get("devices") or {}).items()):
        if t - float(d.get("enrolled") or 0) < 86400:
            out.append({"id": f"paired:{did[:12]}:{int(d.get('enrolled') or 0)}",
                        "x": f"New device paired: {d.get('name') or did[:8]} ({d.get('role', 'user')}) at "
                        f"{time.strftime('%d %b %H:%M', time.localtime(float(d.get('enrolled') or 0)))}. "
                        "If that was not you, remove it in Manager → Devices."})
    return out
