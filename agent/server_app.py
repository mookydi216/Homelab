"""The FastAPI app and the state every route shares: device security and lockdown, accounts, keys,
alerts, the tunnel, the web UI and the encrypted gate (`secure_app`) that wraps the app.
The routes themselves are in the `routes_*.py` files; `load_routes()` registers them.
"""

from __future__ import annotations

import net_hold  # 2026-12-07: download hold - patch urllib/requests/subprocess before anything downloads
net_hold.install()
import asyncio
import contextvars
import json
import concurrent.futures
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request

import albums as albums_mod
import alert_dismiss as alert_dismiss_mod
import alert_rules as alert_rules_mod
import apps as apps_mod
import backup as backup_mod
import cloud as cloud_mod
import locator as locator_mod
import modules as modules_mod
import portable
import profiles as profiles_mod
import book_reading_plan as book_reading_plan_mod
import listen_control as listen_control_mod
import mesh_control as mesh_control_mod
import mesh_hub as mesh_hub_mod
import mesh_mqtt_bridge as mesh_mqtt_bridge_mod
import mesh_radio as mesh_radio_mod
import retro_sync as retro_sync_mod
import game_store as game_store_mod
import yt_download as yt_download_mod
import session_guard as session_guard_mod
import extras
import smart
import data_hub
import push as push_mod
import shares as shares_mod
import scan as scan_mod
import drops as drops_mod
import media_library as media_library_mod
import media_normalize as media_normalize_mod
import loop_watch
import upkeep
import torrent_reclaim as torrent_reclaim_mod
import screen as screen_mod
import security as security_mod
import server_update
import service
import tunnel_guard
import sync_dest as sync_dest_mod
import tailscale as tailscale_mod
import webui_server
from portable import FileStore
from secure import DesktopApprovals, DeviceKeys, Gate
import version as version_mod
from version import __version__

from server_config import (
    CFG, CONFIG_PATH, FINDER_TOKEN_PATH, HERE, LOCATOR_PATH, MODULES_PATH, NAME, PORT, PROFILES_PATH,
    SECURITY_PATH, SEEN_PATH, TOKEN, TUNNEL, WEB_KEY_PATH, set_config_value,
)
import host_monitor
from host_monitor import (
    DISK_ALERT, IS_WIN, TEMP_ALERT, access, action_list, apps, backup_status, disks, docker, hub, jobs,
    network, network_identity, scheduler, services, stats, steam, sunshine,
)
from ask_claude import bridge_claude, claude

# Owner request 2026-11-28: keep new downloads at 1080p H.264 CRF 24. The normalizer is shared by
# the background tick and the manager API so both see the same single-flight state and history.
media_normalizer = media_normalize_mod.MediaNormalizer(
    CONFIG_PATH.parent / "media-normalize.json", CFG.get("media_normalize") or {},
    log=lambda m: print(m, flush=True))
_MEDIA_TASKS: set[asyncio.Task] = set()


def _integrations_raw() -> dict[str, Any]:
    try:
        return json.loads((CONFIG_PATH.parent / "integrations.json").read_text())
    except (OSError, ValueError):
        return {}


# Owner request 2026-11-29: once Sonarr/Radarr imported a download, delete the torrent original
# (exact import-history evidence only; see torrent_reclaim.py). `[media_normalize] delete_torrent_copy`.
torrent_reclaimer = torrent_reclaim_mod.TorrentReclaim(
    _integrations_raw, CONFIG_PATH.parent / "torrent-reclaim.json", CFG.get("media_normalize") or {},
    log=lambda m: print(m, flush=True))


def _audiobook_cleaner() -> Any:  # noqa: ANN401
    """Built on first use: `library` is defined further down this module."""
    global _AB_CLEANER
    if _AB_CLEANER is None:
        import audiobook_cleanup
        _AB_CLEANER = audiobook_cleanup.AudiobookCleanup(
            library, torrent_reclaimer, CONFIG_PATH.parent / "audiobook-cleanup.json",
            enabled=bool((CFG.get("media_normalize") or {}).get("audiobook_cleanup", True)),
            log=lambda m: print(m, flush=True))
    return _AB_CLEANER


_AB_CLEANER: Any = None
_MUSIC_CAP: Any = None


def _music_cap() -> Any:  # noqa: ANN401
    """Hi-res FLAC -> 24-bit / 44.1 kHz (music_cap.py, owner 2026-11-29). Built on first use like the cleaner."""
    global _MUSIC_CAP
    if _MUSIC_CAP is None:
        import music_cap
        _MUSIC_CAP = music_cap.MusicCap(
            lambda: [Path(p) for p in (library.dirs.get("music") or [])], CONFIG_PATH.parent / "music-cap.json",
            enabled=bool((CFG.get("media_normalize") or {}).get("music_cap", True)),
            log=lambda m: print(m, flush=True))
    return _MUSIC_CAP


_AB_CAP: Any = None


def _audiobook_cap() -> Any:  # noqa: ANN401
    """Audiobooks -> 64 kbps mono (audiobook_cap.py, owner 2026-12-18: "the same quality reduction as anime/movies/series
    for the audiobooks"). Off with [media_normalize] audiobook_cap = false."""
    global _AB_CAP
    if _AB_CAP is None:
        import audiobook_cap
        _AB_CAP = audiobook_cap.AudiobookCap(
            lambda: [Path(p) for p in (library.dirs.get("books") or [])], CONFIG_PATH.parent / "audiobook-cap.json",
            enabled=bool((CFG.get("media_normalize") or {}).get("audiobook_cap", True)),
            log=lambda m: print(m, flush=True))
    return _AB_CAP


def _spawn_audiobook_cap() -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    cap = _audiobook_cap()
    if cap.busy or not cap.enabled:
        return
    task = loop.create_task(asyncio.to_thread(cap.run, False))
    _MEDIA_TASKS.add(task)
    task.add_done_callback(lambda t: (_MEDIA_TASKS.discard(t), t.cancelled() or t.exception()))


_MEM_GUARD: Any = None


def memory_guard() -> Any:  # noqa: ANN401
    """Stops low-value containers when memory runs low and brings them back later (memory_guard.py, 2026-12-18)."""
    global _MEM_GUARD
    if _MEM_GUARD is None:
        import memory_guard as mg
        _MEM_GUARD = mg.MemoryGuard(CONFIG_PATH.parent / "memory-guard.json",
                                    enabled=bool((CFG.get("memory_guard") or {}).get("enabled", True)),
                                    log=lambda m: print(m, flush=True))
    return _MEM_GUARD


def _spawn_audiobook_cleanup() -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    def daily() -> None:
        _audiobook_cleaner().run(False)
        _music_cap().run(False)
        import housekeeping   # 2026-12-18 (F9): half-finished copies untouched for 7+ days
        h = Path.home()
        r = housekeeping.stale_parts([h / "Games/Retro", h / "Books", h / "Movies", h / "TV", h / "Music",
                                      h / "Downloads", h / "homelab/out"])
        if r["removed"]:
            print(f"housekeeping: removed {r['removed']} stale partial file(s), {r['freed_bytes'] / 2**20:.0f} MiB", flush=True)
    task = loop.create_task(asyncio.to_thread(daily))
    _MEDIA_TASKS.add(task)
    task.add_done_callback(lambda t: (_MEDIA_TASKS.discard(t), t.cancelled() or t.exception()))


def _spawn_torrent_reclaim() -> None:
    if not torrent_reclaimer.enabled:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(asyncio.to_thread(torrent_reclaimer.run))
    _MEDIA_TASKS.add(task)
    task.add_done_callback(lambda t: (_MEDIA_TASKS.discard(t), t.cancelled() or t.exception()))


