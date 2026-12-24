"""Everyday-life routes on top of assistant_lifestyle.py (groups H and I). Small JSON stores next to the agent's config.

  POST /v1/ideas {text}  GET /v1/ideas                        idea inbox: a spoken idea -> title + tags (I5)
  POST /v1/flashcards {front, back, deck?}                    add a card     POST /v1/flashcards/from-text {text, deck?}  cards from notes (local AI)
  GET  /v1/flashcards/due                                     cards due today   POST /v1/flashcards/{id}/review {quality 0-5}   (H4, SM-2)
  POST /v1/calendar/scan {text, source?}  GET /v1/calendar    tests/deadlines found in messages and notes (H5)
  POST /v1/prices/watch {name, target?}  POST /v1/prices/{id}/sample {price}  GET /v1/prices    price watch + alert (H7/H9)
  POST /v1/sleep/samples {samples:[{t,motion,hr?}]}  GET /v1/sleep/last                         sleep from the watch (H10)
  GET  /v1/diary  POST /v1/diary/write                        automatic private diary, one entry per night (H13)
"""

from __future__ import annotations

import asyncio
import datetime as dt
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException

import assistant_lifestyle as life
import calendar_store
import jsonfile
import life_extras
from server_app import ALERT_SOURCES, CONFIG_PATH, app, manager_auth

_D = CONFIG_PATH.parent
IDEAS, CARDS, CAL, PRICES, SLEEP, DIARY = (_D / n for n in ("ideas.json", "flashcards.json", "calendar.json", "prices.json", "sleep.json", "diary.json"))
_lock = threading.Lock()


def _load(p: Any, default: Any = None) -> Any:  # noqa: ANN401
    d = jsonfile.load(p, [] if default is None else default)
    return d


def _add(p: Any, row: dict[str, Any], keep: int = 2000) -> dict[str, Any]:  # noqa: ANN401
    with _lock:
        rows = _load(p)
        rows.append(row)
        jsonfile.save(p, rows[-keep:])
    return row


def _new_id() -> str:
    return uuid.uuid4().hex[:8]


# ---------------------------------------------------------------- ideas
@app.post("/v1/ideas", dependencies=[Depends(manager_auth)])
async def idea_add(body: dict[str, Any]) -> Any:  # noqa: ANN401
    text = str((body or {}).get("text") or "").strip()[:2000]
    if not text:
        raise HTTPException(400, "say the idea")
    return _add(IDEAS, {**life.idea_tag(text), "id": _new_id(), "ts": int(time.time())})


@app.get("/v1/ideas", dependencies=[Depends(manager_auth)])
async def ideas_list() -> Any:  # noqa: ANN401
    return {"items": list(reversed(_load(IDEAS)))[:200]}


# ---------------------------------------------------------------- flashcards
@app.post("/v1/flashcards", dependencies=[Depends(manager_auth)])
async def card_add(body: dict[str, Any]) -> Any:  # noqa: ANN401
    front, back = str((body or {}).get("front") or "").strip()[:500], str((body or {}).get("back") or "").strip()[:1000]
    if not front or not back:
        raise HTTPException(400, "send {front, back}")
    return _add(CARDS, {"id": _new_id(), "front": front, "back": back, "deck": str(body.get("deck") or "general")[:40],
                        **life.sm2_next({}, 3), "due": dt.date.today().isoformat(), "reps": 0, "interval": 0}, 20000)   # the oldest cards are still studied


def _qa_from_text(text: str) -> list[tuple[str, str]]:
    """Q:/A: lines from the local AI; without one, "term: definition" or "term - definition" lines."""
    pairs = []
    for m in re.finditer(r"^\s*Q[:.)]\s*(.+?)\s*\n\s*A[:.)]\s*(.+?)\s*$", text, re.M):
        pairs.append((m.group(1), m.group(2)))
    return pairs


