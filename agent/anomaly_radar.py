"""M2 #11 anomaly radar: "something is unusual" by comparing now with the last two weeks of this machine's own numbers.

`sample()` reads load, free memory and free disk; `detect(history, now)` flags a metric that is far outside its own normal range
(mean + 3 standard deviations AND a meaningful absolute jump) so a busy-but-normal machine stays quiet. Pure logic + tests;
the sampler thread and the alert live in routes_assistant_tools.py.
"""

from __future__ import annotations

import os
import shutil
import statistics
from typing import Any

MIN_SAMPLES = 60          # about 10 hours of history before anything is called unusual
# metric -> (label, direction (+1 high is bad / -1 low is bad), smallest absolute jump that matters)
METRICS = {"load": ("CPU load", 1, 4.0), "mem_free_pct": ("Free memory %", -1, 15.0), "fast_free_gb": ("Free space on /fast (GB)", -1, 5.0),
           "hdd_free_gb": ("Free space on the big drive (GB)", -1, 30.0)}


def sample(paths: dict[str, str] | None = None) -> dict[str, float]:
    paths = paths or {k: p for k, p in (("fast", "/fast"), ("hdd", "/hdd")) if os.path.ismount(p)}
    out: dict[str, float] = {"load": round(os.getloadavg()[0], 2)}
    try:
        info = {k: int(v.split()[0]) for k, v in (ln.split(":", 1) for ln in open("/proc/meminfo").read().splitlines() if ":" in ln)}
        out["mem_free_pct"] = round(100 * info["MemAvailable"] / info["MemTotal"], 1)
    except (OSError, KeyError, ValueError):
        pass
    for k, p in paths.items():
        try:
            out[f"{k}_free_gb"] = round(shutil.disk_usage(p).free / 2**30, 1)
        except OSError:
            continue
    return out


def detect(history: list[dict[str, float]], now: dict[str, float]) -> list[dict[str, Any]]:
    """Unusual metrics right now: [{metric, label, now, normal, text}]. Needs MIN_SAMPLES of history."""
    found = []
    for key, (label, direction, jump) in METRICS.items():
        vals = [float(h[key]) for h in history if key in h]
        if key not in now or len(vals) < MIN_SAMPLES:
            continue
        mean, sd = statistics.fmean(vals), statistics.pstdev(vals)
        delta = (float(now[key]) - mean) * direction
        if delta >= jump and delta >= 3 * max(sd, 0.01):
            found.append({"metric": key, "label": label, "now": now[key], "normal": round(mean, 1),
                          "text": f"{label} is {now[key]} (normally about {round(mean, 1)})."})
    return found
