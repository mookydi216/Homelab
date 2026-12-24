"""Automatic intro finder (owner 2026-11-30: "Skip intro" on every episode; Jellyfin 12.4 has no Intro Skipper build).

Per season: the first minutes of each episode's audio are fingerprinted with ffmpeg's chromaprint muxer, then every
episode is compared with its neighbours. The opening song is the longest stretch (15-150 s) that sounds the same in
two episodes, wherever it starts (cold opens differ per episode). Results live in `intros.json` keyed by Jellyfin
item id:  {"start": s, "end": s}  or  {"none": true}  when the season was checked and this episode has no intro.

Work order: episodes the phone just opened (their season is queued at once) first; then, between 01:00 and 07:00,
every season not checked yet, newest first. One ffmpeg at a time, niced and idle-I/O, so the encoder and Jellyfin
keep the machine. Fingerprints are cached on the big disk, so a new episode only costs one ffmpeg run.
"""

from __future__ import annotations

import collections
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np

FRAME_S = 4096 / 11025 / 3          # chromaprint's step (~0.124 s per 32-bit value)
MAX_BITS = 6                         # values this close (Hamming) count as "the same sound"
GAP_S = 3.5                          # a short mismatch (dialogue over the song) does not end a run
MIN_S, MAX_S = 15.0, 150.0           # an opening is longer than a jingle and shorter than a recap
WINDOW_S = 600                       # look at most this far into an episode ...
WINDOW_FRAC = 0.45                   # ... and never past this part of its runtime (credits/previews repeat too)
NEIGHBOURS = 2                       # compare with this many episodes on each side
NIGHT = (1, 7)                       # the full sweep runs from 01:00 to 07:00


def _popcount(x: np.ndarray) -> np.ndarray:
    if hasattr(np, "bitwise_count"):
        return np.bitwise_count(x)
    return np.unpackbits(x.view(np.uint8)).reshape(-1, 32).sum(1)


def _index(fp: np.ndarray) -> dict[int, list[int]]:
    idx: dict[int, list[int]] = collections.defaultdict(list)
    for j, v in enumerate(fp.tolist()):
        if v:  # silence fingerprints to 0 in every episode: never an anchor
            idx[v].append(j)
    return idx


def match(a: np.ndarray, b: np.ndarray, b_idx: dict[int, list[int]] | None = None,
          min_s: float = MIN_S, max_s: float = MAX_S) -> tuple[float, float, float, float] | None:
    """The longest shared stretch of a and b as (a_start, a_end, b_start, b_end) seconds, or None."""
    if len(a) == 0 or len(b) == 0:
        return None
    b_idx = b_idx if b_idx is not None else _index(b)
    shifts: collections.Counter[int] = collections.Counter()
    for i, v in enumerate(a.tolist()):
        for j in b_idx.get(v, ()):
            shifts[i - j] += 1
    gap = int(GAP_S / FRAME_S)
    best: tuple[float, float, float, float, float] | None = None
    for sh, count in shifts.most_common(8):
        if count < 4:
            break
        i0, j0 = max(0, sh), max(0, -sh)
        n = min(len(a) - i0, len(b) - j0)
        if n <= 0:
            continue
        hits = np.flatnonzero(_popcount(a[i0:i0 + n] ^ b[j0:j0 + n]) <= MAX_BITS).tolist()
        if not hits:
            continue
        start = prev = hits[0]
        for h in hits[1:] + [None]:
            if h is not None and h - prev <= gap:
                prev = h
                continue
            length = (prev - start + 1) * FRAME_S
            if min_s <= length <= max_s and (best is None or length > best[0]):
                best = (length, (i0 + start) * FRAME_S, (i0 + prev + 1) * FRAME_S,
                        (j0 + start) * FRAME_S, (j0 + prev + 1) * FRAME_S)
            if h is not None:
                start = prev = h
    return best[1:] if best else None


def pick(candidates: list[tuple[float, float]], tol: float = 5.0) -> tuple[float, float] | None:
    """The segment most comparisons agree on (start and end within tol seconds); ties go to the longest."""
    if not candidates:
        return None

    def support(c: tuple[float, float]) -> int:
        return sum(1 for d in candidates if abs(d[0] - c[0]) <= tol and abs(d[1] - c[1]) <= tol)
    return max(candidates, key=lambda c: (support(c), c[1] - c[0]))


