"""Custom programs (see programs.py): catalog, download/remove, each program's panel and its own routes.

  GET    /v1/programs                      {items: [{id, title, sub, icon, mb, installed, bytes, job}]}
  POST   /v1/programs/{pid}/install        start downloading the program's files (background)
  DELETE /v1/programs/{pid}                remove its files
  GET    /v1/programs/{pid}/panel          the screen the phone draws (also served as /v1/panel/prog-{pid})
  GET    /v1/programs/{pid}/tracks         {items: [{name, group, root, path}]}  - played with the phone's file player
  GET    /v1/programs/{pid}/images         {items: [{name, image, caption}]}
  GET    /v1/programs/{pid}/img/{file}     a picture (JPEG, ?w= width)
  GET    /v1/programs/{pid}/recordings     audio files a decoder can read
  + per program: voyager/book, voyager/decode, iss/now, iss/sstv, iss/sstvtest, noaa/apt, morse/make, morse/answers,
    morse/decode, apod/fetch, sky/tonight, sky/chart.png, quakes/now
Owner devices only (manager phone or an account with `ai_full`... no: with `manage`), since the decoders run heavy jobs.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request, Response

import background
import localai
import programs
from server_app import app, manager_auth

_cache: dict[str, tuple[float, Any]] = {}
_fetching: dict[str, asyncio.Lock] = {}


def _home() -> tuple[float, float]:
    try:
        import routes_presence
        h = routes_presence.presence.home or {}
        if h.get("lat") is not None:
            return float(h["lat"]), float(h["lon"])
    except Exception:  # noqa: BLE001
        pass
    try:
        import routes_briefing
        fix = routes_briefing._phone_fix()
        if fix:
            return fix
    except Exception:  # noqa: BLE001
        pass
    return 38.72, -9.14


def _pid(pid: str) -> str:
    if pid not in programs.BY_ID:
        raise HTTPException(404, "no such program")
    return pid


async def _cached(key: str, ttl: float, fn: Any, *a: Any) -> Any:  # noqa: ANN401
    async with _fetching.setdefault(key, asyncio.Lock()):      # one panel asks for the same address up to four times at once
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        try:
            val = await asyncio.to_thread(fn, *a)
        except Exception as e:  # noqa: BLE001
            if hit:
                return hit[1]
            raise HTTPException(502, f"could not fetch: {str(e)[:160]}") from None
        _cache[key] = (time.time(), val)
        return val


async def _job(fn: Any, *a: Any) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(fn, *a)
    except FileNotFoundError:
        raise HTTPException(404, "that file is not in Downloads") from None
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, str(e)[:200]) from None


@app.get("/v1/programs", dependencies=[Depends(manager_auth)])
async def programs_list() -> Any:  # noqa: ANN401
    return {"items": await asyncio.to_thread(programs.listing)}


@app.post("/v1/programs/{pid}/install", dependencies=[Depends(manager_auth)])
async def programs_install(pid: str) -> Any:  # noqa: ANN401
    return programs.install(_pid(pid))


@app.delete("/v1/programs/{pid}", dependencies=[Depends(manager_auth)])
async def programs_remove(pid: str) -> Any:  # noqa: ANN401
    await asyncio.to_thread(programs.remove, _pid(pid))
    return {"ok": True}


@app.get("/v1/programs/{pid}/panel", dependencies=[Depends(manager_auth)])
async def programs_panel(pid: str) -> Any:  # noqa: ANN401
    return programs.panel(_pid(pid))


@app.get("/v1/programs/{pid}/tracks", dependencies=[Depends(manager_auth)])
async def programs_tracks(pid: str) -> Any:  # noqa: ANN401
    return {"items": await asyncio.to_thread(programs.tracks, _pid(pid))}


@app.get("/v1/programs/{pid}/images", dependencies=[Depends(manager_auth)])
async def programs_images(pid: str) -> Any:  # noqa: ANN401
    return {"items": await asyncio.to_thread(programs.images, _pid(pid))}


@app.get("/v1/programs/{pid}/img/{rel:path}", dependencies=[Depends(manager_auth)])
async def programs_img(pid: str, rel: str, w: int = 900) -> Any:  # noqa: ANN401
    data = await _job(programs.image_bytes, _pid(pid), rel, max(120, min(int(w), 2400)))
    return Response(data, media_type="image/jpeg", headers={"cache-control": "max-age=86400"})


@app.get("/v1/programs/{pid}/recordings", dependencies=[Depends(manager_auth)])
async def programs_recordings(pid: str) -> Any:  # noqa: ANN401
    return {"items": await asyncio.to_thread(programs.recordings, _pid(pid))}


# ---- public Docker image registry (no credentials; the pull itself stays owner-only)
_REGISTRY_TIMEOUT = 6.0
_DOCKER_IMAGE_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9_.-]{0,61}[a-z0-9])?(?::\d{1,5})?"
    r"(?:/[a-z0-9](?:[a-z0-9_.-]{0,61}[a-z0-9])?)*"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?"
    r"(?:@sha256:[0-9a-f]{64})?$")


def _image_name(value: Any) -> str:  # noqa: ANN401
    image = str(value or "").strip()
    if len(image) > 256 or not _DOCKER_IMAGE_RE.fullmatch(image) or ".." in image:
        raise HTTPException(400, "invalid Docker image name")
    return image


def _docker_search(q: str) -> dict[str, Any]:
    """Docker Hub's public repository search. Never sends a key; any failure is an empty, friendly reply."""
    query = str(q or "").strip()[:80]
    if not query:
        return {"items": []}
    url = "https://hub.docker.com/v2/search/repositories/?" + urllib.parse.urlencode(
        {"query": query, "page_size": 20})
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "homelab-agent"})
        with urllib.request.urlopen(req, timeout=_REGISTRY_TIMEOUT) as r:  # noqa: S310 - a fixed public URL
            raw = r.read(512 * 1024)
        data = json.loads(raw or b"{}")
        rows = data.get("results") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        items: list[dict[str, str]] = []
        for row in rows[:20]:
            if not isinstance(row, dict):
                continue
            name = str(row.get("repo_name") or row.get("name") or "").strip()
            if not name:
                continue
            items.append({"name": name[:256],
                          "description": str(row.get("short_description") or row.get("description") or "")[:300],
                          "pulls": str(row.get("pull_count") or row.get("pulls") or "")[:40],
                          "updated": str(row.get("last_updated") or row.get("updated_at") or "")[:80]})
        if items:
            return {"items": items}
        return {"items": [], "error": "No Docker images matched that name."}
    except Exception:  # noqa: BLE001 - Hub being down must not break the chat
        return {"items": [], "error": "Docker Hub is unavailable right now; try again in a moment."}


