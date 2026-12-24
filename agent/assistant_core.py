"""The assistant's loop (plan §2.1, §2.6, §2.5 nightly): collect events -> learn habits -> decide -> act/suggest.

`Assistant(db, svc)` is pure orchestration; `svc` supplies the real services (routes_assistant.RealServices) or fakes
(tests). One `tick()` every minute: collect new events from every source, and every few minutes predict and decide.
`nightly()` once a day writes the "what I learned" note with the local AI (plain text if no model answers).
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import assistant_actions as acts
import assistant_rules
import jsonfile
from assistant_db import AssistantDB
from assistant_habits import HABIT_KINDS, Habits, recent_keys
from taste import Taste

RELEARN_S = 30 * 60
DECIDE_S = 5 * 60
SUGGESTION_TTL_S = 6 * 3600
NIGHTLY_HOUR = 4


class Assistant:
    def __init__(self, db: AssistantDB, svc: Any, state_path: Path | None = None) -> None:  # noqa: ANN401
        self.db, self.svc = db, svc
        self.state_path = state_path
        self.state: dict[str, Any] = self._load_state()
        self.habits: Habits | None = None
        self._learned_at = 0.0
        self._decided_at = 0.0
        self._saved = ""
        self.last_error = ""

    # ------------------------------------------------------------------ small persistent cursor state
    def _load_state(self) -> dict[str, Any]:
        if self.state_path and self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        return {"playing": [], "book_at": 0, "qb_added": 0, "qb_done": [], "ha": {}}

    def _save_state(self) -> None:
        if self.state_path:
            text = json.dumps(self.state)
            if text != self._saved:   # every minute, and usually nothing changed
                jsonfile.write(self.state_path, text)
                self._saved = text

    # ------------------------------------------------------------------ 1. collect
    def collect(self) -> int:
        """Pull new events from every source. Each source is optional: a failing one never stops the others."""
        n = 0
        for fn in (self._c_jellyfin, self._c_reading, self._c_downloads, self._c_home):
            try:
                n += fn()
            except Exception as e:  # noqa: BLE001 - one source down (Jellyfin restarting, HA offline) is normal
                self.last_error = f"{fn.__name__}: {str(e)[:150]}"
        self._save_state()
        return n

    def _c_jellyfin(self) -> int:
        now_playing = self.svc.jf_now_playing() or []
        keys = []
        n = 0
        for p in now_playing:
            title = p.get("series") or p.get("title") or ""
            key = f"{p.get('user')}|{title}"
            keys.append(key)
            if key not in self.state["playing"]:
                self.db.add_event("watch", title, p.get("title", ""), "jellyfin",
                                  {"device": p.get("device"), "episode": p.get("title"), "user": p.get("user")})
                n += 1
        self.state["playing"] = keys
        return n

    def _c_reading(self) -> int:
        st = self.svc.books_state() or {}
        last = float(self.state.get("book_at") or 0)
        titles = self.svc.reading_titles()          # {iid: (kind, title)} - books by title, manga by series name
        newest = last
        n = 0
        seen: set[tuple[str, str]] = set()
        for iid, pos in (st.get("pos") or {}).items():
            at = float((pos or {}).get("at") or 0) / (1000 if float((pos or {}).get("at") or 0) > 1e12 else 1)
            if at <= last:
                continue
            newest = max(newest, at)
            kind, title = titles.get(iid, ("read_book", iid))
            source = "reader"
            # 2026-12-01 (owner: "the agent should also see the audiobooks I hear through the watch etc., synced through
            # the tunnel or Wi-Fi"): an audio place (has "ms") is listening, from the phone OR the watch - both save into
            # this same state. A bare audiobook is keyed by its audiobook id: name it from the audiobook list.
            if "ms" in (pos or {}):
                kind, source = "listen", "audio"
                if title == iid:
                    title = self.svc.audiobook_titles().get(iid, iid)
            if (kind, title) in seen:           # one event per series per poll, not one per page
                continue
            seen.add((kind, title))
            self.db.add_event(kind, title, iid, source, {"progress": (pos or {}).get("f"),
                                                         "ms": (pos or {}).get("ms")}, ts=at)
            n += 1
        if last == 0:                            # first run: don't replay the whole history as "now"
            n = 0
        self.state["book_at"] = newest
        return n

    def _c_downloads(self) -> int:
        n = 0
        last = float(self.state.get("qb_added") or 0)
        done = dict.fromkeys(self.state.get("qb_done") or [])     # in order, so the cap below drops the oldest
        newest = last
        for t in self.svc.qb_torrents() or []:
            added = float(t.get("added_on") or 0)
            if added > last and last:
                self.db.add_event("download_added", t.get("name", "")[:200], t.get("category", ""), "qbittorrent")
                n += 1
            newest = max(newest, added)
            h = str(t.get("hash") or "")
            if float(t.get("progress") or 0) >= 1 and h and h not in done:
                if last:
                    self.db.add_event("download_done", t.get("name", "")[:200], t.get("category", ""), "qbittorrent")
                    n += 1
                done[h] = None
        self.state["qb_added"] = newest
        self.state["qb_done"] = list(done)[-3000:]
        return n

    def _c_home(self) -> int:
        n = 0
        prev: dict[str, str] = self.state.get("ha") or {}
        cur: dict[str, str] = {}
        for s in self.svc.ha_states() or []:
            eid = str(s.get("entity_id") or "")
            if not eid.startswith(("light.", "switch.", "media_player.", "binary_sensor.", "person.")):
                continue
            state = str(s.get("state") or "")
            cur[eid] = state
            if eid in prev and prev[eid] != state:
                if eid.startswith(("light.", "switch.")) and state in ("on", "off"):
                    self.db.add_event("light_on" if state == "on" else "light_off", eid, state, "homeassistant")
                elif eid.startswith("person."):
                    self.db.add_event("presence", eid, state, "homeassistant")
                elif eid.startswith("media_player.") and state == "playing":
                    attrs = s.get("attributes") or {}
                    self.db.add_event("music", str(attrs.get("media_title") or eid), eid, "homeassistant")
                else:
                    self.db.add_event("sensor", eid, state, "homeassistant")
                n += 1
        self.state["ha"] = cur
        return n

    # ------------------------------------------------------------------ 2. learn
    def learn(self, force: bool = False) -> Habits:
        if force or self.habits is None or time.time() - self._learned_at > RELEARN_S:
            self.habits = Habits().learn(self.db.events_of(HABIT_KINDS, time.time() - 180 * 86400, 200000))
            self._learned_at = time.time()
        return self.habits

    # ------------------------------------------------------------------ 3. decide
    def decide(self, now: float | None = None) -> dict[str, int]:
        now = now or time.time()
        cfg = self.db.settings()
        self.db.expire_suggestions(now - SUGGESTION_TTL_S)
        # 2026-12-06 (owner): downloads that already happen on their own are never suggested; clear old cards once.
        for s in self.db.suggestions():
            if s["action"] in ("prepare_manga", "prepare_series"):
                self.db.decide_suggestion(int(s["id"]), "dismissed")
        if cfg.get("paused"):
            return {"done": 0, "suggested": 0}
        habits = self.learn()
        recent = recent_keys(self.db.events_of(HABIT_KINDS, now - 3600, 50), now)
        hour = time.localtime(now).tm_hour
        q0, q1 = (cfg.get("quiet_hours") or [1, 7])[:2]
        quiet = (q0 <= hour < q1) if q0 <= q1 else (hour >= q0 or hour < q1)
        done = suggested = 0
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        taste = Taste(self.db.ratings())  # owner's 👎: never suggested or done automatically
        todo: list[tuple[str, dict[str, Any], float, str, str]] = []
        for p in habits.predict(now, recent):
            mapped = acts.from_prediction(p, self.svc.resolve)
            if not mapped:
                continue
            name, args = mapped
            if args.get("title") and taste.disliked(title=str(args["title"])):
                continue
            todo.append((name, args, float(p["confidence"]), p["why"],
                         f"{name}|{args.get('title') or args.get('entity') or ''}|{day}"))
        try:  # phase 4 self-healing + disk forecast (assistant_rules.py)
            parked = {str(a["args"].get("hash")) for a in self.db.actions(now - 30 * 86400, 2000)
                      if a["action"] == "torrent_park" and not a["undone"]}
            todo += assistant_rules.proposals(self.svc, self.state, now, taste, parked)
        except Exception as e:  # noqa: BLE001 - a broken rule never stops the habits
            self.last_error = f"rules: {str(e)[:150]}"
        ran = self.db.action_keys(now - 86400)
        for name, args, conf, why, key in todo:
            action = acts.CATALOG[name]
            level = (cfg.get("autonomy") or {}).get(action.area, "suggest")
            if level == "off" or (quiet and action.area in ("home", "music", "power")):
                continue
            can_auto = (level in ("auto", "full") and action.risk == "safe" and action.run is not None
                        and conf >= float(cfg["auto_threshold"]) and self.db.trust(action.area) >= 0.8
                        and self.db.auto_today() < int(cfg["max_auto_per_day"])
                        and key not in ran)
            if can_auto:
                self.run(name, args, conf, why, key)
                ran.add(key)
                done += 1
            elif conf >= float(cfg["suggest_threshold"]) and len(self.db.suggestions()) < int(cfg["max_suggestions"]):
                if self.db.add_suggestion(name, args, action.area, conf, why, key):
                    suggested += 1
        return {"done": done, "suggested": suggested}

    def run(self, name: str, args: dict[str, Any], conf: float, why: str, key: str = "") -> dict[str, Any]:
        action = acts.CATALOG[name]
        try:
            result = action.run(self.svc, args) if action.run else {"shown": True}
            ok = True
        except Exception as e:  # noqa: BLE001 - logged, never raised into the loop
            result, ok = {"error": str(e)[:200]}, False
        aid = self.db.add_action(name, args, action.area, conf, why, result, ok, key)
        return {"id": aid, "ok": ok, "result": result, "text": action.describe(args)}

    def accept(self, sid: int) -> dict[str, Any]:
        s = self.db.suggestion(sid)
        if not s or not self.db.take_suggestion(sid):
            raise ValueError("that suggestion is gone")
        return self.run(s["action"], s["args"], float(s["confidence"]), "you said yes: " + str(s["why"]), s["key"] or "")

    def dismiss(self, sid: int) -> None:
        self.db.decide_suggestion(sid, "dismissed")

    def undo(self, aid: int) -> dict[str, Any]:
        a = self.db.action(aid)
        if not a or a["undone"]:
            raise ValueError("nothing to undo")
        action = acts.CATALOG.get(a["action"])
        out = {"undone": True}
        if action and action.undo and isinstance(a["result"], dict):
            out = action.undo(self.svc, a["args"], a["result"])
        self.db.mark_action(aid, undone=True, feedback=-1)
        return out

    # ------------------------------------------------------------------ 4. nightly note
    def nightly(self, force: bool = False, now: float | None = None) -> dict[str, Any] | None:
        now = now or time.time()
        day = time.strftime("%Y-%m-%d", time.localtime(now - 86400))
        if not force and (time.localtime(now).tm_hour < NIGHTLY_HOUR or self.db.last_note_day() == day):
            return None
        evs = self.db.events(now - 86400, limit=20000)
        counts: dict[str, int] = {}
        subjects: dict[str, int] = {}
        for e in evs:
            counts[e["kind"]] = counts.get(e["kind"], 0) + 1
            if e["subject"]:
                subjects[f"{e['kind']}: {e['subject']}"] = subjects.get(f"{e['kind']}: {e['subject']}", 0) + 1
        top_today = sorted(subjects.items(), key=lambda kv: -kv[1])[:12]
        habits = self.learn(force=True).top(12)
        acts_today = self.db.actions(now - 86400)
        sugg = self.db.suggestions("accepted", 50) + self.db.suggestions("dismissed", 50)
        stats = {"counts": counts, "top": top_today, "habits": habits, "actions": len(acts_today),
                 "undone": sum(1 for a in acts_today if a["undone"]), "suggestions_decided": len(sugg)}
        try:   # plan 8.3: what was on the owner's screens yesterday (screen recall captions), for the note
            seen = [c for c in (self.svc.screen_captions(now - 86400, 40) or []) if c and c != "-"]
            if seen:
                stats["screens"] = seen
        except Exception:  # noqa: BLE001 - recall off or not set up
            pass
        text = ""
        try:
            prompt = ("You are the owner's home assistant. In at most 8 short bullet points in simple English, say what "
                      "you learned about his habits from today's activity and what you will prepare tomorrow. Be specific "
                      "(titles, times). 'screens' are short descriptions of what was on his computer screens. Data: "
                      + json.dumps(stats)[:6000])
            r = self.svc.llm([{"role": "user", "content": prompt}])
            text = str((r or {}).get("text") or "").strip()
        except Exception:  # noqa: BLE001 - the note still gets written without a model
            text = ""
        if not text:
            lines = [f"- {k}: {v} times" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])]
            lines += [f"- habit: {h['kind']} {h['subject']} ({h['when']})" for h in habits[:6]]
            text = "\n".join(lines) or "- Not much happened yesterday."
        self.db.add_note(day, text, stats)
        return {"day": day, "text": text, "stats": stats}

    # ------------------------------------------------------------------ the loop body
    def tick(self, now: float | None = None) -> dict[str, Any]:
        now = now or time.time()
        out: dict[str, Any] = {"collected": self.collect()}
        if now - self._decided_at >= DECIDE_S:
            self._decided_at = now
            out.update(self.decide(now))
        try:
            note = self.nightly(now=now)
            if note:
                out["note"] = note["day"]
        except Exception as e:  # noqa: BLE001
            self.last_error = f"nightly: {str(e)[:150]}"
        return out
