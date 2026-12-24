"""Connections to other things on your network (Jellyfin, Pi-hole / AdGuard Home, an MQTT broker, Immich, qBittorrent,
Paperless-ngx): where they are and how to sign in. Secrets are kept here and are never sent back to a client (they show as ••• ). `Http` is the one place
that talks to those services, so the owner-chosen address is the only thing the server ever contacts for them."""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import jsonfile

MASK = "•••"
KINDS = {
    "jellyfin": {"url", "api_key"},
    "dns": {"url", "flavor", "user", "password"},  # flavor: pihole | adguard
    "mqtt": {"host", "port", "user", "password", "tls"},
    "immich": {"url", "api_key"},
    "qbittorrent": {"url", "user", "password"},
    "paperless": {"url", "token", "inbox"},  # inbox: the folder Paperless consumes (shown as a file-manager root)
    "hass": {"url", "token"},  # Home Assistant: a long-lived access token
    "forgejo": {"url", "token"},
    # the *arr apps (API key from each one's Settings > General, or config.xml)
    "radarr": {"url", "api_key"},
    "sonarr": {"url", "api_key"},
    "lidarr": {"url", "api_key"},
    "lazylibrarian": {"url", "api_key"},  # Easy Librarian: the books downloader on the Library page
    "stacks": {"url", "api_key"},  # Stacks: Anna's Archive download queue (Docker, port 7788); books land in ~/Books
    "prowlarr": {"url", "api_key"},
    # RomM: ROM library manager (optional). token/api_key accepted; user/password kept for future/basic auth.
    "romm": {"url", "user", "password", "token", "api_key"},
    # RetroArr / Questarr (optional external game managers). Homelab keeps local Prowlarr-based flows too.
    "retroarr": {"url", "api_key"},
    "questarr": {"url", "api_key"},
    # ring-mqtt's RTSP server (Ring camera live view / local clips): rtsp = rtsp://127.0.0.1:8554
    "ringmqtt": {"rtsp", "user", "password"},
}
SECRETS = {"api_key", "password", "token"}
URL_KINDS = ("jellyfin", "dns", "immich", "qbittorrent", "paperless", "hass", "forgejo", "radarr", "sonarr", "lidarr", "lazylibrarian", "stacks", "prowlarr", "romm", "retroarr", "questarr")
# integrations-import: env file variables -> (kind, field)
ENV_MAP = {
    "IMMICH_URL": ("immich", "url"), "IMMICH_API_KEY": ("immich", "api_key"),
    "QBIT_URL": ("qbittorrent", "url"), "QBIT_USER": ("qbittorrent", "user"), "QBIT_PASSWORD": ("qbittorrent", "password"),
    "PAPERLESS_URL": ("paperless", "url"), "PAPERLESS_TOKEN": ("paperless", "token"), "PAPERLESS_INBOX": ("paperless", "inbox"),
    "ADGUARD_URL": ("dns", "url"), "ADGUARD_USER": ("dns", "user"), "ADGUARD_PASSWORD": ("dns", "password"),
    "JELLYFIN_URL": ("jellyfin", "url"), "JELLYFIN_API_KEY": ("jellyfin", "api_key"),
    "HASS_URL": ("hass", "url"), "HASS_TOKEN": ("hass", "token"),
    "FORGEJO_URL": ("forgejo", "url"), "FORGEJO_TOKEN": ("forgejo", "token"),
    "RADARR_URL": ("radarr", "url"), "RADARR_API_KEY": ("radarr", "api_key"),
    "SONARR_URL": ("sonarr", "url"), "SONARR_API_KEY": ("sonarr", "api_key"),
    "LIDARR_URL": ("lidarr", "url"), "LIDARR_API_KEY": ("lidarr", "api_key"),
    "LAZYLIBRARIAN_URL": ("lazylibrarian", "url"), "LAZYLIBRARIAN_API_KEY": ("lazylibrarian", "api_key"),
    "STACKS_URL": ("stacks", "url"), "STACKS_API_KEY": ("stacks", "api_key"),
    "PROWLARR_URL": ("prowlarr", "url"), "PROWLARR_API_KEY": ("prowlarr", "api_key"),
    "ROMM_URL": ("romm", "url"), "ROMM_USER": ("romm", "user"), "ROMM_PASSWORD": ("romm", "password"), "ROMM_TOKEN": ("romm", "token"), "ROMM_API_KEY": ("romm", "api_key"),
    "RETROARR_URL": ("retroarr", "url"), "RETROARR_API_KEY": ("retroarr", "api_key"),
    "QUESTARR_URL": ("questarr", "url"), "QUESTARR_API_KEY": ("questarr", "api_key"),
    "RING_RTSP_URL": ("ringmqtt", "rtsp"), "RING_RTSP_USER": ("ringmqtt", "user"), "RING_RTSP_PASSWORD": ("ringmqtt", "password"),
    "MQTT_HOST": ("mqtt", "host"), "MQTT_PORT": ("mqtt", "port"), "MQTT_USER": ("mqtt", "user"), "MQTT_PASSWORD": ("mqtt", "password"),
}


