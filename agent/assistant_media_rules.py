"""Watching rules for the assistant (B3 dub radar, B4 season finished). Pure; the routes/rules feed them Jellyfin/Sonarr data.

B4 `finished_seasons(episodes, now)`: a season whose episodes are all >= 90 % watched (and whose last one was watched in the
    last 3 days) -> a For-now card {series, season, text, actions[next season, similar, free space]}.
B3 `dub_waiting(episodes)`: episodes of a series followed in dub that are on disk without the dub custom format
    (`score < 100`) -> the "waiting for dub" list; `new_dubs(before, after)` = episodes that just became dub.
episodes: [{series, season, episode, played_pct, last_played(epoch), dub(bool), score(int), has_file(bool), dub_followed(bool)}].
Tests: test_assistant_media_rules.py.
"""

from __future__ import annotations

import time
from typing import Any

DONE_PCT, RECENT_S = 90.0, 3 * 86400


def finished_seasons(episodes: list[dict[str, Any]], now: float | None = None) -> list[dict[str, Any]]:
    now = time.time() if now is None else now
    seasons: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for e in episodes:
        if e.get("has_file", True) and int(e.get("season") or 0) > 0:
            seasons.setdefault((str(e["series"]), int(e["season"])), []).append(e)
    out = []
    for (series, season), eps in seasons.items():
        if len(eps) < 2 or any(float(e.get("played_pct") or 0) < DONE_PCT for e in eps):
            continue
        last = max(float(e.get("last_played") or 0) for e in eps)
        if now - last > RECENT_S:
            continue
        out.append({"series": series, "season": season, "series_id": str(eps[0].get("series_id") or ""),
                    "key": f"season_done:{series}:{season}", "text": f"Finished {series} S{season}",
                    "actions": [{"id": "next_season", "label": "Next season"}, {"id": "similar", "label": "Similar shows"},
                                {"id": "free_space", "label": "Free the space (asks first)"}]})
    return sorted(out, key=lambda r: r["key"])


def dub_waiting(episodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: dict[str, list[int]] = {}
    for e in episodes:
        if e.get("dub_followed") and e.get("has_file") and not e.get("dub") and int(e.get("score") or 0) < 100:
            rows.setdefault(str(e["series"]), []).append(int(e.get("episode") or 0))
    return [{"series": s, "episodes": sorted(v), "text": f"{s}: {len(v)} episode{'s' if len(v) != 1 else ''} waiting for an English dub"}
            for s, v in sorted(rows.items())]


def new_dubs(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> list[str]:
    was = {(e["series"], e.get("season"), e.get("episode")) for e in before if not e.get("dub")}
    return [f"English dub of {e['series']} ep {e.get('episode')} is here" for e in after
            if e.get("dub") and (e["series"], e.get("season"), e.get("episode")) in was]
