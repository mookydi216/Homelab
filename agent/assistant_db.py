"""The assistant's memory: one local SQLite file (owner 2026-11-30, docs/AUTONOMOUS-ASSISTANT-PLAN.md §2.2).

Tables
  events       what happened (watch, read, download, light, app, voice, ...) with its context
  suggestions  what the assistant proposes (pending / accepted / dismissed / expired)
  actions      what it did by itself, why, how sure it was, and whether the owner undid it or gave feedback
  rules        owner rules and learned rules (only enabled ones are used)
  facts        things the owner told it ("my sister's birthday is ...")
  notes        nightly "what I learned" notes
  settings     autonomy dial per area, budgets, pause switch
Nothing leaves the server. `forget()` wipes everything learned.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, ts REAL, source TEXT, kind TEXT, subject TEXT,
    value TEXT, context TEXT);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS events_kind ON events(kind, subject);
CREATE TABLE IF NOT EXISTS suggestions(id INTEGER PRIMARY KEY, ts REAL, action TEXT, args TEXT, area TEXT,
    confidence REAL, why TEXT, state TEXT DEFAULT 'pending', key TEXT, decided REAL);
CREATE INDEX IF NOT EXISTS sugg_state ON suggestions(state, ts);
CREATE TABLE IF NOT EXISTS actions(id INTEGER PRIMARY KEY, ts REAL, action TEXT, args TEXT, area TEXT,
    confidence REAL, why TEXT, result TEXT, ok INTEGER, undone INTEGER DEFAULT 0, feedback INTEGER DEFAULT 0, key TEXT);
CREATE INDEX IF NOT EXISTS actions_ts ON actions(ts);
CREATE TABLE IF NOT EXISTS rules(id INTEGER PRIMARY KEY, ts REAL, text TEXT, rule TEXT, enabled INTEGER DEFAULT 0,
    learned INTEGER DEFAULT 0, hits INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS facts(key TEXT PRIMARY KEY, value TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, ts REAL, day TEXT, text TEXT, stats TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS ratings(kind TEXT, key TEXT, title TEXT, rating INTEGER, ts REAL, PRIMARY KEY(kind, key));
CREATE TABLE IF NOT EXISTS kept(id INTEGER PRIMARY KEY, ts REAL, kind TEXT, key TEXT, title TEXT, info TEXT);
"""

# Areas and their starting autonomy (owner: media & downloads automatic-safe, home suggest, security ask).
LEVELS = ("off", "suggest", "auto", "full")
DEFAULT_SETTINGS: dict[str, Any] = {
    "fast_lane": False,                   # A4 SSD fast lane (2026-12-08: was missing here, so the switch never saved)
    "paused": False,                      # learning + actions paused (holiday, guests)
    "autonomy": {"media": "auto", "downloads": "auto", "reading": "auto", "home": "suggest", "power": "suggest",
                 "server": "auto", "music": "suggest", "security": "off"},
    "auto_threshold": 0.7,                # confidence needed to act by itself
    "suggest_threshold": 0.35,            # confidence needed to suggest
    "max_auto_per_day": 30,               # budget: automatic actions per day
    "max_suggestions": 5,                 # pending suggestions shown at once
    "quiet_hours": [1, 7],                # no suggestions / home actions between these hours
    "heavy_only_idle": True,              # heavy work (encodes, sweeps) waits while something is playing (assistant_presence.py)
    "heavy_override_until": 0,            # epoch: "run heavy work now" until then
    "places": [],                         # named places [{name, lat, lon, radius}] (assistant_sensors.py)
    "sensor_latest_watch": {},            # the watch's newest sample (position, battery, steps, heart rate)
    "sensor_latest": {},                  # the newest phone sample (position, battery, steps, ...); overwritten each time
}