def _spawn_media_normalize(limit: int = 1, path: str = "") -> None:
    """Never await an encode on the event loop; one pass holds its own non-blocking lock."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def run() -> None:
        await loop.run_in_executor(None, media_normalizer.tick, limit, path)

    task = loop.create_task(run())
    _MEDIA_TASKS.add(task)

    def done(t: asyncio.Task) -> None:
        _MEDIA_TASKS.discard(t)
        if not t.cancelled():
            try:
                t.exception()
            except Exception:  # noqa: BLE001
                pass

    task.add_done_callback(done)


def _wake_on_access_change() -> None:
    """A pen connect/enrol appeared or resolved: bump the significant cursor so even the
    quiet background sync (home screen, phone in the background) wakes and shows it."""
    try:
        asyncio.get_running_loop().create_task(hub.bump(True))
    except RuntimeError:
        pass  # no loop yet (e.g. CLI use)


access.notify = _wake_on_access_change


# Owner report 2026-11-27: a slow public-API job (manga/book/Arr fan-out) must not make the agent look
# offline. The status poll and the maintenance loop therefore get their own small pools: a saturated
# 64-thread default pool can no longer starve the cheap replies the phone/watch depend on.
EXECUTORS: dict[str, concurrent.futures.ThreadPoolExecutor] = {}


async def offload(pool: str, fn: Any, *args: Any, limit: int = 0) -> Any:  # noqa: ANN401
    """Run blocking work on a named pool (review API-05): slow public sites / downloads no longer starve the
    default pool that health checks, sync and short calls use. `limit` = refuse (503) when that many calls are
    already queued, instead of letting a burst wait minutes behind each other."""
    ex = EXECUTORS.get(pool)
    if ex is None:
        return await asyncio.to_thread(fn, *args)
    if limit and ex._work_queue.qsize() >= limit:  # noqa: SLF001 - stdlib queue depth, read-only
        raise HTTPException(503, "the server is busy with other searches - try again in a moment")
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(ex, lambda: fn(*args))
_MAINTENANCE_INFLIGHT: dict[str, asyncio.Task] = {}


def get_executor(name: str) -> concurrent.futures.ThreadPoolExecutor | None:
    """A reserved pool for a latency-sensitive job, or None to use the default pool."""
    return EXECUTORS.get(name)


async def _bounded_offload(name: str, fn: Any, timeout: float = 8.0, fallback: Any = None) -> Any:
    """Run a synchronous maintenance call off the loop, with single flight and a loop-side deadline.

    The worker is never cancelled (threads cannot be safely killed): a timed-out call keeps running in
    its small pool while this tick uses the fallback. The event loop stays free for contact/sync.
    """
    loop = asyncio.get_running_loop()
    task = _MAINTENANCE_INFLIGHT.get(name)
    if task is None or task.done():
        async def work() -> Any:
            return await loop.run_in_executor(get_executor("maintenance"), fn)

        task = loop.create_task(work())
        _MAINTENANCE_INFLIGHT[name] = task

        def _clear(done: asyncio.Task) -> None:
            if _MAINTENANCE_INFLIGHT.get(name) is done:
                _MAINTENANCE_INFLIGHT.pop(name, None)
            if not done.cancelled():   # consume a late failure so it never becomes an "unretrieved" warning
                try:
                    done.exception()
                except Exception:  # noqa: BLE001
                    pass

        task.add_done_callback(_clear)
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout)
    except (asyncio.TimeoutError, TimeoutError):
        return fallback
    except Exception as e:  # noqa: BLE001 - a broken alert source must not stop the monitor loop
        print(f"{name}: {e}", file=sys.stderr)
        return fallback


# Device identity + lockdown + manager + master code (Pillar 1). Enforcement is OFF unless
# `security_enforce = true` in config.toml, so adding this never locks anyone out by itself;
# the master code and `agent.py lockdown` CLI are always available on the server to recover.
security = security_mod.Security(SECURITY_PATH)
security.notify = _wake_on_access_change
SECURITY_ENFORCE: bool = bool(CFG.get("security_enforce", False))

# User profiles + permissions + per-profile cloud quotas (Pillar 2). Managed by the manager device.
profiles = profiles_mod.Profiles(PROFILES_PATH)

# Pluggable modules for external projects — weather/cameras/alarms (Pillar 8).
modules = modules_mod.Modules(MODULES_PATH)

# Find-my-watch relay — the watch reports its position + battery, a finder phone reads it (Pillar 9).
locator = locator_mod.Locator(LOCATOR_PATH)
seen = security_mod.Seen(SEEN_PATH)


def protect_secret(path: Path) -> None:
    """Only the agent's own account (and administrators) may read a file holding keys or hashes.
    Windows: SYSTEM + Administrators by SID (locale-independent); Linux: owner-only (0600)."""
    try:
        if not path.exists():
            return
        if IS_WIN:
            subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", "*S-1-5-18:F", "*S-1-5-32-544:F"],
                           capture_output=True, timeout=20, check=False)
        else:
            os.chmod(path, 0o600)
    except Exception:  # noqa: BLE001 - best effort; never stop the agent over it
        pass


def _key_file(path: Path) -> str:
    """A long-lived random key kept in a file beside config.toml (made on first use)."""
    try:
        t = path.read_text().strip()
        if len(t) >= 24:
            return t
    except OSError:
        pass
    t = secrets.token_urlsafe(24)
    try:
        path.write_text(t)
        protect_secret(path)
    except OSError:
        pass
    return t


# Each phone/watch's own channel key (see secure.DeviceKeys). With security_enforce on, the shared
# token stops working over the network, so only devices holding their own key get in.
DEVICE_KEYS_PATH = Path(os.environ.get("HOMELAB_DEVICE_KEYS", CONFIG_PATH.parent / "device-keys.json"))
device_keys = DeviceKeys(DEVICE_KEYS_PATH, protect=protect_secret)


def finder_token() -> str:
    """The restricted key the Watch Finder app pairs with: it can ONLY reach the locator endpoints."""
    return _key_file(FINDER_TOKEN_PATH)


# Per-client-type keys: the desktop app and the pen pair with their OWN key, so the agent knows from
# the key itself what is talking - the desktop's approval lock and the pen's narrow surface are
# enforced here, whatever a client claims about itself.
DESKTOP_TOKEN_PATH = CONFIG_PATH.parent / "desktop-token.txt"
PEN_TOKEN_PATH = CONFIG_PATH.parent / "pen-token.txt"
# The e-ink reader (ESP32 firmware) pairs with its OWN key too, and that key can reach nothing but the books:
# its own thin API (/v1/reader: list, page bitmaps, reading position) and the raw book files.
READER_TOKEN_PATH = CONFIG_PATH.parent / "reader-token.txt"
READER_PATHS = (("GET", "/v1/reader"), ("POST", "/v1/reader"), ("GET", "/v1/library/books"))
# Everything a pen may reach; all of it (except the connect ceremony itself) needs a live session
# from a phone/watch-approved connect.
PEN_PATHS = (("GET", "/v1/access/challenge"), ("POST", "/v1/access/enroll"), ("POST", "/v1/access/connect"),
             ("POST", "/v1/access/await"), ("POST", "/v1/access/disconnect"),
             ("GET", "/v1/files"), ("POST", "/v1/files/put"), ("POST", "/v1/files/mkdir"),
             ("POST", "/v1/files/delete"), ("GET", "/v1/shell"), ("POST", "/v1/shell/run"),
             ("GET", "/v1/pen"), ("POST", "/v1/pen"))


# What a finder-scoped connection may do: see the watch, pause/resume sharing, ask for faster fixes.
FINDER_PATHS = (("GET", "/v1/locator"), ("POST", "/v1/locator/settings"), ("POST", "/v1/locator/boost"),
                ("POST", "/v1/locator/locate"), ("GET", "/v1/app"))  # + its own app updates

# The T1000-E card app pairs with its OWN key too (T1000E-homelab handoff §2.1): it can reach the mesh
# data hub, its own app updates and card firmware, and nothing else - never files, photos, the PC or Claude.
MESH_TOKEN_PATH = CONFIG_PATH.parent / "mesh-token.txt"
# Direct server-to-server sync (peer_sync.py): another Homelab server, holding this server's sync
# code, may read `/v1/peer` - and only while the owner has an offer open (peer-offer.json).
PEER_TOKEN_PATH = CONFIG_PATH.parent / "peer-token.txt"
PEER_OFFER_PATH = CONFIG_PATH.parent / "peer-offer.json"
PEER_PATHS = (("GET", "/v1/peer"),)
MESH_PATHS = (("GET", "/v1/mesh"), ("POST", "/v1/mesh"), ("PUT", "/v1/mesh"), ("DELETE", "/v1/mesh"),
             ("GET", "/v1/app/latest"), ("GET", "/v1/app/download"), ("GET", "/v1/firmware"))


# Alert rules and delivery by email / Telegram, set from Manager → Alerts (F8). The config.toml limits
# are the defaults until a manager changes them.
alert_rules = alert_rules_mod.Rules(CONFIG_PATH.parent / "alerts.json", DISK_ALERT, TEMP_ALERT, protect_secret)
alert_delivery = alert_rules_mod.Delivery(alert_rules, NAME)
# Alerts swiped away on a phone: hidden for every device while they stay active (alert_dismiss.py).
dismissed_alerts = alert_dismiss_mod.Dismissed(CONFIG_PATH.parent / "dismissed-alerts.json")


# Feature modules add their own alerts here (a function returning [{"id", "x", "actions"?}]).
ALERT_SOURCES: list[Any] = []
ALERT_SOURCES.append(loop_watch.WATCH.alerts)   # 2026-12-09 idea 1
ALERT_SOURCES.append(upkeep.alerts)   # 2026-12-09 ideas 7 / 14
import jobs_done   # noqa: E402 - 2026-12-18 (Q3): "a long job finished" notifications (done:<key>)
jobs_done.setup(CONFIG_PATH.parent)
ALERT_SOURCES.append(jobs_done.alerts)
ALERT_SOURCES.append(lambda: [{"id": "config:broken", "x": __import__("server_config").CONFIG_ERROR}]
                     if __import__("server_config").CONFIG_ERROR else [])   # 2026-12-09 idea 4: config guard


def current_alerts() -> list[dict[str, str]]:
    """The alerts devices are shown: every active alert except those a phone dismissed."""
    return dismissed_alerts.visible(active_alerts())


def alerts_view() -> tuple[list[dict[str, str]], int]:
    """(shown alerts, how many active ones are hidden) - one pass for the status payload."""
    every = active_alerts()
    return dismissed_alerts.visible(every), dismissed_alerts.hidden(every)


def active_alerts() -> list[dict[str, str]]:
    """Every alert raised right now, dismissed or not (pushes, email/Telegram and the dismiss bookkeeping use this)."""
    import game_mode  # noqa: PLC0415 - tiny, no side effects; containers it holds are stopped on purpose
    alerts = []
    for c in docker.containers.values():
        if not alert_rules.watches(c["n"]) or c["n"] in game_mode.HELD:  # game mode stopped it on purpose
            continue
        if c["h"] == "unhealthy":
            alerts.append({"id": f"c:{c['n']}:unhealthy", "x": f"{c['n']} is unhealthy"})
        # 143 = stopped with SIGTERM (`docker stop`, an on-purpose stop, 2026-12-01: the Tor Browser container
        # showed as a problem after being stopped to free RAM). 137 (killed / out of memory) still alerts.
        elif c["st"] in ("exited", "dead") and not re.search(r"Exited \((0|143)\)", c["s"]):
            alerts.append({"id": f"c:{c['n']}:down", "x": f"{c['n']} stopped: {c['s']}"})
    for a in apps.health.values():
        if not a["ok"] and not a["auto"]:
            alerts.append({"id": f"a:{a['n']}", "x": f"{a['n']} is not answering"})
    for d in stats.data.get("disks", []):
        if d.get("win") and d["m"] not in alert_rules.state["disks"]:
            continue   # the Windows drives have their own warning below, in GB
        if d["p"] >= alert_rules.disk_limit(d["m"]):
            alerts.append({"id": f"d:{d['m']}", "x": f"{d.get('n') or 'Disk ' + d['m']} is {d['p']}% full"})
    # 2026-12-18: WSL's own disk shows ~685 GB free, but it is a file on D: - when the Windows drive under it fills, the
    # whole Homelab stops (that is how it crashed when it lived on C:). Warn on the real Windows drives instead.
    for drive, low_gb in (("/mnt/d", 40), ("/mnt/c", 25)):
        try:
            free_gb = shutil.disk_usage(drive).free / 1e9
        except OSError:
            continue
        if free_gb < low_gb:
            alerts.append({"id": f"windisk:{drive[-1]}", "x": f"Windows drive {drive[-1].upper()}: has only {free_gb:.0f} GB free"
                           + (" - the Homelab's own disk lives there; when it fills, everything stops" if drive == "/mnt/d"
                              else "")})
    for tool, why in (("ffmpeg", "video and audiobook shrinking, conversions"), ("ffprobe", "media checks")):
        if not shutil.which(tool):   # 2026-12-18: ffmpeg went missing after the move and nothing said so
            alerts.append({"id": f"tool:{tool}", "x": f"{tool} is not installed - {why} can't run (sudo apt install ffmpeg)"})
    if (stats.data.get("temp") or 0) >= alert_rules.temp_c:
        alerts.append({"id": "temp", "x": f"Temperature {stats.data['temp']}°C"})
    for d in disks.drives:
        if not d["ok"]:
            alerts.append({"id": f"smart:{d['dev']}", "x": f"Drive {d['m']} is failing its SMART check"})
        elif d.get("rs"):
            alerts.append({"id": f"smart:{d['dev']}:rs", "x": f"Drive {d['m']}: {d['rs']} reallocated sectors"})
        elif (d.get("wear") or 0) >= 90:
            alerts.append({"id": f"smart:{d['dev']}:wear", "x": f"SSD {d['m']} is {d['wear']}% worn"})
    # Keep the write-guard's frozen set current and surface a strong warning for each frozen drive.
    host_monitor.drive_guard.evaluate(disks.drives)
    for dev in host_monitor.drive_guard.frozen:
        alerts.append({"id": f"freeze:{dev}", "x": f"Writes FROZEN on {dev}: "
                       f"{host_monitor.drive_guard.reasons.get(dev, 'drive failing')} — replace it, then thaw"})
    for b in backup_status():
        if not b["ok"]:
            alerts.append({"id": f"bk:{b['n']}", "x": f"Backup {b['n']} is " + (f"{b['age']:.0f} h old" if b["age"] is not None else "missing")})
    for u in services.units:
        if u["a"] == "failed":
            alerts.append({"id": f"svc:{u['u']}", "x": f"Service {u['u']} failed"})
    for d in network.new:
        alerts.append({"id": f"net:{d['mac']}", "x": f"New device on the network: {d['n'] or d['ip']} ({d['mac']})"})
    if network.wan and not network.wan.get("ok"):
        alerts.append({"id": "wan", "x": "Internet is down"})
    if claude.perm:
        alerts.append({"id": "claude:perm", "x": f"Claude needs your OK: {claude.perm['x']}"})
    try:
        from routes_chat import hub as chat_hub
        for w in chat_hub.waiting():
            alerts.append({"id": f"chat:{w['who']}", "x": f"{w['who']}'s Claude wants to run: {w['x']}"})
    except ImportError:
        pass
    for j in list(jobs.jobs.values()):   # a job may start or end while this runs in a worker thread
        if j["done"] and time.time() - j["t"] < 600:
            alerts.append({"id": f"j:{j['id']}", "x": f"{j['n']} finished ({'ok' if j['code'] == 0 else 'exit ' + str(j['code'])})"})
    for p in profiles.list():  # an account's cloud nearly full (I11)
        if p["quota"] > 0 and p["used"] >= p["quota"] * 0.8:
            pct = min(100, p["used"] * 100 // p["quota"])
            level = 95 if pct >= 95 else 80
            alerts.append({"id": f"q{level}:{p['name']}", "x": f"{p['name']}'s cloud is {pct}% full"
                           + (" — empty its trash or raise the limit" if level == 95 else "")})
    alerts += backup_runner.alerts()  # a backup plan failed or is overdue (F2)
    for b in security.blocked():  # too many wrong passwords: a manager must unblock it (I4)
        alerts.append({"id": f"blk:{b['id'][:12]}", "x": f"{b['name'] or 'A device'} is blocked after too many wrong "
                       "passwords — unblock it in Manager → Devices"})
    alerts += [{"id": e["id"], "x": e["x"]} for e in emergency_events if e["t"] > time.time() - 86400]
    alerts += access.pending_alerts()  # pen connect / enrol waiting for your Approve
    if web_ui is not None:
        alerts += web_ui.pending_alerts()  # browser sign-ins waiting for a manager's Approve
    alerts += desktop_gate.pending_alerts()  # desktop-app launches waiting for a manager's Approve
    alerts += drops.alerts()  # files sent through a receive link that need a manager's OK
    alerts += share_links.blocked_alerts()  # receive links that hit their limit and wait for an unlock
    alerts += extras.alerts(disks, int(CFG.get("reallocated_limit", 100)))  # bit rot, restore tests, drive trends, unusual load
    for source in ALERT_SOURCES:  # sorted downloads, restore tests, ... (feature modules)
        try:
            alerts += source()
        except Exception as e:  # noqa: BLE001 - one broken source must not hide every other alert
            print(f"alerts: {e}", file=sys.stderr)
    import machine_fit   # 2026-12-19: only what is true on this computer
    places = [str(p.get("repo") or "") for p in CFG.get("backup") or []] + [str(b.get("path") or "") for b in CFG.get("backups") or []]
    alerts = machine_fit.fit_alerts(alerts, [p for p in places if p])
    return extras.filter_alerts(alerts)  # hold back alerts that only follow from a failing base service


async def _loop_watchdog() -> None:
    """A stuck monitor loop cannot compute its own alerts: this task pushes the "stuck" alert itself (idea 1)."""
    sent = False
    while True:
        await asyncio.sleep(30)
        try:
            stuck = loop_watch.WATCH.alerts()
            stuck = [a for a in stuck if a["id"] == "loop:stuck"]
            if stuck and not sent:
                sent = True
                print(f"loop-watch: {stuck[0]['x']}", flush=True)
                if push_devices is not None:
                    push_devices.notify("alerts")
                alert_delivery.new_alerts(stuck)
            elif not stuck:
                sent = False
        except Exception as e:  # noqa: BLE001
            print(f"loop-watch: {e}", file=sys.stderr)


async def monitor_forever() -> None:
    tick = 0
    lw = loop_watch.WATCH   # 2026-12-09 (idea 1): every step is timed; a stuck or slow loop raises an alert
    while True:
        lw.begin()
        try:
            lw.mark("stats")
            await stats.sample()
            significant = False
            # review C16 (2026-11-24): the heavy checks are spread over the first minutes after a start instead of all
            # landing on tick 0, when the agent is also loading and the phone is reconnecting
            if tick % 3 == 1:  # containers and apps every 15 s (first at 5 s)
                lw.mark("containers and apps")
                significant |= await docker.refresh()
                significant |= await apps.refresh()
            lw.mark("game streaming")
            significant |= await sunshine.refresh()
            if tick % 12 == 6:  # once a minute (first at 30 s)
                lw.mark("services, disks and network")
                significant |= await services.refresh()
                significant |= await disks.refresh()  # itself only every 30 min
                significant |= await network.refresh()  # itself only every 10 min
                # 2026-11-27: these walked disks/state files on the event loop every minute; when a
                # slow backup or SMART check ran, the sealed /v1/contact reply waited behind it and the
                # phone showed "not reachable" while the agent was actually alive.
                lw.mark("backups")
                raw_backups = await _bounded_offload("backups", backup_status, 8.0)
                if raw_backups is not None:
                    backups = [b["ok"] for b in raw_backups]
                    significant |= backups != getattr(monitor_forever, "backups", backups)
                    monitor_forever.backups = backups  # type: ignore[attr-defined]
                significant |= bool(await asyncio.to_thread(backup_runner.run_due))  # scheduled backups (F2)
            lw.mark("alerts")
            now_alerts = await _bounded_offload("alerts", active_alerts, 8.0)  # all: a dismissal never hides a NEW push
            if now_alerts is not None:  # a timed-out snapshot must not clear/push alerts based on no data
                ids = {a["id"] for a in now_alerts}
                dismissed_alerts.prune(ids)  # a problem that went away alerts again if it comes back
                new_ids = ids - getattr(monitor_forever, "alert_ids", ids)
                if push_devices is not None and new_ids:
                    push_devices.notify("alerts")  # a NEW alert: wake the sleeping phones (F1)
                alert_delivery.new_alerts([a for a in now_alerts if a["id"] in new_ids])  # email / Telegram (F8)
                monitor_forever.alert_ids = ids  # type: ignore[attr-defined]
            if tick % 720 == 60:  # 5 min after start (review C12), then hourly
                lw.mark("cloud usage")
                significant |= bool(await asyncio.to_thread(recount_cloud_usage))
            if tick % 180 == 60:  # 5 min after start, then every 15 min: (re)start the continuous backlog
                _spawn_media_normalize(1)
            if tick % 12 == 5:  # every minute: low memory -> park a low-value container; plenty again -> bring it back
                task = asyncio.get_running_loop().create_task(asyncio.to_thread(memory_guard().tick))
                _MEDIA_TASKS.add(task)
                task.add_done_callback(lambda t: (_MEDIA_TASKS.discard(t), t.cancelled() or t.exception()))
            if tick % 180 == 120:  # 10 min after start, then every 15 min: audiobooks to 64 kbps mono (20 min of work max)
                _spawn_audiobook_cap()
            if tick % 720 == 120:  # 10 min after start, then hourly: drop torrent copies already imported
                _spawn_torrent_reclaim()
            if tick % 17280 == 1440:  # 2 h after start, then daily: joined audiobooks replace their chapter files
                _spawn_audiobook_cleanup()
            lw.mark("scheduler")
            await scheduler.tick()
            lw.mark("extras")
            await extras.tick(tick, stats, disks, backup_runner, docker.available, host_monitor.run)
            lw.mark("photos")
            await data_hub.tick(tick)
            lw.mark("phone updates")
            await hub.bump(significant)
            lw.mark("upkeep")
            await upkeep.tick(tick)
        except Exception as e:  # noqa: BLE001
            print(f"monitor: {e}", file=sys.stderr)
        lw.end()
        tick += 1
        await asyncio.sleep(5)


# --------------------------------------------------------------------------- tunnel


TUNNEL_URL_PATH = CONFIG_PATH.parent / "tunnel-url.txt"
tunnel_guard.allowed = tunnel_guard.parse_allowed(CFG.get("tunnel_allow"), str(CFG.get("tunnel_heavy", "off")).lower() in ("on", "yes", "true", "1"))


class Tunnel:
    def __init__(self) -> None:
        # A named tunnel's address is just the configured public_url - known immediately, unlike
        # quick/service mode which has to wait for cloudflared to report one. Setting it here (not
        # only in run_forever()'s background task) closes a startup race: a device pairing (or
        # asking for the tunnel address) in the brief window after a restart, before that task has
        # run, used to get an empty url and so could not be told "never upload games over this
        # address" - seen for real on a T1000E-session retro-sync-client pairing right after a
        # restart (its tunnel_url ended up blank, so the LAN-only check it depends on did nothing).
        if TUNNEL == "named":
            self.url = str(CFG.get("public_url", "") or "")
        else:
            self.url = TUNNEL if TUNNEL.startswith("http") else ""
        if self.url:
            self._publish(self.url)

    def _publish(self, url: str) -> None:
        """Keep the current address in memory and on disk, so it survives / can be read out."""
        self.url = url
        try:
            TUNNEL_URL_PATH.write_text(url + "\n", encoding="utf-8")
        except OSError:
            pass

    async def follow_service(self, metrics: str = service.TUNNEL_METRICS) -> None:
        """The quick tunnel runs as its own service (I2), so its address survives agent restarts: just
        read the address it reports and pass it on whenever it changes."""
        while True:
            url = await asyncio.to_thread(service.read_tunnel_url, metrics)
            if url != self.url:
                if url:
                    self._publish(url)
                    print(f"Tunnel: {self.url} (Homelab Tunnel service)", flush=True)
                else:
                    self.url = ""
                await hub.bump(True)
            await asyncio.sleep(30 if url else 5)

    async def run_forever(self) -> None:
        binary = service.cloudflared_path(HERE)
        if TUNNEL == "named":
            # Permanent address: a Cloudflare named tunnel (token from the Cloudflare dashboard) that
            # forwards your hostname (public_url) to this agent. The address never changes.
            self._publish(str(CFG.get("public_url", "")))
            while True:
                proc = await asyncio.create_subprocess_exec(
                    binary, "tunnel", "--no-autoupdate", "run",
                    env={**os.environ, "TUNNEL_TOKEN": str(CFG.get("tunnel_token", ""))},   # as an argument every user of the PC can read it
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                await _wait_or_stop(proc)
                await asyncio.sleep(10)
        if TUNNEL != "quick":
            return
        if await asyncio.to_thread(service.tunnel_service_installed):
            return await self.follow_service()
        if not Path(binary).exists():
            print("cloudflared not found: no access away from home (tunnel = \"quick\")", file=sys.stderr)
            return
        while True:
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                metrics = f"127.0.0.1:{s.getsockname()[1]}"
            proc = await asyncio.create_subprocess_exec(
                binary, "tunnel", "--no-autoupdate", "--metrics", metrics, "--url", f"http://127.0.0.1:{PORT}",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            for _ in range(120):
                await asyncio.sleep(1)
                if proc.returncode is not None:   # it gave up (no internet yet): start over below
                    break
                url = await asyncio.to_thread(service.read_tunnel_url, metrics)
                if url:
                    self._publish(url)
                    print(f"Tunnel: {self.url}", flush=True)
                    await hub.bump(True)
                    break
            await _wait_or_stop(proc)
            self.url = ""
            await asyncio.sleep(10)  # cloudflared exited: start a new tunnel


tunnel = Tunnel()


# NOTE (2026-10-30): tried having this SYSTEM-run agent both start AND health-check the
# Claude-watch bridge (WSL). Neither works: wsl.exe refuses to run under SYSTEM at all
# (WSL_E_LOCAL_SYSTEM_NOT_SUPPORTED), and SYSTEM could not reach the bridge's WSL2
# loopback-forwarded port either (confirmed empirically - 127.0.0.1:8789 stayed unreachable from
# here the whole time the bridge was actually up and reachable from the normal user session). So
# this agent genuinely cannot see or manage that process - a Scheduled Task running as the real
# signed-in user is the only thing that can start/monitor it (WSL requires that kind of session).
# See HANDOFF.md / the Claude Watch section for the exact task spec this needs.

# --------------------------------------------------------------------------- http


SECRET_FILES = ("finder-token.txt", "desktop-token.txt", "pen-token.txt", "reader-token.txt", "mesh-token.txt", "mesh-radio-token.txt", "peer-token.txt", "peer-offer.json", "spare-offer.json", "spare.json", "anilist.json", "app-catalogue.json", "device-keys.json", "security.json",
                "profiles.json", "sync-keys.json", "access.json", "ssh_keys.json", "seen.json",
                "web-password.json", "push-devices.json", "backup-plans.json",
                "share-links.json", "albums.json", "alerts.json")


@asynccontextmanager
async def lifespan(_: FastAPI):
    tasks = [asyncio.create_task(monitor_forever()), asyncio.create_task(_loop_watchdog()), asyncio.create_task(tunnel.run_forever()),
             asyncio.create_task(mesh_mqtt_bridge.run_forever())]
    # Older installs left these readable by every local user (inherited folder rights): tighten them.
    loop = asyncio.get_running_loop()
    # The default pool (CPUs + 4 = 8 here) ran dry when slow calls (Tailscale status, scans, thumbnails) piled up,
    # and every app request then waited ("offline"/"Canceled" on the phone). Plenty of threads; most just wait on I/O.
    EXECUTORS["default"] = concurrent.futures.ThreadPoolExecutor(max_workers=64, thread_name_prefix="agent")
    # Small reserved pools: long public-API/search/disk jobs fill `default`, but status builds and
    # maintenance still get a turn. Neither pool cancels the other's work.
    EXECUTORS["overview"] = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="agent-status")
    EXECUTORS["maintenance"] = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="agent-maint")
    # Review API-05: public-site calls (Sonarr/Radarr/Prowlarr, book mirrors, MangaDex) and long downloads get
    # their own bounded pools, so a burst of slow searches can never take every default worker.
    EXECUTORS["external"] = concurrent.futures.ThreadPoolExecutor(max_workers=16, thread_name_prefix="agent-ext")
    EXECUTORS["downloads"] = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="agent-dl")
    loop.set_default_executor(EXECUTORS["default"])
    # Review START-04: route modules' background loops start a few seconds after the server listens.
    import background
    import server_care
    if not server_care.SAFE:
        loop.call_later(5.0, background.start_all)
    loop.run_in_executor(None, server_care.ready)
    loop.call_later(server_care.HEALTHY_S, server_care.survived)


    def _wire_pc_encoder() -> None:
        """Films are encoded on the gaming PC's RTX when it is paired and on (pc_encoder.py)."""
        try:
            import pc_encoder
            import routes_gamingpc
            media_normalizer.remote = pc_encoder.PcEncoder(routes_gamingpc.pc, media_tickets,
                                                           log=lambda m: print(m, flush=True))
        except Exception as e:  # noqa: BLE001 - optional
            print(f"pc encoder not wired: {e}", flush=True)
    loop.call_later(4.0, _wire_pc_encoder)
    loop.run_in_executor(None, lambda: [protect_secret(CONFIG_PATH.parent / f) for f in SECRET_FILES])
    tasks.append(asyncio.create_task(_confirm_update()))
    lan = None
    if (CFG.get("lansock") or {}).get("enabled"):
        import lansock
        import routes_lansock
        lan = routes_lansock.LANSOCK["sock"] = lansock.LanSocket(secure_app, int(CFG["lansock"].get("port", 8789)))
        try:
            await lan.start()
        except OSError as e:
            security.log("lan fast-sync", f"could not listen: {e}")
            lan = routes_lansock.LANSOCK["sock"] = None
    yield
    server_care.survived()   # an orderly stop (restart, update) is not a failed start
    if lan is not None:
        lan.stop()
    for t in tasks:
        t.cancel()
    for pool in EXECUTORS.values():
        pool.shutdown(wait=False, cancel_futures=True)
    EXECUTORS.clear()


