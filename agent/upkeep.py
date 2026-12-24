"""Background upkeep jobs (owner picks 2026-12-09, Ideas VI: 7, 8, 14, 17).

Every job runs in a thread started from the monitor loop; `tick()` never waits for one (the loop watchdog, idea 1,
exists because a waited-on job once stalled the loop for hours).

* disk-full alert (7)      - the History page's forecast already says "full in N days"; this raises an alert when a
                              drive will be full within `full_alert_days` (14).
* cache caps (8)            - folders that only hold rebuildable copies are trimmed (oldest first) to a size limit.
                              The logs themselves are kept by log_keeper.py (moved, never deleted).
* dead torrents (14)        - an unfinished torrent with no seeds and no activity for `dead_days` (7) that Sonarr or
                              Radarr is waiting on is removed through Sonarr/Radarr with "blocklist", so they look for
                              another release. Torrents nobody manages are only listed. Off while the data hold is on.
* metadata check (17)       - films and series in Jellyfin without a poster or a description are counted; when the data
                              hold is off, up to 20 a day are asked to refresh their metadata.

GET /v1/upkeep (routes_upkeep.py) shows the last result of each job.
"""
from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import jsonfile
from server_config import CFG

STATE = Path(__file__).with_name("upkeep.json")
_cfg = CFG.get("upkeep") or {}
FULL_ALERT_DAYS = float(_cfg.get("full_alert_days", 14))
DEAD_DAYS = float(_cfg.get("dead_days", 7))
HOME = Path.home()
CACHE_CAPS: dict[str, float] = {   # folder -> limit in GB (rebuildable copies only)
    "/fast/homelab-hot/jellyfin-images": 2.0,
    "/fast/homelab-hot/art": 1.0,
    str(HOME / ".cache/homelab-intro-fp"): 0.5,
    str(HOME / ".cache/pip"): 0.3,
    str(HOME / ".cache/thumbnails"): 0.5,
    str(HOME / ".cache/mesa_shader_cache"): 0.2,
    **{str(k): float(v) for k, v in (_cfg.get("cache_caps") or {}).items()},
}

_state: dict[str, Any] = jsonfile.load(STATE, {}) or {}
_busy: set[str] = set()
_lock = threading.Lock()


def _save() -> None:
    with _lock:
        jsonfile.save(STATE, dict(_state))   # a copy: other jobs add their result meanwhile


def _held() -> bool:
    try:
        import net_hold
        return bool(net_hold.held())
    except Exception:  # noqa: BLE001
        return False


def _spawn(name: str, fn: Any) -> None:  # noqa: ANN401
    if name in _busy:
        return
    _busy.add(name)

    def run() -> None:
        try:
            res = fn()
            _state[name] = {"t": int(time.time()), "ok": True, **(res or {})}
        except Exception as e:  # noqa: BLE001
            _state[name] = {"t": int(time.time()), "ok": False, "error": f"{type(e).__name__}: {e}"[:300]}
            print(f"upkeep {name}: {e}", file=sys.stderr)
        finally:
            _busy.discard(name)
            _save()
    threading.Thread(target=run, name=f"upkeep-{name}", daemon=True).start()


def _due(name: str, every_s: float) -> bool:
    return time.time() - float((_state.get(name) or {}).get("t", 0)) >= every_s


async def tick(n: int) -> None:
    """Called every pass of the monitor loop; starts what is due and returns at once."""
    if n % 6 == 0:       # every 30 s: is the hard disk idle? (idea 9, measuring only)
        IDLE.sample()
    if n >= 12 and _due("machine", 600):   # a changed address or another computer (machine_fit.py)
        import machine_fit
        _spawn("machine", machine_fit.job)
    if n >= 12:                            # 2026-12-19: the printer (camera watch, filament) and new game clips
        import game_clips
        import printer
        if _due("printer", 60) and printer.state()["kind"]:
            _spawn("printer", printer.tick)
        if _due("clips", 300):
            _spawn("clips", lambda: {"new": len(game_clips.job()["new"])})
    import server_care
    if not server_care.SAFE:               # 2026-12-20: uptime, tamper alarm, sunrise, file versions, words in manga...
        import sys as _sys
        if "routes_batch391" in _sys.modules:
            await _sys.modules["routes_batch391"].tick(n)
    if n < 120:          # let the agent settle first (10 min)
        return
    if _due("forecast", 3600):
        _spawn("forecast", job_forecast)
    if _due("caches", 86400):
        _spawn("caches", job_caches)
    if _due("torrents", 86400):
        _spawn("torrents", job_dead_torrents)
    if _due("metadata", 86400):
        _spawn("metadata", job_metadata)
    # 2026-12-19: the care jobs (routes_care.py)
    if server_care.SAFE:
        return
    for name, every in (("databases", 86400), ("copies", 86400), ("links", 86400), ("holes", 7 * 86400), ("manga", 6 * 3600)):
        if _due(name, every) and (name != "holes" or n > 720):
            import container_care
            import manga_care
            import routes_care
            _spawn(name, {"databases": server_care.job_databases, "copies": server_care.job_copies, "links": routes_care.job_links,
                          "holes": container_care.job_holes, "manga": lambda: {"line": (manga_care.start() if manga_care._state()["on"] else manga_care.status())["line"]}}[name])
            break                          # one at a time
    await asyncio.sleep(0)


