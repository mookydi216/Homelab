"""Routes that put the finished assistant cores to work (owner list 2026-12-02). One small route per core:

  GET  /v1/soundscape/{kind}?seconds=30          WAV loop: rain | brown | ocean | cafe | fire   (soundscape.py)
  GET  /v1/config-history                         watched files + their history   POST /snapshot  GET /show?path=&rev=  GET /diff?path=&rev=
  POST /v1/assistant/todos {text}                 plain-word to-do with place/time (assistant_lifestyle.parse_todo)
  GET  /v1/assistant/todos                        open to-dos, `due_now` = time reached or place matches   POST /v1/assistant/todos/{id}/done
  GET  /v1/assistant/incidents                    crashes with a likely cause (incidents.py); containers that die are noticed every minute
  POST /v1/assistant/incidents {source, log}      record one by hand
  GET  /v1/assistant/space-plan?need_gb=20        what could be freed, largest first (space_plan.py); nothing is removed here
  GET  /v1/gamingpc/gpu-share                     may background GPU jobs run beside the game right now? (gpu_share.py)
  GET  /v1/mesh/status                            the Home row + alerts for silent / low-battery mesh devices (mesh_status.py)
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Response

import assistant_lifestyle as life
import config_history
import gpu_share
import incidents as incidents_mod
import jsonfile
import mesh_status
import soundscape
import space_plan
from server_app import ALERT_SOURCES, CFG, CONFIG_PATH, app, docker, manager_auth, mesh_hub

HIST_REPO = Path.home() / "homelab-config-history"
TODOS = CONFIG_PATH.parent / "todos.json"
CAL_FILE = CONFIG_PATH.parent / "calendar.json"
INCIDENTS = CONFIG_PATH.parent / "incidents.json"
_lock = threading.Lock()


def _watched() -> list[Path]:
    extra = (CFG.get("config_history") or {}).get("paths") or []
    return [CONFIG_PATH] + [Path(str(p)) for p in extra]


# ---------------------------------------------------------------- soundscape
@app.get("/v1/soundscape/{kind}", dependencies=[Depends(manager_auth)])
async def soundscape_wav(kind: str, seconds: int = 30) -> Response:
    try:
        data = await asyncio.to_thread(lambda: soundscape.wav_bytes(soundscape.render(kind, max(5, min(seconds, 120))), 22050))
    except ValueError as e:
        raise HTTPException(404, str(e)) from None
    return Response(data, media_type="audio/wav")


# ---------------------------------------------------------------- config history
def _snap() -> list[str]:
    return config_history.snapshot(HIST_REPO, _watched())


def _daily_snapshot() -> None:
    time.sleep(1200)
    while True:
        try:
            _snap()
        except Exception as e:  # noqa: BLE001
            print(f"config-history: {e}", flush=True)
        time.sleep(86400)


threading.Thread(target=_daily_snapshot, name="config-history", daemon=True).start()


def _pick(path: str) -> Path:
    p = next((w for w in _watched() if str(w) == path), None)
    if p is None:
        raise HTTPException(404, "that file is not watched")
    return p


@app.get("/v1/config-history", dependencies=[Depends(manager_auth)])
async def config_history_list() -> Any:  # noqa: ANN401
    def work() -> list[dict[str, Any]]:
        out = []
        for p in _watched():
            try:
                h = config_history.history(HIST_REPO, p, 15) if (HIST_REPO / ".git").exists() else []
            except RuntimeError:
                h = []
            out.append({"path": str(p), "versions": h})
        return out
    return {"files": await asyncio.to_thread(work), "folder": str(HIST_REPO)}


@app.post("/v1/config-history/snapshot", dependencies=[Depends(manager_auth)])
async def config_history_snapshot() -> Any:  # noqa: ANN401
    return {"changed": await asyncio.to_thread(_snap)}


@app.get("/v1/config-history/show", dependencies=[Depends(manager_auth)])
async def config_history_show(path: str, rev: str) -> Any:  # noqa: ANN401
    try:
        return {"text": await asyncio.to_thread(config_history.restore_text, HIST_REPO, _pick(path), rev)}
    except (ValueError, RuntimeError) as e:
        raise HTTPException(400, str(e)) from None


@app.get("/v1/config-history/diff", dependencies=[Depends(manager_auth)])
async def config_history_diff(path: str, rev: str) -> Any:  # noqa: ANN401
    try:
        return {"diff": await asyncio.to_thread(config_history.diff_text, HIST_REPO, _pick(path), rev)}
    except (ValueError, RuntimeError) as e:
        raise HTTPException(400, str(e)) from None


# ---------------------------------------------------------------- to-dos
def _load(path: Path) -> list[dict[str, Any]]:
    d = jsonfile.load(path, [])
    return d if isinstance(d, list) else []


@app.post("/v1/assistant/todos", dependencies=[Depends(manager_auth)])
async def todo_add(body: dict[str, Any]) -> Any:  # noqa: ANN401
    text = str((body or {}).get("text") or "").strip()[:300]
    if not text:
        raise HTTPException(400, "say what to remember")
    t = {**life.parse_todo(text), "id": uuid.uuid4().hex[:8], "created": int(time.time()), "done": False}
    if not t.get("task"):
        raise HTTPException(400, "I could not find the task in that")
    with _lock:
        rows = _load(TODOS) + [t]
        jsonfile.save(TODOS, rows[-500:])
    return t


def _due_now(t: dict[str, Any], latest: dict[str, Any], now: float) -> bool:
    if t.get("done"):
        return False
    if t.get("due") and t["due"] <= time.strftime("%Y-%m-%d", time.localtime(now)):
        tm = t.get("time")
        return not tm or tm <= time.strftime("%H:%M", time.localtime(now))
    place = str(t.get("place") or "")
    if place and latest.get("fix_ts") and now - float(latest["fix_ts"]) < 2400:
        here = str(latest.get("place") or "")
        return (place in ("out", "away") and here != "home") or (place == here) or (place == "leaving" and latest.get("activity") == "vehicle")
    return False


@app.get("/v1/assistant/todos", dependencies=[Depends(manager_auth)])
async def todo_list() -> Any:  # noqa: ANN401
    import routes_assistant
    latest = await asyncio.to_thread(routes_assistant._sensor_latest)
    now = time.time()
    rows = [t for t in await asyncio.to_thread(_load, TODOS) if not t.get("done")]
    return {"items": [{**t, "due_now": _due_now(t, latest, now)} for t in rows]}


@app.post("/v1/assistant/todos/{tid}/done", dependencies=[Depends(manager_auth)])
async def todo_done(tid: str) -> Any:  # noqa: ANN401
    with _lock:
        rows = _load(TODOS)
        hit = next((t for t in rows if t.get("id") == tid), None)
        if hit is None:
            raise HTTPException(404, "no such to-do")
        hit["done"] = True
        jsonfile.save(TODOS, rows)
    return {"ok": True}


# ---------------------------------------------------------------- incidents
def _store_incident(inc: dict[str, Any]) -> None:
    with _lock:
        rows = _load(INCIDENTS)
        if any(r.get("id") == inc["id"] for r in rows):
            return
        jsonfile.save(INCIDENTS, (rows + [inc])[-200:])


@app.get("/v1/assistant/incidents", dependencies=[Depends(manager_auth)])
async def incidents_list() -> Any:  # noqa: ANN401
    return {"items": list(reversed(await asyncio.to_thread(_load, INCIDENTS)))[:50]}


@app.post("/v1/assistant/incidents", dependencies=[Depends(manager_auth)])
async def incidents_add(body: dict[str, Any]) -> Any:  # noqa: ANN401
    inc = incidents_mod.incident(str((body or {}).get("trigger") or "manual"), str((body or {}).get("source") or "unknown")[:60],
                                 str((body or {}).get("log") or "")[-6000:])
    await asyncio.to_thread(_store_incident, inc)
    return inc


_seen_down: set[str] = set()


def _watch_containers() -> None:
    time.sleep(120)
    while True:
        try:
            for c in list(docker.containers.values()):
                s = str(c.get("s") or "")
                key = f"{c['n']}:{s}"
                if c.get("st") in ("exited", "dead") and "Exited (0)" not in s and "Exited (143)" not in s and key not in _seen_down:
                    _seen_down.add(key)
                    log = subprocess.run(["docker", "logs", "--tail", "60", c["n"]], capture_output=True, text=True, timeout=20, check=False)
                    _store_incident(incidents_mod.incident("container_exit", c["n"], (log.stdout + log.stderr)[-6000:] + "\n" + s))
        except Exception as e:  # noqa: BLE001
            print(f"incident watcher: {e}", flush=True)
        time.sleep(60)


threading.Thread(target=_watch_containers, name="incident-watch", daemon=True).start()


# ---------------------------------------------------------------- A5: OOM kills and failed builds are collected too
FAIL_STATE = CONFIG_PATH.parent / "incident-watch.json"


def _fail_state() -> dict[str, Any]:
    try:
        d = json.loads(FAIL_STATE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_fail_state(st: dict[str, Any]) -> None:
    try:
        FAIL_STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FAIL_STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(st), encoding="utf-8")
        tmp.replace(FAIL_STATE)
    except OSError:
        pass


def _enrich(inc: dict[str, Any]) -> None:
    """Best effort: one plain-English line from the local AI (missing when no model answers)."""
    try:
        import smart
        r = smart.ai.chat("incidents", [
            {"role": "system", "content": "Explain this computer failure in ONE short sentence a non-expert understands. No lists."},
            {"role": "user", "content": inc.get("cause", "") + "\n" + str(inc.get("log_tail", ""))[-1200:]}], 80, 20)
        text = str((r or {}).get("text") or "").strip()
        if text:
            inc["summary"] = text[:240]
    except Exception:  # noqa: BLE001 - no local model / busy: the rule-based cause and fix are enough
        pass


def _scan_oom(st: dict[str, Any]) -> None:
    since = float(st.get("oom_at") or (time.time() - 3600))
    try:
        p = subprocess.run(["journalctl", "-k", "--since", f"@{int(since)}", "--no-pager", "-o", "cat"],
                           capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return
    seen = list(st.get("oom") or [])
    fresh = []
    for line in (p.stdout or "").splitlines():
        low = line.lower()
        if "killed process" not in low and "out of memory" not in low:
            continue
        h = hashlib.sha1(line.encode("utf-8")).hexdigest()[:16]
        if h in seen:
            continue
        seen.append(h)
        fresh.append(line)
    st["oom"] = seen[-80:]
    st["oom_at"] = time.time()
    for line in fresh[:5]:
        inc = incidents_mod.incident("oom", "kernel", line)
        _enrich(inc)
        _store_incident(inc)


def _scan_builds(st: dict[str, Any]) -> None:
    done = dict(st.get("build") or {})
    for p in sorted(Path("/fast").glob("build-*.out")):
        try:
            m = p.stat().st_mtime
        except OSError:
            continue
        if done.get(p.name) == m or time.time() - m < 120 or time.time() - m > 3 * 86400:
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")[-30000:]
        except OSError:
            continue
        low = text.lower()
        done[p.name] = m
        if "build failed" in low or "compile check failed" in low:
            inc = incidents_mod.incident("build", "build:" + p.name, text)
            _enrich(inc)
            _store_incident(inc)
    st["build"] = done


def _watch_system_failures() -> None:
    time.sleep(90)
    while True:
        try:
            st = _fail_state()
            _scan_oom(st)
            _scan_builds(st)
            _save_fail_state(st)
        except Exception as e:  # noqa: BLE001 - the watcher must survive any one bad log
            print(f"failure watcher: {e}", flush=True)
        time.sleep(300)


threading.Thread(target=_watch_system_failures, name="failure-watch", daemon=True).start()


# ---------------------------------------------------------------- space plan
def _du(path: Path, older_days: int = 0) -> int:
    total, cut = 0, time.time() - older_days * 86400
    try:
        for p in path.rglob("*") if path.is_dir() else [path]:
            try:
                if p.is_file() and (not older_days or p.stat().st_mtime < cut):
                    total += p.stat().st_size
            except OSError:
                continue
    except OSError:
        pass
    return total


def _docker_reclaimable() -> int:
    try:
        r = subprocess.run(["docker", "system", "df", "--format", "{{json .}}"], capture_output=True, text=True, timeout=25, check=False)
        total = 0
        for ln in r.stdout.splitlines():
            d = json.loads(ln)
            if d.get("Type") in ("Images", "Build Cache"):
                v = str(d.get("Reclaimable", "0B")).split(" ")[0].upper()
                num = float("".join(ch for ch in v if ch.isdigit() or ch == ".") or 0)
                unit = "".join(ch for ch in v if ch.isalpha())
                total += int(num * {"B": 1, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}.get(unit, 1))
        return total
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


@app.get("/v1/assistant/space-plan", dependencies=[Depends(manager_auth)])
async def space_plan_get(need_gb: float = 20.0) -> Any:  # noqa: ANN401
    def work() -> dict[str, Any]:
        sizes = {"docker_prune": _docker_reclaimable(),
                 "old_backups": _du(Path("/tmp/opencode/backups"), 30) + _du(Path("/fast/opencode/backups"), 30),
                 "hdd_old": sum(_du(p) for p in [Path.home() / ".local/share/opencode.hdd-old", Path.home() / ".venvs/homelab-agent.hdd-old"] if p.exists()),
                 "gradle": _du(Path("/fast/gradle"), 60) if Path("/fast/gradle").exists() else 0}
        items = [{"id": i, "label": label, "bytes": sizes.get(i, 0), "action": action, "safe": i != "longstore"}
                 for i, label, action in space_plan.SOURCES if i in sizes]
        return space_plan.build(items, need_gb)
    return await asyncio.to_thread(work)


# ---------------------------------------------------------------- GPU sharing
@app.get("/v1/gamingpc/gpu-share", dependencies=[Depends(manager_auth)])
async def gpu_share_get() -> Any:  # noqa: ANN401
    import routes_gamingpc
    st = routes_gamingpc.pc.live.get("helper") or {}
    gpu = st.get("gpu") or {}
    total, used = float(gpu.get("mem_total") or 0), float(gpu.get("mem_used") or 0)
    sample = {"game": bool(st.get("games")), "gpu_util": gpu.get("util"), "vram_free_mb": max(0.0, total - used),
              "power_w": gpu.get("power_w"), "power_limit_w": gpu.get("power_limit_w")}
    manual = bool(routes_gamingpc.pc.cfg.get("gpu_manual_stop"))
    return {**gpu_share.decide(sample, manual_stop=manual), "manual_stop": manual, "sample": sample, "online": bool(routes_gamingpc.pc.live.get("online"))}


@app.post("/v1/gamingpc/gpu-stop", dependencies=[Depends(manager_auth)])
async def gpu_stop(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """The manual "Stop GPU jobs" button: {on: true} stops and blocks background GPU jobs on the gaming PC, {on: false} allows them again."""
    import routes_gamingpc
    on = bool((body or {}).get("on", True))
    routes_gamingpc.pc.cfg["gpu_manual_stop"] = on
    routes_gamingpc.pc._save()
    return await gpu_share_get()


# ---------------------------------------------------------------- mesh
def _mesh_nodes() -> list[dict[str, Any]]:
    try:
        return mesh_status.mine(list(mesh_hub.nodes()))
    except Exception:  # noqa: BLE001
        return []


@app.get("/v1/mesh/status", dependencies=[Depends(manager_auth)])
async def mesh_status_get() -> Any:  # noqa: ANN401
    nodes = await asyncio.to_thread(_mesh_nodes)
    return {"row": mesh_status.row(nodes), "alerts": mesh_status.alerts(nodes)}


def _mesh_alerts() -> list[dict[str, str]]:
    return mesh_status.alerts(_mesh_nodes())


if _mesh_alerts not in ALERT_SOURCES:
    ALERT_SOURCES.append(_mesh_alerts)


# ---------------------------------------------------------------- weekly digest (E2) and travel pack (G2)
@app.get("/v1/assistant/digest/weekly", dependencies=[Depends(manager_auth)])
async def digest_weekly() -> Any:  # noqa: ANN401
    import assistant_planners
    import routes_assistant

    def work() -> dict[str, Any]:
        db = routes_assistant.db
        events = db.events_of(("watch", "read_book", "read_manga", "finished", "dropped"), time.time() - 7 * 86400, 20000)
        week = time.time() - 7 * 86400
        rated = [r for r in db.ratings() if float(r.get("ts") or 0) >= week]
        liked = [str(r["title"]) for r in rated if int(r.get("rating") or 0) > 0 and r.get("title")]
        disliked = [str(r["title"]) for r in rated if int(r.get("rating") or 0) < 0 and r.get("title")]
        return {"text": assistant_planners.weekly_digest(events, liked, disliked), "liked": liked, "disliked": disliked}
    return await asyncio.to_thread(work)


@app.get("/v1/assistant/travel-pack", dependencies=[Depends(manager_auth)])
async def travel_pack_get(days: int = 3, free_gb: float = 20.0) -> Any:  # noqa: ANN401
    """G2: what the phone should download before a trip, sized to its free space minus 5 GB (the phone passes `free_gb`)."""
    import assistant_planners
    import assistant_trip
    import manga as manga_mod
    import routes_assistant

    def work() -> dict[str, Any]:
        state = routes_assistant.RealServices().books_state()
        view = manga_mod.downloaded()
        chapters = assistant_trip.pick(view.get("series") or [], state, n=min(60, 8 * max(1, days)), max_bytes=2 * 2**30)
        cands = [{"kind": "manga", "title": f"{c['series']} Ch {c['chapter']}", "bytes": c["size"] or 20 * 2**20, "priority": 2, "iid": c["iid"]} for c in chapters]
        titles = routes_assistant.RealServices().audiobook_titles()
        for iid, pos in (state.get("pos") or {}).items():
            if isinstance(pos, dict) and pos.get("ms") and iid in titles and float(pos.get("f") or 0) < 0.97:
                cands.append({"kind": "audiobook", "title": titles[iid], "bytes": 450 * 2**20, "priority": 1, "iid": iid})
        return assistant_planners.travel_pack(int(free_gb * 2**30), days, cands)
    return await asyncio.to_thread(work)


# ---------------------------------------------------------------- dub radar (B3) and season-finished cards (B4)
DUB_STATE = CONFIG_PATH.parent / "dub-radar.json"
_dub_cache: tuple[float, list[dict[str, Any]]] = (0.0, [])


def _dub_episodes() -> list[dict[str, Any]]:
    """Episodes of every anime followed in dub (Sonarr tag anime-dub) with their file's custom-format score (100 = dub)."""
    import routes_arr
    sonarr = routes_arr.client("sonarr")
    out: list[dict[str, Any]] = []
    for s in sonarr.all():
        if "anime-dub" not in (s.get("tags") or []):
            continue
        sid = s.get("id")
        scores = {f.get("id"): int(f.get("customFormatScore") or 0) for f in (sonarr.http.call(f"/episodefile?seriesId={sid}") or [])}
        for e in sonarr.http.call(f"/episode?seriesId={sid}") or []:
            if not e.get("hasFile"):
                continue
            score = scores.get(e.get("episodeFileId"), 0)
            out.append({"series": s.get("title") or s.get("name") or str(sid), "season": int(e.get("seasonNumber") or 0),
                        "episode": int(e.get("episodeNumber") or 0), "has_file": True, "dub_followed": True,
                        "score": score, "dub": score >= 100})
    return out


