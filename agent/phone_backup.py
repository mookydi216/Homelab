"""Text messages, call log and contacts of the owner's phones (2026-12-20, owner's picks 14 and 15). The phone sends what is new; nothing is
ever deleted here because it was deleted on a phone. phone-backup.db is readable by the agent's account only, and only a manager can ask."""

from __future__ import annotations

import os
import re
import sqlite3
import time
from typing import Any

from server_config import CONFIG_PATH

DB = CONFIG_PATH.parent / "phone-backup.db"
CALLS = {1: "incoming", 2: "outgoing", 3: "missed", 4: "voicemail", 5: "rejected", 6: "blocked", 7: "answered elsewhere"}


def _db() -> sqlite3.Connection:
    new = not DB.exists()
    db = sqlite3.connect(DB, timeout=20)
    if new:
        os.chmod(DB, 0o600)
    db.executescript("CREATE TABLE IF NOT EXISTS sms(id INTEGER PRIMARY KEY, dev TEXT, num TEXT, at INTEGER, out INTEGER, body TEXT, UNIQUE(num, at, out, body));"
                     "CREATE INDEX IF NOT EXISTS sn ON sms(num, at);"
                     "CREATE TABLE IF NOT EXISTS call(id INTEGER PRIMARY KEY, dev TEXT, num TEXT, at INTEGER, kind INTEGER, secs INTEGER, UNIQUE(num, at, kind));"
                     "CREATE TABLE IF NOT EXISTS person(uid TEXT PRIMARY KEY, dev TEXT, name TEXT, nums TEXT, card TEXT, at INTEGER, gone INTEGER DEFAULT 0);"
                     "CREATE TABLE IF NOT EXISTS old(uid TEXT, card TEXT, at INTEGER);")
    return db


def num(s: Any) -> str:  # noqa: ANN401
    """+351 912 345 678 and 912345678 are the same person: the last nine digits. Names ("Vodafone") stay as they are."""
    s = str(s or "").strip()
    d = re.sub(r"\D", "", s)
    return d[-9:] if len(d) >= 9 and not re.search(r"[A-Za-z]{3}", s) else (d if d and not re.search(r"[A-Za-z]", s) else s[:60])


def put(dev: str, sms: list[dict[str, Any]], calls: list[dict[str, Any]]) -> dict[str, Any]:
    db = _db()
    with db:
        a = db.total_changes
        db.executemany("INSERT OR IGNORE INTO sms(dev,num,at,out,body) VALUES(?,?,?,?,?)", [(dev, num(m.get("num")), int(m["at"]), int(bool(m.get("out"))), str(m.get("body") or "")[:20000]) for m in sms[:2000]])
        b = db.total_changes
        db.executemany("INSERT OR IGNORE INTO call(dev,num,at,kind,secs) VALUES(?,?,?,?,?)", [(dev, num(c.get("num")), int(c["at"]), int(c.get("kind") or 0), int(c.get("secs") or 0)) for c in calls[:2000]])
        c = db.total_changes
    db.close()
    return {"sms": b - a, "calls": c - b}


def marks(dev: str) -> dict[str, int]:
    """The newest of each this phone has sent, so it knows where to go on."""
    db = _db()
    out = {t: db.execute(f"SELECT COALESCE(MAX(at),0) FROM {t} WHERE dev=?", (dev,)).fetchone()[0] for t in ("sms", "call")}
    db.close()
    return out


def _names(db: sqlite3.Connection) -> dict[str, str]:
    return {n: name for name, nums in db.execute("SELECT name, nums FROM person ORDER BY gone DESC, at") for n in nums.split(",") if n}


def _at(ms: int) -> str:
    return time.strftime("%d %b %Y %H:%M", time.localtime(ms / 1000))


def talks(limit: int = 100) -> list[dict[str, Any]]:
    db = _db()
    who = _names(db)
    rows = db.execute("SELECT num, MAX(at), COUNT(*), body FROM sms GROUP BY num ORDER BY 2 DESC LIMIT ?", (limit,)).fetchall()
    db.close()
    return [{"num": n, "name": who.get(n, n) or "Unknown", "line": f"{_at(a)} · {c} messages · {b[:70]}"} for n, a, c, b in rows]


def talk(n: str, limit: int = 300) -> dict[str, Any]:
    db = _db()
    who = _names(db)
    rows = db.execute("SELECT at, out, body FROM sms WHERE num=? ORDER BY at DESC LIMIT ?", (n, limit)).fetchall()
    db.close()
    return {"name": who.get(n, n), "rows": [{"title": b, "line": f"{'You' if o else who.get(n, n)} · {_at(a)}"} for a, o, b in rows]}


