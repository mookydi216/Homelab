"""State and background jobs of the monitoring extras: long-term metrics, the dependency map, S.M.A.R.T. trends, the
bit-rot sentinel and the restore simulator. Imported by server_app (no import back, so there is no cycle); the routes
live in routes_monitor.py."""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import deps as deps_mod
import metrics_store
import restore_sim
import sentinel as sentinel_mod
import smart_forecast
import jsonfile
from server_config import CFG, CONFIG_PATH

D = CONFIG_PATH.parent
SENTINEL_CFG = D / "sentinel.json"

metrics = metrics_store.Metrics(D / "metrics.db", keep_days=int((CFG.get("metrics") or {}).get("keep_days", 35)))


def _power_now() -> float | None:
    """2026-12-06 (P7): real watts (wall plug via Home Assistant when [power] ha_entity is set, else CPU package)."""
    import power_reader
    ent = str((CFG.get("power") or {}).get("ha_entity") or "")
    ha = None
    if ent:
        def ha(e: str) -> Any:  # noqa: ANN401
            from smart import integrations
            from integrations import Http
            cfg = integrations.get("hass") or {}
            return Http(str(cfg.get("url", "")).rstrip("/") + "/api", headers={"Authorization": "Bearer " + str(cfg.get("token", ""))},
                        timeout=4).call("/states/" + e)
    return power_reader.best(power_reader.read(ha, ent))


metrics.power = _power_now
deps_map = deps_mod.Deps(D / "deps.json")
smart_hist = smart_forecast.History(D / "smart-history.json")
sim_log = restore_sim.Log(D / "restore-sim.json", every_days=float((CFG.get("restore_sim") or {}).get("every_days", 7)))


def _load_sentinel_cfg() -> dict[str, Any]:
    cfg = {"roots": [], "hour": 3, "gb_per_run": 20, "max_minutes": 90}
    cfg.update(jsonfile.load(SENTINEL_CFG, {}))
    return cfg


sentinel_cfg = _load_sentinel_cfg()
sentinel = sentinel_mod.Sentinel(D / "sentinel.db", sentinel_cfg["roots"])


def _removed_on_purpose() -> set[str]:
    """Paths our own tools replaced on purpose: chapter files of audiobooks joined into one (audiobooks-joined/*.json
    with consolidated=True). The file-health check never reports these as missing (2026-11-30)."""
    out: set[str] = set()
    for meta in (D / "audiobooks-joined").glob("*.json"):
        try:
            m = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if m.get("consolidated"):
            out.update(str(p) for p in m.get("parts") or [])
    return out


sentinel.intentional = _removed_on_purpose
held_alerts: list[dict[str, Any]] = []  # alerts the dependency map held back, with the cause
running: dict[str, bool] = {}


def save_sentinel_cfg(roots: list[str] | None = None, **kw: Any) -> dict[str, Any]:
    if roots is not None:
        sentinel_cfg["roots"] = [str(Path(r)) for r in roots if r.strip()][:20]
        sentinel.set_roots(sentinel_cfg["roots"])
    for k in ("hour", "gb_per_run", "max_minutes"):
        if k in kw and kw[k] is not None:
            sentinel_cfg[k] = max(0, int(kw[k]))
    jsonfile.save(SENTINEL_CFG, sentinel_cfg)
    return sentinel_cfg


def mirror_copies(path: str, pairs: list[tuple[str, str]]) -> list[str]:
    """Where a mirrored copy of `path` would be (for the repair options)."""
    out = []
    for src, dst in pairs:
        try:
            rel = Path(path).relative_to(src)
        except ValueError:
            continue
        out.append(str(Path(dst) / rel))
    return out


def smart_findings(disks: Any, limit: int) -> list[dict[str, Any]]:  # noqa: ANN401
    names = {d["dev"]: d.get("m", d["dev"]) for d in getattr(disks, "drives", [])}
    return smart_hist.forecast(names, realloc_limit=limit)


def alerts(disks: Any = None, realloc_limit: int = 100) -> list[dict[str, str]]:  # noqa: ANN401
    out = list(sentinel.alerts()) + sim_log.alerts()
    for f in smart_findings(disks, realloc_limit) if disks is not None else []:
        if f["level"] == "high":
            out.append({"id": f"smartf:{f['dev']}:{f['attr']}", "x": "Drive trend: " + f["x"]})
    for a in metrics.anomalies() if metrics_enabled() else []:
        out.append({"id": f"anom:{a['what']}", "x": f"{a['what']} has been unusually high for the last hour ({a['now']} vs usually {a['usual']})"})
    return out


