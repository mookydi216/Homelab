"""Watchdog for the agent's 5-second background loop (owner pick 2026-12-09, idea 1).

On 2026-12-08 photo tagging was awaited inside the loop and held it for minutes per pass: alerts, scheduled backups
and the media reducer silently stopped for hours. The loop now marks each step; this module

* times every step and every pass, and keeps the slowest recent passes (`status()`);
* raises an alert while the loop is stuck (no pass finished for 2 minutes), naming the step it is in - checked by a
  separate task, because a stuck loop cannot compute its own alerts;
* raises an alert when passes keep taking over a minute, naming the slowest step.
"""
from __future__ import annotations

import time
from typing import Any

STUCK_S = 120.0
SLOW_S = 60.0


class LoopWatch:
    def __init__(self) -> None:
        self.step = ""
        self._step_t = 0.0
        self._pass_t = 0.0
        self.steps: dict[str, float] = {}
        self.last_done = time.time()
        self.passes = 0
        self.slow: list[dict[str, Any]] = []   # the last 20 slow passes {t, total, step, step_s}

    def begin(self) -> None:
        self._pass_t = self._step_t = time.monotonic()
        self.steps = {}
        self.step = "start"

    def mark(self, name: str) -> None:
        now = time.monotonic()
        if self.step:
            self.steps[self.step] = self.steps.get(self.step, 0.0) + (now - self._step_t)
        self.step, self._step_t = name, now

    def end(self) -> None:
        self.mark("")
        total = time.monotonic() - self._pass_t
        self.passes += 1
        self.last_done = time.time()
        if total >= SLOW_S / 2 and self.steps:
            worst = max(self.steps, key=self.steps.get)
            self.slow = (self.slow + [{"t": int(self.last_done), "total": round(total, 1), "step": worst,
                                       "step_s": round(self.steps[worst], 1)}])[-20:]
            print(f"loop-watch: a pass took {total:.0f} s, mostly in {worst} ({self.steps[worst]:.0f} s)", flush=True)

    def stuck_for(self) -> float:
        return max(0.0, time.time() - self.last_done)

    def alerts(self) -> list[dict[str, str]]:
        out = []
        s = self.stuck_for()
        if s >= STUCK_S:
            out.append({"id": "loop:stuck", "x": f"The server's background checks are stuck for {int(s // 60)} min in "
                        f"“{self.step or 'unknown'}” - alerts, backups and the media reducer wait until it finishes"})
        recent = [x for x in self.slow if x["t"] > time.time() - 900 and x["total"] >= SLOW_S]
        if len(recent) >= 2:
            w = max(recent, key=lambda x: x["step_s"])
            out.append({"id": f"loop:slow:{w['step']}", "x": f"The server's background checks are slow: "
                        f"“{w['step']}” took {int(w['step_s'])} s of a {int(w['total'])} s pass"})
        return out

    def status(self) -> dict[str, Any]:
        return {"passes": self.passes, "step": self.step, "stuck_s": round(self.stuck_for(), 1),
                "last_steps": {k: round(v, 2) for k, v in self.steps.items()}, "slow": self.slow[-10:]}


WATCH = LoopWatch()