def season_intros(fps: list[np.ndarray]) -> list[tuple[float, float] | None | bool]:
    """For each episode (in season order): (start, end), False = compared enough and none found, None = unknown."""
    idx = [_index(f) for f in fps]
    cands: list[list[tuple[float, float]]] = [[] for _ in fps]
    compared = [0] * len(fps)
    for x in range(len(fps)):
        for y in range(x + 1, min(len(fps), x + 1 + NEIGHBOURS)):
            if len(fps[x]) == 0 or len(fps[y]) == 0:
                continue
            compared[x] += 1
            compared[y] += 1
            m = match(fps[x], fps[y], idx[y])
            if m:
                cands[x].append((m[0], m[1]))
                cands[y].append((m[2], m[3]))
    out: list[tuple[float, float] | None | bool] = []
    for k in range(len(fps)):
        p = pick(cands[k])
        if p:
            out.append((round(p[0], 2), round(p[1], 2)))
        elif compared[k] >= 2 or (compared[k] >= 1 and len(fps) == 2):
            out.append(False)
        else:
            out.append(None)
    return out


CREDITS_FRAC, CREDITS_MAX_S = 0.25, 360.0     # B1: look at the last min(6 min, 25 %) of an episode


def tail_window(runtime_s: float) -> float:
    """How many seconds from the end to fingerprint for the ending song."""
    return max(0.0, min(CREDITS_MAX_S, runtime_s * CREDITS_FRAC))


def season_credits(tails: list[np.ndarray], runtimes: list[float]) -> list[dict[str, float] | None | bool]:
    """B1: the shared ending song per episode as {"start", "end"} in episode seconds; False = none, None = unknown.

    `tails[i]` is the fingerprint of the last tail_window(runtimes[i]) seconds of episode i."""
    out: list[dict[str, float] | None | bool] = []
    for k, r in enumerate(season_intros(tails)):
        if isinstance(r, tuple):
            off = max(0.0, runtimes[k] - len(tails[k]) * FRAME_S)
            out.append({"start": round(off + r[0], 2), "end": round(off + r[1], 2)})
        else:
            out.append(r)
    return out


def find_recap(head: np.ndarray, prev: np.ndarray, opening: tuple[float, float] | None = None) -> tuple[float, float] | None:
    """B2: a stretch at the start of this episode that already played in the previous one (a "previously on" recap).

    `head` = this episode's first minutes, `prev` = the previous episode's body+tail. A match that overlaps this episode's own
    opening song is the opening (it repeats in every episode), not a recap, and is ignored."""
    m = match(head, prev, min_s=8.0, max_s=120.0)
    if not m:
        return None
    start, end = m[0], m[1]
    if opening and start < opening[1] and end > opening[0]:
        return None
    return (round(start, 2), round(end, 2))