def _safe_docker_line(raw: Any) -> str:  # noqa: ANN401
    """One short progress line; never surface a token/password an auth challenge might echo."""
    line = str(raw or "").strip()[:200]
    low = line.lower()
    if any(word in low for word in ("token=", "password=", "authorization:", "apikey=", "secret=", "bearer ")):
        return ""
    return line


def _docker_pull_start(image: str) -> str:
    """Create one pull job in the same store Ollama pulls use, then run the CLI off the request path."""
    jid = secrets.token_hex(6)
    job: dict[str, Any] = {"id": jid, "kind": "pull", "status": "starting", "progress": 0, "completed": 0,
                           "total": 0, "done": False, "error": "", "model": image, "where": "docker",
                           "stop": threading.Event(), "started": time.time(), "finished": 0.0}
    with localai._stream_lock:
        localai._stream_jobs[jid] = job
        localai._cap_jobs()
    threading.Thread(target=_docker_pull_worker, args=(jid, image), name=f"docker-pull-{jid}", daemon=True).start()
    return jid


def _docker_pull_worker(jid: str, image: str) -> None:
    job = localai._stream_jobs.get(jid)
    if job is None:
        return
    code, last = 1, ""
    proc: subprocess.Popen[str] | None = None
    try:
        proc = subprocess.Popen(["docker", "pull", image], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1)
    except FileNotFoundError:
        last = "Docker is not installed on this server."
    except OSError:
        last = "could not start Docker on this server"
    if proc is None:
        with localai._stream_lock:
            job.update(done=True, finished=time.time(), status="error", error=last)
        return
    try:
        for raw in (getattr(proc, "stdout", None) or ()):
            if job["stop"].is_set():
                proc.terminate()
                break
            line = _safe_docker_line(raw)
            if not line:
                continue
            last = line
            with localai._stream_lock:
                job["status"] = line[:120]
        code = proc.wait(timeout=10)
    except Exception:  # noqa: BLE001 - surface an honest error in the poll result, never in a log
        code = 1
        last = last or "docker pull could not be completed"
    finally:
        close = getattr(getattr(proc, "stdout", None), "close", None)
        if close is not None:
            try:
                close()
            except OSError:
                pass
    with localai._stream_lock:
        job["done"] = True
        job["finished"] = time.time()
        if job["stop"].is_set():
            job["status"] = "stopped"
            job["error"] = job.get("error") or "pull stopped"
        elif code == 0:
            job.update(status="success", progress=100, completed=1, total=1)
        else:
            job["status"] = "error"
            job["error"] = (last or f"docker pull exited with {code}")[:200]


@app.get("/v1/docker-images/search", dependencies=[Depends(manager_auth)])
async def docker_image_search(q: str = "") -> Any:  # noqa: ANN401
    """{items:[{name,description,pulls,updated}]} from Docker Hub's public search."""
    return await asyncio.to_thread(_docker_search, q)