async def _wait_or_stop(proc: asyncio.subprocess.Process) -> None:
    """Wait for a cloudflared we started; when the agent stops (task cancelled), stop it too (review A7: it was left
    running after a manual / non-systemd restart)."""
    try:
        await proc.wait()
    except asyncio.CancelledError:
        if proc.returncode is None:
            proc.terminate()
        raise


async def _confirm_update() -> None:
    """A server update is final once this version has run for a little while (N1)."""
    await asyncio.sleep(3)
    await asyncio.to_thread(server_update.started, HERE)   # it serves: quick restarts from here on are not failures
    await asyncio.sleep(17)
    if await asyncio.to_thread(server_update.confirm, HERE, __version__):
        security.log("server update", f"now running {__version__}")


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


RID: contextvars.ContextVar[str] = contextvars.ContextVar("rid", default="")   # this request's tracking number


class _SlowLog:
    """2026-11-23 review: every request that takes longer than 0.8 s until its answer STARTS is written to the
    journal (method, path without the query, ms) - so slow screens can be found from real use. Pure ASGI: it does
    not buffer or delay anything, streams included. Long-polls (/v1/sync) and streams are left out."""
    SKIP = ("/v1/sync", "/v1/events", "/v1/locator/wait", "/v1/terminal", "/v1/retro/shell", "/v1/screen", "/v1/jellyfin/stream", "/v1/library/stream")

    def __init__(self, inner: Any) -> None:  # noqa: ANN401
        self.inner = inner

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:  # noqa: ANN401
        if scope.get("type") != "http":
            await self.inner(scope, receive, send)
            return
        path = str(scope.get("path", ""))
        # API-OBS-01 (2026-11-28): long-polls/streams stay out of the 800 ms alert, but still get a
        # much quieter 20 s wait log so a stuck sync/stream is visible without flooding the journal.
        skipped = path.startswith(self.SKIP)
        t0 = time.monotonic()
        # 2026-12-19 (owner's pick): one tracking number per request - in every log line about it, in the answer's
        # header and in the text of an error, so "it failed (a1b2c3)" on the phone finds the line in the journal
        rid = secrets.token_hex(3)
        RID.set(rid)
        logged = False

        async def timed_send(msg: Any) -> None:  # noqa: ANN401
            nonlocal logged
            if not logged and msg.get("type") == "http.response.start":
                logged = True
                msg.setdefault("headers", []).append((b"x-request-id", rid.encode()))
                ms = (time.monotonic() - t0) * 1000
                if skipped:
                    if ms > 20_000:
                        print(f"slow-wait {rid} {ms:6.0f} ms {scope.get('method')} {path} -> {msg.get('status')}", flush=True)
                elif ms > 800:
                    print(f"slow {rid} {ms:6.0f} ms {scope.get('method')} {path} -> {msg.get('status')}", flush=True)
            await send(msg)
        try:
            await self.inner(scope, receive, timed_send)
        except Exception as e:
            if logged or isinstance(e, asyncio.CancelledError):
                raise
            import traceback
            print(f"error {rid} {scope.get('method')} {path}: {type(e).__name__}: {e}\n" + "".join(traceback.format_exception(e)[-4:]), file=sys.stderr, flush=True)
            body = json.dumps({"detail": f"Something went wrong on the server (number {rid})."}).encode()
            await timed_send({"type": "http.response.start", "status": 500, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})


