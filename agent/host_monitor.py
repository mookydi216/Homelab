"""What the PC is doing: live stats, Docker, web apps, actions and jobs, power, game streaming, disk
health (SMART), drives and mirrors, backups, schedules, services, the network map and Steam.
Each part is a small class with one shared instance, refreshed by `server_app.monitor_forever`.
"""

from __future__ import annotations

import asyncio
import collections
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import psutil

from fastapi import HTTPException

import access as access_mod
import drives
import jsonfile
import sshkeys as sshkeys_mod
import storage as storage_mod

from server_config import ACCESS_PATH, CFG, CONFIG_PATH, HERE


DISK_ALERT = int(CFG.get("disk_alert_percent", 90))
TEMP_ALERT = int(CFG.get("temp_alert_c", 85))
CLAUDE_CWD = os.path.expanduser(str(CFG.get("claude_cwd", "~")))
IS_WIN = os.name == "nt"


LOG_ERR_RE = re.compile(
    r"\b(error|err|fail(?:ed|ure)?|fatal|critical|crit|panic|exception|traceback|warn(?:ing)?)\b", re.I)


def only_errors(text: str) -> str:
    """Keep just the lines that look like errors/warnings (for the log 'errors' filter)."""
    return "\n".join(ln for ln in text.splitlines() if LOG_ERR_RE.search(ln))


def clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + f" …[+{len(text) - limit}]"


