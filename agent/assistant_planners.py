"""Planner cores for the assistant's bigger features. Pure functions (inputs in, ranked answer out); the routes/phone screens
feed them real data. One function per task:

B5 season_rank        AniList seasonal list ranked by the genres/studios of anime the owner liked
C2 translate_plan     which no-English manga chapters to translate tonight, and whether the PC may do it now
C3 handoff_position   map an audiobook position to the e-book paragraph (and back) using the alignment points
D1 game_suggestions   ROM/game ideas from play history + ratings, skipping what is owned
E2 weekly_digest      the Sunday "what you liked" note from the week's events
G1 merge_search       one grouped Home search result list, best group first
G2 travel_pack        what to download for a trip, sized to the phone's free space

Tests: test_assistant_planners.py.
"""

from __future__ import annotations

import bisect
import re
from pathlib import Path
from typing import Any


def season_rank(shows: list[dict[str, Any]], liked_genres: dict[str, int], liked_studios: dict[str, int], n: int = 20) -> list[dict[str, Any]]:
    """shows: [{id, title, genres[], studios[], score(0-100), followed(bool)}] -> best first, with a "because" line."""
    out = []
    for s in shows:
        if s.get("followed"):
            continue
        g = sum(liked_genres.get(x, 0) for x in s.get("genres") or [])
        st = sum(2 * liked_studios.get(x, 0) for x in s.get("studios") or [])
        pts = g + st + float(s.get("score") or 0) / 20
        why = [x for x in (s.get("genres") or []) if liked_genres.get(x)][:2] + [x for x in (s.get("studios") or []) if liked_studios.get(x)][:1]
        out.append({**s, "points": round(pts, 2), "because": ("Because you like " + ", ".join(why)) if why else "Popular this season"})
    return sorted(out, key=lambda r: (-r["points"], r.get("title", "")))[:n]


def translate_plan(rows: list[dict[str, Any]], pc_free: bool, per_night: int = 30) -> dict[str, Any]:
    """rows: no_english_rows [{series, chapter, path}] -> {ask: text|None, chapters: [...], run_now: bool}."""
    chapters = rows[:per_night]
    if not chapters:
        return {"ask": None, "chapters": [], "run_now": False}
    series = sorted({str(r.get("series")) for r in chapters})
    return {"ask": f"Translate {len(chapters)} chapters of {', '.join(series[:3])}{' and more' if len(series) > 3 else ''} on the gaming PC tonight?",
            "chapters": chapters, "run_now": bool(pc_free), "output_name": "Ch {chapter} (machine translated).cbz"}


def handoff_position(points: list[dict[str, Any]], seconds: float | None = None, paragraph: int | None = None) -> dict[str, Any] | None:
    """points: alignment [{p, t}] sorted by both. Give `seconds` -> the paragraph, or `paragraph` -> the seconds."""
    if not points:
        return None
    ps, ts = [int(p["p"]) for p in points], [float(p["t"]) for p in points]
    if seconds is not None:
        i = max(0, bisect.bisect_right(ts, seconds) - 1)
        return {"paragraph": ps[i], "seconds": ts[i]}
    if paragraph is not None:
        i = max(0, bisect.bisect_right(ps, paragraph) - 1)
        return {"paragraph": ps[i], "seconds": ts[i]}
    return None


def game_suggestions(played: dict[str, float], catalog: list[dict[str, Any]], owned: set[str], disliked: set[str], n: int = 3) -> list[dict[str, Any]]:
    """played: {game title: hours}; catalog: [{title, platform, genres[]}]. Genres of the most played games drive the ranking."""
    by_title = {c["title"]: c for c in catalog}
    weight: dict[str, float] = {}
    for title, hours in played.items():
        for g in (by_title.get(title) or {}).get("genres") or []:
            weight[g] = weight.get(g, 0) + float(hours)
    best = max(played, key=lambda k: played[k]) if played else ""
    out = []
    for c in catalog:
        if c["title"] in owned or c["title"] in disliked or c["title"] in played:
            continue
        pts = sum(weight.get(g, 0) for g in c.get("genres") or [])
        if pts > 0:
            out.append({**c, "points": pts, "why": f"you played {int(played[best])} h of {best}" if best else "popular"})
    return sorted(out, key=lambda r: (-r["points"], r["title"]))[:n]