class Integrations:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.data: dict[str, dict[str, Any]] = jsonfile.load(self.path, {})
        self._mtime = self._stamp()

    def _stamp(self) -> float:
        try:
            return self.path.stat().st_mtime
        except OSError:
            return 0.0

    def _fresh(self) -> None:
        """Read the file again when something else changed it (`agent.py integrations-import` while the server runs)."""
        if self._stamp() != self._mtime:
            self._mtime = self._stamp()   # before reading: a change during the read is then seen next time
            self.data = jsonfile.load(self.path, {})

    def _save(self) -> None:
        jsonfile.save(self.path, self.data, indent=1)
        self._mtime = self._stamp()

    def get(self, kind: str) -> dict[str, Any] | None:
        row = self._get(kind)
        if row and isinstance(row.get("url"), str):
            row = {**row, "url": local_url(row["url"])}
        return row

    def _get(self, kind: str) -> dict[str, Any] | None:
        self._fresh()
        return self.data.get(kind)

    def public(self) -> dict[str, dict[str, Any]]:
        self._fresh()
        return {k: {f: (MASK if f in SECRETS and v else v) for f, v in cfg.items()} for k, cfg in self.data.items()}

    def save(self, kind: str, cfg: dict[str, Any]) -> dict[str, Any]:
        if kind not in KINDS:
            raise ValueError("unknown integration")
        self._fresh()
        old = self.data.get(kind, {})
        new: dict[str, Any] = {}
        for f in KINDS[kind]:
            v = cfg.get(f, old.get(f, ""))
            if f in SECRETS and v == MASK:
                v = old.get(f, "")
            new[f] = v
        if kind in URL_KINDS:
            u = urllib.parse.urlparse(str(new.get("url", "")).strip())
            if u.scheme not in ("http", "https") or not u.hostname:
                raise ValueError("the address must look like http://192.168.1.20:8096")
            new["url"] = str(new["url"]).strip().rstrip("/")
        if kind == "dns" and new.get("flavor") not in ("pihole", "adguard"):
            raise ValueError("choose Pi-hole or AdGuard Home")
        if kind == "mqtt":
            if not str(new.get("host", "")).strip():
                raise ValueError("the broker needs a host name or address")
            try:
                new["port"] = int(new.get("port") or 1883)
            except (TypeError, ValueError):
                raise ValueError("the port must be a number") from None
            new["tls"] = bool(new.get("tls"))
        self.data[kind] = new
        self._save()
        return self.public()[kind]

    def remove(self, kind: str) -> bool:
        self._fresh()
        if self.data.pop(kind, None) is None:
            return False
        self._save()
        return True


