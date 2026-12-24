"""Long-term history of the server's CPU, memory, disk I/O, network and disk fill (7 and 30 day charts).

`Metrics.add()` takes the live sample every few seconds and writes one averaged row per minute into a small SQLite
file; rows older than `keep_days` are pruned. `series()` returns evenly bucketed averages for a chart, and
`disk_forecast()` fits a line through a disk's fill level to say when it will be full.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

FIELDS = ("cpu", "mem", "rx", "tx", "temp", "dr", "dw", "gpu", "watts")   # watts: 2026-12-06 (P7)


class Metrics:
    def __init__(self, path: str | Path, keep_days: int = 35) -> None:
        self.path, self.keep = Path(path), keep_days * 86400
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self.db.execute("CREATE TABLE IF NOT EXISTS m (ts INTEGER PRIMARY KEY, cpu REAL, mem REAL, rx REAL, tx REAL, temp REAL,"
                        " dr REAL, dw REAL, gpu REAL, disks TEXT)")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(m)")}
        if "watts" not in cols:   # 2026-12-06: older files get the power column (empty for the old rows)
            self.db.execute("ALTER TABLE m ADD COLUMN watts REAL")
        self.db.commit()
        self._acc: list[dict[str, float]] = []
        self.power: Any = None   # set by the server: () -> watts or None (power_reader)
        self._minute = 0
        self._disks: dict[str, int] = {}
        self._io: tuple[float, int, int] | None = None
        self._pruned = 0.0
        self._anom: tuple[Any, list[dict[str, Any]]] | None = None

    def _io_rates(self, now: float) -> tuple[float, float]:
        try:
            import psutil
            c = psutil.disk_io_counters()
        except Exception:  # noqa: BLE001 - psutil missing or no counters (containers)
            return 0.0, 0.0
        if c is None:
            return 0.0, 0.0
        prev, self._io = self._io, (now, c.read_bytes, c.write_bytes)
        if prev is None or now <= prev[0]:
            return 0.0, 0.0
        dt = now - prev[0]
        return max(0.0, (c.read_bytes - prev[1]) / dt), max(0.0, (c.write_bytes - prev[2]) / dt)

    def add(self, data: dict[str, Any], now: float | None = None) -> None:
        """Feed one live sample (`Stats.data`)."""
        if now is None:   # review A9: an explicit 0 is a real time, not "now"
            now = time.time()
        dr, dw = self._io_rates(now)
        self._acc.append({"cpu": data.get("cpu") or 0, "mem": data.get("mem") or 0, "rx": data.get("rx") or 0, "tx": data.get("tx") or 0,
                          "temp": data.get("temp") or 0, "dr": dr, "dw": dw, "gpu": (data.get("gpu") or {}).get("u", 0),
                          "watts": self._watts()})
        self._disks = {d["m"]: d["p"] for d in data.get("disks", [])}
        minute = int(now // 60)
        if self._minute and minute != self._minute:
            self._flush(self._minute * 60)
        self._minute = minute

    def _watts(self) -> float | None:
        try:
            return self.power() if self.power else None
        except Exception:  # noqa: BLE001 - a sensor problem never stops the other metrics
            return None

    def _flush(self, ts: int) -> None:
        if not self._acc:
            return
        avg: dict[str, Any] = {}
        for k in FIELDS:
            vals = [a[k] for a in self._acc if a.get(k) is not None]
            avg[k] = sum(vals) / len(vals) if vals else None   # no power sensor -> NULL, not 0 W
        self._acc = []
        self.db.execute("INSERT OR REPLACE INTO m (ts, cpu, mem, rx, tx, temp, dr, dw, gpu, watts, disks) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (ts, *[avg[k] for k in FIELDS], json.dumps(self._disks)))
        self.db.commit()
        if time.time() - self._pruned > 3600:
            self._pruned = time.time()
            self.db.execute("DELETE FROM m WHERE ts < ?", (int(time.time()) - self.keep,))
            self.db.commit()

    def series(self, days: float = 7, points: int = 168) -> dict[str, Any]:
        """Averages in `points` equal buckets over the last `days`."""
        days = max(0.04, min(days, self.keep / 86400))
        points = max(2, min(points, 1000))
        end = int(time.time())
        start = end - int(days * 86400)
        step = max(60, (end - start) // points)
        rows = self.db.execute(
            "SELECT (ts-?)/? AS b, " + ", ".join(f"AVG({k})" for k in FIELDS) + ", MAX(cpu), MAX(mem) "
            "FROM m WHERE ts>=? GROUP BY b ORDER BY b", (start, step, start)).fetchall()
        out: dict[str, Any] = {"step": step, "t": [start + int(r[0]) * step for r in rows]}
        n = len(FIELDS)
        for i, k in enumerate(FIELDS, 1):
            out[k] = [None if r[i] is None else round(r[i], 1) for r in rows]
        out["cpu_max"] = [round(r[n + 1] or 0) for r in rows]
        out["mem_max"] = [round(r[n + 2] or 0) for r in rows]
        return out

    def power_day(self, day_start: int, day_end: int) -> dict[str, Any]:
        """kWh, average and peak watts between two times (minutes with no sensor are skipped and counted)."""
        r = self.db.execute("SELECT COUNT(watts), AVG(watts), MAX(watts), COUNT(*) FROM m WHERE ts>=? AND ts<?",
                            (int(day_start), int(day_end))).fetchone() or (0, None, None, 0)   # 2026-12-13: never crash the chart
        have, avg, peak, total = int(r[0] or 0), r[1], r[2], int(r[3] or 0)
        kwh = round((avg or 0) * have / 60 / 1000, 3) if have else None
        return {"kwh": kwh, "avg_w": None if avg is None else round(avg, 1), "peak_w": None if peak is None else round(peak, 1),
                "minutes": have, "minutes_total": total}

    def disk_series(self, days: float = 30) -> dict[str, list[tuple[int, int]]]:
        """Per mount point: (time, % full), one point per six hours."""
        start = int(time.time()) - int(days * 86400)
        out: dict[str, list[tuple[int, int]]] = {}
        while row := self.db.execute("SELECT ts, disks FROM m WHERE ts>=? ORDER BY ts LIMIT 1", (start,)).fetchone():
            ts, d = row
            start = ts + 6 * 3600   # jump there: reading every minute's row for 120 points was slow
            try:
                for mount, pct in json.loads(d).items():
                    out.setdefault(mount, []).append((ts, int(pct)))
            except ValueError:
                continue
        return out

    def disk_forecast(self, days: float = 30) -> list[dict[str, Any]]:
        """For each disk: the current fill, the change per day (least-squares line) and the days until 100 %."""
        res = []
        for mount, pts in self.disk_series(days).items():
            if len(pts) < 4:
                res.append({"m": mount, "now": pts[-1][1] if pts else 0, "per_day": None, "full_in_days": None})
                continue
            n = len(pts)
            xs = [(t - pts[0][0]) / 86400 for t, _ in pts]
            ys = [p for _, p in pts]
            mx, my = sum(xs) / n, sum(ys) / n
            den = sum((x - mx) ** 2 for x in xs)
            slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den if den else 0.0
            now = ys[-1]
            full = (100 - now) / slope if slope > 0.01 else None
            res.append({"m": mount, "now": now, "per_day": round(slope, 2), "full_in_days": round(full) if full is not None and full < 3650 else None})
        return res

    def anomalies(self, hours: int = 24) -> list[dict[str, Any]]:
        """Metrics whose last hours sit far above their own 7-day normal (mean + 3 sd, and clearly above)."""
        now = int(time.time())
        key = (now // 60, hours, self.db.total_changes)   # asked every 5 s by the alerts, new numbers come once a minute
        if self._anom and self._anom[0] == key:
            return [dict(a) for a in self._anom[1]]
        out = []
        for col, label, floor in (("cpu", "CPU", 40), ("mem", "Memory", 60), ("temp", "Temperature", 55)):
            base = self.db.execute(f"SELECT AVG({col}), AVG({col}*{col}) FROM m WHERE ts BETWEEN ? AND ?",  # noqa: S608 - column names are fixed above
                                   (now - 7 * 86400, now - hours * 3600)).fetchone()
            recent = self.db.execute(f"SELECT AVG({col}) FROM m WHERE ts>?", (now - 3600,)).fetchone()  # noqa: S608
            if base[0] is None or recent[0] is None:
                continue
            sd = max(0.0, base[1] - base[0] ** 2) ** 0.5
            if recent[0] > base[0] + 3 * max(sd, 3) and recent[0] > floor:
                out.append({"what": label, "now": round(recent[0]), "usual": round(base[0])})
        self._anom = (key, [dict(a) for a in out])
        return out

    # ------------------------------------------------------------------ status helpers

    def latest_text(self) -> str:
        """One-line 'latest values' for a small status card (from the in-memory accumulator)."""
        if not self._acc:
            return "no samples yet"
        avg = {k: sum(a[k] for a in self._acc) / len(self._acc) for k in ("cpu", "mem", "rx", "tx")}
        return (f"CPU {avg['cpu']:.0f}% · memory {avg['mem']:.0f}% · "
                f"net ↓{avg['rx'] / 1024:.0f} ↑{avg['tx'] / 1024:.0f} KiB/s")

    def chart_summary(self, days: float = 7) -> dict[str, Any]:
        """A compact summary of a chart series: points, peak CPU / memory and the time span."""
        s = self.series(days=days)
        cpus = s.get("cpu") or []
        mems = s.get("mem") or []
        return {"points": len(cpus), "cpu_peak": max(cpus) if cpus else 0,
                "mem_peak": max(mems) if mems else 0,
                "cpu_max_peak": max(s.get("cpu_max") or [0]) if s.get("cpu_max") else 0,
                "span_days": round((s["t"][-1] - s["t"][0]) / 86400, 1) if len(s.get("t") or []) > 1 else 0}


def forecast_line(f: dict[str, Any]) -> str:
    """One disk's fill forecast as a plain line: current fill and when it will be full."""
    mount = f.get("m") or "?"
    now = f.get("now") or 0
    days = f.get("full_in_days")
    if days is None:
        return f"{mount}: {now}% full, not filling noticeably"
    if days <= 0:
        return f"{mount}: {now}% full, already at the limit"
    if days < 60:
        return f"{mount}: {now}% full, full in about {days} days"
    return f"{mount}: {now}% full, full in about {round(days / 30)} months"


def anomaly_line(a: dict[str, Any]) -> str:
    """One anomaly as a plain line for an alert: what is high, now vs usual."""
    return f"{a.get('what', '?')} is high: {a.get('now', '?')} vs usual {a.get('usual', '?')}"


def anomalies_text(rows: list[dict[str, Any]]) -> str:
    """All anomalies as one short status line, or 'all normal'."""
    if not rows:
        return "all normal"
    return "; ".join(anomaly_line(a) for a in rows[:3])
