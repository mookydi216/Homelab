"""The other apps running on this server (AdGuard Home, Immich, Paperless-ngx, qBittorrent, Ollama): is each one up, where
it is on the home network, and one short line about how it is doing. Each check is a plain HTTP request to the app's
own address with a short timeout; a signed-in detail line is added only for apps set up under Integrations.
"""

from __future__ import annotations

import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

# id -> (name, default local address, a path that answers without signing in, what it is for)
APPS: dict[str, tuple[str, str, str, str]] = {
    "adguard": ("AdGuard Home", "http://127.0.0.1:3003", "/", "network-wide ad blocking"),
    "immich": ("Immich", "http://127.0.0.1:2283", "/api/server/ping", "photos, faces and people"),
    "paperless": ("Paperless-ngx", "http://127.0.0.1:8000", "/api/", "scanned and filed documents"),
    "qbittorrent": ("qBittorrent", "http://127.0.0.1:8085", "/", "torrent downloads"),
    "ollama": ("Ollama", "http://127.0.0.1:11434", "/api/version", "local AI models"),
    "jellyfin": ("Jellyfin", "http://127.0.0.1:8096", "/System/Info/Public", "films and series"),
    "hass": ("Home Assistant", "http://127.0.0.1:8123", "/", "lights, sensors and automations"),
    "forgejo": ("Forgejo", "http://127.0.0.1:3005", "/api/v1/version", "git repositories"),
    "prowlarr": ("Prowlarr", "http://127.0.0.1:9696", "/ping", "torrent indexers for Radarr / Sonarr / Lidarr"),
    "radarr": ("Radarr", "http://127.0.0.1:7878", "/ping", "movies: search, download, file into Movies"),
    "sonarr": ("Sonarr", "http://127.0.0.1:8989", "/ping", "TV series (off by default)"),
    "lidarr": ("Lidarr", "http://127.0.0.1:8686", "/ping", "music artists and albums (off by default)"),
}
INTEGRATION = {"adguard": "dns", "immich": "immich", "paperless": "paperless", "qbittorrent": "qbittorrent", "jellyfin": "jellyfin",
               "hass": "hass", "forgejo": "forgejo", "prowlarr": "prowlarr", "radarr": "radarr", "sonarr": "sonarr", "lidarr": "lidarr"}


def probe(url: str, timeout: float = 3.0) -> tuple[bool, int, float]:
    """(answers at all, HTTP status, milliseconds). 401/403 still means the app is up (it wants a sign-in)."""
    t0 = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=timeout) as r:  # noqa: S310 - fixed local addresses
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except Exception:  # noqa: BLE001
        return False, 0, round((time.time() - t0) * 1000, 1)
    return code < 500, code, round((time.time() - t0) * 1000, 1)


def lan_url(url: str, lan_ip: str) -> str:
    """The same address as seen from the home network (127.0.0.1 -> this server's LAN address)."""
    u = urllib.parse.urlparse(url)
    if lan_ip and u.hostname in ("127.0.0.1", "localhost", "0.0.0.0"):
        return u._replace(netloc=f"{lan_ip}:{u.port}" if u.port else lan_ip).geturl().rstrip("/")
    return url.rstrip("/")


def overview(saved: Callable[[str], dict[str, Any] | None], lan_ip: str, detail: dict[str, Callable[[], str]] | None = None,
             ollama_url: str = "") -> dict[str, Any]:
    """`saved(kind)` = the stored integration (its url wins over the default), `detail[id]()` = a signed-in state line."""
    detail = detail or {}

    def one(aid: str) -> dict[str, Any]:
        name, default, path, what = APPS[aid]
        cfg = (saved(INTEGRATION[aid]) if aid in INTEGRATION else None) or {}
        if aid == "adguard" and cfg.get("flavor") not in (None, "adguard"):
            cfg = {}
        base = str(cfg.get("url") or (ollama_url if aid == "ollama" and ollama_url else default)).rstrip("/")
        up, code, ms = probe(base + path)
        row = {"id": aid, "name": name, "what": what, "up": up, "code": code, "ms": ms, "url": lan_url(base, lan_ip),
               "connected": bool(cfg) or aid == "ollama", "state": ""}
        if not up:
            row["state"] = "not answering"
        elif aid in detail and (cfg or aid == "ollama"):
            try:
                row["state"] = detail[aid]()
            except Exception as e:  # noqa: BLE001
                from integrations import short_error
                row["state"] = f"up, but: {short_error(e)}"
        else:
            row["state"] = "up" + ("" if cfg or aid == "ollama" else " (not connected in Integrations yet)")
        return row

    with ThreadPoolExecutor(max_workers=len(APPS)) as ex:
        rows = list(ex.map(one, APPS))
    return {"services": rows, "up": sum(1 for r in rows if r["up"]), "total": len(rows)}


# --------------------------------------------------------------------------- status helpers
def app_state_word(row: dict[str, Any]) -> str:
    """A plain state word for a server app: running, down or a signed-in state line."""
    r = row or {}
    if not r.get("up"):
        return "not answering"
    state = str(r.get("state") or "")
    return state if state and state != "up" else "running"


def app_line(row: dict[str, Any]) -> str:
    """One line for a server app: name, state and response time."""
    r = row or {}
    ms = float(r.get("ms") or 0)
    return f"{r.get('name') or '?'} - {app_state_word(r)} - {ms:.0f} ms"


def apps_summary(result: dict[str, Any]) -> dict[str, Any]:
    """A status card for server apps: up / total and a one-liner."""
    d = result or {}
    up, total = int(d.get("up") or 0), int(d.get("total") or 0)
    return {"up": up, "total": total,
            "text": f"{up} of {total} app{'s' if total != 1 else ''} up"}


def connected_word(row: dict[str, Any]) -> str:
    """Whether an app is connected in Integrations, in plain words."""
    return "connected" if (row or {}).get("connected") else "not connected"


def ping_text(ms: float) -> str:
    """A response time in plain words for an app status row."""
    m = float(ms or 0)
    return f"{m:.0f} ms" if m < 1000 else f"{m / 1000:.1f} s"