def weekly_digest(events: list[dict[str, Any]], liked: list[str], disliked: list[str]) -> str:
    named = [e for e in events if e.get("subject") and not re.fullmatch(r"[0-9a-f]{10,}", str(e["subject"]))]
    watched = sorted({e["subject"] for e in named if e.get("kind") == "watch"})
    read = sorted({e["subject"] for e in named if e.get("kind") in ("read_book", "read_manga")})
    done = sorted({e["subject"] for e in events if e.get("kind") == "finished" and e.get("subject")})
    dropped = sorted({e["subject"] for e in events if e.get("kind") == "dropped" and e.get("subject")})
    parts = []
    if watched:
        parts.append(f"Watched: {', '.join(watched[:5])}.")
    if read:
        parts.append(f"Read: {', '.join(read[:5])}.")
    if done:
        parts.append(f"Finished: {', '.join(done[:6])}.")
    if dropped:
        parts.append(f"Dropped: {', '.join(dropped[:4])}.")
    if liked:
        parts.append(f"You liked {', '.join(liked[:4])}, so next week's picks lean that way.")
    if disliked:
        parts.append(f"I'll avoid things like {', '.join(disliked[:3])}.")
    return " ".join(parts) or "A quiet week - nothing finished, dropped or rated."


GROUP_ORDER = ("feature", "series", "film", "manga", "book", "song", "person", "file", "answer", "setting")


def merge_search(groups: dict[str, list[dict[str, Any]]], query: str, limit: int = 5) -> list[dict[str, Any]]:
    """groups: {kind: [{title, ...}]} -> [{kind, items}] best group first (group whose top title matches the query best, then fixed order)."""
    q = query.strip().lower()

    def score(kind: str, rows: list[dict[str, Any]]) -> float:
        t = str(rows[0].get("title", "")).lower()
        return (3 if t == q else 2 if t.startswith(q) else 1 if q in t else 0) * 10 - (GROUP_ORDER.index(kind) if kind in GROUP_ORDER else 20)

    ranked = sorted(((k, v) for k, v in groups.items() if v), key=lambda kv: -score(kv[0], kv[1]))
    out = [{"kind": k, "items": v[:limit]} for k, v in ranked]
    if q.endswith("?") or q.split(" ")[0] in ("what", "how", "when", "where", "which", "who", "why"):
        out.append({"kind": "answer", "items": [{"title": "Ask the assistant: " + query.strip()}]})
    return out


def travel_pack(free_bytes: int, days: int, candidates: list[dict[str, Any]], reserve: int = 5 * 2**30) -> dict[str, Any]:
    """candidates: [{kind, title, bytes, priority}] (lower priority number = more important). Fill free space minus the reserve."""
    room, chosen, used = max(0, free_bytes - reserve), [], 0
    for c in sorted(candidates, key=lambda c: (int(c.get("priority", 5)), int(c.get("bytes", 0)))):
        if used + int(c["bytes"]) <= room:
            chosen.append(c)
            used += int(c["bytes"])
    return {"items": chosen, "bytes": used, "room": room, "days": days, "skipped": len(candidates) - len(chosen)}


