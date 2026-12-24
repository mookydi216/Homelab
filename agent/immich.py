"""Immich (v3 API, checked against the installed server's /api/spec.json): the people Immich found in the photos -
list them with how many photos each is in, name one, merge two that are the same person, and their thumbnails.

Signs in with an API key (`x-api-key`). Ids are checked to be UUIDs before they go into an Immich path.
"""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from integrations import Http

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
COUNT_TTL = 600.0


def check_id(pid: str) -> str:
    if not UUID_RE.match(str(pid or "")):
        raise ValueError("not an Immich id")
    return pid


class Immich:
    def __init__(self, url: str, api_key: str, http: Http | None = None) -> None:
        self.http = http or Http(url.rstrip("/") + "/api", {"x-api-key": api_key}, timeout=15)
        self._counts: dict[str, tuple[float, int]] = {}

    def status(self) -> dict[str, Any]:
        v = self.http.call("/server/version")
        out: dict[str, Any] = {"version": f"{v.get('major')}.{v.get('minor')}.{v.get('patch')}", "ok": True}
        try:
            st = self.http.call("/server/statistics")  # admin keys only
            out.update(photos=st.get("photos"), videos=st.get("videos"), usage=st.get("usage"))
        except Exception:  # noqa: BLE001
            pass
        try:
            p = self.http.call("/people?size=1&withHidden=true")
            out.update(people=p.get("total"), hidden=p.get("hidden"))
        except Exception:  # noqa: BLE001
            pass
        return out

    def _count(self, pid: str) -> int | None:
        hit = self._counts.get(pid)
        if hit and time.time() - hit[0] < COUNT_TTL:
            return hit[1]
        try:
            n = int((self.http.call(f"/people/{pid}/statistics") or {}).get("assets", 0))
        except Exception:  # noqa: BLE001
            return None
        self._counts[pid] = (time.time(), n)
        return n

    def people(self, page: int = 1, size: int = 100, hidden: bool = False, counts: bool = True, name: str = "") -> dict[str, Any]:
        q = f"/people?page={max(1, int(page))}&size={max(1, min(int(size), 500))}&withHidden={'true' if hidden else 'false'}"
        if name.strip():
            from urllib.parse import quote
            q += "&name=" + quote(name.strip())
        r = self.http.call(q)
        rows = [{"id": p["id"], "name": p.get("name", ""), "hidden": bool(p.get("isHidden")), "favorite": bool(p.get("isFavorite")),
                 "birth_date": p.get("birthDate"), "thumb": f"/v1/immich/people/{p['id']}/thumb"} for p in r.get("people") or []]
        if counts and rows:
            with ThreadPoolExecutor(max_workers=8) as ex:
                for row, n in zip(rows, ex.map(lambda x: self._count(x["id"]), rows)):
                    row["faces"] = n
        return {"people": rows, "total": r.get("total", len(rows)), "hidden": r.get("hidden", 0), "more": bool(r.get("hasNextPage"))}

    def thumb(self, pid: str) -> tuple[bytes, str]:
        return self.http.raw(f"/people/{check_id(pid)}/thumbnail", headers={"Accept": "image/*"})

    def asset_thumb(self, aid: str, size: str = "thumbnail") -> tuple[bytes, str]:
        size = size if size in ("thumbnail", "preview") else "thumbnail"
        return self.http.raw(f"/assets/{check_id(aid)}/thumbnail?size={size}", headers={"Accept": "image/*"})

    def rename(self, pid: str, name: str) -> dict[str, Any]:
        name = str(name or "").strip()
        if len(name) > 200:
            raise ValueError("that name is too long")
        p = self.http.call(f"/people/{check_id(pid)}", {"name": name}, "PUT")
        return {"id": p.get("id", pid), "name": p.get("name", name)}

    def set_hidden(self, pid: str, hidden: bool) -> dict[str, Any]:
        p = self.http.call(f"/people/{check_id(pid)}", {"isHidden": bool(hidden)}, "PUT")
        return {"id": p.get("id", pid), "hidden": bool(p.get("isHidden", hidden))}

    def assets(self, pid: str, size: int = 60, cursor: str = "") -> dict[str, Any]:
        body: dict[str, Any] = {"personIds": [check_id(pid)], "size": max(1, min(int(size), 250)), "order": "desc"}
        if cursor:
            body["cursor"] = cursor
        r = (self.http.call("/search/metadata", body, "POST") or {}).get("assets") or {}
        items = [{"id": a["id"], "type": a.get("type", ""), "name": a.get("originalFileName", ""), "taken": a.get("localDateTime") or a.get("fileCreatedAt"),
                  "thumb": f"/v1/immich/assets/{a['id']}/thumb"} for a in r.get("items") or []]
        return {"assets": items, "total": r.get("total"), "next": r.get("nextCursor") or r.get("nextPage") or ""}

    def merge(self, into: str, ids: list[str]) -> dict[str, Any]:
        """Merge the people `ids` into `into` (their faces become that person)."""
        ids = [check_id(i) for i in ids if i and i != into]
        if not ids:
            raise ValueError("choose at least one other person to merge")
        r = self.http.call(f"/people/{check_id(into)}/merge", {"ids": ids}, "POST") or []
        self._counts.pop(into, None)
        return {"into": into, "merged": [x.get("id") for x in r if x.get("success")],
                "failed": [{"id": x.get("id"), "error": x.get("error") or x.get("errorMessage")} for x in r if not x.get("success")]}


# --------------------------------------------------------------------------- status helpers
def person_line(person: dict[str, Any]) -> str:
    """One line for an Immich person: name, face count and hidden / favourite flags."""
    p = person or {}
    name = str(p.get("name") or "").strip() or "Unnamed"
    faces = p.get("faces")
    line = f"{name} - {faces if faces is not None else '?'} face{'s' if faces != 1 else ''}"
    flags = []
    if p.get("favorite"):
        flags.append("favourite")
    if p.get("hidden"):
        flags.append("hidden")
    return line + (" (" + ", ".join(flags) + ")" if flags else "")


def people_summary(result: dict[str, Any]) -> dict[str, Any]:
    """A status card for the people list: total, shown here and hidden."""
    r = result or {}
    rows = r.get("people") or []
    shown = sum(1 for p in rows if not p.get("hidden"))
    total = int(r.get("total") or 0)
    return {"total": total, "shown": shown, "hidden": int(r.get("hidden") or 0),
            "text": f"{shown} shown of {total} people" + (" (more)" if r.get("more") else "")}


def usage_text(gb: float | None) -> str:
    """A plain storage size for the Immich status card."""
    if gb is None:
        return "unknown"
    v = float(gb)
    return f"{v:.1f} GB" if v >= 1 else f"{v * 1024:.0f} MB"


def status_line(status: dict[str, Any]) -> str:
    """One-line Immich health: version, photos and people counts."""
    s = status or {}
    bits = [f"Immich {s.get('version') or '?'}"]
    if s.get("photos") is not None:
        bits.append(f"{int(s['photos'])} photos")
    if s.get("people") is not None:
        bits.append(f"{int(s['people'])} people")
    return " · ".join(bits)


def merge_line(result: dict[str, Any]) -> str:
    """One line for a person-merge result: how many faces merged and any failures."""
    r = result or {}
    merged = len(r.get("merged") or [])
    failed = len(r.get("failed") or [])
    line = f"{merged} person{'s' if merged != 1 else ''} merged"
    return line + (f", {failed} failed" if failed else "")
