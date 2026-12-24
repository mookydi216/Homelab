"""The owner's 👍 / 👎 ratings (assistant.db `ratings`, owner 2026-11-30) turned into rules every picker uses:

- disliked  -> never suggested (For You, Similar, the assistant's suggestions and auto actions)
- liked     -> protected from clean-up (long-storage delete asks for force; autopilots call `protected`)
               and its look-alikes go first in For You ("Because you liked X")

Ratings are matched by key (Jellyfin id, book id, ...) and by normalised title, so a film rated on the Jellyfin page
is also known on the Radarr / For You side where the key differs.
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable, Iterable

# rating kind -> the picker kinds it speaks for
GROUPS = {"movie": ("movies",), "series": ("tv", "anime", "anime_new"), "anime": ("anime", "anime_new", "tv"),
          "book": ("books",), "book_series": ("books",), "audiobook": ("books",), "manga": ("manga",),
          "music": ("music",)}
_CACHE: dict[str, Any] = {"at": 0.0, "rows": []}
TTL_S = 30.0


def norm(title: str) -> str:
    t = re.sub(r"\(\s*\d{4}\s*\)", " ", str(title or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def _rows(source: Callable[[], list[dict[str, Any]]] | None = None) -> list[dict[str, Any]]:
    if source is not None:
        return list(source())
    now = time.time()
    if now - _CACHE["at"] < TTL_S:
        return _CACHE["rows"]
    try:
        import routes_assistant
        rows = routes_assistant.db.ratings()
    except Exception:  # noqa: BLE001 - no assistant (tests, old installs): no ratings
        rows = []
    _CACHE.update(at=now, rows=rows)
    return rows


def invalidate() -> None:
    _CACHE["at"] = 0.0


class Taste:
    def __init__(self, rows: Iterable[dict[str, Any]]) -> None:
        self.rows = [r for r in rows if int(r.get("rating") or 0) != 0]
        self._index = [(int(r["rating"]), GROUPS.get(str(r.get("kind")), ()), str(r.get("key")), norm(r.get("title") or ""), r)
                       for r in self.rows]

    @classmethod
    def load(cls, source: Callable[[], list[dict[str, Any]]] | None = None) -> "Taste":
        return cls(_rows(source))

    def _match(self, rating: int, picker_kind: str = "", key: str = "", title: str = "") -> dict[str, Any] | None:
        nt = norm(title)
        for rated, kinds, rkey, rtitle, r in self._index:
            if rated == rating and (not picker_kind or picker_kind in kinds) and ((key and rkey == str(key)) or (nt and rtitle == nt)):
                return r
        return None

    def disliked(self, picker_kind: str = "", key: str = "", title: str = "") -> bool:
        return self._match(-1, picker_kind, key, title) is not None

    def protected(self, picker_kind: str = "", key: str = "", title: str = "") -> bool:
        """Liked: no automatic clean-up may delete, archive or downgrade it."""
        return self._match(1, picker_kind, key, title) is not None

    def liked_titles(self, picker_kind: str, limit: int = 3) -> list[str]:
        rows = [r for r in self.rows if int(r["rating"]) == 1 and picker_kind in GROUPS.get(str(r.get("kind")), ())]
        rows.sort(key=lambda r: -float(r.get("ts") or 0))
        return [str(r.get("title") or "") for r in rows if r.get("title")][:limit]

    def apply(self, rows: list[dict[str, Any]], picker_kind: str,
              similar: Callable[[str], list[dict[str, Any]] | None] | None = None) -> list[dict[str, Any]]:
        """Drop disliked rows; rows that look like a liked title move to the front with a "Because you liked" note."""
        out = [r for r in rows if not self.disliked(picker_kind, str(r.get("key") or ""), str(r.get("title") or ""))]
        if similar is None:
            return out
        front: dict[str, str] = {}
        for liked in self.liked_titles(picker_kind):
            for s in similar(liked) or []:
                front.setdefault(norm(str(s.get("title") or "")), liked)
        if not front:
            return out
        boosted, rest = [], []
        for r in out:
            why = front.get(norm(str(r.get("title") or "")))
            if why and norm(why) != norm(str(r.get("title") or "")):
                boosted.append(dict(r, why=f"Because you liked {why}"))
            else:
                rest.append(r)
        return boosted + rest
