"""The assistant's habit learner (plan §2.3). Pure Python, no extra packages, so it runs anywhere and is testable.

Two signals, both rebuilt from the activity log:
  * time habits  - how often each (kind, subject) happens in this time slot (weekday/weekend x hour, +-1 h), with
                   exponential decay so old habits fade (half-life 21 days);
  * what follows - after event A, how often B came within 3 hours (a simple Markov chain).
`predict()` blends them into a ranked list with a confidence in 0..1 and a plain-English reason.
"""

from __future__ import annotations

import math
import time
from collections import defaultdict
from typing import Any, Iterable

HALF_LIFE_DAYS = 21.0
FOLLOW_WINDOW_S = 3 * 3600
MIN_TIMES = 3            # a habit needs at least this many (decayed) occurrences before it is trusted

# Event kinds that are habits worth predicting (others, like download_done, are context only).
HABIT_KINDS = ("watch", "read_book", "read_manga", "listen", "music", "light_on", "light_off", "app", "pc_on", "play")


def slot(ts: float) -> tuple[int, int]:
    t = time.localtime(ts)
    return (1 if t.tm_wday >= 5 else 0, t.tm_hour)


def _decay(age_s: float) -> float:
    return 0.5 ** (age_s / (HALF_LIFE_DAYS * 86400))


class Habits:
    def __init__(self) -> None:
        self.by_slot: dict[tuple[int, int], dict[tuple[str, str], float]] = defaultdict(lambda: defaultdict(float))
        self.slot_total: dict[tuple[int, int], float] = defaultdict(float)
        self.count: dict[tuple[str, str], float] = defaultdict(float)
        self.follow: dict[tuple[str, str], dict[tuple[str, str], float]] = defaultdict(lambda: defaultdict(float))
        self.last: dict[tuple[str, str], float] = {}
        self.days: set[str] = set()

    def learn(self, events: Iterable[dict[str, Any]], now: float | None = None) -> "Habits":
        now = now or time.time()
        rows = sorted((e for e in events if e.get("kind") in HABIT_KINDS), key=lambda e: float(e["ts"]))
        prev: list[tuple[float, tuple[str, str]]] = []
        for e in rows:
            ts = float(e["ts"])
            key = (str(e["kind"]), str(e.get("subject") or ""))
            w = _decay(now - ts)
            s = slot(ts)
            self.by_slot[s][key] += w
            self.slot_total[s] += w
            self.count[key] += w
            self.last[key] = max(self.last.get(key, 0.0), ts)
            self.days.add(time.strftime("%Y-%m-%d", time.localtime(ts)))
            prev = [(t, k) for t, k in prev if ts - t <= FOLLOW_WINDOW_S]
            for _, k in prev:
                if k != key:
                    self.follow[k][key] += w
            prev.append((ts, key))
        return self

    def _slot_score(self, key: tuple[str, str], s: tuple[int, int]) -> float:
        """Share of this slot (and its neighbours) taken by `key`, weighted toward the exact hour."""
        num = den = 0.0
        for dh, weight in ((0, 1.0), (-1, 0.5), (1, 0.5)):
            ss = (s[0], (s[1] + dh) % 24)
            num += weight * self.by_slot.get(ss, {}).get(key, 0.0)
            den += weight * self.slot_total.get(ss, 0.0)
        return num / den if den else 0.0

    def predict(self, now: float | None = None, recent: list[tuple[str, str]] | None = None,
                limit: int = 10) -> list[dict[str, Any]]:
        now = now or time.time()
        s = slot(now)
        days = max(1, len(self.days))
        after = [(f, sum(f.values())) for f in (self.follow.get(r) for r in set(recent or [])) if f]   # what followed the recent events
        out: list[dict[str, Any]] = []
        for key, total in self.count.items():
            if total < MIN_TIMES:
                continue
            share = self._slot_score(key, s)
            # how many of the observed days had this in this slot (rough "habit strength")
            in_slot = self.by_slot.get(s, {}).get(key, 0.0)
            regularity = min(1.0, in_slot / max(1.0, days / 7.0))
            follow = max((f.get(key, 0.0) / tot for f, tot in after if tot), default=0.0)
            conf = 1 - (1 - min(1.0, share * 1.5)) * (1 - regularity * 0.8) * (1 - follow * 0.9)
            if conf <= 0.05:
                continue
            why = []
            if regularity > 0.2 or share > 0.2:
                when = "weekends" if s[0] else "weekdays"
                why.append(f"you usually do this on {when} around {s[1]:02d}:00")
            if follow > 0.2:
                why.append("it often follows what you just did")
            out.append({"kind": key[0], "subject": key[1], "confidence": round(min(conf, 0.99), 3),
                        "why": "; ".join(why) or "you do this often", "times": round(total, 1)})
        out.sort(key=lambda r: -r["confidence"])
        return out[:limit]

    def top(self, limit: int = 10) -> list[dict[str, Any]]:
        """Overall strongest habits, for the nightly note."""
        rows = []
        for key, total in self.count.items():
            if total < MIN_TIMES:
                continue
            slots = sorted(((self.by_slot[s].get(key, 0.0), s) for s in self.by_slot), reverse=True)
            best = slots[0][1] if slots and slots[0][0] > 0 else None
            rows.append({"kind": key[0], "subject": key[1], "times": round(total, 1),
                         "when": (("weekends" if best[0] else "weekdays") + f" ~{best[1]:02d}:00") if best else ""})
        rows.sort(key=lambda r: -r["times"])
        return rows[:limit]


def recent_keys(events: list[dict[str, Any]], now: float | None = None, window_s: float = 3600) -> list[tuple[str, str]]:
    now = now or time.time()
    return [(str(e["kind"]), str(e.get("subject") or "")) for e in events
            if e.get("kind") in HABIT_KINDS and now - float(e["ts"]) <= window_s]


def clamp01(x: float) -> float:
    return 0.0 if math.isnan(x) else max(0.0, min(1.0, x))
