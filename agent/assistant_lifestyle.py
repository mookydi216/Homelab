"""Pure cores for the "life" tasks (groups H, I, K2, L). Each function is the decision/parsing logic of one task; storage,
sensors and screens call them. Tests: test_assistant_lifestyle.py.

H4  sm2_next            flashcard scheduling (SM-2)
H5  find_dates          test / deadline dates in a message ("test on Thursday", "entrega 12/12")
H7  price_alert         a wishlist/hardware price crossed the owner's target or dropped by 15 %
H10 sleep_summary       a night from watch samples (motion + heart rate) -> hours, restless minutes
H11 parse_todo          "buy flux when I'm out", "remind me to bring the laptop tomorrow 8am"
H12 rain_alert          rain expected in the hour before the usual leaving time
H13 diary_entry         the nightly private diary text from the day's facts
H16 internet_down       the internet (not the server) is down: LAN up but WAN checks failing
I5  idea_tag            a spoken idea -> title + tags
I8  mood_week           weekly mood line from sleep, music, activity
K2  route_task          where a heavy AI job should run: server, gaming PC, free cloud, Claude Code (local first, secrets stripped)
L1/L2 run_chain         try sources in order, remember why each failed
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any, Callable


# ---------------------------------------------------------------- H4
def sm2_next(card: dict[str, Any], quality: int, today: dt.date | None = None) -> dict[str, Any]:
    """quality 0-5 (0-2 = forgot). card: {ease, interval, reps}. Returns the updated card with `due` (ISO date)."""
    today = today or dt.date.today()
    ease, interval, reps = float(card.get("ease", 2.5)), int(card.get("interval", 0)), int(card.get("reps", 0))
    q = max(0, min(5, int(quality)))
    if q < 3:
        reps, interval = 0, 1
    else:
        interval = 1 if reps == 0 else 6 if reps == 1 else max(1, round(interval * ease))
        reps += 1
    ease = max(1.3, ease + 0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))
    return {**card, "ease": round(ease, 3), "interval": interval, "reps": reps, "due": (today + dt.timedelta(days=interval)).isoformat()}


# ---------------------------------------------------------------- H5
_WD = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
       "segunda": 0, "terça": 1, "terca": 1, "quarta": 2, "quinta": 3, "sexta": 4, "sábado": 5, "sabado": 5, "domingo": 6}
_KEY = re.compile(r"\b(test|exam|quiz|deadline|due|teste|prova|exame|entrega|ficha)\b", re.I)


def find_dates(text: str, today: dt.date | None = None) -> list[dict[str, str]]:
    """Dates mentioned near a test/deadline word: weekday names (next one), dd/mm(/yyyy), 'tomorrow'/'amanhã'."""
    today = today or dt.date.today()
    out: list[dict[str, str]] = []
    if not _KEY.search(text or ""):
        return out
    low = text.lower()
    for m in re.finditer(r"\b(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2,4}))?\b", low):
        d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
        year = (int(y) + (2000 if y and len(y) == 2 else 0)) if y else today.year
        try:
            day = dt.date(year, mo, d)
            if not y and day < today:
                day = day.replace(year=year + 1)
        except ValueError:   # not a date, or 29 February next year
            continue
        out.append({"date": day.isoformat(), "why": m.group(0)})
    for w, n in _WD.items():
        if re.search(rf"\b{w}\b", low):
            ahead = (n - today.weekday()) % 7 or 7
            out.append({"date": (today + dt.timedelta(days=ahead)).isoformat(), "why": w})
    if re.search(r"\b(tomorrow|amanhã|amanha)\b", low):
        out.append({"date": (today + dt.timedelta(days=1)).isoformat(), "why": "tomorrow"})
    return sorted({o["date"]: o for o in out}.values(), key=lambda o: o["date"])


# ---------------------------------------------------------------- H7 / H9
def price_alert(history: list[float], target: float | None = None) -> str | None:
    """history: prices oldest->newest. Alert when <= target, or the latest is >= 15 % under the previous 30-sample median."""
    if not history:
        return None
    now = history[-1]
    if target is not None and now <= target:
        return f"Now {now:.2f} - at or under your target {target:.2f}"
    past = sorted(history[-31:-1])
    if len(past) >= 3:
        med = past[len(past) // 2]
        if med > 0 and now <= med * 0.85:
            return f"Down {round((1 - now / med) * 100)} % from the usual {med:.2f} (now {now:.2f})"
    return None


# ---------------------------------------------------------------- H10
def sleep_summary(samples: list[dict[str, float]], night_start_h: int = 21, night_end_h: int = 11) -> dict[str, Any]:
    """samples: [{t(epoch), motion(0-1), hr}] about every minute OR every ~15 min (the watch's low-power sampling).
    Each sample stands for the time until the next one (1 min when alone or when the gap is under 90 s, at most 20 min).
    Asleep = low motion and (hr missing or < 1.25 x the night's minimum)."""
    if not samples:
        return {"hours": 0.0, "restless_min": 0, "awake_min": 0}
    rows = sorted(samples, key=lambda s: s["t"])
    hrs = [s["hr"] for s in rows if s.get("hr")]
    base = min(hrs) if hrs else 0
    asleep = restless = total = 0.0
    for i, s in enumerate(rows):
        gap = (rows[i + 1]["t"] - s["t"]) / 60 if i + 1 < len(rows) else 1.0
        w = 1.0 if gap < 1.5 else min(gap, 20.0)
        total += w
        still = float(s.get("motion", 0)) < 0.15
        calm = not hrs or not s.get("hr") or s["hr"] < base * 1.25
        if still and calm:
            asleep += w
        elif float(s.get("motion", 0)) >= 0.15 and asleep:
            restless += w
    return {"hours": round(asleep / 60, 1), "restless_min": int(restless), "awake_min": int(total - asleep)}


# ---------------------------------------------------------------- H11
def parse_todo(text: str, today: dt.date | None = None) -> dict[str, Any]:
    """-> {task, place?, due?, time?}. Place triggers: 'when I'm out/at X/near X'; time: tomorrow, today, 'at 8am', weekdays."""
    today = today or dt.date.today()
    t = re.sub(r"^\s*(?:remind me to|remember to|todo:?|to-do:?|add)\s+", "", text.strip(), flags=re.I)
    out: dict[str, Any] = {}
    m = re.search(r"\s+when i(?:'m| am)\s+(out|away|at\s+[\w ]+|near\s+[\w ]+|home|leaving)\b", t, re.I)
    if m:
        out["place"] = re.sub(r"^(at|near)\s+", "", m.group(1).lower()).strip()
        t = (t[:m.start()] + t[m.end():]).strip()
    m = re.search(r"\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", t, re.I)
    if m:
        h = int(m.group(1)) % 12 + (12 if m.group(3).lower() == "pm" else 0)
        out["time"] = f"{h:02d}:{int(m.group(2) or 0):02d}"
        t = (t[:m.start()] + t[m.end():]).strip()
    for word, delta in (("tomorrow", 1), ("today", 0), ("tonight", 0)):
        if re.search(rf"\b{word}\b", t, re.I):
            out["due"] = (today + dt.timedelta(days=delta)).isoformat()
            t = re.sub(rf"\s*\b{word}\b", "", t, flags=re.I).strip()
            break
    else:
        for w, n in _WD.items():
            if re.search(rf"\b{w}\b", t, re.I):
                out["due"] = (today + dt.timedelta(days=(n - today.weekday()) % 7 or 7)).isoformat()
                t = re.sub(rf"\s*\b{w}\b", "", t, flags=re.I).strip()
                break
    out["task"] = t.strip(" ,.")
    return out


# ---------------------------------------------------------------- H12
def rain_alert(hourly_rain_pct: dict[int, int], leave_hour: int, threshold: int = 50) -> str | None:
    """hourly_rain_pct: {hour: chance %}. Alert if the leaving hour or the next one is at/over the threshold."""
    worst = max(hourly_rain_pct.get(h, 0) for h in (leave_hour, leave_hour + 1))
    return f"Rain likely around {leave_hour:02d}:00 ({worst} %) - take an umbrella" if worst >= threshold else None


# ---------------------------------------------------------------- H13
def diary_entry(day: str, facts: dict[str, Any]) -> str:
    bits = []
    if facts.get("places"):
        bits.append("Went to " + ", ".join(facts["places"]) + ".")
    if facts.get("watched"):
        bits.append("Watched " + ", ".join(facts["watched"][:4]) + ".")
    if facts.get("read"):
        bits.append("Read " + ", ".join(facts["read"][:4]) + ".")
    if facts.get("steps"):
        bits.append(f"{facts['steps']} steps.")
    if facts.get("photos"):
        bits.append(f"{facts['photos']} photos taken.")
    return f"{day}: " + (" ".join(bits) or "A quiet day.")


# ---------------------------------------------------------------- H16
def internet_down(lan_ok: bool, wan_checks: list[bool], need: int = 3) -> bool:
    """True when the LAN works but the last `need` outside checks all failed."""
    return lan_ok and len(wan_checks) >= need and not any(wan_checks[-need:])


# ---------------------------------------------------------------- I5
def idea_tag(text: str) -> dict[str, Any]:
    words = re.findall(r"[A-Za-z0-9']+", text)
    title = " ".join(words[:6]) or "Idea"
    tags = [k for k, pat in (("project", r"\b(build|make|project|circuit|board|firmware)\b"), ("app", r"\b(app|screen|button|page)\b"),
                             ("buy", r"\b(buy|order|get a)\b"), ("write", r"\b(write|story|note)\b")) if re.search(pat, text, re.I)]
    return {"title": title[:60], "tags": tags or ["idea"], "text": text.strip()}


# ---------------------------------------------------------------- I8
def mood_week(sleep_h: list[float], music_energy: list[float], steps: list[int]) -> str:
    def avg(v: list[float]) -> float:
        return sum(v) / len(v) if v else 0.0
    s, e, st = avg(sleep_h), avg(music_energy), avg([float(x) for x in steps])
    tone = "rested" if s >= 7.5 else "tired" if s and s < 6.5 else "okay"
    return (f"This week you slept about {s:.1f} h a night ({tone}), walked ~{int(st)} steps a day"
            + (", and listened to energetic music." if e > 0.65 else ", and kept the music calm." if e and e < 0.35 else "."))


# ---------------------------------------------------------------- K2
def route_task(job: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """job: {kind, secrets(bool), tokens, needs_code(bool)}; state: {server_ram_free_gb, pc_free(bool), cloud_ok(bool), claude_ok(bool)}.

    Local first: server (small jobs), then the gaming PC, then free cloud models (secrets stripped), then Claude Code."""
    big = int(job.get("tokens", 0)) > 6000 or job.get("kind") in ("code_review", "plan", "translate")
    if not big and float(state.get("server_ram_free_gb", 0)) >= 3:
        return {"where": "server", "strip_secrets": False}
    if state.get("pc_free"):
        return {"where": "gaming_pc", "strip_secrets": False}
    if state.get("cloud_ok") and not job.get("secrets"):
        return {"where": "free_cloud", "strip_secrets": True}
    if state.get("cloud_ok") and job.get("secrets"):
        return {"where": "free_cloud", "strip_secrets": True, "note": "secrets removed before sending"}
    if state.get("claude_ok") and job.get("needs_code"):
        return {"where": "claude_code", "strip_secrets": True}
    return {"where": "queue", "strip_secrets": False, "note": "no machine free - queued"}


_SECRET = re.compile(r"(?i)\b(token|api[_-]?key|password|secret|bearer)\b\s*[:=]\s*\S+|\b[A-Za-z0-9+/_-]{32,}\b")


def strip_secrets(text: str) -> str:
    return _SECRET.sub("[removed]", text)


# ---------------------------------------------------------------- L1 / L2
def run_chain(steps: list[tuple[str, Callable[[], Any]]]) -> dict[str, Any]:
    """Try each (name, fn) until one returns a truthy value. Returns {ok, source, result, tried:[{name, ok, why}]}."""
    tried = []
    for name, fn in steps:
        try:
            r = fn()
        except Exception as e:  # noqa: BLE001 - a failing source is a reason, not a crash
            tried.append({"name": name, "ok": False, "why": str(e)[:120]})
            continue
        if r:
            tried.append({"name": name, "ok": True, "why": ""})
            return {"ok": True, "source": name, "result": r, "tried": tried}
        tried.append({"name": name, "ok": False, "why": "nothing found"})
    return {"ok": False, "source": "", "result": None, "tried": tried}
