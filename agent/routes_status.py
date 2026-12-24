"""Status and control routes: health, the sync feed the apps poll, stats history, processes, Docker,
actions, power, restart, Ask Claude, disks, schedules, services, the network map and Steam.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import psutil
from fastapi import Depends, HTTPException, Request

import security as security_mod
import self_heal
import stream_stats
import system_health
import tunnel_guard
from version import __version__

from server_config import CFG, HERE, TUNNEL, set_config_value
from host_monitor import (
    IS_WIN, action_list, all_actions, clip, delete_action, save_action, disks, docker, hub, jobs, network, power, scheduler, services,
    smartctl_path, stats, steam, sunshine,
)
from ask_claude import claude
from server_app import app, auth, get_executor, locator, manager_auth, overview, rings, security, take_ring


# --------------------------------------------------------------------------- remote desktop (desktop app)
_rustdesk_id: tuple[float, str] = (0.0, "")


def _remote_info() -> dict[str, Any]:
    """How another PC can show this one's screen: RustDesk id (if RustDesk runs here), RDP, Sunshine."""
    global _rustdesk_id
    if time.time() - _rustdesk_id[0] > 600:
        rid = ""
        exe = shutil.which("rustdesk") or next((p for p in (r"C:\Program Files\RustDesk\rustdesk.exe",)
                                                if IS_WIN and Path(p).exists()), None)
        if exe:
            try:
                out = subprocess.run([exe, "--get-id"], capture_output=True, text=True, timeout=15).stdout
                rid = next((w for w in out.split() if w.isdigit() and len(w) >= 6), "")
            except Exception:  # noqa: BLE001
                pass
        _rustdesk_id = (time.time(), rid)
    rdp = False
    try:
        if IS_WIN:
            q = subprocess.run(["reg", "query", r"HKLM\SYSTEM\CurrentControlSet\Control\Terminal Server",
                                "/v", "fDenyTSConnections"], capture_output=True, text=True, timeout=10).stdout
            rdp = "0x0" in q
        else:
            rdp = subprocess.run(["systemctl", "is-active", "--quiet", "xrdp"], timeout=10).returncode == 0
    except Exception:  # noqa: BLE001
        pass
    return {"os": "windows" if IS_WIN else "linux", "rustdesk_id": _rustdesk_id[1], "rdp": rdp,
            "sunshine": bool(sunshine.enabled)}


@app.get("/v1/remote/info", dependencies=[Depends(auth)])
async def remote_info() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(_remote_info)


@app.exception_handler(security_mod.Locked)
async def _on_locked(_request: Request, exc: Exception) -> Any:  # noqa: ANN401
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=423, content={"detail": str(exc) or "network is in lockdown"})


@app.exception_handler(security_mod.Unauthorized)
async def _on_unauth(_request: Request, exc: Exception) -> Any:  # noqa: ANN401
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=403, content={"detail": str(exc) or "not allowed"})


def tool_health() -> list[dict[str, Any]]:
    """Which optional tools each feature needs, whether they're here, and how to fix it."""
    checks = [
        ("Disk health (SMART)", "smartctl", "sudo apt install smartmontools"),
        ("Network map names", "arp", "sudo apt install net-tools"),
        ("Temperatures", "sensors", "sudo apt install lm-sensors && sudo sensors-detect --auto"),
        ("Away-from-home access", "cloudflared", "re-run ./install.sh"),
        ("Docker", "docker", "install Docker, then add yourself to the 'docker' group"),
    ]
    out = []
    for feature, binary, fix in checks:
        ok = (smartctl_path() is not None) if binary == "smartctl" else (shutil.which(binary) is not None)
        if binary == "smartctl" and IS_WIN and not ok:
            fix = "winget install smartmontools.smartmontools (or re-run install-windows.ps1)"
        out.append({"feature": feature, "tool": binary, "ok": 1 if ok else 0, "fix": "" if ok else fix})
    out.append({"feature": "Ask Claude", "tool": "claude", "ok": 1 if claude.available else 0,
                "fix": "" if claude.available else
                "install Claude Code and run 'claude' once to log in, or set claude_bridge in config.toml"})
    return out


