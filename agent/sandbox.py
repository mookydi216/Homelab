"""Throw-away Linux containers for trying commands: strict limits, no network by default, deleted when they time out.

Each one is `docker run` with a memory and CPU cap, a process limit, all capabilities dropped, a read-only root, a small
writable /tmp and /home, and a timer after which Docker removes it. A browser terminal attaches to it through
seqshell.Shells (long-poll, safe against dropped connections)."""

from __future__ import annotations

import asyncio
import re
import secrets
import shutil
import time
from typing import Any

from seqshell import Shells

IMAGES = ("alpine:3.20", "debian:stable-slim", "ubuntu:24.04", "python:3-alpine", "node:lts-alpine")
LIMITS = {"memory": "256m", "cpus": "0.5", "pids": "128", "tmp": "64m"}
PREFIX = "hl-sbx-"


MAX_OUTPUT = 256 * 1024     # what is kept of a command's output (its end)


class SandboxError(Exception):
    pass


async def _docker(*args: str, timeout: float = 60) -> tuple[int, str]:
    exe = shutil.which("docker")
    if not exe:
        raise SandboxError("Docker is not installed on the server")
    p = await asyncio.create_subprocess_exec(exe, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)

    async def read() -> bytes:
        """`yes` in a sandbox writes gigabytes: only the end is kept, or it would fill the server's memory."""
        out = b""
        while chunk := await p.stdout.read(65536):
            out = (out + chunk)[-MAX_OUTPUT:]
        await p.wait()
        return out

    try:
        out = await asyncio.wait_for(read(), timeout)
    except asyncio.TimeoutError:
        p.kill()
        raise SandboxError("Docker did not answer in time") from None
    return p.returncode or 0, out.decode("utf-8", "replace")


def run_args(name: str, image: str, ttl: int, network: bool, limits: dict[str, str]) -> list[str]:
    a = ["run", "-d", "--rm", "--name", name, "--label", "homelab.sandbox=1",
         "--memory", limits["memory"], "--memory-swap", limits["memory"], "--cpus", limits["cpus"], "--pids-limit", limits["pids"],
         "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only",
         "--tmpfs", f"/tmp:rw,size={limits['tmp']},mode=1777", "--tmpfs", f"/home/user:rw,size={limits['tmp']},uid=1000,gid=1000,mode=755",
         "--user", "1000:1000", "-e", "HOME=/home/user", "-w", "/home/user", "--hostname", "sandbox"]
    a += [] if network else ["--network", "none"]
    return a + [image, "sh", "-c", f"sleep {int(ttl)}"]


