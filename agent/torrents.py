"""qBittorrent (Web API v2): list, add, pause/resume, recheck, delete torrents, categories, and the seeding / speed limits.

Signs in with the Web UI user and password and keeps the SID cookie; a 403 (cookie expired, qBittorrent restarted)
signs in once more and repeats the call. qBittorrent 5 renamed pause/resume to stop/start: both are tried.
Completed movies / music / books land in the library folders through categories whose save path is the library
folder as qBittorrent sees it (the Docker container mounts them as /movies, /music, /books), so the library's own
rescans pick them up.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from typing import Any

from integrations import multipart

FIELDS = ("hash", "name", "progress", "dlspeed", "upspeed", "state", "eta", "ratio", "category", "size", "total_size",
          "added_on", "completion_on", "num_seeds", "num_leechs", "save_path", "amount_left", "content_path",
          # Owner request 2026-11-21: stalled downloads need a visible reason on the phone, not just "Stalled".
          "error", "tracker", "last_activity", "reannounce")
# Downloads land in Downloads/torrents/<category>; download_sorter.py then hard-links them into the library with clean names.
DEFAULT_CATEGORIES = {"movies": "/downloads/movies", "tv": "/downloads/tv", "anime": "/downloads/anime",
                      "music": "/downloads/music", "books": "/downloads/books"}
INF_ETA = 8640000  # qBittorrent's "unknown / forever"
# max_ratio_act: 0 = pause/stop, 1 = remove, 3 = remove with files, 2 = super seeding
RATIO_ACTIONS = {"stop": 0, "remove": 1, "remove_files": 3}


class QbitError(Exception):
    pass


class _LockedCookieProcessor(urllib.request.HTTPCookieProcessor):
    """urllib's cookie handler mutates the jar on every request/response (it also prunes expired cookies there).

    Serialize just those short sections - not the network wait - so the shared session is safe when the
    Downloads loop, Inbox and phone requests all use the same client (DL-02).
    """

    def __init__(self, jar: CookieJar, lock: Any) -> None:  # noqa: ANN401
        super().__init__(jar)
        self.lock = lock

    def http_request(self, request: Any) -> Any:  # noqa: ANN401
        with self.lock:
            return super().http_request(request)

    def http_response(self, request: Any, response: Any) -> Any:  # noqa: ANN401
        with self.lock:
            return super().http_response(request, response)


class Qbit:
    def __init__(self, url: str, user: str, password: str, timeout: float = 10) -> None:
        self.base, self.user, self.password, self.timeout = url.rstrip("/"), user, password, timeout
        self.jar = CookieJar()
        self._cookie_lock = threading.RLock()
        self.opener = urllib.request.build_opener(_LockedCookieProcessor(self.jar, self._cookie_lock))
        self.logged_in = False
        # DL-02: one sign-in per generation. A 401/403 after qBittorrent restarts invalidates a generation;
        # the first caller to notice re-logs in, the rest wait for the new generation instead of storming it.
        self._auth_lock = threading.RLock()
        self._generation = 0
        self._login_error: Exception | None = None
        self._login_at = 0.0
        self._login_backoff = 30.0   # a blocked address must not be hammered by every caller
        # DL-12: coalesce bursts of book adds into one short priority pass instead of one full scan each.
        self._priority_lock = threading.Lock()
        self._priority_pending = False

    # ------------------------------------------------------------------ transport
    def _send(self, path: str, form: dict[str, Any] | None = None, body: bytes | None = None, ctype: str = "") -> bytes:
        data, headers = body, {"Referer": self.base, "Origin": self.base}
        if form is not None:
            data = urllib.parse.urlencode({k: v for k, v in form.items() if v is not None}).encode()
            ctype = "application/x-www-form-urlencoded"
        if ctype:
            headers["Content-Type"] = ctype
        req = urllib.request.Request(self.base + "/api/v2" + path, data=data, headers=headers, method="POST" if data is not None else "GET")
        with self.opener.open(req, timeout=self.timeout) as r:
            return r.read(16 * 1024 * 1024)

    def _do_login(self) -> None:
        """Sign in; caller holds `_auth_lock`. Bumps the generation so waiters know the cookie changed."""
        self._login_at = time.monotonic()
        try:
            out = self._send("/auth/login", {"username": self.user, "password": self.password})
        except urllib.error.HTTPError as e:
            err = QbitError("qBittorrent refused the sign-in" + (" (too many tries: it blocks the address for a while)" if e.code == 403 else f" ({e.code})"))
            self.logged_in, self._login_error = False, err
            raise err from None
        except Exception as e:  # noqa: BLE001 - cache the failure so concurrent callers do not retry in a storm
            self.logged_in, self._login_error = False, e
            raise
        if out.strip() not in (b"Ok.", b""):
            err = QbitError("wrong qBittorrent user or password")
            self.logged_in, self._login_error = False, err
            raise err
        self.logged_in, self._login_error = True, None
        self._generation += 1

    def _ensure_login(self) -> None:
        with self._auth_lock:
            if self.logged_in:
                return
            if self._login_error is not None and time.monotonic() - self._login_at < self._login_backoff:
                raise self._login_error
            self._do_login()

    def login(self) -> None:
        with self._auth_lock:
            self._do_login()

    def call(self, path: str, form: dict[str, Any] | None = None, body: bytes | None = None, ctype: str = "") -> bytes:
        for attempt in (0, 1):
            self._ensure_login()
            gen = self._generation
            try:
                return self._send(path, form, body, ctype)
            except urllib.error.HTTPError as e:
                if e.code not in (401, 403) or attempt:
                    raise
                with self._auth_lock:
                    if self._generation == gen:   # the first caller for this generation owns the re-login
                        self.logged_in = False
                        if self._login_error is not None and time.monotonic() - self._login_at < self._login_backoff:
                            raise self._login_error
                        self._do_login()
        raise QbitError("qBittorrent session expired")   # unreachable: both attempts either return or raise

    def newest_first(self, limit: int = 300) -> int:
        """2026-12-17 (owner idea 10): after a hold, the newest downloads go first. Moves every unfinished torrent to the
        top of the queue from oldest to newest, so the newest ends up first. Returns how many were moved."""
        rows = [t for t in (self.json("/torrents/info", {"filter": "all"}) or [])
                if float(t.get("progress") or 0) < 1 and t.get("hash")]
        rows.sort(key=lambda t: int(t.get("added_on") or 0))
        rows = rows[-limit:]
        for t in rows:
            self.call("/torrents/topPrio", {"hashes": t["hash"]})
        return len(rows)

    def json(self, path: str, form: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
        raw = self.call(path, form)
        return json.loads(raw) if raw.strip() else {}

    # ------------------------------------------------------------------ reading
    def version(self) -> str:
        return self.call("/app/version").decode(errors="replace").strip()

    def torrents(self, filter_: str = "", category: str | None = None, hashes: str | None = None,
                 sort: str | None = None, reverse: bool = False, limit: int = 0) -> list[dict[str, Any]]:
        """List torrents. `hashes` asks qBittorrent for exactly those ids instead of returning the whole list."""
        q = {"filter": filter_ or None, "category": category,
             "hashes": short_hashes(hashes) if hashes else None,
             "sort": sort, "reverse": "true" if reverse else None, "limit": limit or None}
        qs = urllib.parse.urlencode({k: v for k, v in q.items() if v is not None})
        out = []
        for t in self.json("/torrents/info" + (f"?{qs}" if qs else "")):
            row = {k: t.get(k) for k in FIELDS}
            row["progress"] = round(float(t.get("progress") or 0), 4)
            row["ratio"] = round(float(t.get("ratio") or 0), 3)
            row["eta"] = None if (t.get("eta") or 0) >= INF_ETA else t.get("eta")
            row["done"] = row["progress"] >= 1
            row.update(pct=round(row["progress"] * 100, 1), dl_kib=int(t.get("dlspeed") or 0) // 1024, up_kib=int(t.get("upspeed") or 0) // 1024)
            # A friendly, short reason the phone can show next to Retry (owner request 2026-11-21).
            state = str(row.get("state") or "")
            err = str(row.get("error") or "").strip()
            if err in ("0", "None", "null"):
                err = ""
            tracker = str(row.get("tracker") or "").strip()
            if not row["done"] and (err or state.startswith("stalled") or state in ("error", "missingFiles")):
                if err:
                    reason = err
                elif state == "missingFiles":
                    reason = "Files are missing — check the download folder"
                elif state == "error":
                    reason = "qBittorrent reported an error"
                else:
                    reason = "No peers or seeds right now" + (f" · tracker: {tracker}" if tracker else "")
            else:
                reason = ""
            row["reason"] = reason[:300]
            out.append(row)
        return out

    def files(self, h: str) -> list[dict[str, Any]]:
        """One torrent's files: [{name (relative to its save path), size, progress}]."""
        return [{"name": f.get("name", ""), "size": f.get("size", 0), "progress": f.get("progress", 0)}
                for f in self.json(f"/torrents/files?hash={short_hashes(h)}") or []]

    def transfer(self) -> dict[str, Any]:
        t = self.json("/transfer/info")
        return {"dl_speed": t.get("dl_info_speed", 0), "up_speed": t.get("up_info_speed", 0), "connection": t.get("connection_status", ""),
                "dl_limit": t.get("dl_rate_limit", 0), "up_limit": t.get("up_rate_limit", 0)}

    def overview(self) -> dict[str, Any]:
        ts = self.torrents()
        return {"version": self.version(), "transfer": self.transfer(), "count": len(ts),
                "downloading": sum(1 for t in ts if not t["done"]), "seeding": sum(1 for t in ts if t["done"] and str(t["state"]).startswith(("upload", "stalledUP", "forcedUP"))),
                "torrents": ts}

    # ------------------------------------------------------------------ changing
    def add(self, urls: list[str] | None = None, torrent: tuple[str, bytes] | None = None, category: str = "", paused: bool = False,
            torrents: list[tuple[str, bytes]] | None = None, savepath: str = "") -> None:
        """Add links and/or one or many .torrent files in a single qBittorrent call.

        `torrent` is the old single-file argument (kept for callers such as routes_arr.py); `torrents` is the
        mass-upload list from the phone. Every file goes into a repeated `torrents` multipart field, which is
        what qBittorrent's Web API expects for multiple torrents.
        """
        fields = {"category": category} if category else {}
        if savepath:     # 2026-12-18: moving a torrent between the VPN and no-VPN qBittorrent keeps its folder
            fields.update(savepath=savepath, autoTMM="false")
        if paused:
            fields.update(paused="true", stopped="true")
        many = list(torrents or [])
        if torrent:
            many.insert(0, torrent)
        files: list[tuple[str, tuple[str, bytes, str]]] = []
        for name, data in many:
            if not data:
                continue
            files.append(("torrents", (name or "file.torrent", data, "application/x-bittorrent")))
        if urls:
            fields["urls"] = "\n".join(urls)
        if not urls and not files:
            raise QbitError("give a magnet link, a .torrent address or a .torrent file")
        body, ctype = multipart(fields, files)
        out = self.call("/torrents/add", body=body, ctype=ctype)
        if out.strip() == b"Fails.":
            raise QbitError("qBittorrent did not take it (a bad link, or the torrent is already there)")
        if category == "books":
            # 2026-11-23 (owner: "the audiobooks aren't showing up"): a book is small and wanted now - put it ahead of
            # the hundreds of episodes Sonarr can queue, which otherwise take every download slot for days.
            self._schedule_books_first()

    def _schedule_books_first(self) -> None:
        """DL-12: several quick adds share one pass. Still one bounded daemon thread, never one per add."""
        with self._priority_lock:
            if self._priority_pending:
                return
            self._priority_pending = True

        def run() -> None:
            try:
                self._books_first()
            finally:
                with self._priority_lock:
                    self._priority_pending = False

        threading.Thread(target=run, name="qbit-books-priority", daemon=True).start()

    def _books_first(self) -> None:
        time.sleep(2)   # qBittorrent needs a moment to list a magnet it was just given
        try:
            # Ask qBittorrent for the newest few book torrents only, instead of walking every torrent in the client.
            rows = self.torrents(category="books", sort="added_on", reverse=True, limit=10)
            hs = [t["hash"] for t in rows if float(t.get("progress") or 0) < 1]
            if hs:
                self.call("/torrents/topPrio", {"hashes": "|".join(hs)})
        except Exception:  # noqa: BLE001 - the order is a bonus
            pass

    def _verb(self, new: str, old: str, hashes: str) -> None:
        try:
            self.call(f"/torrents/{new}", {"hashes": hashes})
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            self.call(f"/torrents/{old}", {"hashes": hashes})

    def pause(self, hashes: str) -> None:
        self._verb("stop", "pause", hashes)

    def resume(self, hashes: str) -> None:
        self._verb("start", "resume", hashes)

    def recheck(self, hashes: str) -> None:
        self.call("/torrents/recheck", {"hashes": hashes})

    def reannounce(self, hashes: str) -> None:
        """Retry a stalled torrent by asking its trackers for peers again."""
        self.call("/torrents/reannounce", {"hashes": hashes})

    def delete(self, hashes: str, files: bool = False) -> None:
        self.call("/torrents/delete", {"hashes": hashes, "deleteFiles": "true" if files else "false"})

    def set_category(self, hashes: str, category: str) -> None:
        self.call("/torrents/setCategory", {"hashes": hashes, "category": category})

    # ------------------------------------------------------------------ categories
    def categories(self) -> dict[str, dict[str, Any]]:
        return {k: {"name": k, "save_path": v.get("savePath", "")} for k, v in (self.json("/torrents/categories") or {}).items()}

    def save_category(self, name: str, save_path: str = "") -> None:
        if not name.strip():
            raise QbitError("name the category")
        if name in self.categories():
            self.call("/torrents/editCategory", {"category": name, "savePath": save_path})
        else:
            self.call("/torrents/createCategory", {"category": name, "savePath": save_path})

    def remove_category(self, name: str) -> None:
        self.call("/torrents/removeCategories", {"categories": name})

    def ensure_default_categories(self, paths: dict[str, str] | None = None) -> dict[str, str]:
        have = self.categories()
        made = {}
        for name, path in (paths or DEFAULT_CATEGORIES).items():
            if name not in have:
                self.save_category(name, path)
                made[name] = path
        return made

    # ------------------------------------------------------------------ settings
    def settings(self) -> dict[str, Any]:
        p = self.json("/app/preferences")
        ratio_on = bool(p.get("max_ratio_enabled"))
        ratio = float(p.get("max_ratio", -1) or 0)
        act = next((k for k, v in RATIO_ACTIONS.items() if v == p.get("max_ratio_act")), "stop")
        return {"seeding": not (ratio_on and ratio <= 0), "ratio_limit": ratio if ratio_on else None, "ratio_action": act,
                "seeding_time_limit_min": p.get("max_seeding_time") if p.get("max_seeding_time_enabled") else None,
                "dl_limit_kib": int(p.get("dl_limit", 0) or 0) // 1024, "up_limit_kib": int(p.get("up_limit", 0) or 0) // 1024,
                "save_path": p.get("save_path", ""), "max_active_downloads": p.get("max_active_downloads"),
                "max_active_torrents": p.get("max_active_torrents"),
                # 2026-11-23 (owner): how many torrents seed back at once is editable too
                "max_active_uploads": p.get("max_active_uploads"),
                # 2026-11-22 night-only downloads: qBittorrent's scheduler slows everything to a crawl during the DAY
                # window (alternative limits), so downloads run at full speed only at night.
                "night_only": bool(p.get("scheduler_enabled")) and int(p.get("alt_dl_limit", 0) or 0) <= 10 * 1024,
                "night_from": int(p.get("schedule_to_hour", 1) or 0), "night_to": int(p.get("schedule_from_hour", 8) or 0)}

    def set_settings(self, body: dict[str, Any]) -> dict[str, Any]:
        """{seeding?: bool, ratio_limit?: float|null, ratio_action?: stop|remove|remove_files, seeding_time_limit_min?,
        dl_limit_kib?, up_limit_kib?} (0 = no speed limit)."""
        prefs: dict[str, Any] = {}
        if "seeding" in body and not body["seeding"]:
            prefs.update(max_ratio_enabled=True, max_ratio=0, max_ratio_act=RATIO_ACTIONS["stop"])
        elif "seeding" in body:
            prefs.update(max_ratio_enabled=False)
        if "ratio_limit" in body and body["ratio_limit"] in (None, "") and "seeding" not in body:
            prefs.update(max_ratio_enabled=False)   # 2026-11-23: "never stop" from the seeding-limits editor
        if body.get("ratio_limit") not in (None, "") and body.get("seeding", True):
            prefs.update(max_ratio_enabled=True, max_ratio=float(body["ratio_limit"]))
        if body.get("ratio_action") in RATIO_ACTIONS:
            prefs["max_ratio_act"] = RATIO_ACTIONS[body["ratio_action"]]
        if "seeding_time_limit_min" in body:
            v = body["seeding_time_limit_min"]
            prefs.update(max_seeding_time_enabled=v not in (None, "", 0), max_seeding_time=int(v or 0))
        for k, pk in (("dl_limit_kib", "dl_limit"), ("up_limit_kib", "up_limit")):
            if k in body:
                prefs[pk] = max(0, int(body[k] or 0)) * 1024
        for k in ("max_active_uploads", "max_active_downloads"):   # 2026-11-23: seeding / download slots
            if k in body and body[k] not in (None, ""):
                prefs[k] = max(0, min(200, int(body[k])))
        if "max_active_uploads" in prefs or "max_active_downloads" in prefs:
            # the overall cap must leave room for both, or qBittorrent quietly queues them
            now = {**self.json("/app/preferences"), **prefs}
            ups, downs = int(now.get("max_active_uploads") or 0), int(now.get("max_active_downloads") or 0)
            prefs["max_active_torrents"] = -1 if min(ups, downs) < 0 else max(ups + downs, 1)      # -1 = no limit
        if "night_only" in body:
            on = bool(body["night_only"])
            start = int(body.get("night_from", 1)) % 24     # night starts
            end = int(body.get("night_to", 8)) % 24         # night ends = the slow day window starts
            prefs.update(scheduler_enabled=on, schedule_from_hour=end, schedule_from_min=0, schedule_to_hour=start,
                         schedule_to_min=0, scheduler_days=0, alt_dl_limit=1024 if on else 0, alt_up_limit=1024 if on else 0)
        if not prefs:
            raise QbitError("nothing to change")
        self.call("/app/setPreferences", {"json": json.dumps(prefs)})
        return self.settings()


