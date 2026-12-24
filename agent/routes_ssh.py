"""SSH access to this PC: is the OpenSSH server installed and running, and which phone keys may log in.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import psutil
from fastapi import Depends, HTTPException, Request

from server_config import CONFIG_PATH
from host_monitor import IS_WIN, ssh_keys
from server_app import app, manager_auth


# --------------------------------------------------------------------------- multiple SSH access
_ssh_job: Any = None
SSH_ENABLE_LOG = CONFIG_PATH.parent / "ssh-enable.log"


def _ssh_server_status() -> dict[str, Any]:
    status = {"installed": False, "running": False, "port": 22}
    try:
        if os.name == "nt":
            out = subprocess.run(["powershell", "-NoProfile", "-Command",
                "$s=Get-Service sshd -ErrorAction SilentlyContinue; if($s){'yes '+$s.Status}else{'no'}"],
                capture_output=True, text=True, timeout=15).stdout.strip()
            status["installed"] = out.startswith("yes")
            status["running"] = "Running" in out
        else:
            status["installed"] = bool(shutil.which("sshd") or Path("/usr/sbin/sshd").exists())
            # Ubuntu 22.10+ starts sshd on demand from ssh.socket, so "no sshd process" can still mean on.
            units = subprocess.run(["systemctl", "is-active", "ssh.socket", "ssh.service", "sshd.service"],
                                   capture_output=True, text=True, timeout=10).stdout.split()
            status["running"] = "active" in units or \
                subprocess.run(["pgrep", "-x", "sshd"], capture_output=True, timeout=10).returncode == 0
    except Exception:  # noqa: BLE001
        pass
    return status


def _ssh_enable_server() -> dict[str, Any]:
    """Install + start OpenSSH Server: Windows (capability + firewall + admin key-file ACL) or Linux
    (apt + systemd, through the sudoers rule install.sh adds)."""
    if os.name == "nt":
        argv = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", (
            "$ErrorActionPreference='Stop';"
            "$c=Get-WindowsCapability -Online -Name 'OpenSSH.Server*';"
            "if($c.State -ne 'Installed'){Add-WindowsCapability -Online -Name $c.Name | Out-Null};"
            "Set-Service -Name sshd -StartupType Automatic; Start-Service sshd;"
            "if(-not (Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue)){"
            "New-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -DisplayName 'OpenSSH Server (sshd)' -Enabled True "
            "-Direction Inbound -Protocol TCP -Action Allow -LocalPort 22 -Profile Private | Out-Null};"
            "$f=\"$env:ProgramData\\ssh\\administrators_authorized_keys\";"
            "if(Test-Path $f){icacls $f /inheritance:r /grant '*S-1-5-32-544:F' '*S-1-5-18:F' | Out-Null};'OK'"
        )]
    else:
        # Debian/Ubuntu name the unit ssh.service, Fedora/Arch sshd.service. `sudo -n` never prompts:
        # without install.sh's sudoers rule it fails fast and the log says what to run by hand.
        argv = ["bash", "-c", (
            "set -e; if ! command -v sshd >/dev/null && [ ! -x /usr/sbin/sshd ]; then "
            "sudo -n apt-get install -y openssh-server; fi; "
            "if systemctl cat ssh.service >/dev/null 2>&1; then sudo -n systemctl enable --now ssh.service; "
            "else sudo -n systemctl enable --now sshd.service; fi; echo OK"
        )]
    global _ssh_job
    if _ssh_job is not None and _ssh_job.poll() is None:
        return {"ok": True, "installing": True, "detail": "Already installing."}
    # Add-WindowsCapability / apt download packages and can take many minutes, so it runs in
    # the background (output to ssh-enable.log); GET /v1/manager/ssh reports "installing" meanwhile.
    try:
        with open(SSH_ENABLE_LOG, "w", encoding="utf-8") as log:   # the child keeps its own copy
            _ssh_job = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT)
        return {"ok": True, "installing": True, "detail": "Installing - this can take a few minutes."}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "detail": str(e)}


def _ssh_job_info() -> dict[str, Any]:
    if _ssh_job is None:
        return {}
    if _ssh_job.poll() is None:
        return {"installing": True}
    try:
        tail = SSH_ENABLE_LOG.read_text(encoding="utf-8", errors="replace").strip()[-400:]
    except OSError:
        tail = ""
    return {"last_result": "ok" if tail.endswith("OK") else "failed", "detail": tail}


def _login_names() -> list[str]:
    """Account names someone could SSH in as: the people signed in on this PC (and, on Linux, the
    account the agent runs as). The phone offers them so nobody has to guess the user name."""
    import getpass

    names = [u.name.split("\\")[-1] for u in psutil.users()]
    if not IS_WIN:
        names.insert(0, getpass.getuser())
    return [n for i, n in enumerate(names) if n and n not in names[:i] and not n.endswith("$")]


@app.get("/v1/manager/ssh", dependencies=[Depends(manager_auth)])
async def ssh_get() -> Any:  # noqa: ANN401
    server = await asyncio.to_thread(_ssh_server_status)
    return {"server": {**server, **_ssh_job_info()}, "keys": ssh_keys.list(),
            "users": _login_names(), "os": "windows" if IS_WIN else "linux"}


@app.post("/v1/manager/ssh/keys", dependencies=[Depends(manager_auth)])
async def ssh_add_key(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    try:
        return ssh_keys.add(str(b.get("name", "")), str(b.get("key", "")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.post("/v1/manager/ssh/keys/{kid}/enable", dependencies=[Depends(manager_auth)])
async def ssh_enable_key(kid: str, request: Request) -> Any:  # noqa: ANN401
    try:
        ssh_keys.set_enabled(kid, bool((await request.json()).get("enabled", True)))
    except KeyError:
        raise HTTPException(404, "no such key") from None
    return {"ok": True}


@app.delete("/v1/manager/ssh/keys/{kid}", dependencies=[Depends(manager_auth)])
async def ssh_remove_key(kid: str) -> Any:  # noqa: ANN401
    try:
        ssh_keys.remove(kid)
    except KeyError:
        raise HTTPException(404, "no such key") from None
    return {"ok": True}


@app.post("/v1/manager/ssh/enable", dependencies=[Depends(manager_auth)])
async def ssh_enable_server_ep() -> Any:  # noqa: ANN401
    return _ssh_enable_server()