app.add_middleware(_SlowLog)


def auth(request: Request) -> None:
    import hmac

    import sec_watch
    ip = request.client.host if request.client else ""
    if ip in ("127.0.0.1", "::1"):
        ip = ""   # the server's own tools are never throttled (it must not lock itself out)
    # 2026-12-09 (idea 19): an address that keeps sending wrong tokens is refused for a while
    if ip and sec_watch.THROTTLE.blocked(ip):
        raise HTTPException(429, "too many wrong passwords from this address - try again later")
    if not hmac.compare_digest(request.headers.get("authorization", "").encode(), f"Bearer {TOKEN}".encode()):
        if ip:
            sec_watch.THROTTLE.fail(ip)
        raise HTTPException(401)
    # When security enforcement is on and the network is in lockdown, only the manager device gets
    # through (for the send-only log feed / to lift it). Everyone else is blocked, fail-closed.
    if SECURITY_ENFORCE and security.locked:
        if not security.is_manager(request.headers.get("x-device-id", "")):
            raise HTTPException(423, "network is in lockdown")


def overview() -> dict[str, Any]:
    shown, hidden = alerts_view()
    return {
        "n": NAME,
        "h": stats.data,
        "net": network_identity(),
        "k": sorted(docker.containers.values(), key=lambda c: (c["st"] != "running", c["n"])),
        "kerr": docker.error,
        "a": sorted(apps.health.values(), key=lambda a: (a["auto"], a["n"])),
        "act": action_list(),
        "j": [jobs.view(j, 3) for j in sorted(list(jobs.jobs.values()), key=lambda j: -j["t"])[:5]],
        "al": shown,
        "dismissed": hidden,  # active alerts a phone swiped away ("show N hidden" -> POST /v1/alerts/restore)
        "cl": {"on": 1 if claude.available else 0, "st": claude.status, "pm": 1 if claude.perm else 0},
        "loc": 1 if locator.state["reporters"] else 0,  # a watch has reported its position: apps show Find my watch
        "g": sunshine.status if sunshine.enabled else None,
        "dk": [{k: v for k, v in d.items() if k != "attrs"} for d in disks.drives],
        "bk": backup_status(),
        "sv": services.units,
        "lan": {"n": len(network.devices), "new": network.new, "wan": network.wan, "speed": network.speed},
        "steam": 1 if steam.root else 0,
        "sch": len(scheduler.items),
        "pen": {"files": 1 if CFG.get("shares") else 0, "shell": 1 if CFG.get("shell") else 0,
                "has_pw": 1 if access.has_password else 0, "dev": len(access.state["devices"])},
        "sec": {"enforce": 1 if SECURITY_ENFORCE else 0, "locked": 1 if security.locked else 0,
                "reason": security.lockdown_info().get("reason", "")},
        "upd": app_store.versions(),  # app -> [version_code, version_name]: "update available" on devices
        "ver": __version__, "api": version_mod.API_LEVEL, "app_min": version_mod.APP_MIN,
        # 2026-11-28: refresh the Tailscale address on every sync, not only when a device is paired or reconnects.
        # A server whose tailnet node has no MagicDNS name still advertises its stable tailnet IP (tailscale.resolve).
        "tailscale": tailscale_mod.resolve(str(CFG.get("tailscale_url", "")), PORT),
    }