def metrics_enabled() -> bool:
    return bool((CFG.get("metrics") or {}).get("enabled", True))


def filter_alerts(alerts_: list[dict[str, str]]) -> list[dict[str, str]]:
    kept, held = deps_map.filter(alerts_)
    held_alerts[:] = held
    return kept


_tasks: set[asyncio.Task[Any]] = set()  # the loop itself only keeps a weak reference


def _spawn(job: Any) -> None:  # noqa: ANN401
    t = asyncio.get_running_loop().create_task(job)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


async def tick(n: int, stats: Any, disks: Any, backup_runner: Any, docker_available: bool, run: Any) -> None:  # noqa: ANN401
    """Called every 5 s by the monitor loop."""
    if metrics_enabled() and stats.data:
        await asyncio.to_thread(metrics.add, stats.data)  # once a minute a database write; the watt meter may be a web request
    if n % 12 == 0 and getattr(disks, "drives", None):
        smart_hist.record(disks.drives)
    if n % 120 == 5 and docker_available:  # every 10 min: re-read the compose dependencies
        try:
            deps_map.auto = await deps_mod.discover(run)
        except Exception as e:  # noqa: BLE001
            print(f"deps: {e}", file=sys.stderr)
    if n % 12 == 7:
        hour = time.localtime().tm_hour
        due = time.time() - sentinel.status()["last_audit"] > 20 * 3600
        if sentinel.roots and due and hour >= int(sentinel_cfg["hour"]) and not running.get("sentinel"):
            _spawn(run_sentinel())
        plans = [p["id"] for p in backup_runner.plans.public()]
        todo = sim_log.due(plans)
        if todo and hour == (int(sentinel_cfg["hour"]) + 1) % 24 and not running.get("sim"):
            _spawn(run_sim(backup_runner, todo))


async def run_sentinel() -> dict[str, int]:
    running["sentinel"] = True
    try:
        return await asyncio.to_thread(sentinel.audit, int(sentinel_cfg["gb_per_run"]) * 1024**3, int(sentinel_cfg["max_minutes"]) * 60)
    finally:
        running["sentinel"] = False


async def run_sim(backup_runner: Any, plans: list[str]) -> list[dict[str, Any]]:  # noqa: ANN401
    running["sim"] = True
    out = []
    try:
        for pid in plans:
            try:
                r = backup_runner.restic(pid)
            except Exception as e:  # noqa: BLE001
                res = {"t": int(time.time()), "ok": False, "steps": [{"step": "setup", "ok": False, "x": str(e)}]}
            else:
                missing = restore_sim.drive_missing(str(r.plan.get("repo", "")))
                if missing:  # the pen is not plugged in: a warning, and it is tried again tomorrow
                    res = restore_sim.skipped(missing)
                else:
                    res = await asyncio.to_thread(restore_sim.simulate, r, shutil.which("docker"))
                res["name"] = str(r.plan.get("name") or pid)
            res["plan"] = pid
            sim_log.record(pid, res)
            out.append(res)
    finally:
        running["sim"] = False
    return out


# --------------------------------------------------------------------------- status helpers
def alert_line(alert: dict[str, str]) -> str:
    """One line for a monitoring alert, for a notification or status row."""
    a = alert or {}
    return str(a.get("x") or a.get("id") or "alert")


def alerts_text(alerts_: list[dict[str, str]], limit: int = 3) -> str:
    """Up to `limit` alert lines joined for a watch glance, or 'all clear'."""
    rows = alerts_ or []
    if not rows:
        return "all clear"
    bits = [alert_line(a) for a in rows[:limit]]
    if len(rows) > limit:
        bits.append(f"+{len(rows) - limit} more")
    return "; ".join(bits)


def jobs_summary(running_: dict[str, bool]) -> dict[str, Any]:
    """Which background jobs are running now, for a status card."""
    active = [k for k, v in (running_ or {}).items() if v]
    return {"running": active, "count": len(active),
            "text": ", ".join(active) + " running" if active else "no jobs running"}


def running_word(name: str, running_: dict[str, bool]) -> str:
    """A plain word for one background job's state."""
    return "running" if (running_ or {}).get(name) else "idle"


def sentinel_schedule(cfg: dict[str, Any]) -> str:
    """The bit-rot scan schedule in plain words, for a settings card."""
    c = cfg or {}
    hour = int(c.get("hour", 3))
    gb = int(c.get("gb_per_run", 20))
    mins = int(c.get("max_minutes", 90))
    roots = len(c.get("roots") or [])
    return f"scan {roots} root{'s' if roots != 1 else ''} at {hour:02d}:00, up to {gb} GB / {mins} min"