@app.post("/v1/docker-images/pull", dependencies=[Depends(manager_auth)])
async def docker_image_pull(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Start a Docker pull in the background; poll GET /v1/docker-images/pull/{job} for progress."""
    image = _image_name(body.get("image"))
    jid = await asyncio.to_thread(_docker_pull_start, image)
    return {"job": jid, "status": "starting", "image": image, "where": "docker"}


@app.get("/v1/docker-images/pull/{jid}", dependencies=[Depends(manager_auth)])
async def docker_image_pull_poll(jid: str) -> Any:  # noqa: ANN401
    view = localai.model_pull_view(jid)
    if view is None or view.get("where") != "docker":
        raise HTTPException(404, "no such Docker pull")
    return view


# ---- Voyager
@app.post("/v1/programs/voyager/book", dependencies=[Depends(manager_auth)])
async def voyager_book() -> Any:  # noqa: ANN401
    n = await _job(programs.voyager_book_pictures)
    return {"ok": True, "message": f"{n} pages of the book are in the gallery"}


@app.post("/v1/programs/voyager/decode", dependencies=[Depends(manager_auth)])
async def voyager_decode(path: str) -> Any:  # noqa: ANN401
    made = await _job(lambda p: programs.voyager_decode(programs.downloads_path(p)), path)
    return {"ok": True, "message": f"{len(made)} picture(s) decoded" if made else "No pictures found in that audio"}


# ---- ISS
@app.get("/v1/programs/iss/now", dependencies=[Depends(manager_auth)])
async def iss_now() -> Any:  # noqa: ANN401
    lat, lon = _home()
    return await _cached("iss", 60, programs.iss, lat, lon)


@app.post("/v1/programs/iss/sstv", dependencies=[Depends(manager_auth)])
async def iss_sstv(path: str) -> Any:  # noqa: ANN401
    made = await _job(lambda p: programs.sstv_decode(programs.downloads_path(p)), path)
    return {"ok": True, "message": f"{len(made)} SSTV picture(s) decoded" if made else "No SSTV picture found in that audio"}


@app.post("/v1/programs/iss/sstvtest", dependencies=[Depends(manager_auth)])
async def iss_sstv_test() -> Any:  # noqa: ANN401
    d = programs.home("iss") / "recordings"
    d.mkdir(parents=True, exist_ok=True)
    await _job(programs.sstv_encode_test, d / "test-martin-m1.wav")
    return {"ok": True, "message": "Test transmission saved - decode it from the list"}


# ---- NOAA APT
@app.post("/v1/programs/noaa/apt", dependencies=[Depends(manager_auth)])
async def noaa_apt(path: str) -> Any:  # noqa: ANN401
    await _job(lambda p: programs.apt_decode(programs.downloads_path(p)), path)
    return {"ok": True, "message": "Picture decoded"}


# ---- Morse
@app.post("/v1/programs/morse/make", dependencies=[Depends(manager_auth)])
async def morse_make(body: dict[str, Any]) -> Any:  # noqa: ANN401
    return await _job(programs.morse_make, str(body.get("text") or ""), int(body.get("wpm") or 18), 650,
                      int(body.get("farnsworth") or 0))


@app.get("/v1/programs/morse/answers", dependencies=[Depends(manager_auth)])
async def morse_answers() -> Any:  # noqa: ANN401
    d = programs.home("morse") / "practice"
    rows = [{"name": f.stem + " - answer", "text": f.read_text()[:300]}
            for f in sorted(d.glob("*.txt"), reverse=True)[:20]] if d.exists() else []
    return {"items": rows}


@app.post("/v1/programs/morse/decode", dependencies=[Depends(manager_auth)])
async def morse_decode(path: str) -> Any:  # noqa: ANN401
    r = await _job(lambda p: programs.morse_decode(programs.downloads_path(p)), path)
    return {"ok": True, "message": f"{r['text'] or '(nothing readable)'}  · about {r['wpm']} wpm", **r}


# ---- APOD
@app.post("/v1/programs/apod/fetch", dependencies=[Depends(manager_auth)])
async def apod_fetch() -> Any:  # noqa: ANN401
    n = await _job(programs.apod_fetch, 7)
    return {"ok": True, "message": f"{n} new picture(s)"}


# ---- sky
@app.get("/v1/programs/sky/tonight", dependencies=[Depends(manager_auth)])
async def sky_tonight() -> Any:  # noqa: ANN401
    lat, lon = _home()
    return await _cached("sky", 600, programs.sky, lat, lon)


@app.get("/v1/programs/sky/chart.png", dependencies=[Depends(manager_auth)])
async def sky_chart() -> Any:  # noqa: ANN401
    lat, lon = _home()
    data = await _cached("skychart", 600, programs.sky_chart, lat, lon)
    return Response(data, media_type="image/png")


# ---- earthquakes + space weather
@app.get("/v1/programs/quakes/now", dependencies=[Depends(manager_auth)])
async def quakes_now() -> Any:  # noqa: ANN401
    lat, lon = _home()
    return await _cached("quakes", 600, programs.quakes, lat, lon)


def _daily() -> None:
    """Installed APOD gets today's picture each morning."""
    while True:
        time.sleep(3600)
        if time.localtime().tm_hour == 9 and programs.installed("apod"):
            try:
                programs.apod_fetch(1)
            except Exception:  # noqa: BLE001
                pass


background.start(_daily, "programs-daily")  # review START-04: starts after the server listens