def _dub_snapshot(force: bool = False) -> list[dict[str, Any]]:
    global _dub_cache
    if not force and time.time() - _dub_cache[0] < 6 * 3600 and _dub_cache[1]:
        return _dub_cache[1]
    _dub_cache = (time.time(), _dub_episodes())
    return _dub_cache[1]


@app.get("/v1/anime/dub-waiting", dependencies=[Depends(manager_auth)])
async def dub_waiting_get(refresh: bool = False) -> Any:  # noqa: ANN401
    import assistant_media_rules
    if not _dub_cache[1] and not refresh:
        # first call after a start: Sonarr is asked for ~75 series, which can take minutes on this machine - answer at once
        # and fill the snapshot in the background (the daily radar also does it)
        if not getattr(dub_waiting_get, "_loading", False):
            dub_waiting_get._loading = True  # type: ignore[attr-defined]

            def fill() -> None:
                try:
                    _dub_snapshot(force=True)
                except Exception as e:  # noqa: BLE001
                    print(f"dub snapshot: {e}", flush=True)
                finally:
                    dub_waiting_get._loading = False  # type: ignore[attr-defined]
            threading.Thread(target=fill, name="dub-snapshot", daemon=True).start()
        return {"waiting": [], "dubbed": 0, "episodes": 0, "loading": True}
    eps = await asyncio.to_thread(_dub_snapshot, refresh)
    return {"waiting": assistant_media_rules.dub_waiting(eps), "dubbed": sum(1 for e in eps if e["dub"]), "episodes": len(eps)}