def _status_routes() -> Any:  # noqa: ANN401
    """The pen reuses a few status routes; they are registered after this module, so look them up
    when the pen calls, not at import time."""
    import routes_status

    return routes_status


portable.register(
    app, auth, CFG, access,
    may_approve=lambda did, kind: may_approve(did, kind),
    other_approvals=lambda aid, ok: resolve_other_approval(aid, ok),
    overview=lambda: _status_routes().sync(),
    health=lambda: _status_routes().health(),
    gaming=lambda verb: _status_routes().gaming_action(verb),
)  # pen client: access ceremony, files, terminal


APPROVER_KINDS = ("phone", "watch")


def may_approve(device_id: str, kind: str) -> bool:
    """Who may press Approve on a pen connect or web sign-in: only a phone or watch - never the
    desktop app, the web UI or a pen (they would approve themselves). Once any manager is set, only
    those exact manager devices (an older app that doesn't say its kind still counts if it IS a
    manager). Desktop-app launch no longer needs per-launch approval."""
    if kind not in APPROVER_KINDS + ("",):
        return False
    managers = [d for d in security.devices() if d["role"] == "manager" and not d["disabled"]]
    if managers:
        return any(d["id"] == device_id for d in managers)
    return kind in APPROVER_KINDS


def resolve_other_approval(aid: str, ok: bool) -> bool:
    if aid.startswith("web:"):
        return web_ui.resolve(aid[4:], ok) if web_ui is not None else False
    if aid.startswith("desk:"):
        # Legacy desktop 4-digit approval is retired; resolving old desk: alerts is harmless.
        return desktop_gate.resolve(aid[5:], ok)
    if aid.startswith("drop:"):
        return drops.resolve(aid[5:], ok)
    if aid.startswith("linkblk:"):
        return share_links.resolve_block(aid[8:], ok)
    return False


