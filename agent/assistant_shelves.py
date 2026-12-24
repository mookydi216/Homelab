"""Round 4 #11 auto-curated shelves from what is in the Jellyfin library and what has been watched. Pure logic on raw Jellyfin items
(`RunTimeTicks`, `Genres`, `CommunityRating`, `UserData.Played`, `UserData.PlayedPercentage`, `UnplayedItemCount`); read-only, nothing is created in Jellyfin.
"""

from __future__ import annotations

from typing import Any

TICKS_MIN = 600_000_000          # Jellyfin ticks per minute
COMFORT = {"Comedy", "Animation", "Family", "Romance", "Music", "Fantasy"}


def _row(i: dict[str, Any], note: str = "") -> dict[str, Any]:
    return {"id": i.get("Id", ""), "title": i.get("Name", ""), "year": i.get("ProductionYear") or 0, "note": note,
            "rating": round(float(i.get("CommunityRating") or 0), 1)}


def shelves(movies: list[dict[str, Any]], series: list[dict[str, Any]], per_shelf: int = 12) -> list[dict[str, Any]]:
    unplayed = [m for m in movies if not (m.get("UserData") or {}).get("Played")]
    short = sorted((m for m in unplayed if 0 < (m.get("RunTimeTicks") or 0) <= 90 * TICKS_MIN), key=lambda m: m.get("RunTimeTicks") or 0)
    comfort = sorted((m for m in unplayed if COMFORT & set(m.get("Genres") or []) and float(m.get("CommunityRating") or 0) >= 6.5),
                     key=lambda m: -float(m.get("CommunityRating") or 0))
    started = [s for s in series if (s.get("UserData") or {}).get("UnplayedItemCount", 0) > 0 and (s.get("UserData") or {}).get("PlayedPercentage", 0) > 0]
    started.sort(key=lambda s: (s.get("UserData") or {}).get("UnplayedItemCount", 99))
    out = [
        {"name": "Short films under 90 minutes", "items": [_row(m, f"{int((m['RunTimeTicks'] or 0) / TICKS_MIN)} min") for m in short[:per_shelf]]},
        {"name": "Rainy-day comfort", "items": [_row(m, ", ".join(sorted(COMFORT & set(m.get("Genres") or [])))) for m in comfort[:per_shelf]]},
        {"name": "Series to finish", "items": [_row(s, f"{(s.get('UserData') or {}).get('UnplayedItemCount')} episodes left") for s in started[:per_shelf]]},
    ]
    return [s for s in out if s["items"]]