class AssistantDB:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
            self._db.commit()

    # ------------------------------------------------------------------ helpers
    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur

    def _rows(self, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    # ------------------------------------------------------------------ settings
    def settings(self) -> dict[str, Any]:
        out = json.loads(json.dumps(DEFAULT_SETTINGS))
        for r in self._rows("SELECT key, value FROM settings"):
            try:
                val = json.loads(r["value"])
            except ValueError:
                continue
            if r["key"] == "autonomy" and isinstance(val, dict):
                out["autonomy"].update({k: v for k, v in val.items() if v in LEVELS})
            else:
                out[r["key"]] = val
        return out

    def set_setting(self, key: str, value: Any) -> None:  # noqa: ANN401
        if key not in DEFAULT_SETTINGS:
            raise ValueError(f"unknown setting {key}")
        if key == "autonomy":
            if not isinstance(value, dict) or any(v not in LEVELS for v in value.values()):
                raise ValueError("autonomy levels: " + ", ".join(LEVELS))
            value = {**self.settings()["autonomy"], **value}
        self._exec("INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)", (key, json.dumps(value)))

    # ------------------------------------------------------------------ events
    def add_event(self, kind: str, subject: str = "", value: str = "", source: str = "", context: dict | None = None,
                  ts: float | None = None) -> int:
        cur = self._exec("INSERT INTO events(ts, source, kind, subject, value, context) VALUES(?,?,?,?,?,?)",
                         (ts or time.time(), source[:40], kind[:40], subject[:300], str(value)[:300],
                          json.dumps(context or {})[:2000]))
        return int(cur.lastrowid)

    def events_of(self, kinds: tuple[str, ...], since: float = 0, limit: int = 500) -> list[dict[str, Any]]:
        """{ts, kind, subject} of these kinds only, newest first: the sensor rows far outnumber the ones habits need."""
        marks = ",".join("?" * len(kinds))
        return self._rows(f"SELECT ts, kind, subject FROM events WHERE ts>=? AND kind IN ({marks}) ORDER BY ts DESC LIMIT ?",  # noqa: S608
                          (since, *kinds, limit))

    def count_events(self, since: float) -> int:
        return int(self._rows("SELECT COUNT(*) n FROM events WHERE ts>=?", (since,))[0]["n"])

    def events(self, since: float = 0, kind: str = "", limit: int = 500) -> list[dict[str, Any]]:
        if kind:
            return self._rows("SELECT * FROM events WHERE ts>=? AND kind=? ORDER BY ts DESC LIMIT ?", (since, kind, limit))
        return self._rows("SELECT * FROM events WHERE ts>=? ORDER BY ts DESC LIMIT ?", (since, limit))

    # ------------------------------------------------------------------ suggestions
    def add_suggestion(self, action: str, args: dict, area: str, confidence: float, why: str, key: str) -> int | None:
        """One pending suggestion per key: the same idea is not repeated while it waits, or for a day after a yes or a no."""
        recent = self._rows("SELECT id, state, decided FROM suggestions WHERE key=? ORDER BY ts DESC LIMIT 1", (key,))
        if recent and (recent[0]["state"] == "pending"
                       or (recent[0]["state"] in ("dismissed", "accepted") and time.time() - float(recent[0]["decided"] or 0) < 86400)):
            return None
        cur = self._exec("INSERT INTO suggestions(ts, action, args, area, confidence, why, key) VALUES(?,?,?,?,?,?,?)",
                         (time.time(), action, json.dumps(args), area, round(confidence, 3), why[:300], key))
        return int(cur.lastrowid)

    def suggestions(self, state: str = "pending", limit: int = 20) -> list[dict[str, Any]]:
        rows = self._rows("SELECT * FROM suggestions WHERE state=? ORDER BY confidence DESC, ts DESC LIMIT ?", (state, limit))
        for r in rows:
            r["args"] = json.loads(r["args"] or "{}")
        return rows

    def suggestion(self, sid: int) -> dict[str, Any] | None:
        rows = self._rows("SELECT * FROM suggestions WHERE id=?", (sid,))
        if not rows:
            return None
        rows[0]["args"] = json.loads(rows[0]["args"] or "{}")
        return rows[0]

    def decide_suggestion(self, sid: int, state: str) -> None:
        self._exec("UPDATE suggestions SET state=?, decided=? WHERE id=?", (state, time.time(), sid))

    def take_suggestion(self, sid: int) -> bool:
        """Accept it if it is still pending; False for the second of two taps, so an action never runs twice."""
        return self._exec("UPDATE suggestions SET state='accepted', decided=? WHERE id=? AND state='pending'", (time.time(), sid)).rowcount == 1

    def expire_suggestions(self, older_than: float) -> int:
        return self._exec("UPDATE suggestions SET state='expired', decided=? WHERE state='pending' AND ts<?",
                          (time.time(), older_than)).rowcount

    # ------------------------------------------------------------------ actions
    def add_action(self, action: str, args: dict, area: str, confidence: float, why: str, result: Any, ok: bool,
                   key: str = "") -> int:
        cur = self._exec("INSERT INTO actions(ts, action, args, area, confidence, why, result, ok, key) "
                         "VALUES(?,?,?,?,?,?,?,?,?)",
                         (time.time(), action, json.dumps(args), area, round(confidence, 3), why[:300],
                          json.dumps(result)[:2000], 1 if ok else 0, key))
        return int(cur.lastrowid)

    def actions(self, since: float = 0, limit: int = 100) -> list[dict[str, Any]]:
        return self._parsed(self._rows("SELECT * FROM actions WHERE ts>=? ORDER BY ts DESC LIMIT ?", (since, limit)))

    @staticmethod
    def _parsed(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for r in rows:
            r["args"] = json.loads(r["args"] or "{}")
            try:
                r["result"] = json.loads(r["result"] or "null")
            except ValueError:
                pass
        return rows

    def action(self, aid: int) -> dict[str, Any] | None:
        rows = self._parsed(self._rows("SELECT * FROM actions WHERE id=?", (aid,)))
        return rows[0] if rows else None

    def action_keys(self, since: float) -> set[str]:
        return {r["key"] for r in self._rows("SELECT DISTINCT key FROM actions WHERE ts>=?", (since,)) if r["key"]}

    def mark_action(self, aid: int, undone: bool | None = None, feedback: int | None = None) -> None:
        if undone is not None:
            self._exec("UPDATE actions SET undone=? WHERE id=?", (1 if undone else 0, aid))
        if feedback is not None:
            self._exec("UPDATE actions SET feedback=? WHERE id=?", (max(-1, min(1, int(feedback))), aid))

    # Housekeeping pings that change nothing (ask trackers again, re-check data) don't use up the daily budget.
    UNBUDGETED = ("torrent_retry", "torrent_recheck")

    def auto_today(self) -> int:
        start = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
        marks = ",".join("?" * len(self.UNBUDGETED))
        return int(self._rows(f"SELECT COUNT(*) n FROM actions WHERE ts>=? AND action NOT IN ({marks})",  # noqa: S608
                              (start, *self.UNBUDGETED))[0]["n"])

    def trust(self, area: str, window: int = 50) -> float:
        """Share of the area's recent automatic actions the owner kept (1.0 = never undone / no thumbs-down)."""
        rows = self._rows("SELECT undone, feedback FROM actions WHERE area=? ORDER BY ts DESC LIMIT ?", (area, window))
        if not rows:
            return 1.0
        bad = sum(1 for r in rows if r["undone"] or r["feedback"] < 0)
        return 1.0 - bad / len(rows)

    # ------------------------------------------------------------------ rules, facts, notes
    def add_rule(self, text: str, rule: dict, enabled: bool = True, learned: bool = False) -> int:
        return int(self._exec("INSERT INTO rules(ts, text, rule, enabled, learned) VALUES(?,?,?,?,?)",
                              (time.time(), text[:500], json.dumps(rule), 1 if enabled else 0, 1 if learned else 0)).lastrowid)

    def rules(self, enabled_only: bool = False) -> list[dict[str, Any]]:
        rows = self._rows("SELECT * FROM rules" + (" WHERE enabled=1" if enabled_only else "") + " ORDER BY id")
        for r in rows:
            r["rule"] = json.loads(r["rule"] or "{}")
        return rows

    def set_rule(self, rid: int, enabled: bool) -> None:
        self._exec("UPDATE rules SET enabled=? WHERE id=?", (1 if enabled else 0, rid))

    def delete_rule(self, rid: int) -> None:
        self._exec("DELETE FROM rules WHERE id=?", (rid,))

    def set_fact(self, key: str, value: str) -> None:
        self._exec("INSERT OR REPLACE INTO facts(key, value, ts) VALUES(?,?,?)", (key[:200], value[:2000], time.time()))

    def facts(self) -> list[dict[str, Any]]:
        return self._rows("SELECT * FROM facts ORDER BY ts DESC")

    def add_note(self, day: str, text: str, stats: dict) -> int:
        blob = json.dumps(stats)
        if len(blob) > 6000:   # drop the longest part (the screen captions) whole: a cut JSON text cannot be read back
            big = max(stats, key=lambda k: len(json.dumps(stats[k])))
            return self.add_note(day, text, {k: v for k, v in stats.items() if k != big})
        return int(self._exec("INSERT INTO notes(ts, day, text, stats) VALUES(?,?,?,?)", (time.time(), day, text[:6000], blob)).lastrowid)

    def notes(self, limit: int = 14) -> list[dict[str, Any]]:
        rows = self._rows("SELECT * FROM notes ORDER BY ts DESC LIMIT ?", (limit,))
        for r in rows:
            try:
                r["stats"] = json.loads(r["stats"] or "{}")
            except ValueError:   # rows saved before 2026-12-23 may be cut at 6000 characters
                r["stats"] = {}
        return rows

    def last_note_day(self) -> str:
        rows = self._rows("SELECT day FROM notes ORDER BY ts DESC LIMIT 1")
        return rows[0]["day"] if rows else ""

    # ------------------------------------------------------------------ ratings (owner 2026-11-30: like / dislike)
    RATING_KINDS = ("movie", "series", "anime", "book", "book_series", "manga", "music", "audiobook")

    def rate(self, kind: str, key: str, title: str, rating: int) -> None:
        """+1 like, -1 dislike, 0 clears. Also logged as an event so habits and taste learn from it."""
        if kind not in self.RATING_KINDS:
            raise ValueError("kind: " + ", ".join(self.RATING_KINDS))
        if not str(key).strip():
            raise ValueError("missing key")
        r = max(-1, min(1, int(rating)))
        if r == 0:
            self._exec("DELETE FROM ratings WHERE kind=? AND key=?", (kind, str(key)[:200]))
        else:
            self._exec("INSERT OR REPLACE INTO ratings(kind, key, title, rating, ts) VALUES(?,?,?,?,?)",
                       (kind, str(key)[:200], str(title)[:300], r, time.time()))
        self.add_event("rating", str(title or key), str(r), "owner", {"kind": kind, "key": str(key)[:200]})

    # ------------------------------------------------------------------ "keep the memory, free the disk" (plan 8.1)
    def add_kept(self, kind: str, key: str, title: str, info: dict[str, Any]) -> int:
        """A record of something whose files were freed: ids, release, size, path - enough to get it again."""
        return int(self._exec("INSERT INTO kept(ts, kind, key, title, info) VALUES(?,?,?,?,?)",
                              (time.time(), kind, str(key)[:200], str(title)[:300], json.dumps(info)[:20000])).lastrowid)

    def kept(self, limit: int = 500) -> list[dict[str, Any]]:
        rows = self._rows("SELECT * FROM kept ORDER BY ts DESC LIMIT ?", (limit,))
        for r in rows:
            try:
                r["info"] = json.loads(r.get("info") or "{}")
            except ValueError:
                r["info"] = {}
        return rows

    def rating(self, kind: str, key: str) -> int:
        rows = self._rows("SELECT rating FROM ratings WHERE kind=? AND key=?", (kind, str(key)))
        return int(rows[0]["rating"]) if rows else 0

    def ratings(self, kind: str = "") -> list[dict[str, Any]]:
        if kind:
            return self._rows("SELECT * FROM ratings WHERE kind=? ORDER BY ts DESC", (kind,))
        return self._rows("SELECT * FROM ratings ORDER BY ts DESC")

    # ------------------------------------------------------------------ privacy
    def forget(self) -> None:
        """Wipe everything learned (events, suggestions, actions, learned rules, notes). Settings and owner rules stay."""
        with self._lock:
            for t in ("events", "suggestions", "actions", "notes"):
                self._db.execute(f"DELETE FROM {t}")  # noqa: S608 - fixed table names
            self._db.execute("DELETE FROM rules WHERE learned=1")
            self._db.commit()
            self._db.execute("VACUUM")
