"""The other apps on this server at a glance (server_apps.py): AdGuard Home, Immich, Paperless-ngx, qBittorrent, Ollama, the *arr apps.
Manager devices only.

  GET /v1/services     {services: [{id, name, what, up, code, ms, url, connected, state}], up, total}
                       url = the app's address on the home network; state = one short line ("up", "12 downloading", ...)
"""

from __future__ import annotations

import asyncio
import json
import urllib.request
from typing import Any, Callable

from fastapi import Depends

import server_apps
from host_monitor import network_identity
from server_app import CFG, app, manager_auth
from smart import integrations


def _adguard() -> str:
    import routes_adguard
    s = routes_adguard._ag().status()
    paused = " (paused)" if s.get("paused_ms") else ""
    return f"protection {'on' if s.get('protection') else 'off'}{paused}, {s.get('filter_lists', 0)} block lists"


def _immich() -> str:
    import routes_immich
    s = routes_immich.client().status()
    bits = [f"v{s['version']}"]
    if s.get("photos") is not None:
        bits.append(f"{s['photos']} photos, {s.get('videos', 0)} videos")
    if s.get("people") is not None:
        bits.append(f"{s['people']} people")
    return ", ".join(bits)


def _paperless() -> str:
    import routes_paperless
    s = routes_paperless.client().status()
    return f"{s.get('documents', 0)} documents" + (f", {s['pending']} waiting" if s.get("pending") else "")


def _qbit() -> str:
    import routes_torrents
    o = routes_torrents.client().overview()
    t = o["transfer"]
    return f"{o['downloading']} downloading, {o['seeding']} seeding, down {t['dl_speed'] // 1024} KiB/s, up {t['up_speed'] // 1024} KiB/s"


def _ollama_url() -> str:
    return str((CFG.get("local_ai") or {}).get("url") or "").rstrip("/")


def _ollama() -> str:
    base = _ollama_url() or "http://127.0.0.1:11434"
    with urllib.request.urlopen(base + "/api/tags", timeout=3) as r:  # noqa: S310 - the configured local address
        models = [m.get("name", "") for m in (json.loads(r.read(1 << 20)) or {}).get("models", [])]
    return f"{len(models)} model{'s' if len(models) != 1 else ''}" + (f": {', '.join(models[:4])}" if models else "")


def _arr(name: str) -> Callable[[], str]:
    def line() -> str:
        import routes_arr
        s = routes_arr.client(name).status()
        if name == "prowlarr":
            return f"{s.get('indexers_enabled', 0)} indexers, synced to {', '.join(s.get('apps') or []) or 'no apps'}"
        bits = [f"{s.get('queue', 0)} in queue"]
        if s.get("issues"):
            bits.append(f"{len(s['issues'])} warning{'s' if len(s['issues']) != 1 else ''}: {s['issues'][0]['message']}")
        return ", ".join(bits)
    return line


DETAIL: dict[str, Callable[[], str]] = {"adguard": _adguard, "immich": _immich, "paperless": _paperless, "qbittorrent": _qbit, "ollama": _ollama,
                                        **{a: _arr(a) for a in ("prowlarr", "radarr", "sonarr", "lidarr")}}


@app.get("/v1/services", dependencies=[Depends(manager_auth)])
async def services_overview() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(server_apps.overview, integrations.get, network_identity().get("ip", ""), DETAIL, _ollama_url())