@app.post("/v1/flashcards/from-text", dependencies=[Depends(manager_auth)])
async def cards_from_text(body: dict[str, Any]) -> Any:  # noqa: ANN401
    import routes_assistant
    text = str((body or {}).get("text") or "").strip()[:6000]
    deck = str((body or {}).get("deck") or "notes")[:40]
    if len(text) < 40:
        raise HTTPException(400, "send some notes (at least a few sentences)")
    pairs: list[tuple[str, str]] = []
    try:
        prompt = ("Make up to 8 study flashcards from these notes. Reply ONLY as lines 'Q: question' then 'A: short answer'.\n\n" + text)
        r = await asyncio.wait_for(asyncio.to_thread(routes_assistant.assistant.svc.llm, [{"role": "user", "content": prompt}]), 120)
        pairs = _qa_from_text(str((r or {}).get("text") or ""))
    except Exception:  # noqa: BLE001 - the local AI may be busy: fall back to definition lines
        pairs = []
    if not pairs:
        for ln in text.splitlines():
            m = re.match(r"^\s*([^:\-–]{3,60})\s*[:\-–]\s*(.{8,300})$", ln)
            if m:
                pairs.append((m.group(1).strip() + "?", m.group(2).strip()))
    made = [await card_add({"front": q, "back": a, "deck": deck}) for q, a in pairs[:10]]
    return {"made": len(made), "cards": made}


@app.get("/v1/flashcards/due", dependencies=[Depends(manager_auth)])
async def cards_due() -> Any:  # noqa: ANN401
    today = dt.date.today().isoformat()
    return {"items": [c for c in _load(CARDS) if str(c.get("due") or "") <= today][:50]}


@app.post("/v1/flashcards/{cid}/review", dependencies=[Depends(manager_auth)])
async def card_review(cid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    with _lock:
        rows = _load(CARDS)
        hit = next((c for c in rows if c.get("id") == cid), None)
        if hit is None:
            raise HTTPException(404, "no such card")
        hit.update(life.sm2_next(hit, int((body or {}).get("quality", 3))))
        jsonfile.save(CARDS, rows)
    return hit


# ---------------------------------------------------------------- calendar
def scan_dates_in(text: str, source: str) -> list[dict[str, str]]:
    """H5: tests / deadlines named in any text (WhatsApp messages, notes) are put on the calendar. Safe to call from other modules."""
    found = life.find_dates(text or "")
    if found:
        with calendar_store._lock:        # the Calendar screen takes items off this same file
            rows = _load(CAL)
            known = {(e.get("date"), e.get("why")) for e in rows}
            new = [f for f in found if (f["date"], f["why"]) not in known]
            if new:
                rows += [{"id": _new_id(), "date": f["date"], "why": f["why"], "text": str(text)[:140], "source": source} for f in new]
                jsonfile.save(CAL, rows[-2000:])
    return found


@app.post("/v1/calendar/scan", dependencies=[Depends(manager_auth)])
async def calendar_scan(body: dict[str, Any]) -> Any:  # noqa: ANN401
    text = str((body or {}).get("text") or "")[:4000]
    return {"found": await asyncio.to_thread(scan_dates_in, text, str((body or {}).get("source") or "message"))}


@app.get("/v1/calendar", dependencies=[Depends(manager_auth)])
async def calendar_list() -> Any:  # noqa: ANN401
    today = dt.date.today().isoformat()
    return {"items": sorted((e for e in _load(CAL) if str(e.get("date")) >= today), key=lambda e: e["date"])[:100]}


# ---------------------------------------------------------------- Steam helpers (H7/H8/H9)
def _steam_json(url: str) -> dict[str, Any]:
    import json
    import urllib.request
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "homelab"}), timeout=20) as r:  # noqa: S310 - fixed Steam store host
        return json.loads(r.read(2_000_000).decode("utf-8", "replace"))


def steam_sample_all() -> int:
    """For every price watch: find its Steam app (once, by name), read today's price in EUR and record it. Returns how many were sampled."""
    import urllib.parse
    n = 0
    for w in _load(PRICES):
        if w.get("store") not in (None, "", "steam"):
            continue
        try:
            app = int(w.get("app") or 0)
            if not app:
                app = life_extras.parse_steam_search(_steam_json("https://store.steampowered.com/api/storesearch/?cc=pt&l=english&term=" + urllib.parse.quote(w["name"])), w["name"])
            if not app:
                continue
            price = life_extras.parse_steam_price(_steam_json(f"https://store.steampowered.com/api/appdetails?appids={app}&cc=pt&filters=price_overview"), app)
            if price is None:
                continue
            with _lock:
                rows = _load(PRICES)
                hit = next((p for p in rows if p.get("id") == w["id"]), None)
                if hit is not None:
                    hit.update(app=app, store="steam", currency="EUR")
                    hit["history"] = (hit.get("history") or [])[-90:] + [price]
                    hit["alert"] = life.price_alert(hit["history"], hit.get("target"))
                    jsonfile.save(PRICES, rows)
                    n += 1
        except Exception:  # noqa: BLE001 - one game failing never stops the rest
            continue
    return n