async def run(*cmd: str, timeout: float = 20) -> tuple[int, str]:
    """Runs a command without a shell; returns (exit code, stdout+stderr)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    except FileNotFoundError:
        return 127, f"{cmd[0]}: not installed"
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        return 124, "timed out"
    return proc.returncode or 0, out.decode(errors="replace")


# --------------------------------------------------------------------------- change hub


class Hub:
    """Two counters: `all` moves on every stats sample, `sig` only on things worth an
    alert (state changes). The watch long-polls `all` while you look at a server and
    `sig` in the background, so an idle background connection stays almost silent."""

    def __init__(self) -> None:
        self.epoch = secrets.token_hex(4)
        self.all = 0
        self.sig = 0
        self.cond = asyncio.Condition()

    async def bump(self, significant: bool) -> None:
        async with self.cond:
            self.all += 1
            if significant:
                self.sig += 1
            self.cond.notify_all()

    async def wait(self, quiet: bool, since: int, timeout: float) -> None:
        async with self.cond:
            current = (lambda: self.sig) if quiet else (lambda: self.all)
            try:
                await asyncio.wait_for(self.cond.wait_for(lambda: current() > since), timeout)
            except TimeoutError:
                pass


hub = Hub()

# --------------------------------------------------------------------------- host


def network_identity() -> dict[str, str]:
    """IP, MAC and broadcast address of the interface used for the LAN (for Wake-on-LAN)."""
    ip = ""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # no packet is sent; just picks the outgoing interface
            ip = s.getsockname()[0]
    except OSError:
        pass
    for iface, addrs in psutil.net_if_addrs().items():
        v4 = next((a for a in addrs if a.family == socket.AF_INET and a.address == ip), None)
        if v4:
            mac = next((a.address for a in addrs if a.family == psutil.AF_LINK), "").replace("-", ":").lower()
            return {"if": iface, "ip": ip, "mac": mac, "bc": v4.broadcast or ""}
    return {"if": "", "ip": ip, "mac": "", "bc": ""}


class Stats:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self._net = psutil.net_io_counters()
        self._net_t = time.time()
        psutil.cpu_percent(None)
        self.gpu: dict[str, Any] | None = None
        # Process CPU % needs two samples, so keep the Process objects between samples.
        self._procs: dict[int, psutil.Process] = {}
        self._top: list[dict[str, Any]] = []
        # One hour of samples (every 5 s) for the phone's charts.
        self.history: collections.deque[tuple[int, int, int, int, int, int]] = collections.deque(maxlen=720)

    async def sample(self) -> None:
        # in a thread: a busy disk or a few hundred processes would hold up every answer of the server
        data = await asyncio.to_thread(self._read)
        if self.gpu is not None or shutil.which("nvidia-smi"):
            code, out = await run("nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu",
                                  "--format=csv,noheader,nounits", timeout=5)
            if code == 0 and out.strip():
                try:
                    u, mu, mt, t = (int(x) for x in out.splitlines()[0].split(","))
                    self.gpu = data["gpu"] = {"u": u, "mu": mu, "mt": mt, "t": t}
                except ValueError:  # "[N/A]" for a value this card does not report
                    pass
        self.data = data

    def _read(self) -> dict[str, Any]:
        now = time.time()
        net = psutil.net_io_counters()
        dt = max(now - self._net_t, 0.001)
        rx = (net.bytes_recv - self._net.bytes_recv) / dt
        tx = (net.bytes_sent - self._net.bytes_sent) / dt
        self._net, self._net_t = net, now
        disks = drives.current()   # 2026-12-19: whatever machine this is (drives.py)
        temp = None
        try:
            readings = [t.current for ts in (psutil.sensors_temperatures() or {}).values() for t in ts if t.current]
            temp = round(max(readings)) if readings else None
        except (AttributeError, OSError):
            pass
        mem = psutil.virtual_memory()
        data = {
            "cpu": round(psutil.cpu_percent(None)),
            "load": [round(x, 2) for x in psutil.getloadavg()],
            "mem": round(mem.percent),
            "memt": mem.total,
            "disks": disks,
            "temp": temp,
            "up": int(now - psutil.boot_time()),
            "rx": int(rx),
            "tx": int(tx),
            "cores": psutil.cpu_count(),
        }
        self.history.append((int(now), data["cpu"], data["mem"], int(rx), int(tx), temp or 0))
        self._sample_processes()
        return data

    def _sample_processes(self) -> None:
        seen, rows = set(), []
        ncpu = psutil.cpu_count() or 1  # cpu_percent() can sum across cores; show % of the whole machine
        for p in psutil.process_iter(["pid", "name", "username"]):
            # "System Idle Process" (pid 0, Windows) is the inverse of CPU usage, not a real process.
            if p.pid == 0 or (p.info.get("name") or "").lower() == "system idle process":
                self._procs.pop(p.pid, None)
                continue
            proc = self._procs.setdefault(p.pid, p)
            seen.add(p.pid)
            try:
                rows.append({
                    "pid": p.pid, "n": p.info["name"] or "?", "u": p.info["username"] or "",
                    "c": round(proc.cpu_percent(None) / ncpu, 1), "m": round(proc.memory_percent(), 1),
                })
            except psutil.Error:
                continue
        self._procs = {pid: pr for pid, pr in self._procs.items() if pid in seen}
        rows.sort(key=lambda x: (x["c"], x["m"]), reverse=True)
        self._top = rows[:12]

    def top_processes(self, n: int = 8) -> list[dict[str, Any]]:
        return self._top[:n]


stats = Stats()

# --------------------------------------------------------------------------- docker


class Docker:
    def __init__(self) -> None:
        self.available = shutil.which("docker") is not None
        self.error = "" if self.available else "Docker is not installed"
        self.containers: dict[str, dict[str, Any]] = {}

    async def refresh(self) -> bool:
        """Returns True when a container changed state or health."""
        if not self.available:
            return False
        code, out = await run("docker", "ps", "-a", "--no-trunc", "--format", "{{json .}}")
        if code != 0:
            self.error = clip(out, 200)
            return False
        self.error = ""
        fresh: dict[str, dict[str, Any]] = {}
        for line in out.splitlines():
            try:
                c = json.loads(line)
            except json.JSONDecodeError:
                continue
            status = c.get("Status", "")
            health = "unhealthy" if "(unhealthy)" in status else "healthy" if "(healthy)" in status \
                else "starting" if "(health: starting)" in status else ""
            ports = sorted({int(m) for m in re.findall(r":(\d+)->\d+/tcp", c.get("Ports", ""))})
            fresh[c["Names"]] = {
                "n": c["Names"], "img": c.get("Image", ""), "st": c.get("State", ""), "s": status,
                "h": health, "ports": ports,
            }
        changed = {k: (v["st"], v["h"]) for k, v in fresh.items()} != \
                  {k: (v["st"], v["h"]) for k, v in self.containers.items()}
        self.containers = fresh
        return changed

    async def action(self, name: str, verb: str) -> str:
        if name not in self.containers:
            raise HTTPException(404, "no such container")
        code, out = await run("docker", verb, name, timeout=90)
        if code != 0:
            raise HTTPException(500, clip(out, 300))
        await self.refresh()
        await hub.bump(True)
        return out.strip()

    async def logs(self, name: str, lines: int, after: str = "", errors: bool = False) -> tuple[str, str]:
        """Container logs. With `after` (an RFC3339 timestamp cursor) only lines newer than it are
        returned, so the phone can follow a log live by polling. Returns (text, new cursor)."""
        if name not in self.containers:
            raise HTTPException(404, "no such container")
        if after:
            _, out = await run("docker", "logs", "-t", "--since", after, name, timeout=20)
        else:
            _, out = await run("docker", "logs", "-t", "--tail", str(lines), name, timeout=20)
        body, cursor = [], after
        for ln in out.splitlines():
            ts = ln.split(" ", 1)[0]
            if after and ts and ts <= after:
                continue  # docker's --since is inclusive: drop the boundary line we already have
            if ts:
                cursor = ts
            body.append(ln)
        text = "\n".join(body)
        return (only_errors(text) if errors else text), cursor

    async def stats(self, name: str) -> dict[str, Any]:
        code, out = await run("docker", "stats", "--no-stream", "--format", "{{json .}}", name, timeout=20)
        if code != 0 or not out.strip():
            return {}
        s = json.loads(out.splitlines()[0])
        return {"cpu": s.get("CPUPerc"), "mem": s.get("MemUsage"), "memp": s.get("MemPerc"),
                "net": s.get("NetIO"), "io": s.get("BlockIO"), "pids": s.get("PIDs")}


docker = Docker()

# --------------------------------------------------------------------------- web apps


class Apps:
    """Your web apps from config.toml plus anything Docker publishes on a TCP port."""

    def __init__(self) -> None:
        self.health: dict[str, dict[str, Any]] = {}

    def targets(self) -> list[dict[str, Any]]:
        ip = network_identity()["ip"] or "127.0.0.1"
        configured = [{"n": a["name"], "url": a["url"], "c": a.get("container", ""), "auto": 0}
                      for a in CFG.get("apps", [])]
        known_ports = {int(m) for a in configured for m in re.findall(r":(\d+)", a["url"])}
        auto = []
        if CFG.get("auto_apps", True):
            for c in docker.containers.values():
                for port in c["ports"]:
                    if port not in known_ports:
                        auto.append({"n": f"{c['n']}:{port}", "url": f"http://{ip}:{port}", "c": c["n"], "auto": 1})
        return configured + auto

    @staticmethod
    def check(url: str) -> dict[str, Any]:
        start = time.time()
        try:
            req = urllib.request.Request(url, method="GET", headers={"User-Agent": "homelab-watch"})
            with urllib.request.urlopen(req, timeout=4) as r:
                code = r.status
        except urllib.error.HTTPError as e:
            e.close()
            code = e.code  # 401/403 still means the app is up
        except Exception:  # noqa: BLE001 - not HTTP: fall back to "is the port open"
            m = re.match(r"\w+://([^/:]+):?(\d+)?", url)
            try:
                host, port = m.group(1), int(m.group(2) or (443 if url.startswith("https") else 80))
                with socket.create_connection((host, port), timeout=2):
                    return {"ok": 1, "code": 0, "ms": int((time.time() - start) * 1000)}
            except (OSError, AttributeError):
                return {"ok": 0, "code": 0, "ms": 0}
        return {"ok": 1 if code < 500 else 0, "code": code, "ms": int((time.time() - start) * 1000)}

    async def refresh(self) -> bool:
        targets = self.targets()
        results = await asyncio.gather(*(asyncio.to_thread(self.check, t["url"]) for t in targets))
        fresh = {t["n"]: {**t, **r} for t, r in zip(targets, results, strict=True)}
        changed = {k: v["ok"] for k, v in fresh.items()} != {k: v["ok"] for k, v in self.health.items()}
        self.health = fresh
        return changed


apps = Apps()

# --------------------------------------------------------------------------- actions & jobs


ACTIONS_PATH = HERE / "actions.json"


def _custom_actions() -> list[dict[str, Any]]:
    try:
        data = json.loads(ACTIONS_PATH.read_text(encoding="utf-8"))
        return [a for a in data if isinstance(a, dict) and a.get("id") and a.get("name") and a.get("run")]
    except (OSError, ValueError):
        return []


def all_actions() -> list[dict[str, Any]]:
    """Quick actions: the ones in config.toml (ids "0", "1", ... fixed - edit that file) and the ones added or
    changed from the phone (actions.json, ids "c<hex>")."""
    fixed = [{**a, "id": str(i), "fixed": True} for i, a in enumerate(CFG.get("actions", []))]
    return fixed + [{**a, "fixed": False} for a in _custom_actions()]


def find_action(action_id: str) -> dict[str, Any] | None:
    return next((a for a in all_actions() if a["id"] == str(action_id)), None)


def save_action(spec: dict[str, Any]) -> dict[str, Any]:
    """Add (no id) or change (id of a phone-made action) one quick action. Raises ValueError on bad input."""
    name, run_ = str(spec.get("name", "")).strip(), str(spec.get("run", "")).strip()
    if not 1 <= len(name) <= 40:
        raise ValueError("give it a name (up to 40 characters)")
    if not 1 <= len(run_) <= 4000:
        raise ValueError("type the command to run")
    cur = _custom_actions()
    aid = str(spec.get("id") or "")
    clean = {"id": aid or "c" + secrets.token_hex(4), "name": name, "run": run_, "confirm": bool(spec.get("confirm")),
             "background": bool(spec.get("background")), "cwd": str(spec.get("cwd", "") or "")[:300]}
    if aid:
        if not any(a["id"] == aid for a in cur):
            raise ValueError("that action is set in config.toml - change it there")
        cur = [clean if a["id"] == aid else a for a in cur]
    else:
        if len(cur) >= 60:
            raise ValueError("too many actions (60)")
        cur.append(clean)
    jsonfile.save(ACTIONS_PATH, cur)
    return clean


def delete_action(action_id: str) -> bool:
    cur = _custom_actions()
    keep = [a for a in cur if a["id"] != str(action_id)]
    if len(keep) == len(cur):
        return False
    jsonfile.save(ACTIONS_PATH, keep)
    return True


def action_list() -> list[dict[str, Any]]:
    return [{"id": a["id"], "n": a["name"], "confirm": 1 if a.get("confirm") else 0, "bg": 1 if a.get("background") else 0}
            for a in all_actions()]


def shell(command: str) -> list[str]:
    """bash on Linux, PowerShell on Windows."""
    return ["powershell", "-NoProfile", "-Command", command] if IS_WIN else ["bash", "-lc", command]


class Jobs:
    """Action jobs. Review DL-03: kept on disk (last 30), so after an agent restart an old job id answers with
    its saved output and a clear "lost" end instead of a 404 that phones polled forever."""

    def __init__(self, path: Path | None = None) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}
        self.path = path
        self._saved_at = 0.0
        if path is not None:
            try:
                raw = json.loads(path.read_text())
            except (OSError, ValueError):
                raw = {}
            for jid, j in (raw.items() if isinstance(raw, dict) else []):
                if not isinstance(j, dict):
                    continue
                out = collections.deque((str(x) for x in j.get("out") or []), maxlen=60)
                if not j.get("done"):
                    out.append("The agent restarted while this was running; check the result and run it again if needed.")
                    j.update(done=1, code=-1, lost=1)
                self.jobs[str(jid)] = {**j, "out": out}

    def save(self, force: bool = False) -> None:
        if self.path is None or (not force and time.time() - self._saved_at < 2):
            return
        self._saved_at = time.time()
        data = {k: {**{a: b for a, b in v.items() if a != "out"}, "out": list(v["out"])} for k, v in self.jobs.items()}
        try:
            jsonfile.save(self.path, data, indent=None)
        except OSError:
            pass

    async def start(self, action_id: str) -> str:
        spec = find_action(action_id)
        if spec is None:
            raise HTTPException(404, "no such action")
        job_id = secrets.token_hex(4)
        job = {"id": job_id, "n": spec["name"], "t": int(time.time()), "done": 0, "code": None,
               "out": collections.deque(maxlen=60)}
        self.jobs[job_id] = job
        if len(self.jobs) > 30:
            for old in sorted(self.jobs.values(), key=lambda j: j["t"])[:-30]:
                self.jobs.pop(old["id"], None)
        self.save(force=True)
        asyncio.create_task(self._follow(job, spec))
        return job_id

    async def _follow(self, job: dict[str, Any], spec: dict[str, Any]) -> None:
        try:
            await self._run(job, spec)
        except Exception as e:  # noqa: BLE001 - e.g. its folder is gone; without an end the phone would ask forever
            job["out"].append(clip(f"Could not run it: {e}", 200))
            job.update(done=1, code=-1)
        self.save(force=True)
        await hub.bump(True)

    async def _run(self, job: dict[str, Any], spec: dict[str, Any]) -> None:
        cwd = os.path.expanduser(spec.get("cwd") or "~")  # the phone saves "" for "no folder given"
        if spec.get("background"):
            # Programs: start detached and report right away; they keep running.
            detach = {"creationflags": 0x00000008 | 0x00000200} if IS_WIN else {"start_new_session": True}
            # The child keeps its own copy of the descriptor; close ours (review DL-03: it leaked one per start).
            with open(HERE / f"job-{job['id']}.log", "wb") as log:
                await asyncio.create_subprocess_exec(*shell(spec["run"]), cwd=cwd, stdout=log, stderr=log, **detach)
            job.update(done=1, code=0)
            job["out"].append("Started in the background.")
        else:
            proc = await asyncio.create_subprocess_exec(
                *shell(spec["run"]), cwd=cwd, limit=1 << 20,  # a program may print a very long line
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            assert proc.stdout
            async for raw in proc.stdout:
                job["out"].append(clip(raw.decode(errors="replace").rstrip(), 200))
                self.save()
            job.update(done=1, code=await proc.wait())

    def view(self, job: dict[str, Any], lines: int = 25) -> dict[str, Any]:
        return {**{k: v for k, v in job.items() if k != "out"}, "out": list(job["out"])[-lines:]}


jobs = Jobs(HERE / "action-jobs.json")


async def power(verb: str) -> None:
    if IS_WIN:
        cmd = {
            "sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
            "restart": ["shutdown", "/r", "/t", "3"],
            "shutdown": ["shutdown", "/s", "/t", "3"],
        }[verb]
    else:
        cmd = ["systemctl", {"sleep": "suspend", "restart": "reboot", "shutdown": "poweroff"}[verb]]
        if os.geteuid() != 0:
            cmd = ["sudo", "-n", *cmd]  # install.sh adds a sudoers rule for exactly these
    await asyncio.sleep(1.5)  # let the reply reach the watch first
    await run(*cmd, timeout=30)


# --------------------------------------------------------------------------- game streaming (Sunshine)
# Bitrate/latency/drop counters are not in serverinfo; stream_stats.py parses them from the log if present.


class Sunshine:
    """Sunshine (the Moonlight host): is it installed, running, ready, streaming?"""

    SERVICE = "SunshineService"

    def __init__(self) -> None:
        setting = CFG.get("sunshine", "auto")
        self.enabled = setting is True or (setting == "auto" and self._installed())
        self.status: dict[str, Any] = {}

    @staticmethod
    def _installed() -> bool:
        if IS_WIN:
            return Path(r"C:\Program Files\Sunshine\sunshine.exe").exists()
        return shutil.which("sunshine") is not None

    def _service_state(self) -> str:
        if IS_WIN:
            try:
                return psutil.win_service_get(self.SERVICE).status()  # running / stopped / start_pending...
            except Exception:  # noqa: BLE001
                return "missing"
        return "running" if any(p.info["name"] == "sunshine" for p in psutil.process_iter(["name"])) else "stopped"

    @staticmethod
    def _serverinfo() -> tuple[str, str]:
        """Asks Sunshine the way Moonlight does: free (ready), busy (streaming) or down."""
        try:
            with urllib.request.urlopen("http://127.0.0.1:47989/serverinfo", timeout=3) as r:
                xml = r.read().decode(errors="replace")
        except Exception:  # noqa: BLE001
            return "down", ""
        state = (re.search(r"<state>([^<]*)</state>", xml) or [None, ""])[1]
        game = (re.search(r"<currentgame>([^<]*)</currentgame>", xml) or [None, "0"])[1]
        if "BUSY" in state or (game and game != "0"):
            return "streaming", game
        return ("ready" if "FREE" in state else "down"), ""

    async def refresh(self) -> bool:
        if not self.enabled:
            return False
        svc = await asyncio.to_thread(self._service_state)
        state, game = await asyncio.to_thread(self._serverinfo)
        fresh = {"on": 1, "svc": svc, "st": state, "game": game, "host": socket.gethostname()}
        changed = (fresh["svc"], fresh["st"]) != (self.status.get("svc"), self.status.get("st"))
        self.status = fresh
        return changed

    async def control(self, verb: str) -> str:
        if not self.enabled:
            raise HTTPException(404, "Sunshine isn't installed on this PC")
        if IS_WIN:
            if verb in ("stop", "restart"):
                await run("sc.exe", "stop", self.SERVICE, timeout=30)
                await asyncio.sleep(2)
            if verb in ("start", "restart"):
                code, out = await run("sc.exe", "start", self.SERVICE, timeout=30)
                if code not in (0, 1056):  # 1056 = already running
                    raise HTTPException(500, clip(out, 300))
        else:
            await run("systemctl", "--user", verb, "sunshine", timeout=30)
        await asyncio.sleep(2)
        await self.refresh()
        await hub.bump(True)
        return self.status.get("st", "")


sunshine = Sunshine()


# --------------------------------------------------------------------------- disk health (SMART)


def sudo_prefix() -> list[str]:
    return [] if IS_WIN or os.geteuid() == 0 else ["sudo", "-n"]


def smartctl_path() -> str | None:
    """smartctl on PATH, or the default smartmontools location on Windows (it isn't on PATH there)."""
    found = shutil.which("smartctl")
    if found:
        return found
    if not IS_WIN:
        # The systemd unit's PATH has no sbin folders, where Linux packages put smartctl.
        for c in ("/usr/sbin/smartctl", "/sbin/smartctl", "/usr/local/sbin/smartctl"):
            if Path(c).exists():
                return c
    if IS_WIN:
        for c in (r"C:\Program Files\smartmontools\bin\smartctl.exe",
                  r"C:\Program Files (x86)\smartmontools\bin\smartctl.exe"):
            if Path(c).exists():
                return c
    return None


class Disks:
    """SMART health per drive (smartctl), checked every 30 minutes."""

    def __init__(self) -> None:
        self.bin = smartctl_path()
        self.available = self.bin is not None
        self.drives: list[dict[str, Any]] = []
        self._last = 0.0

    async def refresh(self) -> bool:
        if not self.available or self.bin is None or time.time() - self._last < 1800:
            return False
        self._last = time.time()
        _, out = await run(*sudo_prefix(), self.bin, "--scan-open", "-j", timeout=30)
        try:
            devices = [d["name"] for d in json.loads(out).get("devices", [])]
        except (ValueError, KeyError):
            return False
        fresh = []
        for dev in devices:
            _, out = await run(*sudo_prefix(), self.bin, "-j", "-a", dev, timeout=60)
            try:
                j = json.loads(out)
            except ValueError:
                continue
            attrs = {a.get("id"): a for a in j.get("ata_smart_attributes", {}).get("table", [])}
            nvme = j.get("nvme_smart_health_information_log", {})
            fresh.append({
                "dev": dev,
                "m": j.get("model_name") or j.get("model_family") or dev,
                "ok": 0 if j.get("smart_status", {}).get("passed") is False else 1,
                "t": j.get("temperature", {}).get("current"),
                "h": j.get("power_on_time", {}).get("hours"),
                "wear": nvme.get("percentage_used"),
                "rs": (attrs.get(5) or {}).get("raw", {}).get("value"),
                # raw values for the trend forecast (smart_forecast.py)
                "attrs": {**{i: (attrs.get(i) or {}).get("raw", {}).get("value") for i in (5, 10, 187, 188, 196, 197, 198, 199)},
                          **{k: nvme.get(k) for k in ("media_errors", "percentage_used", "available_spare", "unsafe_shutdowns")},
                          **({"temperature": j.get("temperature", {}).get("current")} if nvme else {"194": j.get("temperature", {}).get("current")})},
            })
        changed = [(d["dev"], d["ok"]) for d in fresh] != [(d["dev"], d["ok"]) for d in self.drives]
        self.drives = fresh
        return changed


disks = Disks()

# Storage resilience (Pillar 5): freeze writes + warn when a drive fails; optional two-drive mirror.
# Inert unless configured. Settings come from config.toml defaults, overridable AT RUNTIME from the app
# (stored in storage.json), so the double-drive mirror can be set up through the Manager UI with no restart.
STORAGE_PATH = Path(os.environ.get("HOMELAB_STORAGE", CONFIG_PATH.parent / "storage.json"))


def _load_storage_state() -> dict[str, Any]:
    st: dict[str, Any] = {
        "mirror": [{"src": m.get("src", ""), "dst": m.get("dst", "")} for m in CFG.get("mirror", [])],
        "drive_groups": [list(g) for g in CFG.get("drive_groups", [])],
        "reallocated_limit": int(CFG.get("reallocated_limit", 1)),
        "wear_limit": int(CFG.get("wear_limit", 90)),
        "drive_temp_limit": int(CFG.get("drive_temp_limit", 60)),
    }
    try:
        if STORAGE_PATH.exists():
            st.update(json.loads(STORAGE_PATH.read_text()))
    except Exception:  # noqa: BLE001
        pass
    return st


def rebuild_storage() -> dict[str, Any]:
    """(Re)build the drive guard + mirror from config.toml merged with storage.json. No restart needed."""
    global drive_guard, mirror
    st = _load_storage_state()
    drive_guard = storage_mod.DriveGuard(
        reallocated_limit=int(st.get("reallocated_limit", 1)),
        wear_limit=int(st.get("wear_limit", 90)),
        temp_limit=int(st.get("drive_temp_limit", 60)),
        groups=[list(g) for g in st.get("drive_groups", [])],
    )
    mirror = storage_mod.Mirror([(m["src"], m["dst"]) for m in st.get("mirror", [])
                                 if m.get("src") and m.get("dst")])
    return st


drive_guard: storage_mod.DriveGuard = None  # type: ignore[assignment]
mirror: storage_mod.Mirror = None  # type: ignore[assignment]
rebuild_storage()

# Multiple SSH access (set from the app): a named registry of authorized public keys rendered into the
# OpenSSH authorized_keys file(s). Several people/devices can SSH in, each with their own key. The SSH
# server itself is enabled once as a system step (CLI `agent.py ssh enable` / the Manager "Enable SSH").
SSH_KEYS_PATH = Path(os.environ.get("HOMELAB_SSH_KEYS", CONFIG_PATH.parent / "ssh_keys.json"))
_ssh_auth_paths: list[Any] = []
if os.name == "nt":
    _pd = os.environ.get("ProgramData", r"C:\ProgramData")
    _ssh_auth_paths = [Path(_pd) / "ssh" / "administrators_authorized_keys",
                       Path.home() / ".ssh" / "authorized_keys"]
else:
    _ssh_auth_paths = [Path.home() / ".ssh" / "authorized_keys"]
ssh_keys = sshkeys_mod.SshKeys(SSH_KEYS_PATH, _ssh_auth_paths)

# --------------------------------------------------------------------------- backups


def backup_status() -> list[dict[str, Any]]:
    """[[backups]] in config.toml: alert when the newest file in `path` is older than max_age_hours."""
    out = []
    for b in CFG.get("backups", []):
        path = Path(os.path.expanduser(b["path"]))
        try:
            candidates = [path] + (list(path.iterdir()) if path.is_dir() else [])
            newest = max(p.stat().st_mtime for p in candidates if p.exists())
            age = (time.time() - newest) / 3600
        except (OSError, ValueError):
            age = None
        limit = float(b.get("max_age_hours", 26))
        out.append({"n": b["name"], "age": round(age, 1) if age is not None else None,
                    "max": limit, "ok": 1 if age is not None and age <= limit else 0})
    return out


# --------------------------------------------------------------------------- schedules

SCHEDULES_PATH = HERE / "schedules.json"


class Scheduler:
    """Timed actions set from the phone: run an action, power, or restart a container at HH:MM on
    chosen weekdays, optionally only if the machine is idle (low CPU and not streaming)."""

    def __init__(self) -> None:
        try:
            self.items: list[dict[str, Any]] = json.loads(SCHEDULES_PATH.read_text())
        except (OSError, ValueError):
            self.items = []
        self._minute = ""

    def save(self) -> None:
        jsonfile.save(SCHEDULES_PATH, self.items)

    def upsert(self, item: dict[str, Any]) -> dict[str, Any]:
        what = str(item.get("what", ""))
        if not re.fullmatch(
            r"action:(\d+|c[0-9a-f]+)|power:(sleep|restart|shutdown)|docker:[\w.-]+:(start|stop|restart)"
            r"|service:[\w.@-]+:(start|stop|restart)", what):
            raise HTTPException(400, "unknown thing to run")
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(item.get("at", ""))):
            raise HTTPException(400, "time must be HH:MM")
        clean = {
            "id": str(item.get("id") or secrets.token_hex(3)), "what": what, "at": item["at"],
            "days": sorted({int(d) for d in item.get("days", range(7)) if 0 <= int(d) <= 6}),
            "idle": 1 if item.get("idle") else 0, "on": 0 if item.get("on") == 0 else 1,
            "label": clip(str(item.get("label", what)), 60), "last": "",
        }
        self.items = [i for i in self.items if i["id"] != clean["id"]] + [clean]
        self.save()
        return clean

    def remove(self, sid: str) -> None:
        self.items = [i for i in self.items if i["id"] != sid]
        self.save()

    async def tick(self) -> None:
        now = time.localtime()
        minute = time.strftime("%Y-%m-%d %H:%M", now)
        if minute == self._minute:
            return
        self._minute = minute
        ran = False
        for item in self.items:
            if not item["on"] or now.tm_wday not in item["days"] or time.strftime("%H:%M", now) != item["at"]:
                continue
            ran = True
            busy = stats.data.get("cpu", 0) > 15 or sunshine.status.get("st") == "streaming"
            if item["idle"] and busy:
                item["last"] = f"{minute} skipped (busy)"
                continue
            item["last"] = minute
            kind, _, rest = item["what"].partition(":")
            try:
                if kind == "action":
                    await jobs.start(rest)
                elif kind == "power":
                    asyncio.create_task(power(rest))
                elif kind == "docker":
                    name, _, verb = rest.rpartition(":")
                    await docker.action(name, verb)
                elif kind == "service":
                    unit, _, verb = rest.rpartition(":")
                    await services.action(unit, verb)
            except Exception as e:  # noqa: BLE001
                item["last"] = f"{minute} failed: {clip(str(e), 80)}"
        if ran:
            self.save()


