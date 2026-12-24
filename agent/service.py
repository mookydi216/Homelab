"""Start, stop and restart the agent's background service — the same way everywhere.

Windows runs the agent as the "Homelab Agent" scheduled task (as SYSTEM, at boot); Linux as the
homelab-agent systemd service. `agent.py restart` (and the phone's "Restart agent" button) use this.

Windows detail that matters: Task Scheduler's "End" only stops the process it started. Older installs
started the agent through `cmd.exe /c python … >> agent.log`, so ending the task left the real
python.exe running — still holding port 8791, still running the OLD code — and the next "Run" was a
copy that exited at once ("already running"). So a restart here always also ends any leftover agent
process (and the cloudflared it started), waits until the port is really free, then starts the task.

The quick tunnel can run as its own service ("Homelab Tunnel" task / homelab-tunnel.service, I2), so
its free address survives agent restarts. That cloudflared is told apart by its fixed metrics address
and is never ended by an agent restart.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

TASK = "Homelab Agent"
UNIT = "homelab-agent.service"
TUNNEL_TASK = "Homelab Tunnel"
TUNNEL_UNIT = "homelab-tunnel.service"
# The tunnel service's cloudflared reports its address here (the agent reads it; a restart spares it).
TUNNEL_METRICS = "127.0.0.1:8792"
IS_WIN = os.name == "nt"

# `python agent.py` or `python agent.py --log <file>`: the server itself, not a CLI command such as
# `agent.py pair` / `agent.py restart` (those must never be killed by a restart).
_SERVER_ARGS = re.compile(r"^(--log\s+.*)?$")


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def answering(port: int) -> bool:
    """The agent's /lan/hello answers (port open AND the app is serving)."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/lan/hello", timeout=2) as r:
            return bool(json.loads(r.read()).get("fp"))
    except Exception:  # noqa: BLE001 - not up (yet)
        return False


def wait_until(check, seconds: float) -> bool:  # noqa: ANN001
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.5)
    return check()


def leftover_processes(here: Path) -> list:  # list[psutil.Process]
    """Agent server processes started from `here` (not CLI commands, not us), plus the cloudflared
    next to it that such a process started."""
    import psutil

    def norm(path: str | Path) -> str:
        return os.path.normcase(os.path.realpath(path))

    agent_py = norm(here / "agent.py")
    cloudflared = norm(here / ("cloudflared.exe" if IS_WIN else "cloudflared"))
    found = []
    for p in psutil.process_iter(["pid", "cmdline", "exe", "cwd"]):
        if p.info["pid"] == os.getpid():
            continue
        cmd = p.info.get("cmdline") or []
        # `python agent.py` started from the folder has a relative path: resolve it against its cwd
        idx = next((i for i, a in enumerate(cmd) if a.lower().endswith("agent.py")
                    and norm(Path(p.info.get("cwd") or "", a)) == agent_py), None)
        if idx is None:
            if p.info.get("exe") and norm(p.info["exe"]) == cloudflared and TUNNEL_METRICS not in cmd:
                found.append(p)  # the agent's own cloudflared, not the tunnel service's
            continue
        if _SERVER_ARGS.match(" ".join(cmd[idx + 1:])):
            found.append(p)
    return found


def kill_leftovers(here: Path) -> int:
    import psutil

    procs = leftover_processes(here)
    for p in procs:
        try:
            p.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(procs, timeout=10)
    return len(procs)


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["schtasks", *args, "/TN", TASK], capture_output=True, text=True, check=False)


def _task_running() -> bool:
    out = _schtasks("/Query", "/FO", "CSV", "/NH").stdout
    return "Running" in out


def systemd_unit_installed(unit: str = UNIT) -> bool:
    return not IS_WIN and shutil.which("systemctl") is not None and Path("/etc/systemd/system", unit).exists()


# ---------------------------------------------------------------------------- the tunnel service (I2)

def cloudflared_path(here: Path) -> str:
    """cloudflared on PATH; else the one beside the agent (the Windows installer puts it there), else
    the Linux installer's ~/.local/bin."""
    found = shutil.which("cloudflared")
    if found:
        return found
    beside = here / ("cloudflared.exe" if IS_WIN else "cloudflared")
    return str(beside if beside.exists() else Path.home() / ".local/bin/cloudflared")


def tunnel_command(here: Path, port: int) -> list[str]:
    return [cloudflared_path(here), "tunnel", "--no-autoupdate", "--metrics", TUNNEL_METRICS,
            "--url", f"http://127.0.0.1:{port}"]