def short_hashes(h: str) -> str:
    """A hash, '|'-joined hashes or 'all' - nothing else reaches qBittorrent."""
    parts = [x for x in str(h or "").lower().split("|") if x]
    if parts == ["all"]:
        return "all"
    if not parts or any(not (len(x) in (40, 64) and all(c in "0123456789abcdef" for c in x)) for x in parts):
        raise QbitError("not a torrent hash")
    return "|".join(parts)


# --------------------------------------------------------------------------- status helpers
def speed_text(kib: int | float) -> str:
    """A speed in KiB/s as '820 KiB/s', '1.4 MiB/s' for a transfer card."""
    v = float(kib or 0)
    unit = "KiB/s"
    if v >= 1024:
        v, unit = v / 1024, "MiB/s"
    return f"{v:.0f} {unit}" if unit == "KiB/s" else f"{v:.1f} {unit}"


def eta_text(seconds: int | None) -> str:
    """qBittorrent ETA seconds as '2 h 5 min' / '45 s', or 'unknown' when it has none."""
    if seconds is None:
        return "unknown"
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h} h {m} min"
    if m:
        return f"{m} min {sec} s"
    return f"{sec} s"


def state_label(state: str) -> str:
    """A friendly word for a qBittorrent state, for a list chip."""
    s = str(state or "")
    if s.startswith("stalled"):
        return "stalled" + (" (seeding)" if "UP" in s else "")
    if s.startswith("upload"):
        return "seeding"
    return {"downloading": "downloading", "forcedDL": "downloading (forced)", "metaDL": "fetching metadata",
            "queuedDL": "queued", "pausedDL": "paused", "checkingDL": "checking", "completed": "completed",
            "error": "error", "missingFiles": "files missing"}.get(s, s or "unknown")