def behaviour(settings: dict[str, Any], rules: list[dict[str, Any]], facts: list[dict[str, Any]]) -> dict[str, Any]:
    """M3 #20: "How my assistant behaves" - everything that decides what it may do, in plain lines."""
    levels = {"off": "never", "suggest": "asks you first", "auto": "does safe things by itself (you can undo)", "full": "does bigger things too"}
    areas = {"media": "Films and series", "downloads": "Downloads", "reading": "Reading", "server": "The server", "home": "Home", "power": "Power and the gaming PC",
             "music": "Music", "security": "Security"}
    auto = settings.get("autonomy") or {}
    q = settings.get("quiet_hours") or [1, 7]
    sections = [
        {"title": "What it may do", "lines": [f"{areas.get(a, a)}: {levels.get(l, l)}" for a, l in auto.items()]},
        {"title": "Limits", "lines": [
            f"It acts alone only when it is at least {int(float(settings.get('auto_threshold', 0.7)) * 100)} % sure.",
            f"At most {settings.get('max_auto_per_day', 30)} automatic actions a day and {settings.get('max_suggestions', 5)} suggestions at once.",
            f"Quiet from {q[0]:02d}:00 to {q[1]:02d}:00 (no suggestions, no home actions).",
            "Paused" if settings.get("paused") else "Learning and helping are on.",
            "Heavy work waits while you are using the system." if settings.get("heavy_only_idle", True) else "Heavy work runs at any time."]},
        {"title": "Your rules", "lines": [str(r.get("text")) for r in rules if r.get("enabled", True)] or ["None yet. Say \"I only watch anime in English dub\" or \"never suggest horror\"."]},
        {"title": "What it remembers", "lines": [f"{f.get('key')}: {f.get('value')}" for f in facts[:15]] or ["Nothing yet."]},
        {"title": "Always true", "lines": ["It never sends passwords, tokens or keys anywhere.", "Deleting anything big always asks you first.",
                                           "Every automatic action is listed under What I did, with Undo."]}]
    return {"sections": sections}


def homelab_manual(containers: list[dict[str, Any]], apps: dict[str, Any], version: str, disks: list[dict[str, Any]], generated: str) -> str:
    """M3 #4: an always-current manual of this homelab, generated from what is actually running (Markdown)."""
    lines = [f"# Homelab manual (generated {generated})", "", f"Agent version: {version}", "", "## Services (Docker)"]
    for c in sorted(containers, key=lambda c: str(c.get("n"))):
        lines.append(f"- **{c.get('n')}** - {c.get('s') or c.get('st')}")
    lines += ["", "## Apps published on the server"]
    for name, v in sorted(apps.items()):
        lines.append(f"- {name}: {v[1] if isinstance(v, (list, tuple)) and len(v) > 1 else v}")
    lines += ["", "## Disks"]
    for d in disks:
        lines.append(f"- {d.get('n') or d.get('name') or d.get('dev')}: {d.get('size') or ''} {d.get('h') or ''}".rstrip())
    lines += ["", "## Where things are", f"- Agent code: {Path(__file__).resolve().parent}",
              "- Library: ~/Books, ~/Movies, ~/Music; apps: <agent>/apps", "- Backups: see Server > Backups", "- Handoff: docs/LINUX-SERVER-HANDOFF.md"]
    return "\n".join(lines) + "\n"


def home_line(hour: int, new_episodes: int = 0, new_chapters: int = 0, next_event: str = "", finishing: int = 0) -> dict[str, str]:
    """J1: the living Home header - a greeting for the time of day and one line of what matters now."""
    greet = ("Good night" if hour < 5 else "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening")
    bits = []
    if new_episodes:
        bits.append(f"{new_episodes} new episode{'s' if new_episodes != 1 else ''}")
    if new_chapters:
        bits.append(f"{new_chapters} new chapter{'s' if new_chapters != 1 else ''}")
    if finishing:
        bits.append(f"{finishing} download{'s' if finishing != 1 else ''} finishing")
    if next_event:
        bits.append(next_event)
    return {"greeting": greet, "line": " · ".join(bits) if bits else "All quiet", "full": greet + (" · " + " · ".join(bits) if bits else "")}