class Sandboxes:
    def __init__(self, cfg: dict[str, Any] | None = None) -> None:
        cfg = cfg or {}
        self.images = tuple(cfg.get("images") or IMAGES)
        self.limits = {**LIMITS, **{k: str(v) for k, v in (cfg.get("limits") or {}).items() if k in LIMITS}}
        self.allow_network = bool(cfg.get("allow_network", False))
        self.max_total = int(cfg.get("max", 4))
        self.max_minutes = int(cfg.get("max_minutes", 60))
        self.items: dict[str, dict[str, Any]] = {}
        self._starting: dict[str, str] = {}   # container name -> owner, while Docker is still making it
        self.shells = Shells(max_sessions=self.max_total * 2)
        self.shell_owner: dict[str, tuple[str, str]] = {}  # shell id -> (owner, sandbox id)

    def status(self) -> dict[str, Any]:
        return {"docker": bool(shutil.which("docker")), "images": list(self.images), "limits": self.limits,
                "network_allowed": self.allow_network, "max": self.max_total, "max_minutes": self.max_minutes}

    async def create(self, owner: str, image: str, minutes: int = 20, network: bool = False) -> dict[str, Any]:
        self.reap_local()
        if image not in self.images:
            raise SandboxError("that image is not on the allowed list")
        if network and not self.allow_network:
            raise SandboxError("containers with internet access are switched off (allow_network in config.toml)")
        owners = [c["owner"] for c in self.items.values()] + list(self._starting.values())
        if len(owners) >= self.max_total or owners.count(owner) >= 2:
            raise SandboxError("too many sandboxes open; delete one first")
        minutes = max(1, min(int(minutes), self.max_minutes))
        name = PREFIX + secrets.token_hex(4)
        self._starting[name] = owner
        try:
            code, out = await _docker(*run_args(name, image, minutes * 60, network, self.limits), timeout=300)  # the first run may pull the image
        finally:
            del self._starting[name]
        if code != 0:
            raise SandboxError(re.sub(r"\s+", " ", out).strip()[-200:] or "docker could not start it")
        cid = name[len(PREFIX):]
        self.items[cid] = {"id": cid, "name": name, "owner": owner, "image": image, "created": time.time(), "expires": time.time() + minutes * 60,
                           "network": network}
        return self.public(cid)

    def public(self, cid: str) -> dict[str, Any]:
        c = self.items[cid]
        return {"id": cid, "image": c["image"], "expires": c["expires"], "network": c["network"], "owner": c["owner"]}

    def list(self, owner: str | None = None) -> list[dict[str, Any]]:
        self.reap_local()
        return [self.public(k) for k, c in self.items.items() if owner is None or c["owner"] == owner]

    def reap_local(self) -> None:
        now = time.time()
        for k in [k for k, c in self.items.items() if c["expires"] < now]:
            self.items.pop(k)

    def owned(self, cid: str, owner: str | None) -> dict[str, Any]:
        c = self.items.get(cid)
        if c is None or (owner is not None and c["owner"] != owner) or c["expires"] < time.time():
            raise KeyError(cid)
        return c

    async def run_once(self, cid: str, owner: str | None, cmd: str, timeout: int = 30) -> dict[str, Any]:
        c = self.owned(cid, owner)
        timeout = max(1, min(timeout, 120))
        code, out = await _docker("exec", c["name"], "timeout", str(timeout), "sh", "-c", cmd[:4000], timeout=timeout + 10)
        return {"code": code, "out": out[-60000:]}

    async def shell(self, cid: str, owner: str | None, rows: int = 24, cols: int = 80) -> str:
        c = self.owned(cid, owner)
        exe = shutil.which("docker")
        if not exe:
            raise SandboxError("Docker is not installed on the server")
        sid = await self.shells.open([exe, "exec", "-it", "-e", "TERM=xterm-256color", c["name"], "sh"], rows, cols)
        self.shell_owner[sid] = (c["owner"], cid)
        return sid

    def own_shell(self, sid: str, owner: str | None):  # noqa: ANN201 - a seqshell.Shell
        """The shell, if it belongs to `owner` (None = anyone, for managers) and its sandbox still exists."""
        who = self.shell_owner.get(sid)
        if who is not None and who[1] not in self.items:  # the sandbox is gone: drop its shell
            self.shells.close(sid)
            self.shell_owner.pop(sid, None)
            who = None
        if who is None or (owner is not None and who[0] != owner):  # a wrong owner must not kill it
            raise KeyError(sid)
        return self.shells.get(sid)

    async def destroy(self, cid: str, owner: str | None) -> None:
        c = self.owned(cid, owner)
        await _docker("rm", "-f", c["name"], timeout=30)
        self.items.pop(cid, None)
        for sid in [k for k, v in self.shell_owner.items() if v[1] == cid]:
            self.shells.close(sid)
            self.shell_owner.pop(sid, None)

    async def cleanup_orphans(self) -> int:
        """After a restart: remove sandbox containers this process does not know about."""
        try:
            code, out = await _docker("ps", "-aq", "--filter", "label=homelab.sandbox=1", timeout=20)
        except SandboxError:
            return 0
        ids = out.split() if code == 0 else []
        n = 0
        for i in ids:
            code, nm = await _docker("inspect", "-f", "{{.Name}}", i, timeout=20)
            known = {c["name"] for c in self.items.values()} | self._starting.keys()
            if code == 0 and nm.strip().lstrip("/") not in known:
                await _docker("rm", "-f", i, timeout=30)
                n += 1
        return n
