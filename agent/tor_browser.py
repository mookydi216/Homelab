"""2026-11-30 (owner): Tor Browser in its own small container, shown as a Screens target.

The container only holds Xvfb, x11vnc and the official Tor Browser. Its profile and download folder are bind
mounts under the server's own home; stop/start never deletes either. No library scan, no qBittorrent category,
no host Tor install. Pure enough to test the command line without starting Docker.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

DEFAULT_IMAGE = "homelab-tor-browser:16.0.4"
DEFAULT_NAME = "homelab-tor-browser"
PROXY_IMAGE = "homelab-tor-proxy:2"   # 2: + privoxy HTTP proxy on 8118 for phone browsers (2026-12-06)
HTTP_PORT = 8118
PROXY_NAME = "homelab-tor-proxy"
PROXY_PORT = 9050


def run(*args: str, timeout: int = 90) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:      # a stuck Docker must not take the whole Screens page down
        return subprocess.CompletedProcess(args, 124, "", "Docker did not answer in time")


class TorBrowser:
    def __init__(self, port: int = 5913, socks: int = 9150, folder: Path | None = None,
                 image: str = DEFAULT_IMAGE, name: str = DEFAULT_NAME, runner: Any = None,
                 proxy_port: int = PROXY_PORT) -> None:
        self.port, self.socks, self.proxy_port = int(port), int(socks), int(proxy_port)
        self.folder = Path(folder or Path.home() / "Downloads" / "Tor Browser")
        self.image, self.name = str(image or DEFAULT_IMAGE), str(name or DEFAULT_NAME)
        self._run = runner or run

    @property
    def proxy(self) -> str:
        """Server-side Tor downloads go through the small Tor proxy container (2026-11-30), not the browser's Tor."""
        return f"socks5h://127.0.0.1:{self.proxy_port}"

    # ---- 2026-11-30 (owner: "Tor browser as a full phone version"): a plain Tor daemon for the phone app's own
    # browser and the server's downloads. --network host so its SocksPolicy (LAN, Tailscale, this server) sees real
    # client addresses; tools/services/tor-proxy holds the image.
    def proxy_status(self) -> dict[str, Any]:
        running = False
        if self.tools()["docker"]:
            cp = self._run("docker", "ps", "--filter", f"name=^/{PROXY_NAME}$", "--format", "{{.Status}}", timeout=20)
            running = (cp.stdout or "").lower().startswith("up")
        return {"running": running, "port": self.proxy_port, "http_port": HTTP_PORT, "name": PROXY_NAME,
                "setup": f"docker build -t {PROXY_IMAGE} tools/services/tor-proxy"}

    def proxy_start(self) -> str:
        if not self.tools()["docker"]:
            return "Docker isn't available on this server."
        if self.proxy_status()["running"]:
            return ""
        cp = self._run("docker", "start", PROXY_NAME, timeout=60)
        if cp.returncode:
            if self._run("docker", "image", "inspect", PROXY_IMAGE, timeout=20).returncode:
                return "The Tor proxy image isn't built yet: " + self.proxy_status()["setup"]
            cp = self._run("docker", "run", "-d", "--name", PROXY_NAME, "--network", "host", "--restart", "unless-stopped",
                           "--memory", "256m", "--cpus", "0.5", "--pids-limit", "64",
                           "-v", "homelab-tor-proxy-data:/var/lib/tor", PROXY_IMAGE, timeout=120)
        return "" if cp.returncode == 0 else (cp.stderr or cp.stdout or "could not start the Tor proxy").strip()[:240]

    def downloads(self) -> Path:
        d = self.folder / "files"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def tools(self) -> dict[str, str]:
        return {"docker": shutil.which("docker") or ""}

    def status(self) -> dict[str, Any]:
        t = self.tools()
        running = False
        exists = False
        if t["docker"]:
            cp = self._run("docker", "ps", "-a", "--filter", f"name=^/{self.name}$", "--format", "{{.Status}}", timeout=20)
            exists = bool((cp.stdout or "").strip())
            running = exists and (cp.stdout or "").lower().startswith("up")
        return {"supported": bool(t["docker"]), "installed": exists, "running": running,
                "port": self.port, "socks": self.socks, "downloads": str(self.folder),
                "setup": "Build the small Tor container: docker build -t " + self.image +
                         " tools/services/tor-browser  (then tap Start)."}

    def argv(self) -> list[str]:
        """Loopback-only VNC and SOCKS, one CPU / 2 GB, persistent profile + download folder."""
        profile = self.folder / "profile"
        profile.mkdir(parents=True, exist_ok=True)
        self.downloads()
        return ["docker", "run", "-d", "--name", self.name, "--memory", "2g", "--cpus", "1", "--pids-limit", "256",
                "-p", f"127.0.0.1:{self.port}:5900", "-p", f"127.0.0.1:{self.socks}:9150",
                "-v", f"{self.downloads()}:/downloads", "-v", f"{profile}:/home/toruser/profile", self.image]

    def start(self) -> str:
        if not self.tools()["docker"]:
            return "Docker isn't available on this server, so the Tor container can't start."
        s = self.status()
        if s["running"]:
            return ""
        if not s["installed"]:
            # Avoid an accidental pull of an unrelated image with the same name.
            cp = self._run("docker", "image", "inspect", self.image, timeout=20)
            if cp.returncode:
                return "The Tor container image isn't built yet. " + str(s["setup"])
        cp = self._run("docker", "start", self.name, timeout=90) if s["installed"] else self._run(*self.argv(), timeout=180)
        return "" if cp.returncode == 0 else (cp.stderr or cp.stdout or "could not start the Tor container").strip()[:240]

    def stop(self) -> None:
        if self.tools()["docker"]:
            self._run("docker", "stop", self.name, timeout=90)   # keep the container: profile/downloads stay on disk


def from_config(cfg: dict[str, Any], folder: Path | None = None, runner: Any = None) -> TorBrowser:
    c = {**(cfg or {})}
    return TorBrowser(port=int(c.get("port", 5913)), socks=int(c.get("socks", 9150)),
                      folder=folder or (Path(c["download_dir"]).expanduser() if c.get("download_dir") else None),
                      image=str(c.get("image") or DEFAULT_IMAGE),
                      name=str(c.get("name") or DEFAULT_NAME), runner=runner,
                      proxy_port=int(c.get("proxy_port", PROXY_PORT)))