def _dub_radar_once() -> list[str]:
    """Compare with yesterday's snapshot, tell "What I did" about episodes that just became dub."""
    import assistant_media_rules
    import routes_assistant
    now_eps = _dub_snapshot(force=True)
    before = jsonfile.load(DUB_STATE, [])
    msgs = assistant_media_rules.new_dubs(before if isinstance(before, list) else [], now_eps) if before else []
    for m in msgs[:20]:
        routes_assistant.db.add_action("dub_radar", {"text": m}, "media", 1.0, "daily dub check", None, True)
    jsonfile.save(DUB_STATE, now_eps, indent=None)
    return msgs


def _dub_loop() -> None:
    time.sleep(1800)
    while True:
        try:
            _dub_radar_once()
        except Exception as e:  # noqa: BLE001 - Sonarr down: try tomorrow
            print(f"dub radar: {e}", flush=True)
        time.sleep(86400)


threading.Thread(target=_dub_loop, name="dub-radar", daemon=True).start()


@app.get("/v1/assistant/season-finished", dependencies=[Depends(manager_auth)])
async def season_finished_get() -> Any:  # noqa: ANN401
    """B4: seasons whose last episode was just watched (>= 90 %), as For-now style cards."""
    import assistant_media_rules
    import routes_jellyfin

    def work() -> list[dict[str, Any]]:
        jf = routes_jellyfin.client()
        c = jf
        uid = c._user_id()
        r = c.http.call(f"/Items?userId={uid}&includeItemTypes=Episode&recursive=true&isPlayed=true&sortBy=DatePlayed&sortOrder=Descending"
                        "&limit=120&fields=UserData,SeriesName")
        series_ids: dict[str, str] = {}
        for e in r.get("Items", []):
            series_ids[str(e.get("SeriesId"))] = str(e.get("SeriesName") or "")
        eps: list[dict[str, Any]] = []
        for sid, name in list(series_ids.items())[:15]:
            rr = c.http.call(f"/Shows/{sid}/Episodes?userId={uid}&isMissing=false&fields=UserData,Path")
            for e in rr.get("Items", []):
                ud = e.get("UserData") or {}
                played = 100.0 if ud.get("Played") else float(ud.get("PlayedPercentage") or 0)
                last = ud.get("LastPlayedDate") or ""
                try:
                    ts = time.mktime(time.strptime(last[:19], "%Y-%m-%dT%H:%M:%S")) if last else 0.0
                except ValueError:
                    ts = 0.0
                eps.append({"series": name, "series_id": sid, "season": int(e.get("ParentIndexNumber") or 0),
                            "episode": int(e.get("IndexNumber") or 0),
                            "played_pct": played, "last_played": ts, "has_file": e.get("LocationType") != "Virtual"})
        return assistant_media_rules.finished_seasons(eps)
    try:
        return {"items": await asyncio.to_thread(work)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Jellyfin did not answer: {str(e)[:100]}") from None


@app.post("/v1/assistant/season-finished/next", dependencies=[Depends(manager_auth)])
async def season_finished_next(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """B4 "Next season": monitor and search the next season of a just-finished series (dub stays dub when tagged)."""
    import routes_arr
    import routes_jellyfin

    sid = str((body or {}).get("series_id") or "")
    season = int((body or {}).get("season") or 0)
    if not sid or season <= 0:
        raise HTTPException(400, "send series_id and season")

    def work() -> dict[str, Any]:
        jf = routes_jellyfin.client()
        info = jf.http.call(f"/Items/{sid}?userId={jf._user_id()}&fields=ProviderIds,SeriesName,Name")
        title = str(info.get("Name") or info.get("SeriesName") or "")
        tvdb = int(((info.get("ProviderIds") or {}).get("Tvdb")) or 0)
        c = routes_arr.client("sonarr")
        hits = c.lookup(f"tvdb:{tvdb}") if tvdb else c.lookup(title)
        hit = next((h for h in hits if (not tvdb or int(h.get("tvdbId") or 0) == tvdb)), None)
        if hit is None and hits:
            hit = hits[0]
        if hit is None:
            raise HTTPException(404, "Sonarr does not know this series")
        later = sorted(int(s.get("seasonNumber") or 0) for s in hit.get("seasons") or []
                       if int(s.get("seasonNumber") or 0) > season)
        if not later:
            return {"ok": True, "done": True, "series": title, "text": "There is no later season yet - it will be followed when it airs."}
        nxt = later[0]
        dub = "anime-dub" in [str(t).lower() for t in hit.get("tags") or []]
        c.get_season(tvdb or None, title, nxt, ["anime"] if dub else None, dub=dub)
        return {"ok": True, "series": title, "season": nxt, "text": f"Getting {title} S{nxt}" + (" (English dub)" if dub else "")}
    try:
        return await asyncio.to_thread(work)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Sonarr did not answer: {str(e)[:120]}") from None


@app.post("/v1/assistant/season-finished/free", dependencies=[Depends(manager_auth)])
async def season_finished_free(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """B4 "Free the space": first a preview, then (confirm=true) move the season's files into the TV library's
    `.trash` folder. Never deletes, never touches a liked series, and the owner always confirms twice."""
    import routes_longstore
    import routes_jellyfin
    import taste

    sid = str((body or {}).get("series_id") or "")
    season = int((body or {}).get("season") or 0)
    confirm = bool((body or {}).get("confirm"))
    if not sid or season <= 0:
        raise HTTPException(400, "send series_id and season")

    def work() -> dict[str, Any]:
        jf = routes_jellyfin.client()
        rr = jf.http.call(f"/Shows/{sid}/Episodes?userId={jf._user_id()}&season={season}&fields=Path,SeriesName")
        items = [e for e in rr.get("Items", []) if e.get("Path")]
        files: list[tuple[Path, dict[str, Any]]] = []
        total = 0
        for e in items:
            p = routes_longstore.host_path(str(e.get("Path")))
            try:
                if p and p.is_file():
                    files.append((p, e))
                    total += p.stat().st_size
            except OSError:
                pass
        name = str((items[0].get("SeriesName") if items else "") or "")
        if not confirm:
            return {"ask": True, "series": name, "season": season, "files": len(files), "bytes": total}
        if taste.Taste.load().protected("tv", sid, name):
            raise HTTPException(409, "You liked this (👍), so it is protected. Remove the like first to free it.")
        if not files:
            return {"ok": True, "series": name, "season": season, "files": 0, "bytes": 0}
        root = next((r for r in routes_longstore.JF_MOUNTS.values() if r in files[0][0].parents), files[0][0].parent)
        dest = root / ".trash" / f"{name} S{season:02d}"
        dest.mkdir(parents=True, exist_ok=True)
        moved = 0
        for p, _e in files:
            dst, n = dest / p.name, 1
            while dst.exists():
                dst = dest / f"{p.stem} ({n}){p.suffix}"
                n += 1
            try:
                shutil.move(str(p), str(dst))
                moved += 1
            except OSError:
                pass
        try:
            jf.scan()
        except Exception:  # noqa: BLE001 - the files are already safe in .trash
            pass
        return {"ok": True, "series": name, "season": season, "files": moved, "bytes": total, "trash": str(dest)}
    return await asyncio.to_thread(work)


# ---------------------------------------------------------------- where was I? (E1)
@app.get("/v1/assistant/where-was-i", dependencies=[Depends(manager_auth)])
async def where_was_i_get() -> Any:  # noqa: ANN401
    """One screen of "what you were doing": last watched / read / listened (events), Jellyfin's resume rows, and the last
    thing on each computer screen (screen recall captions). Each line says when."""
    import assistant_stats
    import routes_assistant

    def work() -> dict[str, Any]:
        events = routes_assistant.db.events(time.time() - 3 * 86400, "", 100000)
        lines: list[dict[str, str]] = []
        text = assistant_stats.where_was_i(events)
        for part in text.split(" · "):
            if ": " in part and not part.startswith("I haven't"):
                lines.append({"kind": "event", "text": part})
        try:
            import routes_jellyfin
            for r in (routes_jellyfin.client().resume(3) or [])[:3]:
                left = ""
                if r.get("runtime_s") and r.get("resume_s") is not None:
                    left = f" ({max(0, int((float(r['runtime_s']) - float(r['resume_s'])) / 60))} min left)"
                lines.append({"kind": "watch", "text": f"{r.get('series') or ''} {r.get('name') or ''}".strip() + left, "id": str(r.get("id") or "")})
        except Exception:  # noqa: BLE001 - Jellyfin may be down
            pass
        try:
            import routes_recall
            for target, label in (("pc", "On the server"), ("gaming", "On the gaming PC"), ("phone", "On the phone")):
                rows = routes_recall.recall.timeline("", target, 500)
                if rows:
                    last = rows[-1]
                    cap = str(last.get("caption") or last.get("app") or "").strip()
                    when = time.strftime("%a %H:%M", time.localtime(float(last["ts"])))
                    lines.append({"kind": "screen", "text": f"{label} ({when}): {cap[:100]}" if cap else f"{label} ({when})"})
        except Exception:  # noqa: BLE001
            pass
        return {"text": text, "lines": lines}
    return await asyncio.to_thread(work)


# ---------------------------------------------------------------- internet-down mode (H16)
_wan: list[bool] = []
_wan_at = 0.0


def _wan_ok() -> bool:
    import socket
    for host, port in (("1.1.1.1", 443), ("8.8.8.8", 53), ("9.9.9.9", 443)):
        try:
            with socket.create_connection((host, port), timeout=3):
                return True
        except OSError:
            continue
    return False


def _wan_loop() -> None:
    global _wan_at
    time.sleep(60)
    while True:
        try:
            _wan.append(_wan_ok())
            del _wan[:-10]
            _wan_at = time.time()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(30)


threading.Thread(target=_wan_loop, name="wan-check", daemon=True).start()


def _internet_down() -> bool:
    return life.internet_down(True, list(_wan), 3)


@app.get("/v1/net/internet", dependencies=[Depends(manager_auth)])
async def internet_state() -> Any:  # noqa: ANN401
    """The server's view: is the OUTSIDE internet reachable? (the phone switches to internet-down mode: Wi-Fi-only apps, local AI, offline shelves)"""
    return {"down": _internet_down(), "checks": list(_wan), "checked": int(_wan_at)}


def _internet_alerts() -> list[dict[str, str]]:
    return [{"id": "inet:down", "x": "The internet is down (the server and your network work). Local features, downloads already on the phone and the local AI still work."}] if _internet_down() else []


if _internet_alerts not in ALERT_SOURCES:
    ALERT_SOURCES.append(_internet_alerts)


# ---------------------------------------------------------------- device health (M1 #16) and the live manual (M3 #4)
@app.get("/v1/assistant/device-health", dependencies=[Depends(manager_auth)])
async def device_health() -> Any:  # noqa: ANN401
    """Drive trends (SMART forecast) in the assistant's words: what may fail soon and why."""
    import extras
    import host_monitor
    import smart_forecast

    def work() -> dict[str, Any]:
        limit = int(host_monitor.CFG.get("reallocated_limit", 100)) if hasattr(host_monitor, "CFG") else 100
        findings = extras.smart_findings(host_monitor.disks, max(limit, 10))
        return {"text": smart_forecast.forecast_line(findings), "worst": smart_forecast.worst_level(findings),
                "items": [{"level": f.get("level"), "text": smart_forecast.finding_line(f)} for f in findings][:20]}
    return await asyncio.to_thread(work)


@app.get("/v1/assistant/manual", dependencies=[Depends(manager_auth)])
async def live_manual() -> Any:  # noqa: ANN401
    import assistant_planners
    import server_app

    def work() -> str:
        return assistant_planners.homelab_manual(list(server_app.docker.containers.values()), dict(server_app.app_store.versions()),
                                                 str(server_app.__version__), list(getattr(server_app.host_monitor, "disks", []) or []),
                                                 time.strftime("%Y-%m-%d %H:%M"))
    return {"markdown": await asyncio.to_thread(work)}


# ---------------------------------------------------------------- living Home header (J1)
@app.get("/v1/assistant/home-line", dependencies=[Depends(manager_auth)])
async def home_line_get() -> Any:  # noqa: ANN401
    import assistant_planners
    import routes_assistant

    def work() -> dict[str, str]:
        now = time.time()
        eps = chapters = finishing = 0
        try:
            import routes_jellyfin
            for r in routes_jellyfin.client().latest(30) or []:
                added = str(r.get("added") or "")
                try:
                    ts = time.mktime(time.strptime(added[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
                except ValueError:
                    continue
                if now - ts < 86400 and str(r.get("type")) == "Episode" and not r.get("played"):
                    eps += 1
        except Exception:  # noqa: BLE001 - Jellyfin may be down
            pass
        try:
            import manga as manga_mod
            for r in manga_mod.recent() or []:
                at = float(r.get("at") or 0)
                if now - (at / 1000 if at > 1e11 else at) < 86400:
                    chapters += 1
        except Exception:  # noqa: BLE001
            pass
        try:
            for t in routes_assistant.RealServices().qb_torrents() or []:
                if 0.85 <= float(t.get("progress") or 0) < 1.0 and "paused" not in str(t.get("state") or ""):
                    finishing += 1
        except Exception:  # noqa: BLE001
            pass
        event = ""
        try:
            today = time.strftime("%Y-%m-%d")
            upcoming = sorted((e for e in _load(CAL_FILE) if str(e.get("date")) >= today), key=lambda e: e["date"])
            if upcoming:
                import datetime as _dt
                d = _dt.date.fromisoformat(upcoming[0]["date"])
                words = str(upcoming[0].get("text") or upcoming[0].get("why") or "").split()
                event = " ".join(words[:3]) + " " + d.strftime("%a")
        except Exception:  # noqa: BLE001
            pass
        return assistant_planners.home_line(time.localtime(now).tm_hour, eps, chapters, event.strip(), finishing)
    return await asyncio.to_thread(work)


# ---------------------------------------------------------------- bandwidth brain (A1): downloads slow down while the owner streams from outside
_bw_state = {"limited": False}


def _bandwidth_once() -> str:
    """While a remote stream plays, qBittorrent's global download limit drops to 60 % of the line (config [assistant] line_mbps);
    it goes back to unlimited afterwards. Does nothing when line_mbps is not set. Downloads are never paused."""
    import routes_assistant
    line = float((CFG.get("assistant") or {}).get("line_mbps") or 0)
    if line <= 0:
        return "off (set [assistant] line_mbps)"
    sig = routes_assistant._presence_signals()
    remote = bool(sig.get("playing") and sig.get("remote_stream"))
    q = routes_assistant.RealServices()._qb()
    if remote and not _bw_state["limited"]:
        q.call("/transfer/setDownloadLimit", {"limit": int(line * 0.6 * 125_000)})
        _bw_state["limited"] = True
        routes_assistant.db.add_action("bandwidth", {"text": f"Downloads limited to {int(line * 0.6)} Mbit/s while you stream from outside"}, "downloads", 1.0, "remote stream", None, True)
        return "limited"
    if not remote and _bw_state["limited"]:
        q.call("/transfer/setDownloadLimit", {"limit": 0})
        _bw_state["limited"] = False
        return "released"
    return "limited" if _bw_state["limited"] else "idle"


def _bandwidth_loop() -> None:
    time.sleep(240)
    while True:
        try:
            _bandwidth_once()
        except Exception as e:  # noqa: BLE001 - qBittorrent / Jellyfin down: try again next minute
            print(f"bandwidth brain: {e}", flush=True)
        time.sleep(60)


threading.Thread(target=_bandwidth_loop, name="bandwidth-brain", daemon=True).start()


# ---------------------------------------------------------------- usual leaving time (N2: pack the trip reading before leaving)
@app.get("/v1/assistant/leaving-time", dependencies=[Depends(manager_auth)])
async def leaving_time() -> Any:  # noqa: ANN401
    """Median time of day of the owner's weekday departures from home (place_leave events), minus 45 minutes = when the phone should pack."""
    import routes_assistant

    def work() -> dict[str, Any]:
        evs = routes_assistant.db.events(time.time() - 60 * 86400, "place_leave", 5000)
        mins = []
        for e in evs:
            if str(e.get("subject")) != "home":
                continue
            t = time.localtime(float(e["ts"]))
            if t.tm_wday < 5:
                mins.append(t.tm_hour * 60 + t.tm_min)
        if len(mins) < 3:
            return {"known": False, "samples": len(mins)}
        mins.sort()
        mid = mins[len(mins) // 2]
        pack = max(0, mid - 45)
        return {"known": True, "samples": len(mins), "leave": f"{mid // 60:02d}:{mid % 60:02d}", "pack_at": f"{pack // 60:02d}:{pack % 60:02d}"}
    return await asyncio.to_thread(work)


# ---------------------------------------------------------------- to-do reminders (H11): a due to-do becomes a Home alert until it is done
def _todo_alerts() -> list[dict[str, str]]:
    try:
        import routes_assistant
        latest = routes_assistant._sensor_latest()
        now = time.time()
        return [{"id": f"todo:{t['id']}", "x": "Reminder: " + str(t.get("task")),
                 "actions": [{"label": "Done", "method": "POST", "path": f"/v1/assistant/todos/{t['id']}/done", "body": {}}]}
                for t in _load(TODOS) if _due_now(t, latest, now)]
    except Exception:  # noqa: BLE001 - reminders are optional
        return []


if _todo_alerts not in ALERT_SOURCES:
    ALERT_SOURCES.append(_todo_alerts)


# ---------------------------------------------------------------- rain alert before leaving (H12)
# Open-Meteo (free, no key) for the home point set in Home & away; asked at most every 30 min and only when a usual
# leaving time is known, today is a weekday and it is within 90 minutes before that time.
_rain: dict[str, Any] = {"at": 0.0, "day": "", "hours": {}}


def _rain_hours(lat: float, lon: float) -> dict[int, int]:
    import urllib.request
    url = (f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&hourly=precipitation_probability"
           "&forecast_days=1&timezone=auto")
    with urllib.request.urlopen(url, timeout=10) as r:  # noqa: S310 - fixed https host
        d = json.loads(r.read().decode())
    hrs = (d.get("hourly") or {})
    return {int(str(t)[11:13]): int(p or 0) for t, p in zip(hrs.get("time") or [], hrs.get("precipitation_probability") or [])}


def _rain_alerts() -> list[dict[str, str]]:
    try:
        now = time.localtime()
        if now.tm_wday >= 5:
            return []
        import routes_assistant
        import routes_presence
        home = routes_presence.presence.home
        if home.get("lat") is None or home.get("lon") is None:
            return []
        evs = routes_assistant.db.events(time.time() - 60 * 86400, "place_leave", 5000)
        mins = sorted(time.localtime(float(e["ts"])).tm_hour * 60 + time.localtime(float(e["ts"])).tm_min
                      for e in evs if str(e.get("subject")) == "home" and time.localtime(float(e["ts"])).tm_wday < 5)
        if len(mins) < 3:
            return []
        leave = mins[len(mins) // 2]
        cur = now.tm_hour * 60 + now.tm_min
        if not (leave - 90 <= cur <= leave):
            return []
        day = time.strftime("%Y-%m-%d")
        if _rain["day"] != day or time.time() - float(_rain["at"]) > 1800:
            _rain.update(day=day, at=time.time(), hours=_rain_hours(float(home["lat"]), float(home["lon"])))
        msg = life.rain_alert(_rain["hours"], leave // 60)
        return [{"id": f"rain:{day}", "x": msg}] if msg else []
    except Exception:  # noqa: BLE001 - weather is optional; offline = no alert
        return []


if _rain_alerts not in ALERT_SOURCES:
    ALERT_SOURCES.append(_rain_alerts)


# ---------------------------------------------------------------- anime season planner (B5)
_season: dict[str, Any] = {"at": 0.0, "rows": []}


def _anilist_season() -> list[dict[str, Any]]:
    import urllib.request
    now = time.localtime()
    season = ("WINTER", "SPRING", "SUMMER", "FALL")[(now.tm_mon - 1) // 3]
    q = ("query{Page(perPage:50){media(type:ANIME,season:%s,seasonYear:%d,sort:POPULARITY_DESC,isAdult:false,format_in:[TV,TV_SHORT,ONA])"
         "{id title{english romaji} genres averageScore studios(isMain:true){nodes{name}} coverImage{large} description(asHtml:false)}}}" % (season, now.tm_year))
    req = urllib.request.Request("https://graphql.anilist.co", data=json.dumps({"query": q}).encode(),
                                 headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"})
    with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 - fixed public API
        media = ((json.loads(r.read(4 << 20)).get("data") or {}).get("Page") or {}).get("media") or []
    out = []
    for m in media:
        t = m.get("title") or {}
        out.append({"id": int(m.get("id") or 0), "title": str(t.get("english") or t.get("romaji") or ""), "genres": [str(g) for g in (m.get("genres") or [])],
                    "studios": [str(n.get("name")) for n in ((m.get("studios") or {}).get("nodes") or [])], "score": int(m.get("averageScore") or 0),
                    "poster": str((m.get("coverImage") or {}).get("large") or ""), "overview": str(m.get("description") or "")[:300]})
    return [r for r in out if r["id"] and r["title"]]


@app.get("/v1/anime/season-planner", dependencies=[Depends(manager_auth)])
async def anime_season_planner(refresh: int = 0) -> Any:  # noqa: ANN401
    """This season's anime, best first for the owner's taste (genres/studios of the anime already followed in Sonarr); followed ones are left out."""
    import assistant_planners
    import routes_arr

    def work() -> dict[str, Any]:
        if refresh or time.time() - float(_season["at"]) > 6 * 3600 or not _season["rows"]:
            _season.update(at=time.time(), rows=_anilist_season())
        from taste import norm
        genres: dict[str, int] = {}
        followed: set[str] = set()
        try:
            for s in routes_arr.client("sonarr").all():
                if str(s.get("seriesType")) != "anime" and "anime-dub" not in (s.get("tags") or []):
                    continue
                followed.add(norm(str(s.get("title") or "")))
                for g in s.get("genres") or []:
                    genres[str(g)] = genres.get(str(g), 0) + 1
        except Exception:  # noqa: BLE001 - Sonarr down: rank by score only
            pass
        rows = [{**r, "followed": norm(r["title"]) in followed} for r in _season["rows"]]
        return {"season": time.strftime("%Y"), "items": assistant_planners.season_rank(rows, genres, {}, 20)}
    try:
        return await asyncio.to_thread(work)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"AniList did not answer: {str(e)[:80]}") from None


# ---------------------------------------------------------------- Sunday digest push (E2): the weekly note becomes an alert (so the phone/watch push shows it) on Sundays 18:00-23:59
_digest_cache: dict[str, Any] = {"day": "", "text": ""}


def _digest_alerts() -> list[dict[str, str]]:
    try:
        now = time.localtime()
        if now.tm_wday != 6 or now.tm_hour < 18:
            return []
        day = time.strftime("%Y-%m-%d")
        if _digest_cache["day"] != day:
            import assistant_planners
            import routes_assistant
            db = routes_assistant.db
            week = time.time() - 7 * 86400
            rated = [r for r in db.ratings() if float(r.get("ts") or 0) >= week]
            liked = [str(r["title"]) for r in rated if int(r.get("rating") or 0) > 0 and r.get("title")]
            disliked = [str(r["title"]) for r in rated if int(r.get("rating") or 0) < 0 and r.get("title")]
            _digest_cache.update(day=day, text=assistant_planners.weekly_digest(db.events(week, "", 100000), liked, disliked))
        return [{"id": f"digest:{day}", "x": "Your week: " + str(_digest_cache["text"])[:400]}] if _digest_cache["text"] else []
    except Exception:  # noqa: BLE001
        return []


if _digest_alerts not in ALERT_SOURCES:
    ALERT_SOURCES.append(_digest_alerts)


# ---------------------------------------------------------------- one book resolver (L1)
@app.get("/v1/books/resolve", dependencies=[Depends(manager_auth)])
async def books_resolve(title: str = "", author: str = "", kind: str = "ebook") -> Any:  # noqa: ANN401
    """Which source has this book? Tries the sources in order (book_sources.ORDER) and returns the first with a matching English result:
    {ok, source, result: [rows], tried: [{name, ok, why}]}. Nothing is downloaded - grab the row with the usual Get button."""
    from collections import OrderedDict

    import audiobook_sources as abs_
    import book_sources
    import libgen
    import open_books
    import routes_arr
    if len(title.strip()) < 2 or kind not in ("ebook", "audiobook"):
        raise HTTPException(400, "title (2+ letters) and kind ebook|audiobook")
    q = (title + " " + author).strip()
    steps: OrderedDict[str, Any] = OrderedDict()
    steps["open_books"] = lambda: open_books.search(title)
    steps["libgen"] = lambda: libgen.search(q)
    steps["abb"] = lambda: abs_.abb_search(q)
    steps["librivox"] = lambda: abs_.librivox_search(title)
    steps["prowlarr_books"] = lambda: routes_arr.client("prowlarr").find(q, "books")
    steps["prowlarr_audio"] = lambda: routes_arr.client("prowlarr").find(q, "audiobooks")
    return await asyncio.to_thread(book_sources.resolve, title.strip(), author.strip(), kind, steps)


# ---------------------------------------------------------------- series / anime / film fallback chain (L2)
@app.get("/v1/series/resolve", dependencies=[Depends(manager_auth)])
async def series_resolve(title: str = "", season: int = 1, kind: str = "tv", dub: int = 0, alt: str = "") -> Any:  # noqa: ANN401
    """When Sonarr/Radarr found nothing: search Prowlarr under alternative names (S02 / 2nd Season / Part 2 / alt names split by |).
    {ok, source, result, tried:[{name, ok, why}], names}. Nothing is grabbed; the series page shows 'no source found anywhere' with these names."""
    import routes_arr
    import series_sources
    if len(title.strip()) < 2 or kind not in ("tv", "anime", "movies"):
        raise HTTPException(400, "title and kind tv|anime|movies")
    names = series_sources.name_variants(title, max(1, season), [a for a in alt.split("|") if a])
    prow = routes_arr.client("prowlarr")
    res = await asyncio.to_thread(series_sources.resolve, names, lambda n: prow.find(n, kind), bool(dub))
    return {**res, "names": names}


# ---------------------------------------------------------------- routines (M2 #4), idle task queue (#5), weekly plan (#18)
QUEUE = CONFIG_PATH.parent / "assistant-queue.json"


@app.get("/v1/assistant/routines", dependencies=[Depends(manager_auth)])
async def assistant_routines() -> Any:  # noqa: ANN401
    """Habits found in the last 4 weeks (same weekday + hour, 3+ times). Suggestions only: nothing runs by itself."""
    import assistant_routines as ar
    import routes_assistant
    return {"items": await asyncio.to_thread(lambda: ar.discover_routines(routes_assistant.db.events(time.time() - 28 * 86400, "", 100000), time.time()))}


def _queue_run(task: str) -> str:
    """The harmless things the idle queue may run, by name (assistant_routines.QUEUE_SAFE)."""
    if task == "season_refresh":
        _season.update(at=0.0)
        return f"{len(_anilist_season())} shows this season"
    if task == "dub_radar":
        return f"{len(_dub_snapshot(True))} dub episodes checked"
    if task == "scan_notes":
        import routes_life
        return f"{routes_life.scan_recent_notes(30)} dates found in notes"
    if task == "restore_drill":
        import routes_restore_drill
        return "passed" if routes_restore_drill.run().get("ok") else "FAILED - see the alert"
    if task == "config_snapshot":
        return f"{len(_snap())} files changed"
    if task == "code_check":
        import routes_assistant_tools
        r = routes_assistant_tools._code_check()
        return f"{r.get('files', 0)} test files, new failures: {', '.join(r.get('new_failures') or []) or 'none'}"
    if task == "logs_compact":
        import routes_logs
        return str(routes_logs._run())[:80]
    raise ValueError("not a queue task")


@app.get("/v1/assistant/queue", dependencies=[Depends(manager_auth)])
async def queue_list() -> Any:  # noqa: ANN401
    import assistant_routines as ar
    return {"items": _load(QUEUE)[-50:], "allowed": list(ar.QUEUE_SAFE)}


@app.post("/v1/assistant/queue", dependencies=[Depends(manager_auth)])
async def queue_add(body: dict[str, Any]) -> Any:  # noqa: ANN401
    import assistant_routines as ar
    task = str((body or {}).get("task") or "")
    if task not in ar.QUEUE_SAFE:
        raise HTTPException(400, "task must be one of: " + ", ".join(ar.QUEUE_SAFE))
    rows = _load(QUEUE)
    if any(r.get("task") == task and not r.get("done") for r in rows):
        return {"ok": True, "already": True}
    rows.append({"id": uuid.uuid4().hex[:8], "task": task, "at": int(time.time()), "done": False, "result": ""})
    jsonfile.save(QUEUE, rows[-100:])
    return {"ok": True}


def _queue_loop() -> None:
    """Every 5 minutes, when the owner is not using the system, run ONE waiting task."""
    time.sleep(900)
    while True:
        try:
            import assistant_presence
            if not assistant_presence.heavy_wait():
                rows = _load(QUEUE)
                nxt = next((r for r in rows if not r.get("done")), None)
                if nxt:
                    try:
                        nxt["result"] = _queue_run(str(nxt["task"]))[:120]
                    except Exception as e:  # noqa: BLE001 - a failing task is a result, not a crash
                        nxt["result"] = "failed: " + str(e)[:80]
                    nxt["done"], nxt["ran"] = True, int(time.time())
                    jsonfile.save(QUEUE, rows[-100:])
        except Exception:  # noqa: BLE001
            pass
        time.sleep(300)


threading.Thread(target=_queue_loop, name="assistant-queue", daemon=True).start()


@app.get("/v1/assistant/week-plan", dependencies=[Depends(manager_auth)])
async def assistant_week_plan() -> Any:  # noqa: ANN401
    """Sunday planning: the next 7 days of the calendar, open to-dos, routines and what waits in the queue - in one list."""
    import assistant_routines as ar
    import routes_assistant
    import routes_life

    def work() -> dict[str, Any]:
        routines = ar.discover_routines(routes_assistant.db.events(time.time() - 28 * 86400, "", 100000), time.time())
        return ar.week_plan(_load(routes_life.CAL), _load(TODOS), routines, [r for r in _load(QUEUE) if not r.get("done")])
    return await asyncio.to_thread(work)


def _plan_alerts() -> list[dict[str, str]]:
    """Sunday from 17:00: one alert with the week's plan; 'Queue the checks' asks the idle queue to run the weekly refreshes."""
    try:
        now = time.localtime()
        if now.tm_wday != 6 or now.tm_hour < 17:
            return []
        import assistant_routines as ar
        import routes_assistant
        import routes_life
        plan = ar.week_plan(_load(routes_life.CAL), _load(TODOS), ar.discover_routines(routes_assistant.db.events(time.time() - 28 * 86400, "", 100000), time.time()), [])
        if not plan["lines"]:
            return []
        return [{"id": "plan:" + time.strftime("%Y-%m-%d"), "x": "Your week: " + " | ".join(plan["lines"][:6])[:420],
                 "actions": [{"label": "Queue the weekly checks", "method": "POST", "path": "/v1/assistant/queue", "body": {"task": "restore_drill"}}]}]
    except Exception:  # noqa: BLE001
        return []


if _plan_alerts not in ALERT_SOURCES:
    ALERT_SOURCES.append(_plan_alerts)
