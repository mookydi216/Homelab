"""App catalogue (2026-12-20, owner's pick 27): a short list of server apps that can be installed with one tap. Space, memory and the port are
checked first. Each gets its own folder in ~/services, listens on this computer only (the Homelab app opens it through its own encrypted
connection), has a memory limit, and can be removed with or without its data."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import jsonfile
from server_config import CONFIG_PATH

ROOT = Path.home() / "services"
STATE = CONFIG_PATH.parent / "app-catalogue.json"
SPARE_MB, SPARE_GB = 700, 8                 # left over after installing
# id: name, what it does, image, port inside, memory MB, disk GB, folders inside, settings
APPS: dict[str, dict[str, Any]] = {
    "mealie": {"name": "Mealie", "what": "Recipes from a link, meal plan and shopping list", "image": "ghcr.io/mealie-recipes/mealie:latest", "port": 9000, "mb": 500, "gb": 1.2, "dirs": ["/app/data"], "env": {"ALLOW_SIGNUP": "false"},
               "first": "Sign in with changeme@example.com / MyPassword and change both."},
    "actual": {"name": "Actual Budget", "what": "Your money by category, on this computer only", "image": "actualbudget/actual-server:latest", "port": 5006, "mb": 300, "gb": 0.5, "dirs": ["/data"], "first": "Choose a password when it opens."},
    "freshrss": {"name": "FreshRSS", "what": "News and blogs in one list, without ads", "image": "freshrss/freshrss:latest", "port": 80, "mb": 250, "gb": 0.5, "dirs": ["/var/www/FreshRSS/data"], "env": {"CRON_MIN": "13,43"}, "first": "Follow the setup page; choose SQLite."},
    "changedetection": {"name": "Changedetection", "what": "Watches web pages and tells what changed", "image": "ghcr.io/dgtlmoon/changedetection.io:latest", "port": 5000, "mb": 350, "gb": 0.8, "dirs": ["/datastore"], "first": "Set a password under Settings."},
    "wallos": {"name": "Wallos", "what": "Subscriptions: what you pay and when", "image": "bellamy/wallos:latest", "port": 80, "mb": 150, "gb": 0.4, "dirs": ["/var/www/html/db", "/var/www/html/images/uploads/logos"], "first": "Make your account when it opens."},
    "grocy": {"name": "Grocy", "what": "What is in the fridge and cupboards, with dates", "image": "lscr.io/linuxserver/grocy:latest", "port": 80, "mb": 250, "gb": 0.5, "dirs": ["/config"], "env": {"PUID": "{uid}", "PGID": "{gid}"}, "first": "Sign in with admin / admin and change it."},
    "linkding": {"name": "Linkding", "what": "Bookmarks with tags and search", "image": "sissbruecker/linkding:latest", "port": 9090, "mb": 300, "gb": 0.5, "dirs": ["/etc/linkding/data"], "env": {"LD_SUPERUSER_NAME": "homelab", "LD_SUPERUSER_PASSWORD": "{password}"}, "first": "Sign in as homelab; the password is shown on this page once it is installed."},
    "excalidraw": {"name": "Excalidraw", "what": "A whiteboard for quick sketches", "image": "excalidraw/excalidraw:latest", "port": 80, "mb": 100, "gb": 0.2, "dirs": [], "first": "Drawings stay in the browser; save them as a file."},
    "ittools": {"name": "IT-Tools", "what": "Small tools: converters, codes, colours, dates", "image": "ghcr.io/corentinth/it-tools:latest", "port": 80, "mb": 100, "gb": 0.2, "dirs": [], "first": ""},
    "cyberchef": {"name": "CyberChef", "what": "Take data apart: decode, hash, convert", "image": "ghcr.io/gchq/cyberchef:latest", "port": 80, "mb": 100, "gb": 0.2, "dirs": [], "first": ""},
    "kavita": {"name": "Kavita", "what": "A second reader for your books and manga, in any browser", "image": "jvmilazz0/kavita:latest", "port": 5000, "mb": 600, "gb": 1.0, "dirs": ["/kavita/config"], "books": True, "first": "Make the admin account, then add the library /books."},
    "n8n": {"name": "n8n", "what": "Connect services with blocks: when this happens, do that", "image": "docker.n8n.io/n8nio/n8n:latest", "port": 5678, "mb": 500, "gb": 1.5, "dirs": ["/home/node/.n8n"], "env": {"N8N_SECURE_COOKIE": "false"}, "owner": 1000, "first": "Make the owner account when it opens."},
}
_lock = threading.Lock()
_busy: dict[str, str] = {}


def _docker(*a: str, timeout: float = 60) -> str:
    p = subprocess.run(["docker", *a], capture_output=True, text=True, timeout=timeout, check=False)
    if p.returncode:
        raise ValueError((p.stderr or p.stdout).strip()[-300:] or "Docker did not do it")
    return p.stdout


def _st() -> dict[str, Any]:
    return {"ports": {}, "said": {}, "secret": {}, **(jsonfile.load(STATE, {}) or {})}


def _put(fn: Any) -> None:  # noqa: ANN401
    with _lock:
        d = _st()
        fn(d)
        jsonfile.save(STATE, d)


def _free_port(taken: set[int]) -> int:
    for p in range(18800, 18900):
        if p in taken:
            continue
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise ValueError("no free port was found")


def folder(aid: str) -> Path:
    return ROOT / f"app-{aid}"


def room(a: dict[str, Any], mem_mb: int | None = None, disk_gb: float | None = None) -> str:
    """"" = it fits, else why not."""
    if mem_mb is None:
        mem_mb = int(re.search(r"MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text()).group(1)) // 1024      # type: ignore[union-attr]
    if disk_gb is None:
        disk_gb = shutil.disk_usage(Path.home()).free / 1e9
    if mem_mb < a["mb"] + SPARE_MB:
        return f"Not enough memory: it needs about {a['mb']} MB and {max(0, mem_mb - SPARE_MB)} MB can be used now."
    if disk_gb < a["gb"] + SPARE_GB:
        return f"Not enough space: it needs about {a['gb']} GB and {max(0, disk_gb - SPARE_GB):.0f} GB can be used now."
    return ""


def compose(aid: str, port: int, password: str = "") -> str:
    a = APPS[aid]
    fill = {"{uid}": str(os.getuid()), "{gid}": str(os.getgid()), "{password}": password}
    vols = [f"./data{i or ''}:{d}" for i, d in enumerate(a["dirs"])] + ([f"{Path.home()}/Books:/books:ro"] if a.get("books") else [])
    env = {"TZ": "Europe/Lisbon", **{k: fill.get(v, v) for k, v in a.get("env", {}).items()}}
    out = [f"# {a['name']}: installed from the Homelab app catalogue", "services:", f"  {aid}:", f"    image: {a['image']}", f"    container_name: app-{aid}", "    restart: unless-stopped",
           f"    mem_limit: {a['mb'] * 2}m", "    security_opt: [\"no-new-privileges:true\"]" if not a.get("env", {}).get("PUID") else "", "    ports:", f"      - \"127.0.0.1:{port}:{a['port']}\"", "    environment:", *[f"      {k}: {json.dumps(v)}" for k, v in env.items()]]
    if vols:
        out += ["    volumes:", *[f"      - {json.dumps(v)}" for v in vols]]
    return "\n".join(x for x in out if x) + "\n"


def install(aid: str, wait: bool = False) -> dict[str, Any]:
    if aid not in APPS:
        raise KeyError(aid)
    if aid in _busy:
        return {"message": "It is already being installed."}
    if (folder(aid) / "docker-compose.yml").is_file() and aid in running():
        return {"message": "It is already installed."}
    why = room(APPS[aid])
    if why:
        raise ValueError(why)
    _busy[aid] = "installing"

    def go() -> None:
        d = folder(aid)
        try:
            st = _st()
            port = st["ports"].get(aid) or _free_port(set(st["ports"].values()))
            pw = st["secret"].get(aid) or (secrets.token_urlsafe(12) if "{password}" in APPS[aid].get("env", {}).values() else "")
            d.mkdir(parents=True, exist_ok=True)
            for i, _ in enumerate(APPS[aid]["dirs"]):
                (d / f"data{i or ''}").mkdir(exist_ok=True)
            f = d / "docker-compose.yml"
            f.write_text(compose(aid, port, pw))
            os.chmod(f, 0o600)
            _put(lambda s: (s["ports"].update({aid: port}), s["secret"].update({aid: pw}) if pw else None, s["said"].pop(aid, None)))
            _docker("compose", "-f", str(f), "pull", "-q", timeout=1800)
            _docker("compose", "-f", str(f), "up", "-d", timeout=300)
            for _ in range(45):
                if answers(port):
                    break
                time.sleep(2)
            else:
                raise ValueError("it started but does not answer yet; open it again in a few minutes")
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            _put(lambda s, e=e: s["said"].update({aid: str(e)[:300]}))
        finally:
            _busy.pop(aid, None)
    t = threading.Thread(target=go, name=f"catalogue-{aid}", daemon=True)
    t.start()
    if wait:
        t.join()
    return {"message": f"Installing {APPS[aid]['name']}. This takes a few minutes; pull down to refresh."}


def answers(port: int) -> bool:
    import urllib.error
    import urllib.request
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3).close()  # noqa: S310 - this computer
        return True
    except urllib.error.HTTPError:
        return True
    except OSError:
        return False


def running() -> dict[str, str]:
    out = {}
    for ln in _docker("ps", "-a", "--filter", "name=^app-", "--format", "{{.Names}}\t{{.State}}").splitlines():
        n, _, s = ln.partition("\t")
        out[n.removeprefix("app-")] = s
    return out


def switch(aid: str, what: str) -> dict[str, Any]:
    """start | stop | remove (its data stays) | erase (its data too)."""
    if aid not in APPS:
        raise KeyError(aid)
    f = folder(aid) / "docker-compose.yml"
    if aid in _busy:
        raise ValueError("Wait until it is installed.")
    if not f.is_file():
        raise ValueError("It is not installed.")
    if what in ("start", "stop"):
        _docker("compose", "-f", str(f), what, timeout=120)
        return {"message": "Started." if what == "start" else "Stopped."}
    if what not in ("remove", "erase"):
        raise ValueError("unknown change")
    _docker("compose", "-f", str(f), "down", timeout=180)
    f.unlink()
    if what == "erase":
        try:
            shutil.rmtree(folder(aid))
        except OSError:                                    # files made by the app's own user
            _docker("run", "--rm", "--network", "none", "-v", f"{folder(aid)}:/d", "--entrypoint", "sh", APPS[aid]["image"], "-c", "rm -rf /d/* /d/.[!.]*", timeout=120)
            shutil.rmtree(folder(aid), ignore_errors=True)
            if folder(aid).exists():
                raise ValueError(f"The app is removed, but some of its files could not be deleted: {folder(aid)}") from None
        _put(lambda s: (s["secret"].pop(aid, None), s["ports"].pop(aid, None)))
    _put(lambda s: s["said"].pop(aid, None))
    return {"message": "Removed. Its data is still in " + str(folder(aid)).replace(str(Path.home()), "~") if what == "remove" else "Removed, with its data."}


def listing() -> dict[str, Any]:
    try:
        run, err = running(), ""
    except (ValueError, OSError, subprocess.SubprocessError) as e:
        run, err = {}, str(e)[:120]
    st = _st()
    here, more = [], []
    for k, a in APPS.items():
        base = {"id": k, "name": a["name"], "what": a["what"]}
        if k in run or k in _busy:
            pw = f" Password: {st['secret'][k]}" if st["secret"].get(k) else ""
            here.append({**base, "port": st["ports"].get(k, 0), "line": f"{_busy.get(k) or run.get(k, '')} · {a['what']}", "first": (a["first"] + pw).strip(), "said": st["said"].get(k, "")})
        else:
            more.append({**base, "line": f"{a['what']} · about {a['mb']} MB memory, {a['gb']} GB" + (f" · last try: {st['said'][k]}" if st["said"].get(k) else ""), "size": a["gb"]})
    mem = int(re.search(r"MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text()).group(1)) // 1024      # type: ignore[union-attr]
    return {"here": here, "more": more, "room": f"{mem / 1024:.1f} GB memory and {shutil.disk_usage(Path.home()).free / 1e9:.0f} GB space free", "error": err or "none"}
