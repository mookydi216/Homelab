"""Put a new install back the way it was, from a backup's rebuild-lists.json (owner request 2026-11-23).

    agent.py rebuild-restore <rebuild-lists.json>            # dry run: shows what it would do, changes nothing
    agent.py rebuild-restore <rebuild-lists.json> --apply    # does it
    agent.py rebuild-restore <rebuild-lists.json> --apply --progress-only
                                                             # again later, once Jellyfin has found the films/episodes

What it does with --apply (each part is skipped if that service isn't set up yet, and nothing is ever deleted):
  manga      follow every series again (the server then downloads its chapters in the background)
  movies     add each film to Radarr (it searches for a download)
  series     add each series to Sonarr; anime keep the "anime" tag and type
  torrents   add every torrent that is not in qBittorrent yet (magnet link, same category)
  progress   reading positions (books + manga), followed manga details, Watched / long storage and media positions are
             written back - an existing file is merged, the newest position wins; Jellyfin films/episodes are marked
             watched and get their resume position, matched by name + year or series + season + episode
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from server_config import CONFIG_PATH

D = CONFIG_PATH.parent


def _merge_state(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Reading state: keep everything, and for each book/chapter the newer saved position."""
    out = dict(old)
    for k, v in new.items():
        if k == "pos" and isinstance(v, dict):
            pos = dict(old.get("pos") or {})
            for iid, p in v.items():
                if not isinstance(p, dict) or int(p.get("at") or 0) >= int((pos.get(iid) or {}).get("at") or 0):
                    pos[iid] = p
            out["pos"] = pos
        elif k not in out:
            out[k] = v
    return out


def _progress_files(files: dict[str, Any], apply: bool, log: list[str]) -> None:
    for rel, doc in files.items():
        target = D / rel
        if not target.resolve().is_relative_to(D.resolve()):
            continue   # never outside the agent folder
        if target.exists():
            try:
                cur = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cur = {}
            if rel == "manga.json":
                following = dict(cur.get("following") or {})
                for mid, e in (doc.get("following") or {}).items():
                    following.setdefault(mid, e)
                merged = {**doc, **cur, "following": following}
            elif rel == "longstore.json":
                merged = {"hidden": {k: {**(doc.get("hidden") or {}).get(k, {}), **(cur.get("hidden") or {}).get(k, {})}
                                     for k in set(doc.get("hidden") or {}) | set(cur.get("hidden") or {})},
                          "auto": {**(doc.get("auto") or {}), **(cur.get("auto") or {})}}
            else:
                merged = _merge_state(cur, doc)
            log.append(f"progress  merge {rel}")
        else:
            merged = doc
            log.append(f"progress  write {rel}")
        if apply:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(target.suffix + ".tmp")
            tmp.write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
            tmp.replace(target)


def _jellyfin(rows: list[dict[str, Any]], apply: bool, log: list[str]) -> None:
    try:
        import routes_jellyfin
        jf = routes_jellyfin.client()
        uid = jf._user_id()
    except Exception as e:  # noqa: BLE001
        log.append(f"jellyfin  skipped: {e}"[:120])
        return
    have: dict[tuple, str] = {}
    start = 0
    while True:
        page = jf.http.call(f"/Users/{uid}/Items?Recursive=true&IncludeItemTypes=Movie,Episode&StartIndex={start}&Limit=500") or {}
        items = page.get("Items") or []
        for i in items:
            if i.get("Type") == "Movie":
                have[("m", str(i.get("Name") or "").lower(), i.get("ProductionYear"))] = i["Id"]
            else:
                have[("e", str(i.get("SeriesName") or "").lower(), i.get("ParentIndexNumber"), i.get("IndexNumber"))] = i["Id"]
        start += len(items)
        if not items or start >= int(page.get("TotalRecordCount") or 0):
            break
    found = missing = 0
    for r in rows:
        key = (("m", str(r.get("name") or "").lower(), r.get("year")) if r.get("type") == "Movie"
               else ("e", str(r.get("series") or "").lower(), r.get("season"), r.get("episode")))
        iid = have.get(key)
        if not iid:
            missing += 1
            continue
        found += 1
        if apply:
            try:
                if r.get("played"):
                    jf.set_played(iid, True)
                elif r.get("position_s"):
                    jf.http.call(f"/Users/{uid}/Items/{iid}/UserData",
                                 {"PlaybackPositionTicks": int(r["position_s"]) * 10_000_000}, method="POST")
            except Exception:  # noqa: BLE001
                pass
    log.append(f"jellyfin  {found} films/episodes matched" + (f", {missing} not in Jellyfin yet (run --progress-only later)" if missing else ""))


def restore(path: str, apply: bool = False, progress_only: bool = False) -> list[str]:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    cats = doc.get("categories") or {}
    prog = doc.get("progress") or {}
    log: list[str] = [f"rebuild list version {doc.get('version')} from {doc.get('generated_at')}" + ("" if apply else "  (dry run)")]
    if not progress_only:
        try:
            import manga
            known = set((manga._st.get("following") or {}).keys())
            todo = [m for m in cats.get("manga") or [] if m.get("mid") and m["mid"] not in known]
            log.append(f"manga     follow {len(todo)} series")
            if apply:
                for m in todo:
                    try:
                        manga.follow(m["mid"], m.get("title") or "")
                    except Exception as e:  # noqa: BLE001
                        log.append(f"          {m.get('title')}: {e}"[:120])
        except Exception as e:  # noqa: BLE001
            log.append(f"manga     skipped: {e}"[:120])
        try:
            import routes_arr
            for app_name, rows, idkey in (("radarr", cats.get("movies") or [], "tmdbId"), ("sonarr", cats.get("series") or [], "tvdbId")):
                c = routes_arr.client(app_name)
                existing = {int(x.get(idkey) or 0) for x in c.all()}
                todo = [r for r in rows if r.get(idkey) and int(r[idkey]) not in existing]
                log.append(f"{app_name:9} add {len(todo)}")
                if apply:
                    for r in todo:
                        try:
                            tags = ["anime"] if "anime" in [str(t).lower() for t in (r.get("tags") or [])] else None
                            c.add(int(r[idkey]), tags=tags) if app_name == "sonarr" else c.add(int(r[idkey]))
                        except Exception as e:  # noqa: BLE001
                            log.append(f"          {r.get('title')}: {e}"[:120])
        except Exception as e:  # noqa: BLE001
            log.append(f"arr       skipped: {e}"[:120])
        try:
            import routes_torrents
            tc = routes_torrents.client()
            hashes = {str(t.get("hash")).lower() for t in tc.torrents()}
            todo = [t for t in cats.get("torrents") or [] if t.get("magnet") and str(t.get("hash")).lower() not in hashes]
            log.append(f"torrents  add {len(todo)}")
            if apply:
                for t in todo:
                    try:
                        tc.add([t["magnet"]], None, str(t.get("category") or ""))
                    except Exception:  # noqa: BLE001
                        pass
        except Exception as e:  # noqa: BLE001
            log.append(f"torrents  skipped: {e}"[:120])
    _progress_files(prog.get("files") or {}, apply, log)
    _jellyfin(prog.get("jellyfin") or [], apply, log)
    return log


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    for line in restore(argv[0], apply="--apply" in argv, progress_only="--progress-only" in argv):
        print(line)
    if "--apply" not in argv:
        print("Nothing was changed. Add --apply to do it.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