def tunnel_service_installed() -> bool:
    if IS_WIN:
        return subprocess.run(["schtasks", "/Query", "/TN", TUNNEL_TASK], capture_output=True, check=False).returncode == 0
    return systemd_unit_installed(TUNNEL_UNIT)


def restart_tunnel_service(say=print) -> bool:  # noqa: ANN001
    """After the tunnel setting changed: the service starts cloudflared again only if it is "quick"."""
    if IS_WIN:
        subprocess.run(["schtasks", "/End", "/TN", TUNNEL_TASK], capture_output=True, check=False)
        kill_tunnel_cloudflared()
        ok = subprocess.run(["schtasks", "/Run", "/TN", TUNNEL_TASK], capture_output=True, check=False).returncode == 0
    else:
        cmd = ["systemctl", "restart", TUNNEL_UNIT]
        if os.geteuid() != 0:
            cmd = ["sudo", "-n", *cmd] if not sys.stdin.isatty() else ["sudo", *cmd]
        ok = subprocess.run(cmd, check=False).returncode == 0
    say("Tunnel service restarted." if ok else "Couldn't restart the tunnel service.")
    return ok


def kill_tunnel_cloudflared() -> None:
    """Windows: ending the task ends only its python wrapper; end the cloudflared it started too."""
    import psutil

    for p in psutil.process_iter(["cmdline"]):
        cmd = p.info.get("cmdline") or []
        if cmd and "cloudflared" in os.path.basename(cmd[0]).lower() and TUNNEL_METRICS in cmd:
            try:
                p.kill()
            except psutil.Error:
                pass


def read_tunnel_url(metrics: str = TUNNEL_METRICS) -> str:
    """The quick tunnel's address from cloudflared's metrics port ("" when it isn't up yet)."""
    try:
        with urllib.request.urlopen(f"http://{metrics}/quicktunnel", timeout=2) as r:
            host = json.loads(r.read()).get("hostname") or ""
    except Exception:  # noqa: BLE001 - not running / not ready
        return ""
    return f"https://{host}" if host else ""