# ------------------------------------------------------------------ 7: disk-full alert
def job_forecast() -> dict[str, Any]:
    import extras
    rows = extras.metrics.disk_forecast(30)
    import drives
    here = {d["m"] for d in drives.current()}
    soon = [r for r in rows if r["m"] in here and r.get("full_in_days") is not None and r["full_in_days"] <= FULL_ALERT_DAYS]
    return {"soon": [{"m": r["m"], "days": r["full_in_days"], "now": r.get("now"), "per_day": r.get("per_day")} for r in soon]}


# ------------------------------------------------------------------ 8: cache caps
def _files(root: Path) -> list[tuple[float, int, Path]]:
    out = []
    for folder, _dirs, files in os.walk(root):
        for f in files:
            p = Path(folder) / f
            try:
                st = p.lstat()
            except OSError:
                continue
            if p.is_symlink():
                continue
            out.append((st.st_atime if st.st_atime > st.st_mtime else st.st_mtime, st.st_size, p))
    return out


def trim(root: Path, cap_bytes: int) -> dict[str, int]:
    """Delete the least recently used files until the folder is under `cap_bytes`. Returns {before, after, removed}."""
    files = _files(root)
    total = sum(s for _, s, _ in files)
    before, removed = total, 0
    for _, size, p in sorted(files):
        if total <= cap_bytes:
            break
        try:
            p.unlink()
            total -= size
            removed += 1
        except OSError:
            pass
    return {"before": before, "after": total, "removed": removed}


def job_caches() -> dict[str, Any]:
    out = {}
    for folder, gb in CACHE_CAPS.items():
        p = Path(folder)
        if p.is_dir() and gb > 0:
            out[folder] = trim(p, int(gb * 1e9))
    return {"folders": out, "freed": sum(v["before"] - v["after"] for v in out.values())}


# ------------------------------------------------------------------ 14: dead torrents
def dead(rows: list[dict[str, Any]], now: float, days: float = DEAD_DAYS) -> list[dict[str, Any]]:
    """Unfinished torrents with no seeds that have done nothing for `days` and are at least that old."""
    cut = now - days * 86400
    return [t for t in rows if not t.get("done") and int(t.get("num_seeds") or 0) == 0
            and float(t.get("last_activity") or 0) < cut and float(now if t.get("added_on") is None else t["added_on"]) < cut
            and not str(t.get("state") or "").startswith(("paused", "stopped"))]   # stopped: qBittorrent 5's word for paused


