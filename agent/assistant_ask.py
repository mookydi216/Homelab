"""Talking to the assistant (plan phase 5, voice): the phone turns speech into text (Android speech recognition, as
in the AI chat) and reads the answer aloud; this file decides what plain words mean.

  "send me / give me / find the dentist invoice"  -> the file concierge (routes_find.fetch_text)
  "remember that my sister is called Ana"         -> a fact the assistant keeps (used in its answers and notes)
  "I only watch anime in English dub" / "never suggest horror" -> a rule the assistant keeps (and shows under How I behave)
  "pause" / "stop helping" / "resume"             -> the pause switch
  "what did you do (today)?"                      -> the "What I did" log, in words
  "what have you learned?"                        -> the last nightly note
  "this is school" / "I'm at work"                 -> saves the phone's current position as a named place
  "where am I?"                                   -> the phone's place, activity, battery, steps (assistant_sensors.py)
  "movie night" / "what film should I watch?"     -> 3 unwatched films from the library, picked by taste (plan 8.2)
  anything else                                   -> the local AI, told the facts and habits it knows
"""

from __future__ import annotations

import re
from typing import Any

_FETCH = re.compile(r"^\s*(?:please\s+)?(?:can you\s+|could you\s+)?(?:send|give|get|find|fetch|bring|show)\s+(?:me\s+)?(.+)$", re.I)
_REMEMBER = re.compile(r"^\s*(?:please\s+)?remember(?:\s+that)?\s+(.+)$", re.I)
_PAUSE = re.compile(r"^\s*(?:pause|stop helping|be quiet|take a break)\b", re.I)
_RESUME = re.compile(r"^\s*(?:resume|start helping|carry on|you can help again)\b", re.I)
_DID = re.compile(r"\bwhat (?:did|have) you (?:do|done)\b", re.I)
_LEARNED = re.compile(r"\bwhat (?:did|have) you learn(?:ed|t)?\b", re.I)
_MOVIE = re.compile(r"\bmovie night\b|\bfilm night\b|\bwhat (?:film|movie) (?:should|could|can) (?:i|we) watch\b|"
                    r"\bpick (?:a|me a|us a) (?:film|movie)\b|\bsomething to watch tonight\b", re.I)
_PLACE = re.compile(r"^\s*(?:please\s+)?(?:this is|i'?m at|i am at|save (?:this|here) as|remember (?:this|here) as)\s+(?:my\s+|the\s+)?([a-z][\w' -]{1,30}?)\s*[.!]?$", re.I)
_WHERE = re.compile(r"\bwhere (?:am i|are we)\b|\bwhat(?:'s| is) my (?:location|position)\b|\bhow(?:'s| is) my phone\b", re.I)
_RULE = re.compile(r"^\s*(?:from now on[, ]+|please\s+)?(?:i\s+)?(?:only\s+(?:watch|want|read|listen)|never\s+(?:suggest|show|download|offer|play)|always\s+(?:use|pick|download|play|choose)|don'?t\s+(?:suggest|show|download|offer))\b.{3,}$", re.I)
_FILEY = re.compile(r"\b(file|photo|picture|pic|document|pdf|invoice|receipt|manual|book|apk|zip|video|screenshot|letter|contract)s?\b", re.I)


def intent(text: str) -> tuple[str, str]:
    """-> (kind, argument). kind: fetch | remember | rule | pause | resume | did | learned | movie | place | where |
    where_was | stats | chat."""
    t = str(text or "").strip()
    m = _REMEMBER.match(t)
    if m and not _PLACE.match(t):   # "remember this as school" saves a place, not a fact
        return "remember", m.group(1).strip().rstrip(".")
    if _PAUSE.match(t):
        return "pause", ""
    if _RESUME.match(t):
        return "resume", ""
    if _LEARNED.search(t):
        return "learned", ""
    if _RULE.match(t):
        return "rule", t.rstrip(".")
    if _MOVIE.search(t):
        return "movie", ""
    m = _PLACE.match(t)
    if m and m.group(1).strip().lower() not in ("sorry", "fine", "good", "ok", "okay", "tired", "bored", "here"):
        return "place", m.group(1).strip().lower()
    if _WHERE.search(t):
        return "where", ""
    import assistant_stats
    if assistant_stats.is_where(t):
        return "where_was", ""
    if assistant_stats.is_stats(t):
        return "stats", t
    if _DID.search(t):
        return "did", ""
    m = _FETCH.match(t)
    if m and (_FILEY.search(t) or re.match(r"^\s*(?:send|give|fetch|bring)", t, re.I)):
        return "fetch", m.group(1).strip().rstrip("?.")
    return "chat", t


def fact_key(text: str) -> str:
    """A short stable key for a remembered sentence ("my sister is called Ana" -> "my sister")."""
    m = re.match(r"^\s*(my|our|the)\s+([\w' -]{2,40}?)\s+(?:is|are|was|lives|works|likes|has)\b", text, re.I)
    if m:
        return f"{m.group(1).lower()} {m.group(2).strip().lower()}"
    return " ".join(re.findall(r"[a-z0-9]+", text.lower())[:6])


def did_text(actions: list[dict[str, Any]]) -> str:
    if not actions:
        return "I haven't done anything by myself today."
    lines = [str(a.get("text") or a.get("action")) + (" (undone)" if a.get("undone") else "") for a in actions[:6]]
    more = f" And {len(actions) - 6} more." if len(actions) > 6 else ""
    return "Today I: " + "; ".join(lines) + "." + more


def chat_prompt(question: str, facts: list[dict[str, Any]], habits: list[dict[str, Any]], here: str = "") -> str:
    known = "; ".join(f"{f['key']}: {f['value']}" for f in facts[:30]) or "nothing yet"
    hab = "; ".join(f"{h['kind']} {h['subject']} {h.get('when', '')}".strip() for h in habits[:10]) or "none yet"
    return ("You are the owner's home assistant on his Homelab server. Answer in at most 3 short sentences of plain "
            "English, friendly and direct; it will be read aloud. What you know about him: " + known +
            ". His habits: " + hab + (". Right now: " + here if here else "") + ". Question: " + question)


def movie_picks(films: list[dict[str, Any]], liked_genres: dict[str, int], disliked: Any = None, n: int = 3) -> list[dict[str, Any]]:  # noqa: ANN401
    """Unwatched films, best first: genres of films the owner liked count most, then the community rating.
    `disliked(title) -> bool` drops 👎 titles."""
    def score(f: dict[str, Any]) -> float:
        g = sum(liked_genres.get(x, 0) for x in f.get("genres") or [])
        return g * 2 + float(f.get("community_rating") or 0) + (1 if f.get("favorite") else 0)
    pool = [f for f in films if not f.get("played") and float(f.get("played_pct") or 0) < 50
            and not (disliked and disliked(str(f.get("name") or "")))]
    return sorted(pool, key=lambda f: -score(f))[:n]


def movie_text(picks: list[dict[str, Any]]) -> str:
    if not picks:
        return "I couldn't find an unwatched film in the library. Want me to suggest one to download?"
    names = [f"{p.get('name')}" + (f" ({p.get('year')})" if p.get("year") else "") for p in picks]
    return "For movie night: " + ", ".join(names[:-1]) + (" or " if len(names) > 1 else "") + names[-1] + ". Tap one to open it."
