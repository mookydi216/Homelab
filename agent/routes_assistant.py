"""The Homelab assistant: learns the owner's habits and prepares or does things before he asks (owner 2026-11-30,
docs/AUTONOMOUS-ASSISTANT-PLAN.md). Phases 0-3 of the plan: activity log, habit learner, nightly note, suggestions,
safe automatic actions with an autonomy dial, budgets, trust and Undo.

  GET  /v1/assistant                      status: settings, counts, last note, last error
  POST /v1/assistant/event {kind, subject?, value?, context?}   the phone/watch/web report what the owner did
  GET  /v1/assistant/events?hours=24      the activity log
  GET  /v1/assistant/predict              what it thinks comes next (with why)
  GET  /v1/assistant/suggestions          pending suggestions
  POST /v1/assistant/suggestions/{id}/accept | /dismiss
  GET  /v1/assistant/actions?hours=48     "What I did" log
  POST /v1/assistant/actions/{id}/undo | /good | /bad
  GET  /v1/assistant/notes                nightly "what I learned" notes
  POST /v1/assistant/nightly              write tonight's note now
  GET/POST /v1/assistant/settings         autonomy dial per area, budgets, pause
  POST /v1/assistant/facts {key, value}   remember something the owner said
  POST /v1/assistant/forget               wipe everything learned
Everything is local (SQLite in the agent folder, the local AI for the note).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import sqlite3
import threading
import time
from typing import Any

from fastapi import Depends, HTTPException, Request

import background
import taste
from assistant_core import Assistant
from assistant_db import AssistantDB
from assistant_habits import HABIT_KINDS, recent_keys
from server_app import CONFIG_PATH, app, manager_auth

_ALLOWED_EVENTS = re.compile(r"^[a-z_]{2,30}$")


class RealServices:
    """The agent's real clients, imported lazily so a missing integration only disables that one source."""

    def jf_now_playing(self) -> list[dict[str, Any]]:
        import routes_jellyfin
        return routes_jellyfin.client().now_playing()

    def books_state(self) -> dict[str, Any]:
        import routes_library
        try:
            return json.loads((routes_library.STATE_DIR / "_owner" / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    _titles: tuple[float, dict[str, tuple[str, str]]] = (0.0, {})

    def reading_titles(self) -> dict[str, tuple[str, str]]:
        """iid -> ("read_book", book or series title) / ("read_manga", series). Cached 10 minutes."""
        if time.time() - self._titles[0] < 600:
            return self._titles[1]
        from server_app import library
        out: dict[str, tuple[str, str]] = {}
        try:
            import book_meta
            meta = book_meta.all()
        except Exception:  # noqa: BLE001
            meta = {}
        for b in library.scan("books"):
            m = meta.get(str(b.get("id")), {}) if isinstance(meta, dict) else {}
            out[str(b.get("id"))] = ("read_book", str(m.get("series") or m.get("title") or b.get("title") or ""))
        for c in library.scan("manga"):
            out[str(c.get("id"))] = ("read_manga", str(c.get("folder") or "").split("/")[0] or str(c.get("title") or ""))
        RealServices._titles = (time.time(), out)
        return out

    _audio_titles: tuple[float, dict[str, str]] = (0.0, {})

    def audiobook_titles(self) -> dict[str, str]:
        """audiobook id -> title (bare audiobooks have no e-book). Cached 10 minutes."""
        if time.time() - self._audio_titles[0] < 600:
            return self._audio_titles[1]
        from server_app import library
        out: dict[str, str] = {}
        try:
            for a in library.audiobooks(False):
                out[str(a.get("id") or "")] = str(a.get("title") or a.get("name") or "")
        except Exception:  # noqa: BLE001
            pass
        RealServices._audio_titles = (time.time(), out)
        return out

    def _qb(self) -> Any:  # noqa: ANN401
        import torrents
        from smart import integrations
        c = integrations.get("qbittorrent")
        return torrents.Qbit(c["url"], c.get("user", ""), c.get("password", ""))

    def qb_torrents(self) -> list[dict[str, Any]]:
        return self._qb().torrents()

    def qb_slots(self) -> int:
        return int(self._qb().json("/app/preferences").get("max_active_downloads") or 4)

    def qb_verb(self, verb: str, h: str) -> None:
        q = self._qb()
        if verb in ("top", "bottom"):
            q.call(f"/torrents/{verb}Prio", {"hashes": h})
            return
        {"reannounce": q.reannounce, "recheck": q.recheck, "pause": q.pause, "resume": q.resume}[verb](h)

    def qb_remove(self, h: str) -> None:
        self._qb().delete(h, files=True)   # an unfinished download: its partial files go with it

    def arr_replace(self, h: str, name: str = "") -> dict[str, Any]:
        """Find the release in Sonarr's / Radarr's queue by torrent hash, remove it with blocklist -> they search again."""
        import routes_arr
        for app in ("sonarr", "radarr"):
            try:
                c = routes_arr.client(app)
                data = c.http.call("/queue?pageSize=500&includeUnknownSeriesItems=true")
            except Exception:  # noqa: BLE001
                continue
            for r in data.get("records", []):
                if str(r.get("downloadId") or "").lower() == h.lower():
                    c.http.call(f"/queue/{r['id']}?removeFromClient=true&blocklist=true&skipRedownload=false", method="DELETE")
                    return {"replaced": name, "app": app}
        self.qb_remove(h)   # not in any queue any more: just remove the dead download
        return {"removed": name, "note": "not in the Sonarr/Radarr queue"}

    def qb_top_priority(self, title: str) -> int:
        key = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
        if len(key) < 3:
            return 0
        q = self._qb()
        hashes = [t["hash"] for t in q.torrents()
                  if float(t.get("progress") or 0) < 1 and key in re.sub(r"[^a-z0-9]+", " ", str(t.get("name", "")).lower())]
        if hashes:
            q.call("/torrents/topPrio", {"hashes": "|".join(hashes)})
        return len(hashes)

    def _ha_cfg(self) -> dict[str, Any] | None:
        import server_app
        for m in server_app.modules.all():
            if m.get("kind") == "homeassistant" and m.get("enabled", True):
                return m.get("config") or None
        return None

    def ha_states(self) -> list[dict[str, Any]]:
        import homeassistant
        cfg = self._ha_cfg()
        return homeassistant.states(cfg) if cfg else []

    def ha_state(self, entity: str) -> str:
        import homeassistant
        cfg = self._ha_cfg()
        return str((homeassistant.state(cfg, entity) or {}).get("state") or "") if cfg else ""

    def ha_call(self, domain: str, service: str, data: dict[str, Any]) -> None:
        import homeassistant
        cfg = self._ha_cfg()
        if not cfg:
            raise RuntimeError("Home Assistant is not set up")
        homeassistant.call(cfg, domain, service, data)

    def sonarr_series(self) -> list[dict[str, Any]]:
        import routes_arr
        return routes_arr.client("sonarr").http.call("/series") or []

    def sonarr_command(self, body: dict[str, Any]) -> Any:  # noqa: ANN401
        import routes_arr
        return routes_arr.client("sonarr").http.call("/command", body)

    def manga_download_all(self, mid: str) -> bool:
        import manga
        if not mid:
            return False
        manga.start_download_all(mid, "assistant")
        return True

    def resolve(self, kind: str, name: str) -> dict[str, Any] | None:
        if kind == "manga":
            import manga
            key = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
            for mid, e in (manga._st.get("following") or {}).items():
                for t in (e.get("title"), e.get("title_en")):
                    if t and re.sub(r"[^a-z0-9]+", " ", str(t).lower()).strip() == key:
                        return {"mid": mid}
            return None
        if kind == "light":
            for s in self.ha_states():
                if s.get("entity_id") == name:
                    return {"name": (s.get("attributes") or {}).get("friendly_name") or name}
        return None

    def alerted_disks(self) -> list[str]:
        """Mount points that already have a "Disk ... is N% full" alert (the For-now card skips them)."""
        import server_app
        return [str(a.get("id") or "")[2:] for a in server_app.active_alerts() if str(a.get("id") or "").startswith("d:")]

    def pc_wake(self) -> bool:
        import routes_gamingpc
        return bool(routes_gamingpc.pc.wake())

    def containers(self) -> list[dict[str, Any]]:
        from host_monitor import docker
        if not docker.available:
            return []
        return list(docker.containers.values())

    def docker_restart(self, name: str) -> str:
        import subprocess
        from host_monitor import docker
        if name not in docker.containers:
            raise RuntimeError(f"no container {name}")
        r = subprocess.run(["docker", "restart", name], capture_output=True, text=True, timeout=180, check=False)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip()[-200:])
        return r.stdout.strip()

    def foryou(self, kind: str) -> list[dict[str, Any]]:
        """For You rows with the owner's taste applied (cached lists only: never a slow lookup from the loop)."""
        import routes_foryou
        return routes_foryou._with_taste(routes_foryou._cache_rows(kind) or [], kind)

    def add_media(self, kind: str, key: Any, title: str) -> dict[str, Any]:  # noqa: ANN401
        import routes_arr
        if kind == "movies":
            out = routes_arr.client("radarr").add(key or None, title, quality="compact")
        elif kind == "tv":
            out = routes_arr.client("sonarr").add(key or None, title, quality="compact")
        elif kind == "anime":   # AniList ids are not Sonarr ids: add by title, as an English-dub anime
            out = routes_arr.client("sonarr").add(None, title, tags=["anime"], quality="compact", dub=True)
        else:
            raise ValueError(f"can't download kind {kind}")
        return {"added": bool((out or {}).get("added")), "title": title}

    def longstore_hidden(self) -> dict[str, Any]:
        import routes_longstore
        return routes_longstore.load().get("hidden") or {}

    def longstore_free(self, kind: str, key: str, title: str) -> dict[str, Any]:
        import taste as taste_mod
        import routes_longstore
        if taste_mod.Taste.load().protected(kind, key, title):
            raise RuntimeError("you liked it, so it stays")
        info: dict[str, Any] = {"title": title}
        try:
            if kind == "books":
                p = routes_longstore.item_path(kind, key)
            else:
                p, raw = routes_longstore._jf_path(key)
                info.update(ids=raw.get("ProviderIds") or {}, year=raw.get("ProductionYear"), type=raw.get("Type"))
            if p is not None and p.exists():
                info.update(path=str(p), size=sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.is_dir() else p.stat().st_size)
        except Exception as e:  # noqa: BLE001 - the record is still written with what is known
            info["note"] = str(e)[:200]
        db.add_kept(kind, key, title, info)
        routes_longstore.delete(kind, key)
        return {"freed": title, "bytes": info.get("size", 0)}

    def screen_captions(self, since: float, limit: int = 40) -> list[str]:
        """Distinct screen-recall captions since `since` (plan 8.3), newest first."""
        import routes_recall
        with contextlib.closing(sqlite3.connect(routes_recall.recall.db_path, timeout=5)) as c:
            rows = c.execute("SELECT DISTINCT caption FROM shots WHERE ts>=? AND caption NOT IN ('', '-') "
                             "ORDER BY ts DESC LIMIT ?", (since, limit)).fetchall()
        return [r[0] for r in rows]

    def disk_forecast(self) -> list[dict[str, Any]]:
        import extras
        return extras.metrics.disk_forecast(30)

    def llm(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        from smart import ai
        return ai.chat("assistant_nightly", messages, 600, 60)


db = AssistantDB(CONFIG_PATH.parent / "assistant.db")
assistant = Assistant(db, RealServices(), CONFIG_PATH.parent / "assistant-state.json")
try:  # A4: the SSD fast lane starts the way the owner left it (off by default)
    import hot_cache
    hot_cache.set_prefetch(bool(db.settings().get("fast_lane")))
except Exception:  # noqa: BLE001 - the fast lane is optional
    pass
_tick_lock = threading.Lock()


def _loop() -> None:
    time.sleep(90)                                     # let the agent and its services settle after a start
    while True:
        if _tick_lock.acquire(blocking=False):
            try:
                assistant.tick()
            except Exception as e:  # noqa: BLE001 - never let the loop die
                assistant.last_error = f"tick: {str(e)[:150]}"
            finally:
                _tick_lock.release()
        time.sleep(60)


background.start(_loop, "assistant")


def _since(hours: float) -> float:
    return time.time() - max(0.0, min(float(hours), 24 * 365)) * 3600


@app.get("/v1/assistant", dependencies=[Depends(manager_auth)])
async def assistant_status() -> Any:  # noqa: ANN401
    notes = await asyncio.to_thread(db.notes, 1)
    return {"settings": await asyncio.to_thread(db.settings),
            "events_24h": await asyncio.to_thread(db.count_events, _since(24)),
            "actions_24h": len(await asyncio.to_thread(db.actions, _since(24), 1000)),
            "suggestions": len(await asyncio.to_thread(db.suggestions)),
            "last_note": notes[0] if notes else None, "last_error": assistant.last_error}


@app.post("/v1/assistant/event", dependencies=[Depends(manager_auth)])
async def assistant_event(body: dict[str, Any]) -> Any:  # noqa: ANN401
    kind = str((body or {}).get("kind") or "")
    if not _ALLOWED_EVENTS.match(kind):
        raise HTTPException(400, "kind: a short lowercase word like watch, read_book, music, app")
    ctx = body.get("context") if isinstance(body.get("context"), dict) else {}
    eid = await asyncio.to_thread(db.add_event, kind, str(body.get("subject") or ""), str(body.get("value") or ""),
                                  str(body.get("source") or "phone"), ctx)
    return {"ok": True, "id": eid}


@app.get("/v1/assistant/events", dependencies=[Depends(manager_auth)])
async def assistant_events(hours: float = 24, kind: str = "", limit: int = 300) -> Any:  # noqa: ANN401
    return {"items": await asyncio.to_thread(db.events, _since(hours), kind, max(1, min(limit, 5000)))}


@app.get("/v1/assistant/predict", dependencies=[Depends(manager_auth)])
async def assistant_predict() -> Any:  # noqa: ANN401
    habits = await asyncio.to_thread(assistant.learn)
    recent = recent_keys(await asyncio.to_thread(db.events_of, HABIT_KINDS, _since(1), 50))
    return {"items": habits.predict(recent=recent), "habits": habits.top(15)}


@app.get("/v1/assistant/suggestions", dependencies=[Depends(manager_auth)])
async def assistant_suggestions() -> Any:  # noqa: ANN401
    import assistant_actions as acts
    rows = await asyncio.to_thread(db.suggestions)
    for r in rows:
        a = acts.CATALOG.get(r["action"])
        r["text"] = a.describe(r["args"]) if a else r["action"]
    return {"items": rows}


@app.post("/v1/assistant/suggestions/{sid}/{what}", dependencies=[Depends(manager_auth)])
async def assistant_suggestion_decide(sid: int, what: str) -> Any:  # noqa: ANN401
    try:
        if what == "accept":
            return await asyncio.to_thread(assistant.accept, sid)
        if what == "dismiss":
            await asyncio.to_thread(assistant.dismiss, sid)
            return {"ok": True}
    except ValueError as e:
        raise HTTPException(404, str(e)) from None
    raise HTTPException(400, "accept or dismiss")


@app.get("/v1/assistant/actions", dependencies=[Depends(manager_auth)])
async def assistant_actions(hours: float = 48) -> Any:  # noqa: ANN401
    import assistant_actions as acts
    rows = await asyncio.to_thread(db.actions, _since(hours), 300)
    for r in rows:
        a = acts.CATALOG.get(r["action"])
        r["text"] = a.describe(r["args"]) if a else r["action"]
        r["can_undo"] = bool(a and a.undo) and not r["undone"]
    return {"items": rows}


@app.post("/v1/assistant/actions/{aid}/{what}", dependencies=[Depends(manager_auth)])
async def assistant_action_feedback(aid: int, what: str) -> Any:  # noqa: ANN401
    try:
        if what == "undo":
            return await asyncio.to_thread(assistant.undo, aid)
        if what in ("good", "bad"):
            await asyncio.to_thread(db.mark_action, aid, None, 1 if what == "good" else -1)
            return {"ok": True}
    except ValueError as e:
        raise HTTPException(404, str(e)) from None
    raise HTTPException(400, "undo, good or bad")


@app.get("/v1/assistant/notes", dependencies=[Depends(manager_auth)])
async def assistant_notes(limit: int = 14) -> Any:  # noqa: ANN401
    return {"items": await asyncio.to_thread(db.notes, max(1, min(limit, 100)))}


@app.post("/v1/assistant/nightly", dependencies=[Depends(manager_auth)])
async def assistant_nightly_now() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(assistant.nightly, True)


@app.get("/v1/assistant/settings", dependencies=[Depends(manager_auth)])
async def assistant_settings() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(db.settings)


@app.post("/v1/assistant/settings", dependencies=[Depends(manager_auth)])
async def assistant_settings_save(body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        for k, v in (body or {}).items():
            await asyncio.to_thread(db.set_setting, str(k), v)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    if "fast_lane" in (body or {}):  # A4: applies at once, no restart
        import hot_cache
        hot_cache.set_prefetch(bool(body["fast_lane"]))
    return await asyncio.to_thread(db.settings)


@app.post("/v1/assistant/facts", dependencies=[Depends(manager_auth)])
async def assistant_fact(body: dict[str, Any]) -> Any:  # noqa: ANN401
    key, value = str((body or {}).get("key") or "").strip(), str((body or {}).get("value") or "").strip()
    if not key or not value:
        raise HTTPException(400, "send {key, value}")
    await asyncio.to_thread(db.set_fact, key, value)
    return {"ok": True}


@app.post("/v1/assistant/rate", dependencies=[Depends(manager_auth)])
async def assistant_rate(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{kind: movie|series|anime|book|book_series|manga|music|audiobook, key, title, rating: 1 | -1 | 0}.
    Likes and dislikes teach the taste profile and protect liked things from automatic clean-up."""
    b = body or {}
    try:
        await asyncio.to_thread(db.rate, str(b.get("kind") or ""), str(b.get("key") or ""), str(b.get("title") or ""),
                                int(b.get("rating") or 0))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from None
    taste.invalidate()
    return {"ok": True, "rating": await asyncio.to_thread(db.rating, str(b.get("kind")), str(b.get("key")))}


@app.get("/v1/assistant/ratings", dependencies=[Depends(manager_auth)])
async def assistant_ratings(kind: str = "", key: str = "") -> Any:  # noqa: ANN401
    if key:
        return {"rating": await asyncio.to_thread(db.rating, kind, key)}
    return {"items": await asyncio.to_thread(db.ratings, kind)}


def _movie_night() -> list[dict[str, Any]]:
    """Movie night (plan 8.2): unwatched library films ranked by the genres of films the owner 👍-liked."""
    import assistant_ask as aa
    import routes_jellyfin
    import taste as taste_mod
    jf = routes_jellyfin.client()
    films = jf.items(types="Movie", limit=200, sort="CommunityRating", desc=True).get("items") or []
    t = taste_mod.Taste.load()
    liked = {str(r.get("key")) for r in t.rows if int(r["rating"]) == 1 and r.get("kind") == "movie"}
    liked_titles = {taste_mod.norm(x) for x in t.liked_titles("movies", 50)}
    genres: dict[str, int] = {}
    for f in films:
        if str(f.get("id")) in liked or taste_mod.norm(str(f.get("name") or "")) in liked_titles:
            for g in f.get("genres") or []:
                genres[g] = genres.get(g, 0) + 1
    picks = aa.movie_picks(films, genres, lambda name: t.disliked("movies", title=name))
    return [{k: p.get(k) for k in ("id", "name", "year", "genres", "community_rating", "image")} for p in picks]


def _sensor_latest() -> dict[str, Any]:
    v = db.settings().get("sensor_latest")
    return v if isinstance(v, dict) else {}


def _sensor_latest_watch() -> dict[str, Any]:
    v = db.settings().get("sensor_latest_watch")
    return v if isinstance(v, dict) else {}


def _save_place_here(name: str) -> str:
    """"this is school": the phone's newest position becomes the named place (replaces one with the same name)."""
    import assistant_sensors as sens
    latest = _sensor_latest()
    if "lat" not in latest or time.time() - float(latest.get("fix_ts") or 0) > 1800:
        return "I don't have a fresh position from your phone - turn on 'Location & sensors' in Assistant and try again in a minute."
    places = [p for p in sens.clean_places(db.settings().get("places")) if p["name"] != name.lower()]
    places += sens.clean_places([{"name": name, "lat": latest["lat"], "lon": latest["lon"], "radius": sens.DEFAULT_RADIUS_M}])
    db.set_setting("places", places)
    return f"Saved this spot as {name.lower()}."


async def ask_intent(request: Request, text: str, manager: bool) -> dict[str, Any] | None:
    """The habit assistant's part of POST /v1/assistant/ask (routes_home owns the route: one voice entry for the
    phone, the watch and the ESP32 panels). Returns None for plain chat, which routes_home first offers to the home
    assistant (lights, scenes) and then to `ask_chat`."""
    import assistant_ask as aa
    text = str(text or "").strip()[:500]
    kind, arg = aa.intent(text)
    if kind == "chat" or not text:
        return None
    if not manager:
        return {"kind": kind, "reply": "Only the owner's phone or watch can ask me that."}
    await asyncio.to_thread(db.add_event, "asked", text[:200], kind, "voice", {})
    if kind == "fetch":
        import routes_find
        out = await routes_find.fetch_text(request, arg, True)
        if out.get("sent"):
            return {"kind": kind, "reply": f"Here it is: {out['sent']['name']}. It's in Files from the AI.", "sent": out["sent"]}
        if out.get("choices"):
            names = ", ".join(str(c.get("title")) for c in out["choices"][:3])
            return {"kind": kind, "reply": f"I found a few: {names}. Pick one below.", "choices": out["choices"]}
        return {"kind": kind, "reply": f"I couldn't find anything for {out.get('q') or arg}."}
    if kind == "remember":
        await asyncio.to_thread(db.set_fact, aa.fact_key(arg), arg)
        return {"kind": kind, "reply": "Got it, I'll remember that."}
    if kind in ("pause", "resume"):
        await asyncio.to_thread(db.set_setting, "paused", kind == "pause")
        return {"kind": kind, "reply": "Okay, I'm pausing." if kind == "pause" else "Okay, I'm back."}
    if kind == "did":
        import assistant_actions as acts
        rows = await asyncio.to_thread(db.actions, _since(24), 50)
        for r in rows:
            a = acts.CATALOG.get(r["action"])
            r["text"] = a.describe(r["args"]) if a else r["action"]
        return {"kind": kind, "reply": aa.did_text(rows)}
    if kind == "learned":
        notes = await asyncio.to_thread(db.notes, 1)
        return {"kind": kind, "reply": notes[0]["text"] if notes else "I haven't written a note yet; the first one comes at 4 am."}
    if kind == "rule":
        await asyncio.to_thread(db.add_rule, arg, {"text": arg, "source": "voice"}, True, False)
        await asyncio.to_thread(db.set_fact, "rule: " + arg[:40].lower(), arg)
        return {"kind": kind, "reply": f"Got it. I'll follow that from now on: {arg}"}
    if kind in ("stats", "where_was"):
        import assistant_stats as ast
        evs = await asyncio.to_thread(db.events_of, HABIT_KINDS, time.time() - 400 * 86400, 100000)
        reply = ast.answer(text, evs) if kind == "stats" else ast.where_was_i(evs)
        return {"kind": kind, "reply": reply or "I can't answer that from what I've seen."}
    if kind == "place":
        return {"kind": kind, "reply": await asyncio.to_thread(_save_place_here, arg)}
    if kind == "where":
        import assistant_sensors as sens
        return {"kind": kind, "reply": sens.describe(await asyncio.to_thread(_sensor_latest))}
    if kind == "movie":
        picks = await asyncio.to_thread(_movie_night)
        return {"kind": kind, "reply": aa.movie_text(picks), "films": picks}
    return None


async def ask_chat(text: str) -> dict[str, Any]:
    """A plain question: the local AI, told the facts and habits the assistant knows."""
    import assistant_ask as aa
    await asyncio.to_thread(db.add_event, "asked", text[:200], "chat", "voice", {})
    habits = await asyncio.to_thread(lambda: assistant.learn().top(10))
    facts = await asyncio.to_thread(db.facts)
    import assistant_sensors as sens
    latest = await asyncio.to_thread(_sensor_latest)
    here = sens.describe(latest) if latest.get("ts") else ""
    try:
        r = await asyncio.wait_for(asyncio.to_thread(assistant.svc.llm, [{"role": "user", "content": aa.chat_prompt(text, facts, habits, here)}]), 90)
        reply = str((r or {}).get("text") or "").strip()
    except Exception:  # noqa: BLE001 - the local AI may be busy or off
        reply = ""
    return {"kind": "chat", "reply": reply or "Sorry, the local AI didn't answer. Try again in a moment."}


def _presence_signals() -> dict[str, Any]:
    st = db.settings()
    playing, remote = False, False
    try:
        rows = assistant.svc.jf_now_playing() or []
        playing = bool(rows)
        remote = any(str((r or {}).get("remote_end_point") or (r or {}).get("ip") or "").startswith(("100.", "172.", "10.8.")) for r in rows)
    except Exception:  # noqa: BLE001
        pass
    person = ""
    try:
        for e in assistant.svc.ha_states() or []:
            if str(e.get("entity_id", "")).startswith("person."):
                person = str(e.get("state") or "")
                break
    except Exception:  # noqa: BLE001
        pass
    return {"enabled": bool(st.get("heavy_only_idle", True)), "playing": playing, "remote_stream": remote,
            "sensors": st.get("sensor_latest") or {}, "ha_person": person, "quiet": st.get("quiet_hours"),
            "override_until": float(st.get("heavy_override_until") or 0)}


try:
    import assistant_presence as _presence
    _presence.set_provider(_presence_signals)
except Exception:  # noqa: BLE001
    pass


@app.get("/v1/assistant/presence", dependencies=[Depends(manager_auth)])
async def assistant_presence_get() -> Any:  # noqa: ANN401
    import assistant_presence as ap
    ap._cache = (0.0, {})
    return await asyncio.to_thread(ap.current)


@app.post("/v1/assistant/presence/override", dependencies=[Depends(manager_auth)])
async def assistant_presence_override(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{minutes} run heavy work now for that long (0 cancels)."""
    m = max(0, min(int((body or {}).get("minutes", 60)), 720))
    await asyncio.to_thread(db.set_setting, "heavy_override_until", time.time() + m * 60 if m else 0)
    return await assistant_presence_get()


@app.get("/v1/assistant/behaviour", dependencies=[Depends(manager_auth)])
async def assistant_behaviour() -> Any:  # noqa: ANN401
    """"How my assistant behaves": its limits, rules and memory in plain lines (M3 #20)."""
    import assistant_planners as ap

    def work() -> dict[str, Any]:
        return ap.behaviour(db.settings(), db.rules(True), db.facts())
    return await asyncio.to_thread(work)


@app.post("/v1/assistant/sensors", dependencies=[Depends(manager_auth)])
async def assistant_sensors_post(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """The phone's sample {lat, lon, acc, speed, alt, bearing, batt, chg, net, steps, light, pressure}; every field optional."""
    import assistant_sensors as sens

    def work() -> dict[str, Any]:
        sample = sens.clean_sample(body or {})
        if len(sample) <= 1:
            raise ValueError("no usable sensor values")
        if db.settings().get("paused"):
            return {"ok": True, "paused": True}
        places = sens.clean_places(db.settings().get("places"))
        latest, events = sens.update(_sensor_latest(), sample, places)
        db.set_setting("sensor_latest", latest)
        ctx = {"at": sens.coarse(sample["lat"], sample["lon"])} if "lat" in sample else {}
        for kind, subject, value in events:
            db.add_event(kind, subject, value, "phone", ctx)
        return {"ok": True, "place": latest.get("place", ""), "activity": latest.get("activity", ""), "events": [e[0] for e in events]}
    try:
        return await asyncio.to_thread(work)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.get("/v1/assistant/sensors", dependencies=[Depends(manager_auth)])
async def assistant_sensors_get() -> Any:  # noqa: ANN401
    import assistant_sensors as sens
    return {**sens.public_view(await asyncio.to_thread(_sensor_latest)), "watch": await asyncio.to_thread(_sensor_latest_watch),
            "places": sens.clean_places((await asyncio.to_thread(db.settings)).get("places"))}


@app.post("/v1/assistant/places", dependencies=[Depends(manager_auth)])
async def assistant_places(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{name, lat, lon, radius?} | {name, here: true} (the phone's current position) | {name, remove: true}."""
    import assistant_sensors as sens
    name = str((body or {}).get("name") or "").strip().lower()[:40]
    if not name:
        raise HTTPException(400, "give the place a name")

    def work() -> list[dict[str, Any]]:
        places = [p for p in sens.clean_places(db.settings().get("places")) if p["name"] != name]
        if not body.get("remove"):
            if body.get("here"):
                latest = _sensor_latest()
                if "lat" not in latest:
                    raise ValueError("no position from the phone yet")
                body["lat"], body["lon"] = latest["lat"], latest["lon"]
            new = sens.clean_places([{**body, "name": name}])
            if not new:
                raise ValueError("send lat and lon (or here: true)")
            places += new
        db.set_setting("places", places)
        return places
    try:
        return {"places": await asyncio.to_thread(work)}
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.get("/v1/assistant/trip/pack", dependencies=[Depends(manager_auth)])
async def assistant_trip_pack(n: int = 12, mb: int = 150, have: str = "") -> Any:  # noqa: ANN401
    """Chapters the phone should hold for the trip (assistant_trip.py). The phone downloads them and deletes each
    once read; `have` = comma-separated chapter ids it already holds."""
    import assistant_trip as trip
    import manga as manga_mod
    import taste as taste_mod

    def work() -> dict[str, Any]:
        state = RealServices().books_state()
        view = manga_mod.downloaded()
        t = taste_mod.Taste.load()
        liked = lambda s: s.get("status") in ("liked", "want") or t.protected("manga", str(s.get("mid") or ""), str(s.get("title") or ""))  # noqa: E731
        hated = lambda s: t.disliked("manga", str(s.get("mid") or ""), str(s.get("title") or ""))  # noqa: E731
        items = trip.pick(view.get("series") or [], state, max(1, min(n, 40)), max(5, min(mb, 2000)) * 2**20,
                          {h for h in have.split(",") if h}, liked, hated)
        db.add_event("trip_pack", "", str(len(items)), "phone", {})
        return {"items": items, "bytes": sum(i["size"] for i in items)}
    return await asyncio.to_thread(work)


@app.post("/v1/assistant/trip/finished", dependencies=[Depends(manager_auth)])
async def assistant_trip_finished(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """The phone's trip copies {ids: [...]}: which ones are read to the end (the phone deletes those)."""
    import assistant_trip as trip
    ids = [str(i) for i in ((body or {}).get("ids") or [])][:500]
    state = await asyncio.to_thread(RealServices().books_state)
    return {"done": trip.stale_trip_copies(state, ids)}


@app.get("/v1/assistant/kept", dependencies=[Depends(manager_auth)])
async def assistant_kept() -> Any:  # noqa: ANN401
    """Things whose files were freed (plan 8.1) with what is needed to get them again."""
    return {"items": await asyncio.to_thread(db.kept)}


@app.post("/v1/assistant/kept/{kid}/restore", dependencies=[Depends(manager_auth)])
async def assistant_kept_restore(kid: int) -> Any:  # noqa: ANN401
    """Get a freed film / series again from its record (Radarr by TMDB id, Sonarr by TVDB id, compact quality)."""
    row = next((r for r in await asyncio.to_thread(db.kept, 5000) if int(r["id"]) == int(kid)), None)
    if row is None:
        raise HTTPException(404, "no such record")
    ids = {str(k).lower(): v for k, v in ((row.get("info") or {}).get("ids") or {}).items()}
    import routes_arr
    try:
        if row["kind"] == "movies" and ids.get("tmdb"):
            out = await asyncio.to_thread(routes_arr.client("radarr").add, int(ids["tmdb"]), row["title"], quality="compact")
        elif row["kind"] == "tv" and ids.get("tvdb"):
            out = await asyncio.to_thread(routes_arr.client("sonarr").add, int(ids["tvdb"]), row["title"], quality="compact")
        else:
            raise HTTPException(409, "this record has no TMDB/TVDB id; search for it in Downloads instead")
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e)[:200]) from None
    return {"ok": True, "added": bool((out or {}).get("added")), "title": row["title"]}


@app.post("/v1/assistant/forget", dependencies=[Depends(manager_auth)])
async def assistant_forget() -> Any:  # noqa: ANN401
    await asyncio.to_thread(db.forget)
    return {"ok": True}
