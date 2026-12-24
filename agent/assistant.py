"""The home assistant: plain commands for lights and scenes work by themselves (no AI needed, fast on a small server);
anything else goes to the local AI if the `assistant` feature is on."""

from __future__ import annotations

import re
import time
from typing import Any, Callable

import home as home_mod
from localai import Disabled, LocalAI, Unavailable

COLOR_RE = "|".join(sorted((re.escape(k) for k in home_mod.NAMES), key=len, reverse=True))


class Assistant:
    def __init__(self, home: home_mod.Home, ai: LocalAI | None = None, now: Callable[[], float] = time.time) -> None:
        self.home, self.ai, self.now = home, ai, now

    def ask(self, text: str, speak_lang: str = "") -> dict[str, Any]:
        t = " ".join(text.lower().replace("'", "").split())
        if not t:
            raise ValueError("say or type something")
        for rule in (self._scene, self._state, self._lights, self._time):
            r = rule(t)
            if r:
                return r
        return self._llm(text)

    # -- rules
    def _targets(self, t: str) -> tuple[str, list[str]]:
        if re.search(r"\b(everything|all (the )?lights|every light|whole house)\b", t):
            return "all", list(self.home.state["devices"])
        return self.home.resolve(t)

    def _scene(self, t: str) -> dict[str, Any] | None:
        for name in sorted(self.home.state["scenes"], key=len, reverse=True):
            n = name.lower()
            if re.search(rf"\b{re.escape(n)}\b", t) and re.search(r"\b(scene|mode|activate|start|set|apply|run|good ?night|movie)\b", t + " scene" if t.strip() == n else t):
                self.home.apply_scene(name)
                return {"reply": f"{name} is on.", "actions": [{"scene": name}], "by": "rules"}
        return None

    def _lights(self, t: str) -> dict[str, Any] | None:
        on = re.search(r"\b(turn|switch|put|set)?\s*(on|off)\b", t)
        m_pct = re.search(r"\b(\d{1,3})\s*(%|percent)", t) or re.search(r"\b(?:brightness|dim|set)\b.*?\bto (\d{1,3})\b", t)
        col = re.search(rf"\b({COLOR_RE})\b", t)
        rel = re.search(r"\b(brighter|brighten|dimmer|dim|darker|lower|raise|increase|decrease)\b", t)
        verbs = bool(re.search(r"\b(turn|switch|set|make|dim|brighten|lights?|lamp|put|everything|all)\b", t))
        if not verbs or not (on or m_pct or col or rel):
            return None
        kind, ids = self._targets(t)
        if not ids:
            return None
        kw: dict[str, Any] = {}
        if m_pct:
            kw["bri"] = int(m_pct.group(1))
        elif rel:
            up = rel.group(1) in ("brighter", "brighten", "raise", "increase")
            for i in ids:
                cur = self.home.device_state(i).get("bri") or 50
                self.home.set(i, bri=max(5, min(100, cur + (25 if up else -25))))
            return {"reply": "Done.", "actions": [{"devices": ids, "relative": "up" if up else "down"}], "by": "rules"}
        if col:
            kw["color"] = col.group(1)
        if on and not m_pct:
            kw["on"] = on.group(2) == "on"
        if not kw:
            return None
        for i in ids:
            self.home.set(i, **kw)
        what = "everything" if kind == "all" else self.home.state["devices"][ids[0]]["name"] if kind == "device" else "the lights"
        return {"reply": f"OK, {what}.", "actions": [{"devices": ids, **kw}], "by": "rules"}

    def _state(self, t: str) -> dict[str, Any] | None:
        m = re.match(r"^(?:is|are) (?:the )?(.+?) (on|off)\??$", t) or re.match(r"^(?:is|are) (?:the )?(.+?) (?:turned |switched )?(on|off)\??$", t)
        if m:
            kind, ids = self._targets(m.group(1))
            if ids:
                states = [self.home.device_state(i)["on"] for i in ids]
                if None in states:
                    return {"reply": "I can't tell right now.", "actions": [], "by": "rules"}
                yes = [s for s in states if s]
                return {"reply": ("Yes." if len(yes) == len(states) else "No." if not yes else f"{len(yes)} of {len(states)} are on.") if m.group(2) == "on"
                        else ("Yes." if not yes else "No."), "actions": [], "by": "rules"}
        if re.search(r"\bhow many lights are on\b", t):
            n = sum(1 for i in self.home.state["devices"] if self.home.device_state(i)["on"])
            return {"reply": f"{n} on.", "actions": [], "by": "rules"}
        return None

    def _time(self, t: str) -> dict[str, Any] | None:
        if re.search(r"\bwhat time is it\b|\bwhats the time\b|\bthe time\b$", t):
            return {"reply": "It is " + time.strftime("%H:%M", time.localtime(self.now())) + ".", "actions": [], "by": "rules"}
        if re.search(r"\bwhat(s| is) (the )?(date|day)\b|\bwhat day is it\b", t):
            return {"reply": time.strftime("It is %A, %d %B.", time.localtime(self.now())), "actions": [], "by": "rules"}
        return None

    def _llm(self, text: str) -> dict[str, Any]:
        if self.ai is None:
            return {"reply": "I only understand light and scene commands.", "actions": [], "by": "rules"}
        devs = ", ".join(f"{d['name']} ({d['room'] or 'no room'})" for d in self.home.state["devices"].values()) or "none"
        sys_msg = ("You are a short, friendly home assistant. Answer in one or two sentences, plain text, no markdown. "
                   f"Time: {time.strftime('%A %H:%M', time.localtime(self.now()))}. Lights you can control with commands like 'turn on the desk lamp': {devs}.")
        try:
            r = self.ai.chat("assistant", [{"role": "system", "content": sys_msg}, {"role": "user", "content": text[:1000]}], max_tokens=200)
        except Disabled:
            return {"reply": "I can control lights and scenes. Turn on the AI in Settings to chat with me.", "actions": [], "by": "rules"}
        except Unavailable as e:
            return {"reply": "The AI is not reachable right now.", "actions": [], "error": str(e), "by": "rules"}
        return {"reply": r["text"], "actions": [], "by": r["where"]}