def restart(here: Path, port: int, say=print) -> bool:  # noqa: ANN001
    """Restart the installed agent service and wait until it answers. Returns True when it does."""
    if IS_WIN:
        if _schtasks("/Query").returncode != 0:
            say(f'The "{TASK}" task isn\'t installed - run install-windows.ps1 first.')
            return False
        say("Stopping the agent...")
        r = _schtasks("/End")
        if r.returncode != 0 and "denied" in (r.stdout + r.stderr).lower():
            say("Access denied - run this as Administrator (restart.bat does that for you).")
            return False
        n = kill_leftovers(here)
        if n:
            say(f"  ended {n} leftover process(es)")
        wait_until(lambda: not port_open(port) and not _task_running(), 20)
        say("Starting it again...")
        _schtasks("/Run")
    elif systemd_unit_installed():
        say(f"Restarting {UNIT}...")
        cmd = ["systemctl", "restart", UNIT]
        if os.geteuid() != 0:
            # install.sh allows `systemctl restart *.service` without a password; ask if it doesn't.
            cmd = ["sudo", "-n", *cmd] if not sys.stdin.isatty() else ["sudo", *cmd]
        if subprocess.run(cmd, check=False).returncode != 0:
            say("Couldn't restart the service (try: sudo systemctl restart homelab-agent).")
            return False
    else:
        say("No installed service found - starting the agent in the background from this folder.")
        kill_leftovers(here)
        wait_until(lambda: not port_open(port), 15)
        log = open(here / "agent.log", "ab")  # noqa: SIM115 - handed to the child
        subprocess.Popen([sys.executable, str(here / "agent.py")], cwd=here, stdout=log, stderr=log,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    say("Waiting for it to answer (the first start after an update can take a minute)...")
    if wait_until(lambda: answering(port), 150):
        say(f"OK: the agent is running and answering on port {port}.")
        return True
    say(f"The agent isn't answering on port {port} yet. Check the log: "
        + (str(here / "agent.log") if IS_WIN else "journalctl -u homelab-agent -e"))
    return False


def spawn_detached(args: list[str], here: Path) -> None:
    """Start a helper that outlives the agent (a restart or an update ends the agent's process).
    Windows: leave Task Scheduler's job object, so ending the task doesn't end the helper too."""
    log = open(here / "agent.log", "ab")  # noqa: SIM115 - handed to the child
    if IS_WIN:
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            subprocess.Popen(args, cwd=here, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                             creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB)
        except OSError:
            subprocess.Popen(args, cwd=here, stdout=log, stderr=log, stdin=subprocess.DEVNULL, creationflags=flags)
    else:
        subprocess.Popen(args, cwd=here, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)


def under_systemd() -> bool:
    """This process is the systemd service (its helpers die with it when the service restarts)."""
    return not IS_WIN and bool(os.environ.get("INVOCATION_ID"))


def restart_soon(here: Path) -> str:
    """Called by the RUNNING agent (the app's "Restart agent" button) after it has replied.

    Linux/systemd: just exit — Restart=always starts a fresh copy within seconds.
    Windows: hand over to a detached `agent.py restart` (it ends this task and starts it again).
    Started by hand: replace this process with a fresh copy."""
    if under_systemd():
        os._exit(75)
    if IS_WIN:
        spawn_detached([sys.executable, str(here / "agent.py"), "restart"], here)
        return "restarting"
    os.execv(sys.executable, [sys.executable, *sys.argv])
    return "restarting"  # not reached


def stop(here: Path, port: int, say=print) -> bool:  # noqa: ANN001
    """Stop the agent (old copies too) and wait until its port is free. Used by the server update, which
    must not replace files under a running agent on Windows (loaded libraries are locked there)."""
    if IS_WIN and _schtasks("/Query").returncode == 0:
        _schtasks("/End")
    elif systemd_unit_installed():
        cmd = ["systemctl", "stop", UNIT]
        if os.geteuid() != 0:
            cmd = ["sudo", "-n", *cmd] if not sys.stdin.isatty() else ["sudo", *cmd]
        subprocess.run(cmd, check=False)
    n = kill_leftovers(here)
    if n:
        say(f"  ended {n} agent process(es)")
    return wait_until(lambda: not port_open(port), 30)


def start(here: Path, port: int, say=print) -> bool:  # noqa: ANN001
    """Start the installed service (or a background copy) and wait until it answers."""
    if IS_WIN and _schtasks("/Query").returncode == 0:
        _schtasks("/Run")
    elif systemd_unit_installed():
        cmd = ["systemctl", "start", UNIT]
        if os.geteuid() != 0:
            cmd = ["sudo", "-n", *cmd] if not sys.stdin.isatty() else ["sudo", *cmd]
        subprocess.run(cmd, check=False)
    else:
        log = open(here / "agent.log", "ab")  # noqa: SIM115 - handed to the child
        subprocess.Popen([sys.executable, str(here / "agent.py")], cwd=here, stdout=log, stderr=log,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    say("Waiting for it to answer (the first start after an update can take a minute)...")
    return wait_until(lambda: answering(port), 150)


def open_log(path: str) -> None:
    """Send this process's output to `path` (the Windows task runs python.exe directly, without the
    old cmd.exe wrapper, so the agent writes its own log). Keeps one old copy above 10 MB."""
    p = Path(path)
    try:
        if p.exists() and p.stat().st_size > 10 * 2**20:
            p.replace(p.with_suffix(p.suffix + ".1"))
    except OSError:
        pass
    f = open(p, "a", encoding="utf-8", errors="replace", buffering=1)  # noqa: SIM115 - process lifetime
    sys.stdout = sys.stderr = f
    print(f"\n==== agent starting {time.strftime('%Y-%m-%d %H:%M:%S')} (pid {os.getpid()}) ====", flush=True)


# --------------------------------------------------------------------------- status helpers
def platform_word(is_win: bool) -> str:
    """A plain word for how the agent runs as a service on this machine."""
    return "Windows scheduled task" if is_win else "Linux systemd service"


def port_word(port: int, is_open: bool) -> str:
    """A plain state word for the agent's listening port."""
    return f"port {int(port)} is listening" if is_open else f"port {int(port)} is free"


def tunnel_line(url: str) -> str:
    """The quick-tunnel address for a status row, or 'not ready yet'."""
    u = str(url or "").strip()
    return u if u else "not ready yet"


def service_word(ok: bool) -> str:
    """A plain word for whether the service answered after an action."""
    return "running and answering" if ok else "not responding"


def restart_result(ok: bool, port: int) -> str:
    """A one-line summary of a service restart."""
    return (f"agent restarted and answering on port {int(port)}" if ok
            else f"agent did not come back on port {int(port)}")