scheduler = Scheduler()

# --------------------------------------------------------------------------- systemd services


class Services:
    """The services you list in config.toml (services = ["nginx", ...]) plus any that failed."""

    def __init__(self) -> None:
        self.wanted = {s if s.endswith(".service") else s + ".service" for s in CFG.get("services", [])}
        self.available = not IS_WIN and shutil.which("systemctl") is not None
        self.units: list[dict[str, str]] = []

    async def refresh(self) -> bool:
        if not self.available:
            return False
        code, out = await run("systemctl", "list-units", "--type=service", "--all", "--no-legend", "--plain", "--no-pager")
        if code != 0:
            return False
        fresh = []
        for line in out.splitlines():
            parts = line.split(None, 4)
            if len(parts) < 4:
                continue
            unit, _load, active, sub = parts[:4]
            if unit in self.wanted or active == "failed":
                fresh.append({"u": unit, "a": active, "s": sub, "d": parts[4] if len(parts) > 4 else "", "mine": 1 if unit in self.wanted else 0})
        changed = {(u["u"], u["a"]) for u in fresh} != {(u["u"], u["a"]) for u in self.units}
        self.units = sorted(fresh, key=lambda u: (u["a"] != "failed", u["u"]))
        return changed

    async def action(self, unit: str, verb: str) -> None:
        unit = unit if unit.endswith(".service") else unit + ".service"
        if unit not in self.wanted:
            raise HTTPException(403, "add it to services = [...] in config.toml first")
        code, out = await run(*sudo_prefix(), "systemctl", verb, unit, timeout=60)
        if code != 0:
            raise HTTPException(500, clip(out, 300))
        await self.refresh()
        await hub.bump(True)

    async def logs(self, unit: str, lines: int, after: str = "", errors: bool = False) -> tuple[str, str]:
        """Journal for a unit. With `after` (a journald cursor) only entries written since it are
        returned, so the phone can follow the log live by polling. Returns (text, new cursor)."""
        unit = unit if unit.endswith(".service") else unit + ".service"
        if unit not in self.wanted and not any(u["u"] == unit for u in self.units):
            raise HTTPException(403)
        base = ["journalctl", "-u", unit, "--no-pager", "-o", "short-iso", "--show-cursor"]
        if after:
            cmd = base + ["--after-cursor", after, "--lines", "500"]
        else:
            cmd = base + ["-n", str(lines)]
        _, out = await run(*cmd, timeout=20)
        body, cursor = [], after
        for ln in out.splitlines():
            if ln.startswith("-- cursor:"):
                cursor = ln.split(":", 1)[1].strip()
            else:
                body.append(ln)
        text = "\n".join(body)
        return (only_errors(text) if errors else text), cursor