@app.get("/v1/contact", dependencies=[Depends(auth)])
async def contact() -> Any:  # noqa: ANN401
    """Cheap reachability answer for the phone's status pill.

    No tool discovery, no filesystem walk, no overview build: a sealed reply here means the agent is
    alive and the phone's key is valid, even while a book/film/manga job is running. The encrypted
    channel answers this route directly (see `secure.Gate._envelope`), so it never queues behind a
    slower API handler.
    """
    return {"ok": True, "version": __version__, "ts": time.time()}


@app.get("/v1/health", dependencies=[Depends(auth)])
async def health() -> Any:  # noqa: ANN401
    tools = await asyncio.to_thread(tool_health)
    return {"tools": tools, "missing": [t for t in tools if not t["ok"]], "version": __version__}


@app.get("/v1/self-heal", dependencies=[Depends(manager_auth)])
async def self_heal_status() -> Any:  # noqa: ANN401
    """Domains that can be reset in-process, and the last result for each."""
    return await asyncio.to_thread(self_heal.status)


@app.post("/v1/self-heal/{domain}", dependencies=[Depends(manager_auth)])
async def self_heal_reset(domain: str) -> Any:  # noqa: ANN401
    """Clear and rebuild only one feature's derived state. Never restarts the agent."""
    try:
        return await asyncio.to_thread(self_heal.reset, domain)
    except KeyError:
        raise HTTPException(404, "unknown recovery domain") from None
    except Exception as exc:  # noqa: BLE001 - a bad handler must not take the route down
        raise HTTPException(500, f"self-heal failed: {exc}") from None


_HOME_NET: tuple[float, Any] = (-1e9, None)


def _home_net() -> Any:  # noqa: ANN401
    """This server's own LAN, looked up at most once a minute: every open phone asks every few seconds."""
    global _HOME_NET
    if time.monotonic() - _HOME_NET[0] > 60:
        net = None
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "scope", "global"], capture_output=True, text=True, timeout=3).stdout
        for line in out.splitlines():
            parts = line.split()
            if len(parts) > 3 and not parts[1].startswith(("docker", "br-", "veth", "tailscale", "lo")):
                net = ipaddress.ip_interface(parts[3]).network
                break
        _HOME_NET = (time.monotonic(), net)
    return _HOME_NET[1]


def _phone_home(request: Request, lan: str) -> bool:
    """2026-12-06 (P8, owner: "turn Tailscale off when the server detects the phone at home"). True when this request
    came straight over the home network, or the phone's reported Wi-Fi address is a live neighbour on the server's
    own LAN (ip neigh). The phone then turns its Tailscale off (opt-in, Settings › Connection)."""
    try:
        lan_net = _home_net()
        if lan_net is None:
            return False
        client = request.client.host if request.client else ""
        if client and ipaddress.ip_address(client) in lan_net:
            return True
        if lan and ipaddress.ip_address(lan) in lan_net:
            st = subprocess.run(["ip", "neigh", "show", lan], capture_output=True, text=True, timeout=3).stdout
            return any(w in st for w in ("REACHABLE", "STALE", "DELAY"))
    except (ValueError, OSError, subprocess.SubprocessError):
        return False
    return False


@app.get("/v1/sync", dependencies=[Depends(auth)])
async def sync(request: Request, e: str = "", s: int = 0, q: int = 0, wait: int = 0, lan: str = "") -> Any:
    """Everything the watch shows, when it changed. q=1: only significant changes. A phone that a
    watch is looking for also gets `ring` (F6)."""
    did = request.headers.get("x-device-id", "")
    cursor = hub.sig if q else hub.all
    waited = 0.0
    if e == hub.epoch and s >= cursor and wait > 0 and did not in rings:
        t0 = time.monotonic()
        # Reserve room for the overview build: the phone's client deadline is `wait + 20 s`, so a
        # 90 s wait plus a slow build made a healthy agent look offline (owner report 2026-11-27).
        # Review START-03: at most ~30 s per long-poll so a restart's 3 s graceful window finds few sleepers
        # (clients simply poll again; the phone's deadline is wait + 20 s, so this only shortens the answer).
        try:
            await hub.wait(bool(q), s, max(0.0, min(wait, 30) - _SYNC_BUILD_BUDGET_S))
        except asyncio.CancelledError:
            # Shutdown cancelled the sleeper: an expected stop, not an error worth a traceback.
            from fastapi import Response
            return Response(status_code=204)
        waited = (time.monotonic() - t0) * 1000
        _OV_TIMING["wait_ms"] = waited
        cursor = hub.sig if q else hub.all
    ring = take_ring(did) if did else None
    if e == hub.epoch and s >= cursor and ring is None:
        from fastapi import Response

        return Response(status_code=204)
    lost = locator.phone_directives(did)["lost"] if did and locator.is_phone(did) else None
    ov = await _overview_shared(_SYNC_BUILD_BUDGET_S)
    # API-OBS-01: /v1/sync is excluded from the generic slow log (a long-poll always looks slow). Log the two
    # interesting parts separately - building the snapshot and waiting for a change - without touching the payload.
    if max(_OV_TIMING["build_ms"], waited) > 800:
        print(f"slow sync: build {_OV_TIMING['build_ms']:.0f} ms, wait {waited:.0f} ms", flush=True)
    home = await asyncio.to_thread(_phone_home, request, lan) if lan or request.headers.get("x-device-kind") == "phone" else False
    return {"e": hub.epoch, "s": cursor, **ov, **({"ring": ring} if ring else {}), **({"lost": lost} if lost else {}),
            **({"home": True} if home else {})}