# Owner 2026-11-27: active transfers go first; torrents waiting for a qBittorrent slot are a
# separate group (the phone puts them on its Waiting page), not counted as active any more.
_ACTIVE_DOWNLOAD_STATES = {"downloading", "forcedDL", "metaDL", "checkingDL",
                           "stalledDL", "allocating"}
_QUEUED_STATES = {"queuedDL", "queuedUP"}


def is_queued_download(t: dict[str, Any]) -> bool:
    """True for a torrent waiting for a download/upload slot, not using one."""
    state = str(t.get("state") or "")
    return state.startswith("queued") or state in _QUEUED_STATES


def is_active_download(t: dict[str, Any]) -> bool:
    """A torrent qBittorrent has actually started - not queued, paused, seeding, done or in error."""
    if t.get("done") or float(t.get("progress") or 0) >= 1:
        return False
    state = str(t.get("state") or "")
    if is_queued_download(t):
        return False
    if state.startswith(("paused", "stopped", "upload", "stalledUP", "forcedUP")):
        return False
    if state in ("seeding", "completed", "error", "missingFiles"):
        return False
    return state in _ACTIVE_DOWNLOAD_STATES or int(t.get("dlspeed") or 0) > 0


def active_first(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Stable three-tier order for every Downloads surface: active, waiting/other, finished.
    Keeps qBittorrent's relative order inside each tier and never changes the row set."""
    def tier(t: dict[str, Any]) -> int:
        if is_active_download(t):
            return 0
        if is_queued_download(t):
            return 1
        return 2 if (t.get("done") or float(t.get("progress") or 0) >= 1) else 1
    return sorted(rows or [], key=tier)


def torrent_line(t: dict[str, Any]) -> str:
    """One line for a torrent row: name, percent, speeds and state."""
    name = str(t.get("name") or "?")
    pct = float(t.get("pct") if t.get("pct") is not None else float(t.get("progress") or 0) * 100)
    return f"{name} - {pct:.0f}% - {state_label(t.get('state'))} - ↓{speed_text(t.get('dl_kib', 0))}"


def seeding_summary(torrents_list: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for the torrent list: active / seeding / stalled counts and total speeds."""
    rows = torrents_list or []
    return {"total": len(rows),
            "downloading": sum(1 for t in rows if not t.get("done")),
            "seeding": sum(1 for t in rows if t.get("done") and str(t.get("state", "")).startswith(("upload", "stalledUP", "forcedUP"))),
            "stalled": sum(1 for t in rows if str(t.get("state", "")).startswith("stalled")),
            "errors": sum(1 for t in rows if t.get("state") in ("error", "missingFiles")),
            "dl_kib": sum(int(t.get("dl_kib") or 0) for t in rows),
            "up_kib": sum(int(t.get("up_kib") or 0) for t in rows)}