services = Services()

# --------------------------------------------------------------------------- network map

NETWORK_PATH = HERE / "network.json"


def _wan_probe() -> int | None:
    """Milliseconds to reach the internet (first of several public addresses that answers), or None."""
    for host in ("1.1.1.1", "8.8.8.8", "9.9.9.9", "1.0.0.1"):
        start = time.time()
        try:
            socket.create_connection((host, 443), timeout=5).close()
            return int((time.time() - start) * 1000)
        except OSError:
            continue
    return None


class Network:
    """Devices on the LAN (with a new-device alert), internet check and an on-demand speed test."""

    def __init__(self) -> None:
        try:
            saved = json.loads(NETWORK_PATH.read_text())
        except (OSError, ValueError):
            saved = {}
        self.known: dict[str, dict[str, Any]] = saved.get("known", {})
        self.devices: list[dict[str, Any]] = []
        self.new: list[dict[str, Any]] = []
        self.wan: dict[str, Any] = {}
        self.speed: dict[str, Any] = saved.get("speed", {})
        self._last = 0.0
        self._wan_fails = 0

    def save(self) -> None:
        jsonfile.save(NETWORK_PATH, {"known": self.known, "speed": self.speed}, indent=None)

    async def _poke(self, ip: str) -> None:
        try:  # any answer (even "refused") puts the device in the ARP table
            _, w = await asyncio.wait_for(asyncio.open_connection(ip, 9), 0.5)
            w.close()
        except Exception:  # noqa: BLE001
            pass

    async def refresh(self) -> bool:
        if time.time() - self._last < 600:
            return False
        self._last = time.time()
        me = network_identity()
        base = ".".join(me["ip"].split(".")[:3]) if me["ip"] else ""
        if not base:
            return False
        gate = asyncio.Semaphore(64)

        async def poke(i: int) -> None:
            async with gate:
                await self._poke(f"{base}.{i}")

        await asyncio.gather(*(poke(i) for i in range(1, 255)))
        if IS_WIN:
            _, out = await run("arp", "-a", timeout=15)
            pairs = re.findall(r"(\d+\.\d+\.\d+\.\d+)\s+([0-9a-f]{2}(?:-[0-9a-f]{2}){5})\s+dynamic", out, re.I)
        else:
            _, out = await run("ip", "neigh", "show", timeout=15)
            pairs = re.findall(r"(\d+\.\d+\.\d+\.\d+) .*?lladdr ([0-9a-f:]{17}) (?:REACHABLE|STALE|DELAY|PROBE)", out, re.I)
        seen = {}
        for ip, mac in pairs:
            if ip.startswith(base + "."):
                seen[mac.replace("-", ":").lower()] = ip
        seen[me["mac"]] = me["ip"]
        first_run = not self.known

        async def name_of(ip: str) -> str:
            try:
                return (await asyncio.wait_for(asyncio.to_thread(socket.gethostbyaddr, ip), 2))[0]
            except Exception:  # noqa: BLE001
                return ""

        # side by side: one after the other, each nameless device held up the whole monitor for 2 s
        nameless = [mac for mac in seen if not self.known.get(mac, {}).get("n")]
        found = dict(zip(nameless, await asyncio.gather(*(name_of(seen[mac]) for mac in nameless)), strict=True))
        devices, new = [], []
        for mac, ip in seen.items():
            name = found.get(mac) or self.known.get(mac, {}).get("n") or ""
            entry = self.known.setdefault(mac, {"n": name, "first": int(time.time())})
            entry.update(n=name or entry.get("n", ""), last=int(time.time()), ip=ip)
            if not first_run and entry["first"] > time.time() - 700:
                new.append({"mac": mac, "ip": ip, "n": name})
            devices.append({"mac": mac, "ip": ip, "n": name or entry.get("n", ""), "me": 1 if mac == me["mac"] else 0})
        self.devices = sorted(devices, key=lambda d: tuple(int(x) for x in d["ip"].split(".")))
        changed = [d["mac"] for d in new] != [d["mac"] for d in self.new]
        self.new = new
        # Internet: time to open a connection to a public resolver. 2026-11-23 (owner: "says internet down when
        # there is internet"): one attempt inside the busy event loop gave false alarms. Now several targets,
        # each tried off the loop in a thread, and "down" only after two checks in a row fail.
        ms = await asyncio.to_thread(_wan_probe)
        if ms is not None:
            self._wan_fails = 0
            self.wan = {"ok": True, "ms": ms}   # a real boolean: the phone reads it with optBoolean
        else:
            self._wan_fails = self._wan_fails + 1
            if self._wan_fails >= 2:
                self.wan = {"ok": False, "ms": 0}
        self.save()
        return changed

    # Cloudflare's speed endpoint answers 403 to Python's default user agent, so ask like a browser; if a server is
    # down or refuses, try the next one. (url, bytes the test is expected to move)
    SPEED_SOURCES = (("https://speed.cloudflare.com/__down?bytes=25000000", 25_000_000),
                     ("https://proof.ovh.net/files/10Mb.dat", 1_250_000),
                     ("https://speed.hetzner.de/100MB.bin", 100_000_000))

    def speedtest(self) -> dict[str, Any]:
        errors: list[str] = []
        for url, _size in self.SPEED_SOURCES:
            start = time.time()
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Homelab speed test)", "Accept": "*/*"})
                got = 0
                with urllib.request.urlopen(req, timeout=60) as r:
                    while chunk := r.read(65536):
                        got += len(chunk)
                        if got >= 30_000_000:  # enough to measure; don't pull a whole big file
                            break
            except (OSError, ValueError) as e:  # URLError / HTTPError / timeouts
                errors.append(f"{url.split('/')[2]}: {e}")
                continue
            secs = max(time.time() - start, 0.001)
            if got < 200_000:
                errors.append(f"{url.split('/')[2]}: too little data")
                continue
            self.speed = {"down": round(got * 8 / secs / 1e6, 1), "at": int(time.time())}
            self.save()
            return self.speed
        raise RuntimeError("the speed test could not reach a test server (" + "; ".join(errors)[:300] + ")")


network = Network()

# --------------------------------------------------------------------------- Steam (gaming PC)


class Steam:
    """Installed games (launch one into the logged-in desktop, ready for Moonlight) and,
    with steam_api_key + steam_id in config.toml, which friends are online and playing what."""

    SKIP = re.compile(r"Steamworks|Redistributable|Proton|Steam Linux Runtime|SteamVR|Soundtrack", re.I)

    def __init__(self) -> None:
        roots = [Path(r"C:\Program Files (x86)\Steam"), Path(r"C:\Program Files\Steam")] if IS_WIN \
            else [Path.home() / ".steam/steam", Path.home() / ".local/share/Steam"]
        self.root = next((r for r in roots if (r / "steamapps").exists()), None)
        self.wsl = False
        if self.root is None and not IS_WIN:   # 2026-12-18: the server runs in WSL - Steam is the one on Windows
            win = Path("/mnt/c/Program Files (x86)/Steam")
            if (win / "steamapps").exists():
                self.root, self.wsl = win, True
        self._friends: tuple[float, list[dict[str, Any]]] = (0.0, [])

    def libraries(self) -> set[Path]:
        if not self.root:
            return set()
        libraries = {self.root / "steamapps"}
        vdf = self.root / "steamapps" / "libraryfolders.vdf"
        if vdf.exists():
            for path in re.findall(r'"path"\s+"([^"]+)"', vdf.read_text(errors="replace")):
                path = path.replace("\\\\", "\\")
                if self.wsl and re.match(r"[A-Za-z]:", path):
                    path = f"/mnt/{path[0].lower()}" + path[2:].replace("\\", "/")
                libraries.add(Path(path) / "steamapps")
        return libraries

    def app_state(self, appid: str) -> dict[str, Any]:
        """Steam's own record of one game on this PC: {present, flags, to, done}."""
        for lib in self.libraries():
            try:
                text = (lib / f"appmanifest_{appid}.acf").read_text(errors="replace")
            except OSError:
                continue
            num = {k: int(m.group(1)) if (m := re.search(rf'"{k}"\s+"(\d+)"', text)) else 0
                   for k in ("StateFlags", "BytesToDownload", "BytesDownloaded")}
            return {"present": True, "flags": num["StateFlags"], "to": num["BytesToDownload"], "done": num["BytesDownloaded"]}
        return {"present": False, "flags": 0, "to": 0, "done": 0}

    def _open_on_windows(self, url: str) -> None:
        """Hand a steam:// link to Windows' Steam from WSL. A one-off task in the signed-in user's desktop, because the
        server may have been started at boot, where a program it starts itself would have no screen."""
        exe = str(self.root / "steam.exe").replace("/mnt/c/", "C:\\", 1).replace("/", "\\")
        script = (
            "$ErrorActionPreference='Stop';"
            "if(-not (Get-Process explorer -ErrorAction SilentlyContinue)){throw 'NOBODY'};"
            f"$a=New-ScheduledTaskAction -Execute '{exe}' -Argument '{url}';"
            "$s=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
            "-ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances Parallel;"
            "$p=New-ScheduledTaskPrincipal -UserId \"$env:USERDOMAIN\\$env:USERNAME\" -LogonType Interactive;"
            "Register-ScheduledTask -TaskName 'Homelab Steam' -Action $a -Settings $s -Principal $p -Force|Out-Null;"
            "Start-ScheduledTask -TaskName 'Homelab Steam'")
        r = subprocess.run(["/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe", "-NoProfile", "-NonInteractive",
                            "-Command", script], capture_output=True, text=True, errors="replace", timeout=60, cwd="/mnt/c")
        if r.returncode != 0:
            raise RuntimeError("Nobody is signed in to Windows on this PC. Sign in and try again." if "NOBODY" in r.stderr
                               else "Windows could not start Steam: " + r.stderr.strip()[:200])

    async def install(self, appid: str) -> None:
        """Ask this PC's Steam to install a game. Steam checks that the account owns it and asks for the drive."""
        if not re.fullmatch(r"\d{1,10}", appid):
            raise HTTPException(400)
        if not self.wsl:
            raise HTTPException(409, "Steam was not found on this PC")
        try:
            await asyncio.to_thread(self._open_on_windows, f"steam://install/{appid}")
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            raise HTTPException(409, str(e)[:300]) from None

    def games(self) -> list[dict[str, Any]]:
        games = []
        for lib in self.libraries():
            for acf in lib.glob("appmanifest_*.acf"):
                text = acf.read_text(errors="replace")
                appid = re.search(r'"appid"\s+"(\d+)"', text)
                name = re.search(r'"name"\s+"([^"]+)"', text)
                if appid and name and not self.SKIP.search(name.group(1)):
                    size = re.search(r'"SizeOnDisk"\s+"(\d+)"', text)
                    games.append({"id": appid.group(1), "n": name.group(1), "sz": int(size.group(1)) if size else 0,
                                  "t": int(acf.stat().st_mtime)})
        return sorted(games, key=lambda g: g["n"].lower())

    async def launch(self, appid: str) -> None:
        if not re.fullmatch(r"\d+", appid):
            raise HTTPException(400)
        url = f"steam://rungameid/{appid}"
        if self.wsl:
            try:
                await asyncio.to_thread(self._open_on_windows, url)
            except (RuntimeError, OSError, subprocess.SubprocessError) as e:
                raise HTTPException(409, str(e)[:300]) from None
            return
        if not IS_WIN:
            await run("steam", url, timeout=10)
            return
        # The agent runs as SYSTEM: start the game in the logged-in user's desktop via a one-off task.
        user = next((p.info["username"] for p in psutil.process_iter(["name", "username"])
                     if (p.info["name"] or "").lower() == "explorer.exe" and p.info["username"]), None)
        if not user:
            raise HTTPException(409, "Nobody is logged in on the PC. Log in (Moonlight can show the login screen) and try again.")
        await run("schtasks", "/create", "/tn", "HomelabLaunch", "/tr", f'cmd /c start "" {url}', "/sc", "once",
                  "/st", "00:00", "/ru", user, "/it", "/f", timeout=20)
        code, out = await run("schtasks", "/run", "/tn", "HomelabLaunch", timeout=20)
        if code != 0:
            raise HTTPException(500, clip(out, 200))

    def friends(self) -> list[dict[str, Any]]:
        key, me = CFG.get("steam_api_key", ""), str(CFG.get("steam_id", ""))
        if not key or not me:
            raise HTTPException(404, "Add steam_api_key and steam_id to config.toml to see friends")
        if time.time() - self._friends[0] < 60:
            return self._friends[1]
        api = "https://api.steampowered.com"
        flist = json.loads(urllib.request.urlopen(
            f"{api}/ISteamUser/GetFriendList/v1/?key={key}&steamid={me}&relationship=friend", timeout=10).read())
        ids = [f["steamid"] for f in flist.get("friendslist", {}).get("friends", [])][:99] + [me]
        players = json.loads(urllib.request.urlopen(
            f"{api}/ISteamUser/GetPlayerSummaries/v2/?key={key}&steamids={','.join(ids)}", timeout=10).read())
        states = ["offline", "online", "busy", "away", "snooze", "trading", "looking to play"]
        out = [{"n": p.get("personaname", ""), "st": states[min(p.get("personastate", 0), 6)],
                "game": p.get("gameextrainfo", ""), "me": 1 if p["steamid"] == me else 0}
               for p in players.get("response", {}).get("players", [])]
        out.sort(key=lambda f: (not f["game"], f["st"] == "offline", f["n"].lower()))
        self._friends = (time.time(), out)
        return out


steam = Steam()
access = access_mod.Access(ACCESS_PATH)