def fingerprint(path: Path, seconds: float, timeout: float = 300) -> np.ndarray:
    cmd = ["nice", "-n", "19", "ionice", "-c", "3", "ffmpeg", "-nostdin", "-v", "error", "-i", str(path),
           "-t", str(int(seconds)), "-map", "0:a:0", "-ac", "1", "-ar", "11025",
           "-f", "chromaprint", "-fp_format", "raw", "-"]
    r = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or b"").decode("utf-8", "replace").strip()[-300:] or f"ffmpeg rc={r.returncode}")
    return np.frombuffer(r.stdout[: len(r.stdout) // 4 * 4], dtype="<u4").astype(np.uint32)


def fingerprint_tail(path: Path, seconds: float, timeout: float = 300) -> np.ndarray:
    """Fingerprint of the LAST `seconds` of an episode (ending song, B1)."""
    cmd = ["nice", "-n", "19", "ionice", "-c", "3", "ffmpeg", "-nostdin", "-v", "error", "-sseof", f"-{int(seconds)}", "-i", str(path),
           "-map", "0:a:0", "-ac", "1", "-ar", "11025", "-f", "chromaprint", "-fp_format", "raw", "-"]
    r = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or b"").decode("utf-8", "replace").strip()[-300:] or f"ffmpeg rc={r.returncode}")
    return np.frombuffer(r.stdout[: len(r.stdout) // 4 * 4], dtype="<u4").astype(np.uint32)


class IntroFinder:
    def __init__(self, state: Path, fp_dir: Path, jf: Callable[[], Any], host_path: Callable[[str], Path | None],
                 log: Callable[[str], None] = print, enabled: bool = True,
                 fingerprinter: Callable[[Path, float], np.ndarray] = fingerprint,
                 clock: Callable[[], float] = time.time,
                 tail_fingerprinter: Callable[[Path, float], np.ndarray] | None = fingerprint_tail) -> None:
        self.tail_fingerprinter = tail_fingerprinter      # None = credits / recap are not looked for
        self.state_path, self.fp_dir, self.jf, self.host_path, self.log = Path(state), Path(fp_dir), jf, host_path, log
        self.enabled, self.fingerprinter, self.clock = enabled, fingerprinter, clock
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._queue: collections.OrderedDict[str, None] = collections.OrderedDict()  # item ids the phone opened
        self.busy = ""
        self.last_error = ""
        self.state = self._load()

    # ------------------------------------------------------------------ state
    def _load(self) -> dict[str, Any]:
        try:
            d = json.loads(self.state_path.read_text())
            if isinstance(d, dict):
                d.setdefault("items", {})
                d.setdefault("seasons", {})
                return d
        except (OSError, ValueError):
            pass
        return {"items": {}, "seasons": {}, "sweep_day": ""}

    def _save(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        with self._lock:
            data = json.dumps(self.state, separators=(",", ":"))
        tmp.write_text(data)
        tmp.replace(self.state_path)

    def lookup(self, iid: str) -> dict[str, Any] | None:
        with self._lock:
            r = self.state["items"].get(str(iid))
        if not r:
            return None
        out: dict[str, Any] = {"none": True} if r.get("none") else {"start": float(r["start"]), "end": float(r["end"])}
        for k in ("credits", "recap"):          # 2026-12-02 (B1/B2): the ending song and the "previously on" recap
            if isinstance(r.get(k), dict):
                out[k] = r[k]
        return out

    def request(self, iid: str) -> None:
        """The phone opened an episode we know nothing about: do its season next."""
        if not self.enabled or not iid:
            return
        with self._lock:
            if str(iid) in self.state["items"] or str(iid) in self._queue:
                return
            self._queue[str(iid)] = None
            while len(self._queue) > 200:
                self._queue.popitem(last=False)
        self._wake.set()

    def status(self) -> dict[str, Any]:
        with self._lock:
            items = self.state["items"]
            found = sum(1 for v in items.values() if not v.get("none"))
            return {"enabled": self.enabled, "busy": self.busy, "queued": len(self._queue), "episodes": len(items),
                    "with_intro": found, "without_intro": len(items) - found, "seasons": len(self.state["seasons"]),
                    "sweep_day": self.state.get("sweep_day", ""), "last_error": self.last_error}

    # ------------------------------------------------------------------ work
    def _episodes(self, season_id: str, series_id: str) -> list[dict[str, Any]]:
        c = self.jf()
        uid = c._user_id()
        r = c.http.call(f"/Shows/{series_id}/Episodes?userId={uid}&seasonId={season_id}&isMissing=false"
                        "&fields=Path,MediaSources")
        eps = [e for e in r.get("Items", []) if e.get("LocationType") != "Virtual" and e.get("Path")]
        eps.sort(key=lambda e: (int(e.get("ParentIndexNumber") or 0), int(e.get("IndexNumber") or 0)))
        return eps

    def _fp(self, ep: dict[str, Any]) -> np.ndarray:
        iid = str(ep.get("Id"))
        cache = self.fp_dir / f"{iid}.u32"
        if cache.is_file():
            return np.fromfile(cache, dtype="<u4").astype(np.uint32)
        path = self.host_path(str(ep.get("Path") or ""))
        if path is None or not path.is_file():
            return np.zeros(0, dtype=np.uint32)
        runtime = int(ep.get("RunTimeTicks") or 0) / 10_000_000
        seconds = min(WINDOW_S, runtime * WINDOW_FRAC) if runtime > 0 else WINDOW_S
        fp = self.fingerprinter(path, max(60.0, seconds))
        self.fp_dir.mkdir(parents=True, exist_ok=True)
        fp.astype("<u4").tofile(cache)
        return fp

    def _tail_fp(self, ep: dict[str, Any]) -> np.ndarray:
        iid = str(ep.get("Id"))
        cache = self.fp_dir / f"{iid}.tail.u32"
        if cache.is_file():
            return np.fromfile(cache, dtype="<u4").astype(np.uint32)
        runtime = int(ep.get("RunTimeTicks") or 0) / 10_000_000
        path = self.host_path(str(ep.get("Path") or ""))
        if self.tail_fingerprinter is None or runtime <= 0 or path is None or not path.is_file():
            return np.zeros(0, dtype=np.uint32)
        fp = self.tail_fingerprinter(path, max(60.0, tail_window(runtime)))
        self.fp_dir.mkdir(parents=True, exist_ok=True)
        fp.astype("<u4").tofile(cache)
        return fp

    def _credits_and_recaps(self, eps: list[dict[str, Any]], fps: list[np.ndarray], res: list[Any]) -> tuple[list[Any], list[Any]]:
        """B1 credits (shared ending song) and B2 recaps (the start of an episode that replays the previous one's end)."""
        if self.tail_fingerprinter is None:
            return [None] * len(eps), [None] * len(eps)
        tails = []
        for e in eps:
            try:
                tails.append(self._tail_fp(e))
            except Exception as ex:  # noqa: BLE001
                self.last_error = f"{e.get('Path')}: {ex}"
                tails.append(np.zeros(0, dtype=np.uint32))
        runtimes = [int(e.get("RunTimeTicks") or 0) / 10_000_000 for e in eps]
        credits = season_credits(tails, runtimes)
        recaps: list[Any] = [None] * len(eps)
        for i in range(1, len(eps)):
            if len(fps[i]) and len(tails[i - 1]):
                opening = res[i] if isinstance(res[i], tuple) else None
                recaps[i] = find_recap(fps[i], tails[i - 1], opening)
        return credits, recaps

    def process_season(self, season_id: str, series_id: str, label: str = "") -> int:
        eps = self._episodes(season_id, series_id)
        if len(eps) < 2:
            with self._lock:
                self.state["seasons"][season_id] = {"ts": self.clock(), "n": len(eps)}
            self._save()
            return 0
        self.busy = label or season_id
        fps = []
        for e in eps:
            try:
                fps.append(self._fp(e))
            except Exception as ex:  # noqa: BLE001 - one bad file must not stop the season
                self.last_error = f"{e.get('Path')}: {ex}"
                fps.append(np.zeros(0, dtype=np.uint32))
        res = season_intros(fps)
        credits, recaps = self._credits_and_recaps(eps, fps, res)
        n = 0
        with self._lock:
            for e, r, cr, rc in zip(eps, res, credits, recaps):
                iid = str(e.get("Id"))
                if r is None:
                    self.state["items"].pop(iid, None)
                    continue
                self.state["items"][iid] = {"none": True} if r is False else {"start": r[0], "end": r[1]}
                if r is not False:
                    n += 1
                if isinstance(cr, dict):
                    self.state["items"][iid]["credits"] = cr
                if rc:
                    self.state["items"][iid]["recap"] = {"start": rc[0], "end": rc[1]}
            self.state["seasons"][season_id] = {"ts": self.clock(), "n": len(eps)}
        self._save()
        self.log(f"intro finder: {label or season_id}: {n}/{len(eps)} episodes with an intro")
        self.busy = ""
        return n

    def _season_of(self, iid: str) -> tuple[str, str, str] | None:
        c = self.jf()
        i = c.http.call(f"/Items/{iid}?userId={c._user_id()}")
        if i.get("Type") != "Episode" or not i.get("SeasonId") or not i.get("SeriesId"):
            return None
        return str(i["SeasonId"]), str(i["SeriesId"]), f"{i.get('SeriesName', '')} {i.get('SeasonName', '')}".strip()

    def _todo_seasons(self, limit: int = 4000) -> list[tuple[str, str, str]]:
        """Seasons with an episode not checked yet, newest episode first."""
        c = self.jf()
        r = c.http.call(f"/Items?userId={c._user_id()}&includeItemTypes=Episode&recursive=true&isMissing=false"
                        f"&sortBy=DateCreated&sortOrder=Descending&limit={limit}&fields=Path")
        out: list[tuple[str, str, str]] = []
        seen: set[str] = set()
        with self._lock:
            items = dict(self.state["items"])
        for e in r.get("Items", []):
            sid, ser = str(e.get("SeasonId") or ""), str(e.get("SeriesId") or "")
            if not sid or not ser or sid in seen or e.get("LocationType") == "Virtual":
                continue
            if str(e.get("Id")) in items:
                continue
            seen.add(sid)
            out.append((sid, ser, f"{e.get('SeriesName', '')} {e.get('SeasonName', '')}".strip()))
        return out

    def _night(self) -> bool:
        h = time.localtime(self.clock()).tm_hour
        return NIGHT[0] <= h < NIGHT[1]

    def step(self) -> bool:
        """One unit of work; False when there was nothing to do now."""
        with self._lock:
            iid = next(iter(self._queue), None)
            if iid:
                self._queue.pop(iid, None)
        if iid:
            s = self._season_of(iid)
            if s:
                self.process_season(*s)
            return True
        if not self._night():
            return False
        today = time.strftime("%Y-%m-%d", time.localtime(self.clock()))
        if self.state.get("sweep_day") == today:
            return False
        todo = self._todo_seasons()
        # A season that was checked but keeps unknown episodes (a lone new episode) is retried only after a day.
        todo = [t for t in todo if self.clock() - float((self.state["seasons"].get(t[0]) or {}).get("ts", 0)) > 86400]
        if not todo:
            with self._lock:
                self.state["sweep_day"] = today
            self._save()
            return False
        self.process_season(*todo[0])
        return True

    def run_forever(self) -> None:
        while True:
            worked = False
            if self.enabled:
                try:
                    import assistant_presence
                    if assistant_presence.heavy_wait():   # A1: ffmpeg fingerprinting waits while the owner is using the server
                        worked = False
                    else:
                        worked = self.step()
                except Exception as e:  # noqa: BLE001 - Jellyfin down etc.: try again later
                    self.last_error = str(e)[:300]
                    self.busy = ""
            if not worked:
                self._wake.wait(300)
                self._wake.clear()