def manager_auth(request: Request) -> str:
    """Manager-only gate. Needs the agent token (via `auth`) AND, once any device is enrolled, an
    `X-Device-Id` that belongs to a manager. Before the first device exists, the token holder (the
    admin) may bootstrap — enrol the first device, which becomes the manager."""
    auth(request)
    device_id = request.headers.get("x-device-id", "")
    kind = request.headers.get("x-device-kind", "")
    # The web UI and the desktop app are approved BY the manager devices, so they must never be able
    # to change who the managers are (or bootstrap themselves as one). The desktop app keeps only its
    # "register this PC's SSH key" call.
    if kind in ("web", "pen", "finder") or (kind == "desktop" and not request.url.path.startswith("/v1/manager/ssh")):
        raise HTTPException(403, "manage devices from your phone or watch")
    if security.devices() and not security.is_manager(device_id):
        raise HTTPException(403, "manager device required")
    return device_id


# --------------------------------------------------------------------------- account clouds
# Shared by the cloud routes and the manager's account routes (deleting an account signs it out).

CLOUD_ROOT = Path(os.environ.get("HOMELAB_CLOUD", str(CFG.get("cloud_root", CONFIG_PATH.parent / "cloud"))))
sync_dest = sync_dest_mod.DestStore(CONFIG_PATH.parent / "sync-dest.json", CLOUD_ROOT)  # which drive/folder each account's files (and synced photos) live in
cloud = cloud_mod.CloudStore(str(CLOUD_ROOT), root_for=sync_dest.root_for)
scanner = scan_mod.Scanner()  # ClamAV if installed, else a safe no-op that only warns
_DRIVE_MOUNTS: dict[str, str] = dict(CFG.get("drive_mounts", {}))  # device name -> mount/root path

PROFILE_SESSION_TTL = 3600
_profile_sessions: dict[str, dict[str, Any]] = {}   # session token -> {name, expires}
_profile_challenges: dict[str, tuple[bytes, float]] = {}  # cid -> (challenge, expires)


def recount_cloud_usage() -> int:
    """Count every account's cloud again from the disk, so files copied into (or deleted from) the
    cloud folder on the PC itself show up in its usage and quota (I10). Returns how many changed."""
    changed = 0
    for p in profiles.list():
        # Files copied in / deleted from a profile folder on the PC bypass the CloudStore writes that normally
        # clear the 60 s usage cache. A recount must see the disk NOW, including a file removed since the last walk.
        cloud.forget_used(p["name"])
        used = cloud.used_bytes(p["name"])
        if used != p["used"]:
            try:
                profiles.set_cloud_used(p["name"], used)
                changed += 1
            except KeyError:  # deleted meanwhile
                pass
    return changed


# --------------------------------------------------------------------------- backups (F2)

def _backup_source(s: str) -> list[str]:
    """A plan's source on disk: a folder, the whole cloud ("cloud") or one account's ("cloud:anna")."""
    if s == "cloud":
        return [str(CLOUD_ROOT)]
    if s.startswith("cloud:"):
        return [str(cloud.profile_root(s[6:]))]
    return [s]


backup_plans = backup_mod.Plans(CONFIG_PATH.parent / "backup-plans.json", fixed=list(CFG.get("backup", []) or []),
                                protect=protect_secret)
def _rebuild_manifest() -> str:
    """Write the names/magnets-only rebuild list so every pen snapshot can reconstruct the media libraries."""
    import rebuild_lists
    rebuild_lists.build()
    return str(CONFIG_PATH.parent / "rebuild-lists.json")


backup_runner = backup_mod.Runner(backup_plans, lambda: backup_mod.restic_path(HERE), _backup_source,
                                  manifest=_rebuild_manifest)


# --------------------------------------------------------------------------- apps to hand out

# Newest phone / watch / Watch Finder APKs: the installers copy them into apps/ beside config.toml
# (or `agent.py publish <apk>`); versions are read from each APK itself.
app_store = apps_mod.Apps(Path(os.environ.get("HOMELAB_APPS", CONFIG_PATH.parent / "apps")),
                          str(CFG.get("app_apk", "") or ""), str(CFG.get("app_version", "") or ""))


# --------------------------------------------------------------------------- the encrypted gate
# Wraps `app`: every request from a device arrives sealed and is opened here (see secure.py). It is
# built at the end of this file, once the web UI and the approval queues below exist.

class HomelabGate(Gate):
    app_name = "homelab-watch"


# --------------------------------------------------------------------------- web UI files + notes
# Browser-only, behind the web password. Reuses the pen's confined FileStore (".." and symlinks
# can't escape a share) so the web UI can move files to/from this PC within allowed folders.


def default_web_files() -> list[dict[str, Any]]:
    base = CONFIG_PATH.parent / "files"
    try:
        base.mkdir(exist_ok=True)
    except OSError:
        pass
    return [{"name": "Shared", "path": str(base), "writable": True}]


web_files = FileStore(CFG.get("web_files") or default_web_files())
NOTES_DIR = Path(os.path.expanduser(str(CFG.get("notes_dir") or (CONFIG_PATH.parent / "notes"))))
try:
    NOTES_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass


class WebAccounts:
    """What the web UI needs to let a cloud account sign in (F9): its salt, the proof check, and a
    profile session for it - the same kind a phone gets from /v1/profile/login, so every cloud,
    gallery and album route checks that account's permissions as usual. `web_accounts = false` in
    config.toml turns account sign-in off."""

    iterations = profiles_mod.PBKDF2_ITERATIONS

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def any(self) -> bool:
        return bool(profiles.list())

    def has(self, name: str) -> bool:
        return profiles.exists(name)

    def salt(self, name: str) -> str | None:
        return profiles.login_salt(name)["salt"] if profiles.exists(name) else None

    def verify(self, name: str, proof: str, challenge: bytes) -> bool:
        return profiles.verify_proof(name, proof, challenge)

    def verify_duress(self, name: str, proof: str, challenge: bytes) -> bool:
        return profiles.verify_duress_proof(name, proof, challenge)

    def perms(self, name: str) -> list[str]:
        try:
            return profiles.perms(name)
        except KeyError:
            return []

    def session(self, name: str, old: str) -> str:
        """The account's live profile session: `old` kept alive, or a new one. "" = account gone."""
        if not profiles.exists(name):
            _profile_sessions.pop(old, None)
            return ""
        s = _profile_sessions.get(old) if old else None
        if s is None or s["name"] != name or s["expires"] < time.time():
            _profile_sessions.pop(old, None)
            old = secrets.token_urlsafe(24)
        _profile_sessions[old] = {"name": name, "expires": time.time() + PROFILE_SESSION_TTL}
        return old

    def end(self, token: str) -> None:
        _profile_sessions.pop(token, None)