def parse_env(text: str) -> dict[str, str]:
    """KEY=VALUE lines (`export `, quotes and # comments allowed)."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip().removeprefix("export ").strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        elif " #" in v:
            v = v.split(" #", 1)[0].rstrip()
        out[k] = v
    return out


def env_integrations(env: dict[str, str]) -> dict[str, dict[str, Any]]:
    """The integrations an env file describes (a kind only when its address - MQTT: its host - is set). AdGuard is the "dns" kind."""
    found: dict[str, dict[str, Any]] = {}
    for var, (kind, f) in ENV_MAP.items():
        if env.get(var):
            found.setdefault(kind, {})[f] = env[var]
    found = {k: v for k, v in found.items() if v.get("url") or (k == "mqtt" and v.get("host")) or (k == "ringmqtt" and v.get("rtsp"))}
    if "dns" in found:
        found["dns"]["flavor"] = "adguard"
    return found


def import_env(store: Integrations, text: str) -> dict[str, str]:
    """Save every integration the env text describes; returns kind -> "saved" or the reason it was not."""
    result: dict[str, str] = {}
    for kind, cfg in env_integrations(parse_env(text)).items():
        try:
            store.save(kind, cfg)
            result[kind] = "saved"
        except ValueError as e:
            result[kind] = str(e)
    return result


class Http:
    """JSON over HTTP(S) to one service."""

    def __init__(self, base: str, headers: dict[str, str] | None = None, timeout: float = 8) -> None:
        self.base, self.headers, self.timeout = base.rstrip("/"), dict(headers or {}), timeout

    def call(self, path: str, body: Any = None, method: str | None = None, headers: dict[str, str] | None = None) -> Any:  # noqa: ANN401
        data = json.dumps(body).encode() if body is not None else None
        h = {"Accept": "application/json", **self.headers, **(headers or {})}
        if data is not None:
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, headers=h, method=method or ("POST" if data is not None else "GET"))
        with urllib.request.urlopen(req, timeout=self.timeout) as r:  # noqa: S310 - the owner chose this address
            raw = r.read(8 * 1024 * 1024)
        return json.loads(raw) if raw.strip() else {}

    def raw(self, path: str, data: bytes | None = None, method: str | None = None, headers: dict[str, str] | None = None,
            limit: int = 64 * 1024 * 1024) -> tuple[bytes, str]:
        """Bytes out (an image, a document) and in (an upload): (body, content type)."""
        h = {**self.headers, **(headers or {})}
        req = urllib.request.Request(self.base + path, data=data, headers=h, method=method or ("POST" if data is not None else "GET"))
        with urllib.request.urlopen(req, timeout=max(self.timeout, 30)) as r:  # noqa: S310 - the owner chose this address
            return r.read(limit), r.headers.get("Content-Type", "application/octet-stream")


def multipart(fields: dict[str, str], files: dict[str, tuple[str, bytes, str]] | list[tuple[str, tuple[str, bytes, str]]]) -> tuple[bytes, str]:
    """A multipart/form-data body (fields + files name -> (filename, bytes, type)) and its content type.

    `files` may also be a list of (field name, (filename, bytes, type)) pairs, so the same field name can be
    repeated - qBittorrent's /torrents/add expects a repeated `torrents` field for a mass upload.
    """
    b = "----homelab" + secrets.token_hex(12)
    out = bytearray()
    for k, v in fields.items():
        out += f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    for k, (fname, data, ctype) in (files.items() if isinstance(files, dict) else files):
        safe = fname.replace('"', "'").replace("\r", " ").replace("\n", " ")
        out += f'--{b}\r\nContent-Disposition: form-data; name="{k}"; filename="{safe}"\r\nContent-Type: {ctype}\r\n\r\n'.encode()
        out += data + b"\r\n"
    out += f"--{b}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={b}"


def basic(user: str, password: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


def short_error(e: Exception) -> str:
    if isinstance(e, urllib.error.HTTPError):
        return f"it answered {e.code}" + (" (wrong key or password?)" if e.code in (401, 403) else "")
    return re.sub(r"\s+", " ", str(getattr(e, "reason", e)))[:120]



# 2026-12-07: services on this machine were saved with its home-Wi-Fi address. On another network (the
# phone's hotspot) that address is gone, so Sonarr/RomM/... looked down. The agent talks to its own services on 127.0.0.1.
# Former addresses of this machine go into config.toml as `old_addresses = ["192.168.1.20"]`.


_ips: tuple[float, set[str]] = (0.0, set())


def _own_ips() -> set[str]:
    """Asked for every call to a service, and the look-up can hang without a network: remembered for a minute."""
    global _ips
    if _ips[1] and time.monotonic() - _ips[0] < 60:
        return _ips[1]
    conf = getattr(sys.modules.get("server_config"), "CFG", None) or {}
    ips = {str(ip) for ip in conf.get("old_addresses") or []}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    _ips = (time.monotonic(), ips)
    return ips


def local_url(url: str) -> str:
    u = urllib.parse.urlsplit(url)
    if u.hostname and u.hostname in _own_ips() and u.hostname not in ("127.0.0.1", "localhost"):
        port = f":{u.port}" if u.port else ""
        return urllib.parse.urlunsplit((u.scheme, f"127.0.0.1{port}", u.path, u.query, u.fragment))
    return url