def _steam_loop() -> None:
    time.sleep(1500)
    while True:
        try:
            steam_sample_all()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(6 * 3600)


@app.post("/v1/prices/sample-steam", dependencies=[Depends(manager_auth)])
async def prices_sample_steam() -> Any:  # noqa: ANN401
    """Read today's Steam price (EUR) of every watched game now. Normally runs by itself every 6 hours."""
    return {"sampled": await asyncio.to_thread(steam_sample_all)}


threading.Thread(target=_steam_loop, name="steam-prices", daemon=True).start()


# ---------------------------------------------------------------- prices
@app.post("/v1/prices/watch", dependencies=[Depends(manager_auth)])
async def price_watch(body: dict[str, Any]) -> Any:  # noqa: ANN401
    name = str((body or {}).get("name") or "").strip()[:80]
    if not name:
        raise HTTPException(400, "name the thing to watch")
    target = body.get("target")
    return _add(PRICES, {"id": _new_id(), "name": name, "target": float(target) if target not in (None, "") else None, "history": [], "alerted": ""})


@app.post("/v1/prices/{pid}/sample", dependencies=[Depends(manager_auth)])
async def price_sample(pid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    with _lock:
        rows = _load(PRICES)
        hit = next((p for p in rows if p.get("id") == pid), None)
        if hit is None:
            raise HTTPException(404, "no such watch")
        hit["history"] = (hit.get("history") or [])[-90:] + [float((body or {}).get("price"))]
        hit["alert"] = life.price_alert(hit["history"], hit.get("target"))
        jsonfile.save(PRICES, rows)
    return hit


@app.get("/v1/prices", dependencies=[Depends(manager_auth)])
async def prices_list() -> Any:  # noqa: ANN401
    return {"items": _load(PRICES)}


def _price_alerts() -> list[dict[str, str]]:
    return [{"id": f"price:{p['id']}", "x": f"{p['name']}: {p['alert']}"} for p in _load(PRICES) if p.get("alert")]


if _price_alerts not in ALERT_SOURCES:
    ALERT_SOURCES.append(_price_alerts)


# ---------------------------------------------------------------- sleep
@app.post("/v1/sleep/samples", dependencies=[Depends(manager_auth)])
async def sleep_samples(body: dict[str, Any]) -> Any:  # noqa: ANN401
    rows = [s for s in (body or {}).get("samples", []) if isinstance(s, dict) and "t" in s][:3000]
    if not rows:
        raise HTTPException(400, "send {samples: [{t, motion, hr?}]}")
    summary = life.sleep_summary([{"t": float(s["t"]), "motion": float(s.get("motion", 0)), "hr": float(s.get("hr") or 0)} for s in rows])
    out = {"day": time.strftime("%Y-%m-%d", time.localtime(float(rows[-1]["t"]))), **summary}
    with _lock:
        nights = [n for n in _load(SLEEP) if n.get("day") != out["day"]] + [out]
        jsonfile.save(SLEEP, nights[-120:])
    return out


@app.get("/v1/sleep/last", dependencies=[Depends(manager_auth)])
async def sleep_last() -> Any:  # noqa: ANN401
    rows = _load(SLEEP)
    return {"last": rows[-1] if rows else None, "week": [r["hours"] for r in rows[-7:]]}


# ---------------------------------------------------------------- diary
def _diary_facts(day: str) -> dict[str, Any]:
    import routes_assistant
    t0 = time.mktime(time.strptime(day, "%Y-%m-%d"))
    kinds = ("place_enter", "watch", "read_book", "read_manga")
    events = [e for e in routes_assistant.db.events_of(kinds, t0, 100000) if float(e["ts"]) < t0 + 86400]
    hexid = re.compile(r"[0-9a-f]{10,}")
    pick = lambda kinds: sorted({e["subject"] for e in events if e["kind"] in kinds and e["subject"] and not hexid.fullmatch(e["subject"])})  # noqa: E731
    latest = routes_assistant._sensor_latest()
    return {"places": pick(("place_enter",)), "watched": pick(("watch",)), "read": pick(("read_book", "read_manga")),
            "steps": latest.get("steps") if time.strftime("%Y-%m-%d", time.localtime(float(latest.get("ts") or 0))) == day else None}


def _write_diary(day: str | None = None) -> dict[str, Any]:
    day = day or time.strftime("%Y-%m-%d")
    entry = {"day": day, "text": life.diary_entry(day, _diary_facts(day))}
    with _lock:
        rows = [r for r in _load(DIARY) if r.get("day") != day] + [entry]
        jsonfile.save(DIARY, rows[-800:])
    return entry


def _diary_loop() -> None:
    while True:
        now = time.localtime()
        wait = ((23 - now.tm_hour) * 60 + (30 - now.tm_min)) * 60 - now.tm_sec
        if wait <= 0:
            wait += 86400
        if wait > 600:           # short naps: this clock stands still while the laptop is suspended
            time.sleep(600)
            continue
        time.sleep(wait)
        try:
            _write_diary()
        except Exception as e:  # noqa: BLE001
            print(f"diary: {e}", flush=True)


threading.Thread(target=_diary_loop, name="diary", daemon=True).start()


@app.get("/v1/diary", dependencies=[Depends(manager_auth)])
async def diary_list() -> Any:  # noqa: ANN401
    return {"items": list(reversed(_load(DIARY)))[:60]}


@app.post("/v1/diary/write", dependencies=[Depends(manager_auth)])
async def diary_write() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(_write_diary)


# ---------------------------------------------------------------- free games (H8)
_epic: tuple[float, list[dict[str, Any]]] = (0.0, [])


@app.get("/v1/games/free", dependencies=[Depends(manager_auth)])
async def games_free() -> Any:  # noqa: ANN401
    """Games that are free: Epic's this week and next (cached 6 h) and Steam titles at a 100 % discount right now."""
    import json
    import urllib.request

    def work() -> list[dict[str, Any]]:
        global _epic
        if time.time() - _epic[0] < 6 * 3600 and _epic[1]:
            return _epic[1]
        url = "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions?locale=en-US&country=PT&allowCountries=PT"
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "homelab"}), timeout=20) as r:  # noqa: S310
            rows = life_extras.parse_epic_free(json.loads(r.read().decode("utf-8")))
        _epic = (time.time(), rows)
        return rows

    def steam() -> list[dict[str, Any]]:
        try:
            return life_extras.parse_steam_free(_steam_json("https://store.steampowered.com/api/featuredcategories?cc=pt&l=english"))
        except Exception:  # noqa: BLE001 - Steam is a bonus next to Epic
            return []
    epic, st = await asyncio.gather(asyncio.to_thread(work), asyncio.to_thread(steam), return_exceptions=True)
    if isinstance(epic, Exception) and not st:
        raise HTTPException(502, f"Epic did not answer: {str(epic)[:100]}")
    return {"items": [*({**e, "store": "epic"} for e in (epic if isinstance(epic, list) else [])), *(st if isinstance(st, list) else [])]}