def search(q: str, limit: int = 80) -> list[dict[str, Any]]:
    w = q.split()
    if not w:
        return []
    db = _db()
    who = _names(db)
    rows = db.execute(f"SELECT num, at, out, body FROM sms WHERE {' AND '.join(['body LIKE ?'] * len(w))} ORDER BY at DESC LIMIT ?", (*[f'%{x}%' for x in w], limit)).fetchall()
    db.close()
    return [{"title": b, "line": f"{'To' if o else 'From'} {who.get(n, n)} · {_at(a)}"} for n, a, o, b in rows]


def calls(limit: int = 150) -> list[dict[str, Any]]:
    db = _db()
    who = _names(db)
    rows = db.execute("SELECT num, at, kind, secs FROM call ORDER BY at DESC LIMIT ?", (limit,)).fetchall()
    db.close()
    return [{"title": who.get(n, n) or "Hidden number", "line": f"{CALLS.get(k, 'call')} · {_at(a)}" + (f" · {s // 60} min {s % 60} s" if s else "")} for n, a, k, s in rows]


# ------------------------------------------------------------------ contacts
def people_put(dev: str, cards: list[dict[str, Any]], whole: bool) -> dict[str, Any]:
    """cards: [{uid, name, nums, card (vCard text)}]. `whole` = this is the full list of that phone: the others from it are marked as gone, never removed."""
    db = _db()
    new = changed = gone = 0
    t = int(time.time())
    with db:
        for c in cards[:5000]:
            uid, card = str(c.get("uid") or "")[:200], str(c.get("card") or "")[:600000]
            if not uid or "BEGIN:VCARD" not in card:
                continue
            nums = ",".join(dict.fromkeys(num(n) for n in c.get("nums") or [] if num(n)))
            old = db.execute("SELECT card, gone FROM person WHERE uid=?", (uid,)).fetchone()
            if old and old[0] == card and not old[1]:
                continue
            if old and old[0] != card:
                db.execute("INSERT INTO old VALUES(?,?,?)", (uid, old[0], t))
                changed += 1
            new += not old
            db.execute("INSERT OR REPLACE INTO person VALUES(?,?,?,?,?,?,0)", (uid, dev, str(c.get("name") or "")[:200], nums, card, t))
        if whole and cards:
            keep = {str(c.get("uid")) for c in cards}
            lost = [u for (u,) in db.execute("SELECT uid FROM person WHERE dev=? AND gone=0", (dev,)) if u not in keep]
            db.executemany("UPDATE person SET gone=? WHERE uid=?", [(t, u) for u in lost])
            gone = len(lost)
    db.close()
    return {"new": new, "changed": changed, "gone": gone}


def people(q: str = "") -> list[dict[str, Any]]:
    db = _db()
    rows = db.execute("SELECT uid, name, nums, gone FROM person ORDER BY name COLLATE NOCASE").fetchall()
    db.close()
    w = q.lower().split()
    return [{"uid": u, "name": n or "No name", "line": " · ".join(x for x in (ns.replace(",", ", "), f"no longer on the phone since {time.strftime('%d %b %Y', time.localtime(g))}" if g else "") if x), "gone": bool(g)}
            for u, n, ns, g in rows if all(x in f"{n} {ns}".lower() for x in w)]


def cards(uids: list[str] | None = None, dev: str = "") -> str:
    """vCard file. `dev`: only people whose numbers are not among that phone's own contacts."""
    db = _db()
    rows = db.execute("SELECT uid, dev, nums, card, gone FROM person").fetchall()
    db.close()
    mine = {n for _, d, ns, _, g in rows if d == dev and not g for n in ns.split(",") if n}
    if uids is not None:
        rows = [r for r in rows if r[0] in uids]
    elif dev:
        rows = [r for r in rows if r[1] != dev and not r[4] and not set(x for x in r[2].split(",") if x) & mine]
    else:
        rows = [r for r in rows if not r[4]]
    return "\r\n".join(c.strip() for *_, c, _ in rows) + ("\r\n" if rows else "")


def page() -> dict[str, Any]:
    db = _db()
    one = lambda q: db.execute(q).fetchone()[0]  # noqa: E731
    out = {"sms": one("SELECT COUNT(*) FROM sms"), "calls": one("SELECT COUNT(*) FROM call"), "people": one("SELECT COUNT(*) FROM person WHERE gone=0"), "gone": one("SELECT COUNT(*) FROM person WHERE gone>0")}
    last = max(one("SELECT COALESCE(MAX(at),0) FROM sms"), one("SELECT COALESCE(MAX(at),0) FROM call"))
    db.close()
    return {**out, "newest": _at(last) if last else "nothing yet"}