# --------------------------------------------------------------------------- status helpers
BY_WORDS = {"rules": "quick command", "pc": "the big PC", "server": "this server", "local": "this server"}


def by_word(by: str) -> str:
    """A friendly word for who answered an assistant request."""
    b = str(by or "")
    return BY_WORDS.get(b, b or "unknown")


def answer_line(result: dict[str, Any]) -> str:
    """One line for an assistant answer: reply plus who handled it and any error."""
    r = result or {}
    line = str(r.get("reply") or "")[:90]
    if r.get("error"):
        line += f" (error: {str(r['error'])[:50]})"
    return f"{line} - by {by_word(r.get('by'))}"


def action_word(action: dict[str, Any]) -> str:
    """Describe one assistant action in plain words."""
    a = action or {}
    if "scene" in a:
        return f"scene {a['scene']}"
    if "devices" in a:
        n = len(a["devices"] or [])
        what = "everything" if n > 1 else "a light"
        if a.get("bri") is not None:
            return f"set {what} brightness {a['bri']}"
        if a.get("color"):
            return f"set {what} colour {a['color']}"
        if "on" in a:
            return f"turn {what} {'on' if a['on'] else 'off'}"
        if a.get("relative"):
            return f"make {what} {a['relative']}"
        return f"changed {what}"
    return "did something"


def actions_text(actions: list[dict[str, Any]]) -> str:
    """All of an answer's actions as readable text, or 'nothing to do'."""
    words = [action_word(a) for a in (actions or [])]
    return "; ".join(words) if words else "nothing to do"


def assistant_summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Count quick-command vs AI answers for a status card."""
    rows = results or []
    rules = sum(1 for r in rows if r.get("by") == "rules")
    return {"total": len(rows), "rules": rules, "ai": len(rows) - rules,
            "text": f"{rules} quick, {len(rows) - rules} by AI"}