_OV: tuple[tuple[int, int], float, dict[str, Any]] = ((-1, -1), 0.0, {})
# API-03: one build per (hub counters, 2 s bucket) even when several devices wake on the same tick.
_OV_INFLIGHT: tuple[tuple[int, int, int], asyncio.Task] | None = None
_OV_TIMING = {"build_ms": 0.0, "wait_ms": 0.0}
# The phone allows `wait + 20 s` for a sync; never spend the whole grace on a slow overview build.
_SYNC_BUILD_BUDGET_S = 10.0


async def _overview_shared(budget_s: float = _SYNC_BUILD_BUDGET_S) -> dict[str, Any]:
    """Review C20 (2026-11-24): the phone, the watch and the mini apps all long-poll /v1/sync; one overview is built
    per change of the hub counters (and at most every 2 s), not one per device per stats sample. The build itself
    walks many state sources: API-03 moves it off the event loop and coalesces concurrent callers.

    2026-11-27: the build uses a reserved pool and a loop-side deadline. A slow disk/state source can
    no longer hold a sync open past the phone's timeout: the previous snapshot is served instead. The
    build is shielded, so one cancelled device never cancels the shared work for the others.
    """
    global _OV, _OV_INFLIGHT
    key = (hub.all, hub.sig)
    if _OV[0] == key and time.monotonic() - _OV[1] < 2.0:
        return _OV[2]
    loop = asyncio.get_running_loop()
    slot = (*key, int(time.time() // 2))
    task: asyncio.Task | None = None
    if _OV_INFLIGHT is not None and _OV_INFLIGHT[0] == slot and not _OV_INFLIGHT[1].done() \
            and _OV_INFLIGHT[1].get_loop() is loop:
        task = _OV_INFLIGHT[1]
    if task is None:
        async def build() -> dict[str, Any]:
            t0 = time.monotonic()
            try:
                return await loop.run_in_executor(get_executor("overview"), overview)
            finally:
                _OV_TIMING["build_ms"] = (time.monotonic() - t0) * 1000

        task = loop.create_task(build())
        _OV_INFLIGHT = (slot, task)

        def _clear(done: asyncio.Task) -> None:
            global _OV_INFLIGHT
            if _OV_INFLIGHT is not None and _OV_INFLIGHT[1] is done:
                _OV_INFLIGHT = None
            if not done.cancelled():   # a late failure after a budget timeout is already reported by the call that saw it
                try:
                    done.exception()
                except Exception:  # noqa: BLE001
                    pass

        task.add_done_callback(_clear)
    try:
        ov = await asyncio.wait_for(asyncio.shield(task), budget_s)
    except (asyncio.TimeoutError, TimeoutError):
        print(f"slow sync: overview build exceeded {budget_s:.0f}s; serving the last snapshot", flush=True)
        return dict(_OV[2])
    if (hub.all, hub.sig) == key:   # never cache a snapshot made before a bump under the new counters
        _OV = (key, time.monotonic(), ov)
    return ov


@app.get("/v1/history", dependencies=[Depends(auth)])
async def history(points: int = 120) -> Any:
    """Last hour of CPU / RAM / network / temperature, averaged down to `points` buckets."""
    rows = list(stats.history)
    if not rows:
        return {"t": [], "cpu": [], "mem": [], "rx": [], "tx": [], "temp": []}
    size = max(1, len(rows) // max(1, min(points, 720)))
    buckets = [rows[i:i + size] for i in range(0, len(rows), size)]
    avg = lambda b, k: round(sum(r[k] for r in b) / len(b))  # noqa: E731
    return {"t": [b[-1][0] for b in buckets], "cpu": [avg(b, 1) for b in buckets], "mem": [avg(b, 2) for b in buckets],
            "rx": [avg(b, 3) for b in buckets], "tx": [avg(b, 4) for b in buckets], "temp": [avg(b, 5) for b in buckets]}


@app.get("/v1/processes", dependencies=[Depends(auth)])
async def processes() -> Any:
    return {"p": stats.top_processes()}


@app.post("/v1/processes/{pid}/kill", dependencies=[Depends(auth)])
async def kill_process(pid: int) -> Any:
    try:
        psutil.Process(pid).terminate()
    except psutil.Error as e:
        raise HTTPException(400, str(e)) from None
    return {}


@app.post("/v1/docker/{name}/{verb}", dependencies=[Depends(auth)])
async def docker_action(name: str, verb: str) -> Any:
    if verb not in ("start", "stop", "restart"):
        raise HTTPException(400, "unknown action")
    return {"out": await docker.action(name, verb)}


@app.get("/v1/docker/{name}", dependencies=[Depends(auth)])
async def docker_detail(name: str, lines: int = 30) -> Any:
    text, cursor = await docker.logs(name, min(lines, 200))
    return {"c": docker.containers.get(name), "stats": await docker.stats(name),
            "logs": clip(text, 6000), "cursor": cursor}


@app.get("/v1/docker/{name}/logs", dependencies=[Depends(auth)])
async def docker_logs(name: str, lines: int = 50, after: str = "", errors: int = 0) -> Any:
    """Follow a container's logs: pass the last `cursor` back as `after` to get only new lines."""
    text, cursor = await docker.logs(name, min(lines, 300), after, bool(errors))
    return {"logs": clip(text, 12000), "cursor": cursor}


@app.post("/v1/actions/{action_id}", dependencies=[Depends(auth)])
async def run_action(action_id: str) -> Any:
    return {"id": await jobs.start(action_id)}


@app.get("/v1/manager/actions", dependencies=[Depends(manager_auth)])
async def actions_manage() -> Any:  # noqa: ANN401
    """Every quick action with its command, for editing on a manager phone."""
    return {"actions": [{k: a.get(k) for k in ("id", "name", "run", "confirm", "background", "cwd", "fixed")} for a in all_actions()]}


@app.post("/v1/manager/actions", dependencies=[Depends(manager_auth)])
async def actions_save(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Add or change a quick action (a PowerShell / bash command, so manager phones only)."""
    try:
        saved = save_action(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    security.log("action", f"quick action '{saved['name']}' {'changed' if body.get('id') else 'added'}", request.headers.get("x-device-id", ""))
    await hub.bump(True)  # the lists on every device refresh
    return {"action": saved}


@app.delete("/v1/manager/actions/{action_id}", dependencies=[Depends(manager_auth)])
async def actions_delete(request: Request, action_id: str) -> Any:  # noqa: ANN401
    if not delete_action(action_id):
        raise HTTPException(404, "no such action (actions from config.toml are removed there)")
    security.log("action", f"quick action {action_id} removed", request.headers.get("x-device-id", ""))
    await hub.bump(True)
    return {}


@app.get("/v1/jobs/{job_id}", dependencies=[Depends(auth)])
async def job_status(job_id: str) -> Any:
    if job_id not in jobs.jobs:
        raise HTTPException(404)
    return jobs.view(jobs.jobs[job_id], 40)


@app.get("/v1/gaming/quality", dependencies=[Depends(auth)])
async def gaming_quality() -> Any:  # noqa: ANN401
    """Streaming quality: real Sunshine-log counters when this build logs them, plus host state."""
    out: dict[str, Any] = {
        **await asyncio.to_thread(stream_stats.collect),
        "state": sunshine.status.get("st", ""),
        "game": sunshine.status.get("game", ""),
        "on": bool(sunshine.enabled),
    }
    # Cached helper status from the paired gaming PC - no network here. Omit `pc` if there is none.
    try:
        from routes_gamingpc import pc

        helper = (pc.live.get("helper") or {}) if pc.live.get("online") else {}
        gpu = helper.get("gpu") or {}
        if gpu:
            out["pc"] = {"online": True,
                         "gpu": {k: gpu.get(k) for k in ("name", "util", "mem_used", "mem_total", "power_w")}}
    except Exception:  # noqa: BLE001 - the paired PC is optional
        pass
    return out


@app.post("/v1/gaming/{verb}", dependencies=[Depends(auth)])
async def gaming_action(verb: str) -> Any:
    if verb not in ("start", "stop", "restart"):
        raise HTTPException(400)
    return {"st": await sunshine.control(verb)}


@app.post("/v1/power/{verb}", dependencies=[Depends(auth)])
async def power_action(verb: str) -> Any:
    if verb not in ("sleep", "restart", "shutdown"):
        raise HTTPException(400)
    asyncio.create_task(power(verb))
    return {}


@app.post("/v1/agent/restart", dependencies=[Depends(auth)])
async def agent_restart(request: Request) -> Any:  # noqa: ANN401
    """Restart just the agent (not the PC) — the app's "Restart agent" button / `agent.py restart`."""
    import service

    async def later() -> None:
        await asyncio.sleep(1.5)  # let the reply reach the phone first
        service.restart_soon(HERE)

    security.log("restart", "agent restart requested", request.headers.get("x-device-id", ""))
    asyncio.create_task(later())
    return {"ok": True, "tunnel_changes": TUNNEL == "quick"}


@app.post("/v1/agent/stop", dependencies=[Depends(auth)])
async def agent_stop(request: Request) -> Any:  # noqa: ANN401
    """Stop only the Homelab agent service — the PC keeps running. The app loses its link until it is started again."""
    import service

    async def later() -> None:
        await asyncio.sleep(1.5)  # let the reply reach the phone first
        if service.under_systemd():
            cmd = ["sudo", "-n", "systemctl", "stop", service.UNIT] if os.geteuid() != 0 else ["systemctl", "stop", service.UNIT]
            # Wait for the stop job itself: exiting 0.3 s after *launching* it races Restart=always
            # (which schedules a fresh start once the unit leaves "activating").
            stop_proc = await asyncio.create_subprocess_exec(
                *cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            await stop_proc.wait()
            os._exit(0)  # the detached systemctl call stops the unit, so Restart=always does not bring it back
        os._exit(0)

    security.log("stop", "agent stop requested", request.headers.get("x-device-id", ""))
    asyncio.create_task(later())
    return {"ok": True, "message": "Homelab agent is stopping; the PC stays on."}


@app.get("/v1/claude", dependencies=[Depends(auth)])
async def claude_view(after: int = -1) -> Any:
    return await claude.snapshot(after)


@app.post("/v1/claude", dependencies=[Depends(auth)])
async def claude_ask(body: dict[str, Any]) -> Any:
    if not claude.available:
        raise HTTPException(503, "Claude Code isn't set up on this server")
    text = str(body.get("x", "")).strip()
    if not text:
        raise HTTPException(400)
    await claude.ask(text, bool(body.get("new")))
    return {}


@app.post("/v1/claude/perm", dependencies=[Depends(auth)])
async def claude_perm(body: dict[str, Any]) -> Any:
    await claude.answer_perm(body)
    return {}


@app.post("/v1/claude/stop", dependencies=[Depends(auth)])
async def claude_stop() -> Any:
    await claude.stop()
    return {}


@app.get("/v1/disks", dependencies=[Depends(auth)])
async def disk_health() -> Any:
    disks._last = 0  # fresh reading on request
    await disks.refresh()
    return {"d": disks.drives, "on": 1 if disks.available else 0}


@app.get("/v1/schedules", dependencies=[Depends(auth)])
async def schedules_list() -> Any:
    targets = [{"w": f"action:{a['id']}", "n": a["n"]} for a in action_list()]
    targets += [{"w": f"power:{v}", "n": v.capitalize()} for v in ("sleep", "restart", "shutdown")]
    for c in docker.containers:
        for verb in ("restart", "start", "stop"):
            targets.append({"w": f"docker:{c}:{verb}", "n": f"{verb.capitalize()} {c}"})
    for u in services.units:
        if u.get("mine"):
            unit = u["u"].removesuffix(".service")
            for verb in ("restart", "start", "stop"):
                targets.append({"w": f"service:{u['u']}:{verb}", "n": f"{verb.capitalize()} {unit}"})
    return {"s": scheduler.items, "targets": targets}


@app.post("/v1/schedules", dependencies=[Depends(auth)])
async def schedules_save(body: dict[str, Any]) -> Any:
    return scheduler.upsert(body)


@app.delete("/v1/schedules/{sid}", dependencies=[Depends(auth)])
async def schedules_delete(sid: str) -> Any:
    scheduler.remove(sid)
    return {}


@app.post("/v1/services/{unit}/{verb}", dependencies=[Depends(auth)])
async def service_action(unit: str, verb: str) -> Any:
    if verb not in ("start", "stop", "restart"):
        raise HTTPException(400)
    await services.action(unit, verb)
    return {}


@app.get("/v1/services/{unit}/logs", dependencies=[Depends(auth)])
async def service_logs(unit: str, lines: int = 50, after: str = "", errors: int = 0) -> Any:
    """Follow a unit's logs: pass the last `cursor` back as `after` to get only new entries."""
    text, cursor = await services.logs(unit, min(lines, 300), after, bool(errors))
    return {"logs": clip(text, 12000), "cursor": cursor}


@app.get("/v1/network", dependencies=[Depends(auth)])
async def network_view(rescan: int = 0) -> Any:
    if rescan:
        network._last = 0
        await network.refresh()
    return {"d": network.devices, "new": network.new, "wan": network.wan, "speed": network.speed}


@app.post("/v1/network/speedtest", dependencies=[Depends(auth)])
async def network_speedtest() -> Any:
    try:
        return await asyncio.to_thread(network.speedtest)
    except RuntimeError as e:
        raise HTTPException(502, str(e)) from None


@app.get("/v1/steam/games", dependencies=[Depends(auth)])
async def steam_games() -> Any:
    return {"g": await asyncio.to_thread(steam.games)}


@app.post("/v1/steam/launch/{appid}", dependencies=[Depends(auth)])
async def steam_launch(appid: str) -> Any:
    await steam.launch(appid)
    return {}


@app.get("/v1/steam/friends", dependencies=[Depends(auth)])
async def steam_friends() -> Any:
    return {"f": await asyncio.to_thread(steam.friends)}


def _tunnel_view() -> dict[str, Any]:
    return {"kinds": tunnel_guard.settings(), "on": any(k in tunnel_guard.allowed for k in tunnel_guard.CATEGORIES if k not in ("books", "documents")),
            "videos": "allowed" if "videos" in tunnel_guard.allowed else "never"}


@app.get("/v1/tunnel-rules", dependencies=[Depends(auth)])
async def tunnel_rules_public() -> Any:  # noqa: ANN401
    """Every paired phone reads which kinds may use the free tunnel, so it waits for Wi-Fi instead of sending what would be refused."""
    return {"allowed": sorted(tunnel_guard.allowed)}


@app.get("/v1/manager/health", dependencies=[Depends(manager_auth)])
async def manager_health() -> Any:  # noqa: ANN401
    """Disk space, memory and the state of the VM / screen ports, for the manager phone's home screen."""
    vm_port = int((CFG.get("vm") or {}).get("port", 5911))
    screen_port = int((CFG.get("screen") or {}).get("vnc_port", 5900))
    browser_port = int((CFG.get("screen") or {}).get("browser_port", 5912))
    return await asyncio.to_thread(system_health.snapshot, None, [vm_port, screen_port, browser_port])


@app.get("/v1/manager/tunnel-rules", dependencies=[Depends(manager_auth)])
async def tunnel_rules_get() -> Any:  # noqa: ANN401
    """What may go through the free Cloudflare tunnel, one row per kind (books, photos, videos, ...)."""
    return _tunnel_view()


@app.post("/v1/manager/tunnel-rules", dependencies=[Depends(manager_auth)])
async def tunnel_rules_set(request: Request) -> Any:  # noqa: ANN401
    """Body {"allowed": ["books", "photos", ...]} replaces the list; {"kind": "photos", "on": true} flips one kind."""
    body = await request.json()
    if isinstance(body.get("allowed"), list):
        tunnel_guard.set_allowed(body["allowed"])
    elif body.get("kind") in tunnel_guard.CATEGORIES:
        new = set(tunnel_guard.allowed)
        (new.add if body.get("on") else new.discard)(body["kind"])
        tunnel_guard.set_allowed(new)
    else:
        raise HTTPException(400, "send {allowed: [...]} or {kind, on}")
    await asyncio.to_thread(set_config_value, "tunnel_allow", ",".join(sorted(tunnel_guard.allowed)) or "none")
    security.log("tunnel", "tunnel rules: " + (",".join(sorted(tunnel_guard.allowed)) or "nothing"), request.headers.get("x-device-id", ""))
    return _tunnel_view()


@app.post("/v1/manager/tunnel-rules/{kind}/{state}", dependencies=[Depends(manager_auth)])
async def tunnel_rule_flip(kind: str, state: str, request: Request) -> Any:  # noqa: ANN401
    """Same as the {kind, on} body, as a plain path (the server-driven "More" panels can only template the path)."""
    if kind not in tunnel_guard.CATEGORIES or state not in ("on", "off"):
        raise HTTPException(400, "kind must be one of the tunnel kinds and state on or off")
    new = set(tunnel_guard.allowed)
    (new.add if state == "on" else new.discard)(kind)
    tunnel_guard.set_allowed(new)
    await asyncio.to_thread(set_config_value, "tunnel_allow", ",".join(sorted(tunnel_guard.allowed)) or "none")
    security.log("tunnel", f"tunnel rule {kind}: {state}", request.headers.get("x-device-id", ""))
    return _tunnel_view()


@app.get("/v1/manager/tunnel-heavy", dependencies=[Depends(manager_auth)])
async def tunnel_heavy_get() -> Any:  # noqa: ANN401
    return {"on": _tunnel_view()["on"], "videos": _tunnel_view()["videos"]}


@app.get("/v1/manager/tunnel-summary", dependencies=[Depends(manager_auth)])
async def tunnel_summary() -> Any:  # noqa: ANN401
    """Summary of current tunnel rules for the manager device."""
    return {
        "allowed": sorted(list(tunnel_guard.allowed)),
        "categories": tunnel_guard.settings(),
        "heavy_on": any(k in tunnel_guard.allowed for k in {"photos", "audio", "videos", "archives", "sync", "big"}),
        "standard_only": tunnel_guard.allowed == {k for k in tunnel_guard.CATEGORIES if k in ("books", "documents")},
        "summary": tunnel_guard.summary()
    }

@app.post("/v1/manager/tunnel-switch", dependencies=[Depends(manager_auth)])
async def tunnel_switch(request: Request) -> Any:  # noqa: ANN401
    """Unified switch for tunnel rules. Body {"type": "heavy" | "all"}"""
    body = await request.json()
    t = body.get("type")
    if t == "heavy":
        tunnel_guard.toggle_heavy()
    elif t == "all":
        tunnel_guard.toggle_all()
    else:
        raise HTTPException(400, "type must be 'heavy' or 'all'")
    
    await asyncio.to_thread(set_config_value, "tunnel_allow", ",".join(sorted(tunnel_guard.allowed)) or "none")
    security.log("tunnel", f"tunnel switch: {t}", request.headers.get("x-device-id", ""))
    return _tunnel_view()

@app.post("/v1/manager/tunnel-videos", dependencies=[Depends(manager_auth)])
async def tunnel_videos_toggle(request: Request) -> Any:  # noqa: ANN401
    """Allow or refuse video streaming through the tunnel without changing any other rule."""
    tunnel_guard.toggle_videos()
    await asyncio.to_thread(set_config_value, "tunnel_allow", ",".join(sorted(tunnel_guard.allowed)) or "none")
    security.log("tunnel", f"video streaming {'allowed' if 'videos' in tunnel_guard.allowed else 'blocked'}",
                 request.headers.get("x-device-id", ""))
    return {**_tunnel_view(), "summary": tunnel_guard.summary()}


@app.post("/v1/manager/tunnel-heavy", dependencies=[Depends(manager_auth)])
async def tunnel_heavy_set(request: Request) -> Any:  # noqa: ANN401
    """Old one-switch version: on = every kind except videos, off = the defaults (books and documents). Kept for the existing phone app."""
    on = bool((await request.json()).get("on"))
    tunnel_guard.set_allowed((set(tunnel_guard.CATEGORIES) - {"videos"}) if on else tunnel_guard.parse_allowed(None))
    await asyncio.to_thread(set_config_value, "tunnel_allow", ",".join(sorted(tunnel_guard.allowed)) or "none")
    security.log("tunnel", f"big files over the tunnel {'allowed' if on else 'blocked'}", request.headers.get("x-device-id", ""))
    return _tunnel_view()