def _device_pair(kind: str, device_id: str, name: str) -> dict[str, Any]:
    """Mint a phone/watch/retro device its own key straight from a web-password sign-in (see
    webui_server.WebUI.device_pair) - a new handheld needs only this PC's address and the web
    password, no spoken pairing words or physical access to the PC. Includes the tunnel and (if
    configured) Tailscale address, same as the spoken-word /lan/pair reply, so the device can try
    every path home on its own without the person typing each one in by hand."""
    if kind not in DeviceKeys.KINDS or not device_id:
        return {}
    return {"token": device_keys.mint(device_id, kind, name), "url": tunnel.url,
            "ts": tailscale_mod.resolve(str(CFG.get("tailscale_url", "")), PORT)}


def build_webui() -> Any:  # noqa: ANN401
    """Password-protected browser UI (controls the PC + a Claude chat). Off until a password is set;
    the password can be set or changed while the agent runs (`agent.py webpassword`, the phone)."""
    pw = str(CFG.get("web_password", "") or "")
    if pw and not WEB_KEY_PATH.exists():
        # Older installs kept the password itself in config.toml: keep only a salted key from now on.
        try:
            # `web_user` is the installer's "admin username" answer (owner request: a custom admin
            # account name); without it the sign-in name stays "admin".
            webui_server.store_password(WEB_KEY_PATH, pw, webui_server.clean_user(CFG.get("web_user")))
            set_config_value("web_password", "")
            if CFG.get("web_user"):
                set_config_value("web_user", "")  # it lives next to the password key from now on
            pw = ""
        except OSError:
            pass
    ui = webui_server.WebUI(pw, TOKEN, NAME, key_file=WEB_KEY_PATH, caps=lambda: {"claude": 1 if claude.available else 0,
                                                "bridge": 1 if bridge_claude is not None else 0,
                                                "files": 1 if web_files.enabled else 0, "notes": 1,
                                                "library": {k: library.enabled(k) for k in media_library_mod.KINDS}},
                 approval=bool(CFG.get("web_approval", True)), on_pending=_ping_watchers,
                 local_skip=bool(CFG.get("web_local_skip", False)),
                 accounts=WebAccounts(bool(CFG.get("web_accounts", True))), tickets=media_tickets,
                 guard=session_guard_mod.Guard(enabled=bool((CFG.get("security") or {}).get("session_guard", True))),
                 on_duress=duress_triggered, on_anomaly=session_cut, device_pair=_device_pair)
    ui.on_passkey = lambda what, ip: security.log("passkey", what, ip)     # 2026-12-19
    return ui


# --- emergency events (duress passcode, stolen web session): shown as alerts for a day, optionally with lockdown
emergency_events: list[dict[str, Any]] = []


def _emergency(kind: str, text: str) -> None:
    emergency_events[:] = [e for e in emergency_events if e["t"] > time.time() - 86400][-19:] + [
        {"id": f"{kind}:{int(time.time())}", "x": text, "t": time.time()}]
    security.log(kind, text)
    _ping_watchers()


def duress_triggered(acct: str, ip: str) -> None:
    """The duress passcode was typed for `acct`. [duress] action in config.toml: "lockdown" (default) | "alert" | "off"."""
    action = str((CFG.get("duress") or {}).get("action", "lockdown"))
    if action == "off":
        return
    _emergency("duress", f"DURESS passcode used on account {acct} from {ip}")
    if action == "lockdown":
        security.enter_lockdown(f"duress passcode used on account {acct}")


def session_cut(who: str, ip: str, why: list[str]) -> None:
    _emergency("session", f"A web session of {who} was cut: {', '.join(why)} (from {ip})")
    if (CFG.get("security") or {}).get("lockdown_on_theft", False):
        security.enter_lockdown(f"web session of {who} looked stolen")


def _ping_watchers() -> None:  # a new approval request: wake the phones/watch now
    try:
        asyncio.get_running_loop().create_task(hub.bump(True))
    except RuntimeError:
        pass
    if push_devices is not None:
        push_devices.notify("approval")  # and the ones asleep, through UnifiedPush (F1)


# Instant push without Google (F1): this agent is its own UnifiedPush server at /push. On unless
# `push = false` in config.toml.
push_server = push_mod.PushServer() if CFG.get("push", True) else None


def _push_bases() -> list[str]:
    """Where this agent's /push answers from outside: the tunnel, a fixed public address."""
    bases = [tunnel.url, str(CFG.get("public_url", "") or "")]
    return [b.rstrip("/") + "/push" for b in bases if b.startswith("http")]


push_devices = (push_mod.Devices(CONFIG_PATH.parent / "push-devices.json", push_server)
                if push_server is not None else None)


# Find my phone (F6): a watch asks; the phone hears it on its next sync (a push wakes it at once).
RING_S = 120
# phone device id -> {"from", "t", "until", "mode", "flash", "duration"}
rings: dict[str, dict[str, Any]] = {}


def take_ring(device_id: str) -> dict[str, Any] | None:
    """A ring waiting for this phone (handed out once). Old callers only read "from"."""
    r = rings.get(device_id)
    if r and r["until"] > time.time():
        rings.pop(device_id, None)
        return {"from": r["from"], "t": r["t"],
                "mode": r.get("mode", "normal"), "flash": bool(r.get("flash", False)),
                "duration": r.get("duration", RING_S)}
    rings.pop(device_id, None)
    return None


# Shared albums between accounts (F4).
albums = albums_mod.Albums(CONFIG_PATH.parent / "albums.json", protect_secret)

# Share links (F3): /s/<token> through the tunnel, for people without an account.
share_links = shares_mod.Shares(CONFIG_PATH.parent / "share-links.json", protect_secret)


def _share_allowed(owner: str) -> bool:
    return profiles.exists(owner) and profiles.has_perm(owner, "cloud")


def _share_room(owner: str) -> int:
    if host_monitor.drive_guard.frozen and host_monitor.drive_guard.frozen_mount(CLOUD_ROOT, _DRIVE_MOUNTS):
        raise shares_mod.ShareError("a drive is failing - uploads are paused")
    quota = next((p["quota"] for p in profiles.list() if p["name"] == owner), 0)
    return shares_mod.UPLOAD_MAX if quota <= 0 else quota - cloud.used_bytes(owner)


def _count_cloud(owner: str) -> None:
    try:
        profiles.set_cloud_used(owner, cloud.used_bytes(owner))
    except KeyError:   # the account was deleted meanwhile
        pass


async def _share_uploaded(owner: str, f: Path) -> None:
    if scanner.available:
        verdict = await scanner.scan_file(str(f), host_monitor.run)
        if verdict["ok"] is False:
            raise shares_mod.ShareError("the file was rejected by the virus scan")
    cloud.forget_used(owner)
    await asyncio.to_thread(_count_cloud, owner)
    security.log("share", f"{f.name} uploaded through a share link into {owner}'s cloud", "")


def _drop_stored(owner: str, f: Path) -> None:
    """Called on the event loop: counting walks the account's whole folder, so a thread does it."""
    cloud.forget_used(owner)
    try:
        asyncio.get_running_loop().run_in_executor(None, _count_cloud, owner)
    except RuntimeError:
        _count_cloud(owner)


async def _drop_scan(path: str) -> dict[str, Any]:
    return await scanner.scan_file(path, host_monitor.run)


# Receive links (R6): files other people send you, virus-scanned, simple types filed, the rest held for a manager.
drops = drops_mod.Drops(CONFIG_PATH.parent / "drops-pending.json", cloud.profile_root, _drop_scan,
                        log=lambda k, m: security.log(k, m, ""), on_change=lambda: _ping_watchers(),
                        after_store=_drop_stored)

def drop_owner() -> str:
    """Whose cloud gets what an "Uploader" account sends: `drop_owner` in config.toml, else the manager's own
    cloud account (the web sign-in name). "" = nobody can receive yet."""
    for cand in (str(CFG.get("drop_owner", "") or ""), webui_server.stored_user(WEB_KEY_PATH)):
        if cand and profiles.exists(cand):
            return cand
    return ""


share_server = shares_mod.ShareServer(share_links, cloud.profile_root, allowed=_share_allowed, room=_share_room,
                                      after_upload=_share_uploaded, drops=drops,
                                      on_block=lambda t: (security.log("share", "a receive link reached its limit and is paused until a manager unlocks it", ""), _ping_watchers()))


def share_url(token: str) -> str:
    """The link to hand out: through the tunnel, or a fixed public address; else empty."""
    base = next((b for b in (str(CFG.get("public_url", "") or ""), tunnel.url) if b.startswith("http")), "")
    return f"{base.rstrip('/')}/s/{token}" if base else ""


