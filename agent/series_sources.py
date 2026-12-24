"""L2: when Sonarr/Radarr find no release, search Prowlarr under every alternative name and say what was tried.

`name_variants(title, season)` builds the search names (plain, "S2", "2nd Season", "Season 2", "Part 2", year dropped, punctuation
stripped). `resolve(variants, search, dub)` runs `search(name)` for each until a row appears (dub wanted -> rows saying dub/dual
first), returning {ok, source: the name that worked, result: rows, tried: [{name, ok, why}]} so the series page can show
"no source found anywhere - names tried: ...". Pure logic; the route supplies Prowlarr's `find`.
"""

from __future__ import annotations

import re
from typing import Any, Callable

import assistant_lifestyle as life

_ORD = {1: "1st", 2: "2nd", 3: "3rd"}


def name_variants(title: str, season: int = 1, alt_names: list[str] | None = None) -> list[str]:
    base = [title.strip()] + [a.strip() for a in (alt_names or []) if a and a.strip()]
    out: list[str] = []
    for b in base:
        clean = re.sub(r"\s*\(\d{4}\)\s*$", "", b)
        clean = re.sub(r"[^\w\s'-]", " ", clean).strip()
        clean = re.sub(r"\s+", " ", clean)
        forms = [clean]
        if season > 1:
            forms = [f"{clean} S{season:02d}", f"{clean} {_ORD.get(season, str(season) + 'th')} Season", f"{clean} Season {season}",
                     f"{clean} Part {season}", f"{clean} {season}"]
        for f in forms:
            if f and f not in out:
                out.append(f)
    return out[:12]


def _dubbed(r: dict[str, Any]) -> bool:
    return bool(re.search(r"\b(dub|dual[- ]audio|english[- ]dub|multi)\b", str(r.get("title") or r.get("name") or ""), re.I))


def resolve(variants: list[str], search: Callable[[str], list[dict[str, Any]]], dub: bool = False) -> dict[str, Any]:
    def step(name: str) -> Callable[[], Any]:
        def go() -> Any:  # noqa: ANN401
            rows = [r for r in search(name) or [] if r.get("seeders") is None or int(r["seeders"]) > 0]   # Usenet has none
            if dub:
                rows = sorted(rows, key=lambda r: not _dubbed(r))
                if rows and not _dubbed(rows[0]):
                    return None          # a dub follow only counts a release that says dub / dual audio
            return rows[:15] or None
        return go
    return life.run_chain([(v, step(v)) for v in variants])