# ---------------------------------------------------------------- real-life save game (I7)
SAVES = _D / "savepoints.json"


@app.post("/v1/savegame", dependencies=[Depends(manager_auth)])
async def savegame_make(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """One tap: remember where I am, what I was watching/doing and my open to-dos."""
    def work() -> dict[str, Any]:
        import routes_assistant
        import routes_assistant_more as more
        sensors = routes_assistant._sensor_latest()
        todos = [t for t in _load(more.TODOS) if not t.get("done")]
        resume: list[str] = []
        try:
            import routes_jellyfin
            resume = [f"{r.get('series') or ''} {r.get('name') or ''}".strip() for r in (routes_jellyfin.client().resume(3) or [])]
        except Exception:  # noqa: BLE001
            pass
        screens: list[str] = []
        try:
            import routes_recall
            for t in ("pc", "gaming"):
                rows = routes_recall.recall.timeline("", t, 500)
                if rows and (rows[-1].get("caption") or rows[-1].get("app")):
                    screens.append(f"{t}: {str(rows[-1].get('caption') or rows[-1].get('app'))[:80]}")
        except Exception:  # noqa: BLE001
            pass
        return _add(SAVES, life_extras.savepoint(str((body or {}).get("label") or ""), sensors, todos, resume, screens), 200)
    return await asyncio.to_thread(work)


@app.get("/v1/savegame", dependencies=[Depends(manager_auth)])
async def savegame_list() -> Any:  # noqa: ANN401
    return {"items": list(reversed(_load(SAVES)))[:30]}


# ---------------------------------------------------------------- parts drawer (H2)
# The list itself is in parts_drawer.py, its doors in routes_batch391.py (2026-12-20); here is only the photo helper.
@app.post("/v1/parts/photo", dependencies=[Depends(manager_auth)])
async def part_photo(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """A photo of a drawer / component box (base64) -> what the local vision model sees, to pre-fill the new part."""
    import base64

    import screen_recall
    try:
        img = base64.b64decode(str((body or {}).get("image") or ""), validate=True)
    except ValueError:
        raise HTTPException(400, "send {image: base64}") from None
    if not 100 < len(img) < 6_000_000:
        raise HTTPException(413, "photo is empty or too big")
    text = await asyncio.to_thread(lambda: screen_recall.ollama_caption(model="moondream")(img))
    return {"caption": text}


# ---------------------------------------------------------------- game servers on demand (I1)
GAME_DIR = Path.home() / "services" / "gameservers"
_GAMES = {"minecraft": "hl-game-minecraft", "terraria": "hl-game-terraria"}


def _docker(*args: str) -> str:
    import subprocess
    r = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120, check=False)
    return (r.stdout + r.stderr).strip()


@app.get("/v1/gameservers", dependencies=[Depends(manager_auth)])
async def gameservers_list() -> Any:  # noqa: ANN401
    def work() -> list[dict[str, Any]]:
        out = []
        for game, cname in _GAMES.items():
            st = _docker("inspect", "-f", "{{.State.Status}}", cname)
            out.append({"game": game, "container": cname, "state": st if st in ("running", "exited", "created", "paused") else "not created"})
        return out
    return {"items": await asyncio.to_thread(work), "compose": str(GAME_DIR)}


@app.post("/v1/gameservers/{game}/{action}", dependencies=[Depends(manager_auth)])
async def gameserver_action(game: str, action: str) -> Any:  # noqa: ANN401
    """start | stop for a known game. `start` runs the compose profile from ~/services/gameservers (copy tools/services/gameservers there first)."""
    if game not in _GAMES or action not in ("start", "stop"):
        raise HTTPException(404, "game: " + ", ".join(_GAMES) + "; action: start | stop")
    if action == "start" and not (GAME_DIR / "docker-compose.yml").is_file():
        raise HTTPException(409, "copy tools/services/gameservers to ~/services/gameservers first")

    def work() -> dict[str, Any]:
        import subprocess
        cmd = ["compose", "--profile", game, "up", "-d"] if action == "start" else ["stop", _GAMES[game]]
        r = subprocess.run(["docker", *cmd], cwd=GAME_DIR if action == "start" else None, capture_output=True, text=True, timeout=300, check=False)
        return {"ok": r.returncode == 0, "output": (r.stdout + r.stderr).strip()[-300:]}
    return await asyncio.to_thread(work)


# ---------------------------------------------------------------- calendar from notes, automatically (H5)
_NOTES_SEEN = _D / "calendar-notes-seen.json"


def scan_recent_notes(days: float = 2.0, limit: int = 200) -> int:
    """Notes edited in the last `days` days (`.md`/`.txt` under the notes folder) are read once per change; any test/deadline in them
    goes on the calendar with source 'note'. Returns how many dates were found. Nothing is modified in the notes."""
    import server_app
    seen = jsonfile.load(_NOTES_SEEN, {}) or {}
    cutoff = time.time() - days * 86400
    n = new = 0
    for p in server_app.NOTES_DIR.rglob("*"):
        if new >= limit:                  # the rest next time: what was read is remembered
            break
        if p.suffix not in (".md", ".txt") or "_img" in p.parts:
            continue
        try:
            mtime = p.stat().st_mtime
            key = f"{p}|{int(mtime)}"
            if mtime < cutoff or key in seen:
                continue
            n += len(scan_dates_in(p.read_text(encoding="utf-8", errors="replace")[:4000], "note"))
        except OSError:                   # deleted meanwhile, or a folder called "x.md"
            continue
        seen[key] = 1
        new += 1
    if new:
        jsonfile.save(_NOTES_SEEN, dict(list(seen.items())[-3000:]))
    return n


def scan_recent_recall(hours: float = 26.0) -> int:
    """M2 #2 calendar autopilot, screens: captions of what the PC / gaming PC screens showed (screen recall) are scanned for
    tests and deadlines. Each caption is read once (remembered in calendar-notes-seen.json)."""
    import routes_recall
    seen = jsonfile.load(_NOTES_SEEN, {}) or {}
    n = 0
    for target in ("pc", "gaming"):
        try:
            rows = routes_recall.recall.timeline("", target, 400)
        except Exception:  # noqa: BLE001 - recall may be off
            continue
        for r in rows:
            cap = str(r.get("caption") or "")
            ts = float(r.get("ts") or r.get("t") or 0)
            key = f"recall|{target}|{int(ts)}"
            if len(cap) < 8 or key in seen or (ts and ts < time.time() - hours * 3600):
                continue
            n += len(scan_dates_in(cap[:1500], "screen"))
            seen[key] = 1
    jsonfile.save(_NOTES_SEEN, dict(list(seen.items())[-3000:]))
    return n


def _notes_loop() -> None:
    time.sleep(1200)
    while True:
        try:
            scan_recent_notes()
            scan_recent_recall()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(6 * 3600)


def _calendar_alerts() -> list[dict[str, str]]:
    """An alert for each calendar item in the next 2 days (tests/deadlines)."""
    today, soon = dt.date.today(), dt.date.today() + dt.timedelta(days=2)
    return [{"id": f"cal:{e.get('id')}", "x": f"Coming up {e['date']}: {e.get('why')} - {str(e.get('text'))[:90]}"}
            for e in _load(CAL) if today.isoformat() <= str(e.get("date")) <= soon.isoformat()]


@app.post("/v1/calendar/scan-notes", dependencies=[Depends(manager_auth)])
async def calendar_scan_notes(body: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
    days = max(0.1, min(float((body or {}).get("days", 2)), 365))
    return {"found": await asyncio.to_thread(scan_recent_notes, days)}


if _calendar_alerts not in ALERT_SOURCES:
    ALERT_SOURCES.append(_calendar_alerts)
threading.Thread(target=_notes_loop, name="calendar-notes", daemon=True).start()


# ---------------------------------------------------------------- long-term memory notebook (M2 #6): a private wiki the assistant can read and add to
MEMORY = _D / "memory-notebook.json"


def memory_add(text: str, tags: str = "") -> dict[str, Any]:
    """Keep one fact/note. Secrets (passwords, tokens, keys) are replaced by [removed] before anything is stored."""
    clean = life.strip_secrets(str(text or "").strip())[:1000]
    if len(clean) < 3:
        raise ValueError("write what to remember")
    return _add(MEMORY, {"id": _new_id(), "text": clean, "tags": life.strip_secrets(str(tags or ""))[:100], "at": int(time.time())}, 5000)


def memory_find(q: str, limit: int = 20) -> list[dict[str, Any]]:
    words = [w for w in re.findall(r"[a-z0-9]+", q.lower()) if len(w) > 1]
    rows = list(reversed(_load(MEMORY)))
    if not words:
        return rows[:limit]
    scored = [(sum(w in (r["text"] + " " + r.get("tags", "")).lower() for w in words), r) for r in rows]
    return [r for n, r in sorted(scored, key=lambda x: -x[0]) if n][:limit]


@app.post("/v1/memory", dependencies=[Depends(manager_auth)])
async def memory_save(body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        return memory_add(str((body or {}).get("text") or ""), str((body or {}).get("tags") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.get("/v1/memory", dependencies=[Depends(manager_auth)])
async def memory_search(q: str = "") -> Any:  # noqa: ANN401
    return {"items": memory_find(q)}


@app.delete("/v1/memory/{mid}", dependencies=[Depends(manager_auth)])
async def memory_forget(mid: str) -> Any:  # noqa: ANN401
    with _lock:
        rows = _load(MEMORY)
        jsonfile.save(MEMORY, [r for r in rows if r.get("id") != mid])
    return {"ok": True}