def job_dead_torrents() -> dict[str, Any]:
    if _held():
        return {"skipped": "data hold is on"}
    import routes_arr
    import routes_torrents
    rows = routes_torrents.client().torrents()
    found = dead(rows, time.time())
    if not found:
        return {"dead": 0}
    want = {t["hash"].upper(): t for t in found}
    replaced, left = [], []
    for app in ("sonarr", "radarr"):
        try:
            c = routes_arr.client(app)
            recs = (c.http.call("/queue?pageSize=200") or {}).get("records", [])
        except Exception:  # noqa: BLE001 - an app that is off: its torrents stay listed
            continue
        for r in recs:
            h = str(r.get("downloadId") or "").upper()
            if h in want:
                c.http.call(f"/queue/{int(r['id'])}?removeFromClient=true&blocklist=true", None, "DELETE")
                replaced.append({"name": want.pop(h)["name"], "app": app})
    left = [{"name": t["name"], "days": int((time.time() - float(t.get("last_activity") or 0)) // 86400)} for t in want.values()]
    return {"dead": len(found), "replaced": replaced, "unmanaged": left}


# ------------------------------------------------------------------ 17: metadata check
def job_metadata() -> dict[str, Any]:
    import routes_jellyfin
    j = routes_jellyfin.client()
    uid = j._user_id()
    r = j.http.call(f"/Users/{uid}/Items?Recursive=true&IncludeItemTypes=Series,Movie&Fields=Overview,ImageTags&Limit=5000") or {}
    bad = [i for i in r.get("Items") or [] if not (i.get("ImageTags") or {}).get("Primary") or not str(i.get("Overview") or "").strip()]
    fixed = []
    if bad and not _held():
        for i in bad[:20]:
            try:
                j.http.call(f"/Items/{i['Id']}/Refresh?MetadataRefreshMode=FullRefresh&ImageRefreshMode=FullRefresh"
                            "&ReplaceAllMetadata=false&ReplaceAllImages=false", None, "POST")
                fixed.append(i.get("Name"))
            except Exception:  # noqa: BLE001
                pass
    return {"missing": len(bad), "examples": [i.get("Name") for i in bad[:8]], "refreshed": fixed,
            "held": _held()}


# ------------------------------------------------------------------ 9: hard-disk idle measurement
class IdleMeter:
    """How long the USB hard disk goes without any read or write (idea 9). MEASURING ONLY: /home and every service live
    on that disk, and the 2026-12-08 corruption came from its USB link, so the disk is not stopped until the owner has
    seen these numbers and agrees. `would_sleep` counts the idle stretches longer than `sleep_after_min`."""

    def __init__(self, sleep_after_min: float = 30) -> None:
        self.after = sleep_after_min * 60
        self.dev = ""
        self.last_io: tuple[int, int] | None = None
        self.idle_since = time.time()
        st = _state.get("idle") or {}
        self.day = st.get("day", "")
        self.longest = float(st.get("longest_min", 0)) * 60
        self.would_sleep = int(st.get("would_sleep", 0))
        self.counted = False

    def _find(self) -> str:
        import subprocess
        try:
            src = subprocess.run(["findmnt", "-no", "SOURCE", "/home"], capture_output=True, text=True, timeout=5).stdout
            src = src.strip().split("[")[0]
            out = subprocess.run(["lsblk", "-s", "-no", "NAME,TYPE", src], capture_output=True, text=True, timeout=5).stdout
            disks = [ln.split()[0].lstrip("└─├│ ") for ln in out.splitlines() if ln.split()[-1:] == ["disk"]]
            return disks[0] if disks else ""
        except Exception:  # noqa: BLE001
            return ""

    def sample(self, now: float | None = None) -> None:
        t = now or time.time()
        if not self.dev:
            self.dev = self._find() or "-"
        if self.dev == "-":
            return
        try:
            for ln in Path("/proc/diskstats").read_text().splitlines():
                f = ln.split()
                if len(f) > 9 and f[2] == self.dev:
                    io = (int(f[3]), int(f[7]))   # reads, writes completed
                    break
            else:
                return
        except OSError:
            return
        day = time.strftime("%Y-%m-%d", time.localtime(t))
        if day != self.day:
            self.day, self.longest, self.would_sleep = day, 0.0, 0
        if io != self.last_io:
            self.last_io, self.idle_since, self.counted = io, t, False
        idle = t - self.idle_since
        self.longest = max(self.longest, idle)
        if idle >= self.after and not self.counted:
            self.counted = True
            self.would_sleep += 1
        _state["idle"] = {"t": int(t), "dev": self.dev, "day": day, "idle_now_min": round(idle / 60, 1),
                          "longest_min": round(self.longest / 60, 1), "would_sleep": self.would_sleep,
                          "sleep_after_min": self.after / 60, "mode": "measuring only"}


IDLE = IdleMeter(float(_cfg.get("sleep_after_min", 30)))


# ------------------------------------------------------------------ alerts + summary
def alerts() -> list[dict[str, str]]:
    out = []
    for r in (_state.get("forecast") or {}).get("soon") or []:
        out.append({"id": f"full:{r['m']}", "x": f"Drive {r['m']} will be full in about {int(r['days'])} days "
                    f"({r.get('now')}% now, +{r.get('per_day')}%/day)"})
    t = _state.get("torrents") or {}
    if t.get("unmanaged"):
        out.append({"id": "dead-torrents:" + str(len(t["unmanaged"])),
                    "x": f"{len(t['unmanaged'])} torrent(s) have had no seeds for a week: "
                    + ", ".join(x["name"] for x in t["unmanaged"][:3])})
    return out


def summary() -> list[str]:
    """Lines for the weekly report."""
    lines = []
    c = _state.get("caches") or {}
    if c.get("freed"):
        lines.append(f"Caches trimmed: {c['freed'] / 1e9:.1f} GB freed.")
    t = _state.get("torrents") or {}
    if t.get("replaced"):
        lines.append(f"Dead torrents: {len(t['replaced'])} removed and searched again.")
    i = _state.get("idle") or {}
    if i.get("dev"):
        lines.append(f"Hard disk: longest idle stretch today {i.get('longest_min', 0)} min; it would have slept "
                     f"{i.get('would_sleep', 0)} time(s) (measuring only).")
    m = _state.get("metadata") or {}
    if m.get("missing"):
        lines.append(f"Library: {m['missing']} film(s)/series without a poster or description"
                     + (f", {len(m['refreshed'])} refreshed." if m.get("refreshed") else " (refresh waits for the data hold to end)."))
    return lines


def status() -> dict[str, Any]:
    return {"jobs": _state, "running": sorted(_busy), "cache_caps_gb": CACHE_CAPS, "dead_days": DEAD_DAYS,
            "full_alert_days": FULL_ALERT_DAYS}
