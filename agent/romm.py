"""RomM integration (ROM manager). Read-only-ish library browsing + download links/save sync hooks.

This is a thin HTTP client around RomM's API. It is optional: when not configured, routes return
`connected: false` and the existing local retro library remains the source for handheld sync.
"""

from __future__ import annotations

import base64
import urllib.parse
import urllib.request
import uuid
from typing import Any

from integrations import Http


class Romm:
    def __init__(self, url: str, user: str = "", password: str = "", token: str = "", api_key: str = "") -> None:
        base = (url or "").rstrip("/")
        headers: dict[str, str] = {"Accept": "application/json"}
        # RomM deployments vary: bearer token, basic auth, or API key header. Send what is configured.
        if token:
            headers["Authorization"] = "Bearer " + token
        elif api_key:
            headers["Authorization"] = "Bearer " + api_key
            headers["X-API-Key"] = api_key
        elif user and password:   # 2026-12-06: RomM accepts HTTP Basic for its API (the agent's own RomM user)
            headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
        self.headers = headers
        self.http = Http(base + "/api", headers=headers, timeout=20)
        self.user = user
        self.password = password
        self.base = base

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        q = ""
        if params:
            clean = {k: v for k, v in params.items() if v not in (None, "", [])}
            if clean:
                q = "?" + urllib.parse.urlencode(clean, doseq=True)
        return self.http.call(path + q)

    def _abs(self, path: str) -> str:
        """RomM gives its own covers as /assets/... paths; the phone needs the full address."""
        p = str(path or "")
        return p if not p or p.startswith("http") else self.base + (p if p.startswith("/") else "/" + p)

    def heartbeat(self) -> dict[str, Any]:
        """Raises when RomM does not answer (the route then says ok: false with the reason)."""
        data = self._get("/heartbeat")
        if not isinstance(data, dict):
            data = {"value": data}
        return {"ok": True, "connected": True, "version": str(data.get("VERSION") or data.get("version") or data.get("romm_version") or ""), "raw": data}

    def platforms(self) -> list[dict[str, Any]]:
        data = self._get("/platforms")
        rows = data if isinstance(data, list) else (data.get("items") or data.get("data") or [])
        out = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            out.append({
                "id": r.get("id"),
                "slug": r.get("slug") or r.get("fs_slug") or r.get("name"),
                "name": r.get("name") or r.get("display_name") or r.get("slug") or "Platform",
                "rom_count": r.get("rom_count") or r.get("roms_count") or 0,
                "igdb_id": r.get("igdb_id"),
                "moby_id": r.get("moby_id"),
                "logo_path": r.get("url_logo") or r.get("logo_path") or "",
            })
        return out

    def roms(self, platform_id: Any = None, q: str = "", limit: int = 60, offset: int = 0) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": max(1, min(limit, 500)), "offset": max(0, offset)}
        if platform_id not in (None, "", 0, "0"):
            params["platform_id"] = platform_id
        if q:
            params["search_term"] = q
        data = self._get("/roms", params)
        items = data if isinstance(data, list) else (data.get("items") or data.get("data") or data.get("roms") or [])
        total = data.get("total") if isinstance(data, dict) else len(items)
        out = []
        for r in items:
            if not isinstance(r, dict):
                continue
            out.append({
                "id": r.get("id"),
                "name": r.get("name") or r.get("file_name") or "ROM",
                "file_name": r.get("file_name") or r.get("fs_name") or "",
                "platform_id": r.get("platform_id"),
                "platform_slug": r.get("platform_slug") or r.get("platform_fs_slug") or "",
                "size": r.get("file_size_bytes") or r.get("fs_size_bytes") or 0,
                "summary": (r.get("summary") or "")[:500],
                "cover": self._abs(r.get("url_cover") or r.get("path_cover_large") or r.get("path_cover_small") or ""),
                "url": r.get("url") or "",
                "download_path": f"/api/roms/{r.get('id')}/content/{urllib.parse.quote(str(r.get('file_name') or r.get('fs_name') or 'rom'))}" if r.get('id') else "",
                "has_manual": bool(r.get("has_manual")),
                "has_saves": bool(r.get("has_simple_single_file_saves") or r.get("user_saves")),
                "raw": None,
            })
        return {"items": out, "total": total or len(out), "offset": offset, "limit": limit}

    def rom(self, rom_id: Any) -> dict[str, Any]:
        data = self._get(f"/roms/{rom_id}")
        if not isinstance(data, dict):
            return {"id": rom_id}
        return data

    def download_url(self, rom_id: Any, file_name: str = "") -> str:
        name = file_name or "rom"
        return self.base + f"/api/roms/{rom_id}/content/{urllib.parse.quote(name)}"

    # ---- 2026-12-06: save bridge helpers (romm_sync.py) and the web player link
    def all_roms(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        offset = 0
        while True:
            data = self._get("/roms", {"limit": 500, "offset": offset})
            items = data if isinstance(data, list) else (data.get("items") or [])
            for r in items:
                if isinstance(r, dict):
                    out.append({"id": r.get("id"), "fs_name": r.get("fs_name") or r.get("file_name") or "",
                                "platform_fs_slug": r.get("platform_fs_slug") or r.get("platform_slug") or "",
                                "name": r.get("name") or ""})
            if len(items) < 500 or not isinstance(data, dict):
                return out
            offset += 500

    def saves(self, rom_id: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        data = self._get("/saves", {"rom_id": rom_id})
        rows = data if isinstance(data, list) else (data.get("items") or [])
        return [r for r in rows if isinstance(r, dict)]

    def saves_by_rom(self) -> dict[Any, list[dict[str, Any]]] | None:
        """Every save in one request, by ROM id. None when this RomM only answers per ROM, or gives them in pages."""
        try:
            rows = self._get("/saves")
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(rows, list) or not all(isinstance(r, dict) and "rom_id" in r for r in rows):
            return None
        out: dict[Any, list[dict[str, Any]]] = {}
        for r in rows:
            out.setdefault(r["rom_id"], []).append(r)
        return out

    def _raw(self, url: str, method: str = "GET", body: bytes | None = None, ctype: str = "") -> bytes:
        h = dict(self.headers)
        h["Accept"] = "*/*"
        if ctype:
            h["Content-Type"] = ctype
        req = urllib.request.Request(url, data=body, headers=h, method=method)
        with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310 - the configured RomM address
            return r.read(256 * 1024 * 1024)

    def save_bytes(self, save: dict[str, Any]) -> bytes:
        path = str(save.get("download_path") or "")
        if not path:
            path = f"/api/raw/assets/{save.get('file_path', '').strip('/')}/{save.get('file_name', '')}"
        return self._raw(self.base + (path if path.startswith("/") else "/" + path))

    def upload_save(self, rom_id: Any, file_name: str, data: bytes) -> None:  # noqa: ANN401
        b = uuid.uuid4().hex
        file_name = file_name.replace('"', "'").replace("\r", "").replace("\n", "")
        body = (f"--{b}\r\nContent-Disposition: form-data; name=\"saveFile\"; filename=\"{file_name}\"\r\n"
                f"Content-Type: application/octet-stream\r\n\r\n").encode() + data + f"\r\n--{b}--\r\n".encode()
        self._raw(self.base + f"/api/saves?rom_id={rom_id}&emulator=homelab", "POST", body, f"multipart/form-data; boundary={b}")

    def play_url(self, rom_id: Any) -> str:  # noqa: ANN401
        """RomM's own page with its in-browser player (EmulatorJS) for one game."""
        return f"{self.base}/rom/{rom_id}/ej"