# Movies, music and books in the folders chosen under [library] (R23, R18), streamed to the web UI and apps.
library = media_library_mod.Library(CFG.get("library") or media_library_mod.default_dirs())
library.join_dir = CONFIG_PATH.parent / "audiobooks-joined"   # multi-part audiobooks joined into one (audio_join)
media_tickets = media_library_mod.Tickets()

# AI-assisted TTS reading plans (2026-11-09): a local Ollama model tags skip/male/female paragraphs
# per book, once, cached next to books-state. Off automatically if Ollama isn't installed/running -
# see book_reading_plan.py's own module docstring for why that's a graceful fallback, not an error.
reading_plans = book_reading_plan_mod.ReadingPlans(
    CONFIG_PATH.parent / "book-reading-plans",
    model=str((CFG.get("reading_plan") or {}).get("model", book_reading_plan_mod.DEFAULT_MODEL)),
    base=str((CFG.get("reading_plan") or {}).get("ollama_url", book_reading_plan_mod.DEFAULT_OLLAMA_BASE)),
)

# Watch control for the phone's listen-to-book playback (2026-11-10): the watch and phone don't talk
# to each other directly, only each to this server - see listen_control.py's own docstring.
listen_control = listen_control_mod.ListenControl()

# YouTube downloader (2026-11-09; own library since 2026-11-22, apart from films): ~/YouTube unless [library].youtube.
def _yt_dest_dir() -> Path | None:
    roots = library.dirs.get("youtube") or []
    return roots[0] if roots else None


yt_downloads = yt_download_mod.YoutubeDownloads(_yt_dest_dir)

# ROM library, pushed scripts/configs, and save sync for retro handhelds (R36H, Retroid/Armada, Steam Deck...).
retro_library = retro_sync_mod.RetroLibrary(Path(os.environ.get(
    "HOMELAB_RETRO", str(CFG.get("retro_root", CONFIG_PATH.parent / "retro")))))
threading.Thread(target=retro_library.list_roms, daemon=True, name="warm-rom-list").start()  # 2026-12-18: C: is slow

# Modern PC games catalog (Questarr-style section, local state). Separate from retro ROMs.
game_store = game_store_mod.GameStore(CONFIG_PATH.parent / "pc-games.json")


# T1000-E mesh data hub (T1000E-homelab handoff §2.4): messages, positions, nodes/telemetry and GPS
# routes from the T1000 Companion app, so a phone can be replaced without losing any of it.
mesh_hub = mesh_hub_mod.MeshHub(Path(os.environ.get("HOMELAB_MESH_DB", CONFIG_PATH.parent / "mesh.db")), cloud, drop_owner)

# Optional MQTT uplink bridge (2026-11-09, §3.5 of the original T1000E-homelab plan): an always-on
# Wi-Fi gateway node (not a BLE-only card) can feed the mesh into mesh_hub continuously. Off unless
# [mesh_mqtt].enabled is set - see config.example.toml.
mesh_mqtt_bridge = mesh_mqtt_bridge_mod.MeshMqttBridge(CFG.get("mesh_mqtt") or {}, mesh_hub, security.log)

# Watch (or other manager device) -> T1000 Companion app message relay (2026-11-10): same pattern as
# listen_control above, queued rather than a single slot - see mesh_control.py's own docstring.
mesh_control = mesh_control_mod.MeshControl()

# Sending through the server's own USB radio (2026-11-13): mesh_serial_bridge.py owns the serial port and
# takes commands on a localhost port guarded by mesh-radio-token.txt - see mesh_radio.py.
_MESH_CFG = CFG.get("mesh") or {}
mesh_radio = mesh_radio_mod.MeshRadio(CONFIG_PATH.parent / mesh_radio_mod.TOKEN_NAME,
                                      int(_MESH_CFG.get("radio_port", mesh_radio_mod.DEFAULT_PORT)))

web_ui = build_webui()
screen_tickets = screen_mod.ScreenTickets()
web_ui.ws_take = screen_tickets.take
desktop_gate = DesktopApprovals(on_pending=_ping_watchers)
# 2026-12-21: public-on-purpose handlers a route module adds later (routes_recorders.RecorderGate)
public_handlers: list[Any] = []

secure_app = HomelabGate(
    app, TOKEN, set(), lambda: tunnel.url,
    hello_extra=lambda: {"name": NAME, "version": __version__},
    pair_extra=lambda: {"name": NAME, "mac": network_identity()["mac"], "bc": network_identity()["bc"],
                        "ts": tailscale_mod.resolve(str(CFG.get("tailscale_url", "")), PORT)},
    web=web_ui,
    limited_token=finder_token(),
    limited_paths=FINDER_PATHS,
    on_seen=seen.touch,
    desktop=desktop_gate,
    scopes={"desktop": (_key_file(DESKTOP_TOKEN_PATH), None), "pen": (_key_file(PEN_TOKEN_PATH), PEN_PATHS),
            "reader": (_key_file(READER_TOKEN_PATH), READER_PATHS),
            "mesh": (_key_file(MESH_TOKEN_PATH), MESH_PATHS),
            "peer": (_key_file(PEER_TOKEN_PATH), PEER_PATHS)},
    device_keys=device_keys,
    require_device_keys=lambda: SECURITY_ENFORCE,
    push=push_server,
    shares=share_server,
    voice=smart.voice_server,
    publics=public_handlers,
)


# Every API route, registered in this order (it matters only where paths overlap).
ROUTE_MODULES = (
    "routes_manager", "routes_sync_dest", "routes_cloud", "routes_modules", "routes_storage", "routes_ssh", "routes_terminal",
    "routes_find_watch", "routes_app_updates", "routes_status", "routes_aichats", "routes_web_ui", "routes_push", "routes_backups",
    "routes_shares", "routes_albums", "routes_ring", "routes_alerts", "routes_library", "routes_reader", "routes_chat", "routes_screen", "routes_camera", "routes_dns", "routes_pages", "routes_compute", "routes_monitor", "routes_home", "routes_data", "routes_sandbox", "routes_lansock", "routes_panels", "routes_retro", "routes_setup", "routes_digest", "routes_vault", "routes_mesh", "routes_youtube", "routes_peer",
    "routes_files", "routes_adguard", "routes_torrents", "routes_immich", "routes_paperless", "routes_services",
    "routes_downloads", "routes_duplicates", "routes_whisper", "routes_briefing", "routes_weekly", "routes_hass", "routes_jellyfin", "routes_ask",
    "routes_whatsapp", "routes_logs", "routes_restore_drill", "routes_upkeep", "routes_audit", "routes_art", "routes_discord", "routes_assistant_tools", "routes_classes", "routes_assistant_more", "routes_life", "routes_subtitles", "routes_arr", "routes_anime", "routes_media_list_import", "routes_games", "routes_ringcam", "routes_net", "routes_gamingpc", "routes_find",
    "routes_presence", "routes_security_center", "routes_convert", "routes_media_normalize", "routes_docai", "routes_ai", "routes_inbox", "routes_claude_sessions",
    "routes_reminders", "routes_media_progress", "routes_manga", "routes_tv", "routes_surround", "routes_opencode", "routes_programs", "routes_more", "routes_dongle", "routes_spotify", "routes_music", "routes_fuzzy", "routes_longstore", "routes_foryou", "routes_recall",
    "routes_assistant",  # 2026-11-30: the habit-learning assistant (docs/AUTONOMOUS-ASSISTANT-PLAN.md)
    "routes_locked",     # 2026-12-06: locked place (encrypted files, password + manager device)
    "routes_splat",      # 2026-12-06: photos/video -> Gaussian splat on the gaming PC
    "routes_mail",       # 2026-12-07: email manager (mail_manager.py)
    "routes_capture",    # 2026-12-07: send-anything inbox (capture.py)
    "routes_orbit",      # 2026-12-07: release week strip, smart folders, device strip
    "routes_store",      # 2026-12-08: Extras store (themes, looks, shortcut packs)
    "routes_phone",      # 2026-12-13: phones as storage units + manga relay (phone_storage.py)
    "routes_addons",     # 2026-12-08: add-ons from the store (screens + their own programs)
    "routes_care",       # 2026-12-19: manga, server and container care, dead links
    "routes_making",     # 2026-12-19: 3D printer, models, game clips, seek pictures, word list, button layouts
    "routes_batch391",   # 2026-12-20: quotes, AniList, words in manga, calendar, KiCad, uptime, catalogue, versions, spare...
    "routes_recorders",  # 2026-12-21: audioDB recorder links, card, Today page, clips -> memos with summaries
    "routes_gamemode", "routes_pcsaves",   # 2026-12-16: stop heavy containers while a game runs on this PC (game_mode.py)
)


def load_routes() -> FastAPI:
    """Register every route on `app` (the server and the tests call this once)."""
    import importlib

    import server_care
    for name in server_care.routes(ROUTE_MODULES):
        with server_care.step(name):
            importlib.import_module(name)
    return app
