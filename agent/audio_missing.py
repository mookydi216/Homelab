"""Bulk audiobook acquisition for e-books that have no audio (owner 2026-11-26).

This is deliberately two-phase and manager-only. A plan searches the existing audiobook sources,
keeps the Prowlarr result token on the SERVER, and returns an opaque preview. Nothing is added until
the same manager explicitly confirms that opaque plan. The job then calls the normal grab route with
the e-book id/title, so ``audio_match.remember`` still attaches a messy release name to the right book.

Safety caps: at most 20 works per plan, one active job, a daily grab cap, a ledger that prevents replay
or double-add, disk headroom checks on both the home and agent disks, and per-item failure isolation.
No caller-supplied URL, path, search token, magnet, title list or item is ever accepted or returned.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import re
import secrets
import shutil
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable

import audio_match
import jsonfile
from server_config import CONFIG_PATH

MAX_PLAN = 20
MAX_GRABS_PER_DAY = 20
QUERY_MAX = 120
PLAN_TTL = 10 * 60
JOB_TTL = 2 * 3600
MIN_FREE = 5 << 30
RESERVE_FREE = 2 << 30
RETRY_AFTER = 6 * 3600
LEDGER = CONFIG_PATH.parent / "audio-missing-ledger.json"

_LOCK = threading.RLock()
_PLANS: dict[str, dict[str, Any]] = {}
_JOBS: dict[str, dict[str, Any]] = {}
_ACTIVE: set[str] = set()


def reset() -> None:
    """For tests: forget in-memory plans/jobs without touching the durable ledger."""
    with _LOCK:
        _PLANS.clear()
        _JOBS.clear()
        _ACTIVE.clear()
        _AUTO_JOBS.clear()
        _ACTIVE_AUTO.clear()
        _ACTIVE_SERIES.clear()


class NoDiskSpace(RuntimeError):
    """Not enough free space to reserve this batch."""


def _query(text: Any) -> str:
    """A short, one-line, single-field search phrase: no controls, URLs, paths, keys or newlines."""
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = "".join(" " if unicodedata.category(ch) in ("Cc", "Cf") else ch for ch in s)
    s = re.sub(r"https?://\S+|www\.\S+|magnet:\?\S+", " ", s, flags=re.I)
    s = re.sub(r"(?:[A-Za-z]:[\\/]|\\\\+|~/|(?<![\w])/)[^\s]+", " ", s)
    s = re.sub(r"\b(?:bearer|api[_-]?key|token)\b\s*[=:\s]\s*\S+", " ", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip(" \t-–—:*•#")[:QUERY_MAX].strip()


def _safe_error(err: Exception) -> str:
    reason = _query(err)
    return f"{type(err).__name__}: {reason}" if reason else type(err).__name__


def _library() -> Any:  # noqa: ANN401 - server_app owns the singleton
    import server_app
    return server_app.library


def _today(now: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(now or time.time()))


def _load_ledger() -> dict[str, Any]:
    data = jsonfile.load(LEDGER, {})
    if not isinstance(data, dict) or data.get("v") != 1:
        return {"v": 1, "entries": {}, "daily": {}}
    if not isinstance(data.get("entries"), dict):
        data["entries"] = {}
    if not isinstance(data.get("daily"), dict):
        data["daily"] = {}
    if not isinstance(data.get("series_daily"), dict):
        data["series_daily"] = {}
    return data


def _save_ledger(data: dict[str, Any]) -> None:
    jsonfile.save(LEDGER, data)


def _record(key: str, state: str, counter: str = "", **fields: Any) -> None:  # noqa: ANN401
    """Save one work's outcome, and count it in today's `counter` ("daily" or "series_daily").

    The file is read again here: a search or download takes minutes, and the audiobook and the series job run side
    by side, so saving a copy from before would wipe what the other one wrote (and grab a book twice).
    """
    with _LOCK:
        ledger = _load_ledger()
        ledger["entries"][key] = {"state": state, "at": time.time(), **fields}
        if counter:
            day, counts = _today(), ledger.setdefault(counter, {})
            counts[day] = int(counts.get(day, 0)) + 1
        _save_ledger(ledger)


def _release_queued(jid: str) -> None:
    """Forget the works a job stopped before (disk full, daily limit), so a later plan can pick them again."""
    with _LOCK:
        ledger = _load_ledger()
        left = [k for k, e in ledger["entries"].items()
                if isinstance(e, dict) and e.get("state") == "queued" and e.get("job_id") == jid]
        for k in left:
            del ledger["entries"][k]
        if left:
            _save_ledger(ledger)


def _ledger_blocks(entry: dict[str, Any] | None, now: float) -> bool:
    if not isinstance(entry, dict):
        return False
    state, at = str(entry.get("state") or ""), float(entry.get("at") or 0)
    if state == "added":
        return True
    if state == "queued":
        return now - at < JOB_TTL   # older: the agent restarted in the middle of that job
    if state == "planned":
        return now - at < PLAN_TTL
    if state == "failed":
        return now - at < RETRY_AFTER
    return False


def _free_bytes() -> int:
    """The smaller free space of the books/home disk and the agent's private disk."""
    return min(int(shutil.disk_usage(Path.home()).free), int(shutil.disk_usage(CONFIG_PATH.parent).free))


def disk_ok(estimated: int = 0) -> bool:
    try:
        free = _free_bytes()
    except OSError:
        return False
    return free >= MIN_FREE and free - max(0, int(estimated)) >= RESERVE_FREE


def missing_works(lib: Any = None, saved: dict[str, dict[str, Any]] | None = None
                  ) -> tuple[list[dict[str, Any]], int]:
    """Deduped works from the books scan that still have no audio. Never scans with ``force``."""
    rows = (lib or _library()).scan("books")
    if saved is None:
        try:
            import book_meta
            saved = book_meta.all()
        except Exception:  # noqa: BLE001 - metadata is decoration, never the library itself
            saved = {}
    authors = audio_match.author_keys(rows, saved)
    seen: dict[str, dict[str, Any]] = {}
    for row in rows:
        if row.get("audio_size") or row.get("audio_variants"):
            continue
        rec = saved.get(str(row.get("id") or ""), {}) if saved else {}
        title = str(rec.get("title") or row.get("title") or row.get("name") or "")
        keys = audio_match.title_keys(row, str(rec.get("title") or ""), authors)
        key = min(keys) if keys else (audio_match.compact(title) or str(row.get("id") or ""))
        if key in seen:
            continue
        seen[key] = {"work_key": key, "book_id": str(row.get("id") or ""),
                     "title": title, "author": str(rec.get("author") or ""), "keys": keys}
    return list(seen.values()), len(rows)


def _search(query: str) -> dict[str, Any]:  # noqa: ANN401
    async def run() -> dict[str, Any]:  # noqa: ANN401
        import routes_arr
        return await routes_arr.prowlarr_search(q=query, kind="audiobooks")
    return asyncio.run(run())


def _internal_request(body: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
    """A header-less request for the existing manager route helper, with no caller data."""
    from starlette.requests import Request
    payload = json.dumps(body or {}).encode("utf-8")
    sent = False

    async def receive() -> dict[str, Any]:
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": payload, "more_body": False}

    return Request({"type": "http", "method": "POST", "path": "/v1/library/audio-missing/internal",
                    "headers": [], "query_string": b""}, receive)


def _grab(item: dict[str, Any]) -> Any:  # noqa: ANN401
    """Execute one stored item through the normal grab route, keeping the ebook hint."""
    import routes_arr
    body = {"token": item["token"], "n": int(item["n"]), "kind": "audiobooks",
            "book": item["book_id"], "bookTitle": item["query"]}
    return asyncio.run(routes_arr.prowlarr_grab(_internal_request(body)))


def _purge_locked(now: float) -> None:
    for pid in [p for p, v in _PLANS.items() if now - float(v.get("created") or 0) > PLAN_TTL * 2]:
        _PLANS.pop(pid, None)
    for jid in [j for j, v in _JOBS.items() if now - float(v.get("created") or 0) > JOB_TTL]:
        _JOBS.pop(jid, None)
        _ACTIVE.discard(jid)


def make_plan(limit: int = 10, offset: int = 0, *, search: Callable[[str], dict[str, Any]] | None = None,
              lib: Any = None, saved: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:  # noqa: ANN401
    """Search and return a preview only. Nothing is queued or downloaded here."""
    try:
        limit, offset = int(limit), int(offset)
    except (TypeError, ValueError):
        raise ValueError("limit and offset must be numbers") from None
    if not 1 <= limit <= MAX_PLAN or offset < 0:
        raise ValueError(f"limit must be 1..{MAX_PLAN}; offset must be 0 or more")
    if not disk_ok():
        raise NoDiskSpace("not enough free disk space for audiobook downloads")

    works, total_rows = missing_works(lib, saved)
    ledger = _load_ledger()
    now = time.time()
    selected = works[offset:offset + limit]
    items: list[dict[str, Any]] = []
    public: list[dict[str, Any]] = []
    skipped = 0
    planned_now: dict[str, dict[str, Any]] = {}
    for work in selected:
        if _ledger_blocks(ledger["entries"].get(work["work_key"]), now):
            skipped += 1
            continue
        query = _query(work["title"])
        if len(query) < 2:
            skipped += 1
            continue
        try:
            found = (search or _search)(query)
        except Exception:  # noqa: BLE001 - one gutless search only skips this work
            skipped += 1
            continue
        rows = found.get("items") if isinstance(found, dict) else None
        chosen = None
        for cand in rows or []:
            if not isinstance(cand, dict):
                continue
            keys = audio_match.candidates(str(cand.get("title") or ""))
            if not (keys & set(work["keys"])):
                continue
            chosen = cand
            break
        if chosen is None:
            skipped += 1
            continue
        ref = secrets.token_urlsafe(9)
        raw_n = chosen.get("n")
        internal = {"ref": ref, "token": str(found.get("token") or ""),
                    "n": int(raw_n) if raw_n is not None else -1,
                    "book_id": work["book_id"], "work_key": work["work_key"], "query": query,
                    "title": work["title"], "author": work["author"],
                    "size": int(chosen.get("size") or 0)}
        if not internal["token"] or internal["n"] < 0:
            skipped += 1
            continue
        items.append(internal)
        public.append({"ref": ref, "book_id": work["book_id"], "title": _query(work["title"], ),
                       "author": _query(work["author"]), "action": "add",
                       "candidate": {"title": _query(chosen.get("title")), "size": internal["size"],
                                     "seeders": int(chosen.get("seeders") or 0),
                                     "indexer": _query(chosen.get("indexer")),
                                     "source": _query(chosen.get("source")) or "prowlarr"}})
        planned_now[work["work_key"]] = {"state": "planned", "book_id": work["book_id"],
                                         "title": work["title"], "at": now}

    if items and not disk_ok(sum(i["size"] for i in items)):
        raise NoDiskSpace("not enough headroom for this batch")

    pid, confirm = secrets.token_urlsafe(12), secrets.token_hex(16)
    with _LOCK:
        _purge_locked(now)
        if not items:
            return {"plan_id": "", "confirm_token": "", "needs_confirm": True,
                    "summary": {"missing_rows": total_rows, "missing_works": len(works),
                                "planned": 0, "skipped": skipped, "estimated_size": 0,
                                "next_offset": offset + len(selected)}, "items": []}
        _PLANS[pid] = {"confirm": confirm, "created": now, "items": items, "public": public,
                       "consumed": False}
        ledger = _load_ledger()   # again: the searches above took a while
        ledger["entries"].update(planned_now)
        _save_ledger(ledger)
    return {"plan_id": pid, "confirm_token": confirm, "needs_confirm": True,
            "summary": {"missing_rows": total_rows, "missing_works": len(works),
                        "planned": len(items), "skipped": skipped,
                        "estimated_size": sum(i["size"] for i in items),
                        "next_offset": offset + len(selected)}, "items": public}


def start_job(plan_id: str, confirm_token: str) -> str:
    """Start a stored plan. Only the two opaque tokens are accepted; the confirm token is one-use."""
    pid, confirm = str(plan_id or ""), str(confirm_token or "")
    with _LOCK:
        now = time.time()
        _purge_locked(now)
        plan = _PLANS.get(pid)
        if plan is None or not hmac.compare_digest(str(plan.get("confirm") or ""), confirm):
            raise KeyError("no such plan")
        if plan.get("consumed") or now - float(plan.get("created") or 0) > PLAN_TTL:
            raise KeyError("that plan was already used or expired")
        if _ACTIVE:
            raise RuntimeError("a bulk audiobook job is already running")
        plan["consumed"] = True
        plan["confirm"] = ""
        jid = secrets.token_hex(6)
        _JOBS[jid] = {"id": jid, "plan_id": pid, "total": len(plan["items"]), "done": 0,
                      "succeeded": 0, "failed": 0, "skipped": 0, "results": [], "running": True,
                      "stopped": "", "error": "", "created": now}
        _ACTIVE.add(jid)
        ledger = _load_ledger()
        for item in plan["items"]:
            entry = ledger["entries"].get(item["work_key"])
            if isinstance(entry, dict) and entry.get("plan_id") in (None, pid):
                entry.update({"state": "queued", "job_id": jid, "plan_id": pid, "at": now})
        _save_ledger(ledger)
        snapshot = dict(plan)
    threading.Thread(target=_run_job, args=(jid, snapshot), name=f"audio-missing-{jid}", daemon=True).start()
    return jid


def _audio_present(book_id: str) -> bool:
    try:
        path = _library().find("books", str(book_id))
        return bool(path and _library().audio_for(path))
    except Exception:  # noqa: BLE001 - a failed check means "assume missing", the grab still links by hint
        return False


def _run_job(jid: str, plan: dict[str, Any]) -> None:
    def update(**fields: Any) -> None:  # noqa: ANN401
        with _LOCK:
            if jid in _JOBS:
                _JOBS[jid].update(fields)

    def result(ref: str, title: str, ok: bool, detail: str) -> dict[str, Any]:
        return {"ref": ref, "title": _query(title), "ok": ok, "detail": _query(detail)}

    stopped = ""
    try:
        for item in plan["items"]:
            with _LOCK:
                job = _JOBS.get(jid)
                if job is None:
                    return
            ref, title = str(item.get("ref") or ""), str(item.get("title") or "")
            ledger = _load_ledger()
            entry = ledger["entries"].get(item["work_key"])
            if _audio_present(str(item.get("book_id") or "")) or (isinstance(entry, dict) and entry.get("state") == "added"):
                detail = "audio already present - skipped"
                ok = True
                with _LOCK:
                    _JOBS[jid]["skipped"] += 1
            elif int(ledger["daily"].get(_today(), 0)) >= MAX_GRABS_PER_DAY:
                stopped, ok, detail = "daily limit reached", False, "daily limit reached"
            elif not disk_ok(int(item.get("size") or 0)):
                stopped, ok, detail = "low disk space - stopped", False, "low disk space"
            else:
                about = {"book_id": item["book_id"], "title": title, "job_id": jid}
                try:
                    _grab(item)
                    ok, detail = True, "queued"
                    _record(item["work_key"], "added", "daily", **about)
                except Exception as e:  # noqa: BLE001 - one bad item must not stop the rest
                    ok, detail = False, _safe_error(e)
                    _record(item["work_key"], "failed", **about)
            with _LOCK:
                job = _JOBS.get(jid)
                if job is None:
                    return
                job["results"].append(result(ref, title, ok, detail))
                job["done"] += 1
                job["succeeded" if ok else "failed"] += 1
            if stopped:
                break
    finally:
        _release_queued(jid)
        update(running=False, stopped=stopped)
        with _LOCK:
            _ACTIVE.discard(jid)


def job_status(jid: str) -> dict[str, Any]:  # noqa: ANN401
    with _LOCK:
        _purge_locked(time.time())
        job = _JOBS.get(str(jid))
        if job is None:
            raise KeyError("no such job")
        return {k: (list(job[k]) if k == "results" else job[k]) for k in
                ("id", "plan_id", "total", "done", "succeeded", "failed", "skipped", "results",
                 "running", "stopped", "error")}


# --------------------------------------------------------------------------------------------
# 2026-11-30 owner: one-tap "Get audiobook" and "Get full series". The phone sends only book ids
# (or a series name/author); every search stays on the server and every grab goes through the same
# guarded engine as the plan/confirm flow above. No second downloader, no caller-supplied links.
# --------------------------------------------------------------------------------------------

AUTO_MAX_IDS = 100
AUTO_JOB_TTL = 2 * 3600
AUDIO_WAIT_S = 5.0
SERIES_MAX_VOLUMES = 12
_AUDIO_SKIP = re.compile(
    r"\bespa(?:ñ|n)ol\b|\bnarraci(?:ó|o)n\b|\bseason\b|\bepisode\b|\baudio\s+immersion\b|"
    r"\b1\s*[-–—]\s*5\b|\bcollection\b|\bset\b", re.I)
_NON_ENGLISH = re.compile(
    r"\b(?:espa(?:ñ|n)ol|narraci(?:ó|o)n|fran(?:ç|c)ais|deutsch|italiano|portugu(?:ê|e)s|"
    r"русский|日本語|schwedisch|nederlands|polski)\b", re.I)
_SERIES_JUNK = frozenset({"the", "a", "an", "series", "books", "book", "novels", "novel", "saga",
                          "collection", "trilogy", "cycle", "omnibus"})

_AUTO_JOBS: dict[str, dict[str, Any]] = {}
_ACTIVE_AUTO: set[str] = set()
_ACTIVE_SERIES: set[str] = set()


def _auto_purge(now: float) -> None:
    for jid in [j for j, v in _AUTO_JOBS.items() if now - float(v.get("created") or 0) > AUTO_JOB_TTL]:
        _AUTO_JOBS.pop(jid, None)
        _ACTIVE_AUTO.discard(jid)
        _ACTIVE_SERIES.discard(jid)


def _auto_add(jid: str, title: Any, state: str) -> None:  # noqa: ANN401
    """Append one sanitised progress row; never expose a search token, url or disk path."""
    with _LOCK:
        job = _AUTO_JOBS.get(jid)
        if job is None:
            return
        job["items"].append({"title": _query(title)[:120], "state": state})
        job["done"] += 1


def auto_status(jid: str) -> dict[str, Any]:  # noqa: ANN401
    """Progress of a one-tap job: {state: running|done, done, total, items:[{title,state}]}."""
    with _LOCK:
        _auto_purge(time.time())
        job = _AUTO_JOBS.get(str(jid))
        if job is None:
            raise KeyError("no such job")
        return {"state": "running" if job.get("running") else "done",
                "done": int(job.get("done") or 0), "total": int(job.get("total") or 0),
                "items": [dict(i) for i in job.get("items") or []]}


def _english_audio(cand: dict[str, Any]) -> bool:
    """Task-1 skip list: single English releases only, never a season/set/other-language pack."""
    name = str(cand.get("title") or "")
    if _AUDIO_SKIP.search(name) or _NON_ENGLISH.search(name):
        return False
    lang = str(cand.get("language") or "").strip().casefold()
    return not lang or lang in ("en", "eng", "english")


def _pick_audio(rows: Any, keys: set[str] | frozenset[str]) -> dict[str, Any] | None:  # noqa: ANN401
    """Best English single-book result whose title keys meet the e-book's work keys."""
    best: dict[str, Any] | None = None
    best_score: tuple[int, int, int, int] = (-9, -9, -9, -9)
    for cand in rows or []:
        if not isinstance(cand, dict) or not _english_audio(cand):
            continue
        hits = audio_match.candidates(str(cand.get("title") or "")) & set(keys)
        if not hits:
            continue
        try:
            size = int(cand.get("size") or 0)
            seeders = int(cand.get("seeders") or 0)
        except (TypeError, ValueError):
            continue
        title = str(cand.get("title") or "")
        score = (1 if re.search(r"\.m4b\b", title, re.I) else 0,
                 1 if 300 << 20 <= size <= 1600 << 20 else 0, seeders, len(hits))
        if score > best_score:
            best, best_score = cand, score
    return best


def _auto_title(work: dict[str, Any]) -> str:
    """Clean title + author for Prowlarr: filename tags and the author's suffix are not part of a title."""
    raw = _query(work.get("title") or "")
    parts = re.split(r"\s+--+\s+", raw, maxsplit=1)
    title = parts[0].strip()[:120]
    author = _query(work.get("author") or "")
    if not author and len(parts) > 1:  # the shelf name often carries "Title -- Author -- Year"
        author = _query(parts[1])[:120]
    if author and author.casefold() not in title.casefold():
        title = f"{title} {author}"
    return _query(title)


def _auto_works(ids: list[str], lib: Any, saved: dict[str, dict[str, Any]] | None  # noqa: ANN401
                ) -> tuple[dict[str, dict[str, Any]], set[str], dict[str, str]]:
    """Reuse ``missing_works`` (no forced scan) for the requested ids, plus the ids/titles on the shelf."""
    rows = lib.scan("books")

    class _Rows:
        def scan(self, kind: str) -> list[dict[str, Any]]:
            return rows

    works, _ = missing_works(_Rows(), saved)
    titles = {str(r.get("id") or ""): str(r.get("title") or r.get("name") or "") for r in rows}
    return {str(w.get("book_id") or ""): w for w in works}, set(titles), titles


def start_auto(book_ids: Any, *, search: Callable[[str], dict[str, Any]] | None = None,  # noqa: ANN401
               grab: Callable[[dict[str, Any]], Any] | None = None, lib: Any = None,
               saved: dict[str, dict[str, Any]] | None = None) -> str:
    """Start a background audiobook job for these e-book ids. Only ids are accepted, never links or titles."""
    if not isinstance(book_ids, (list, tuple)):
        raise ValueError("book_ids must be a list")
    ids: list[str] = []
    for value in book_ids:
        iid = _query(value)[:64]
        if iid and iid not in ids:
            ids.append(iid)
    if len(ids) > AUTO_MAX_IDS:
        raise ValueError(f"at most {AUTO_MAX_IDS} books at once")
    now = time.time()
    with _LOCK:
        _auto_purge(now)
        if _ACTIVE_AUTO:
            raise RuntimeError("an audiobook job is already running")
        jid = secrets.token_hex(6)
        _AUTO_JOBS[jid] = {"created": now, "running": True, "done": 0,
                           "total": len(ids), "items": []}
        _ACTIVE_AUTO.add(jid)
    threading.Thread(target=_run_auto, args=(jid, ids, search, grab, lib, saved),
                     name=f"audio-auto-{jid}", daemon=True).start()
    return jid


def _run_auto(jid: str, ids: list[str], search: Callable[[str], dict[str, Any]] | None,
              grab: Callable[[dict[str, Any]], Any] | None, lib: Any,
              saved: dict[str, dict[str, Any]] | None) -> None:
    def finish() -> None:
        with _LOCK:
            if jid in _AUTO_JOBS:
                _AUTO_JOBS[jid]["running"] = False
            _ACTIVE_AUTO.discard(jid)

    try:
        source = lib or _library()
        works, known, titles = _auto_works(ids, source, saved)
        stopped = ""
        processed = 0
        for i, bid in enumerate(ids):
            processed = i + 1
            work = works.get(bid)
            if work is None:  # already has audio, a phone-only copy, or an unknown id
                _auto_add(jid, titles.get(bid, bid), "had" if bid in known else "failed")
                continue
            ledger = _load_ledger()
            entry = ledger["entries"].get(str(work.get("work_key") or ""))
            if _audio_present(bid) or _ledger_blocks(entry, time.time()):
                _auto_add(jid, work.get("title") or bid, "had")
                continue
            query = _auto_title(work)
            if len(query) < 2:
                _auto_add(jid, work.get("title") or bid, "none")
                continue
            try:
                found = (search or _search)(query)
            except Exception:  # noqa: BLE001 - one failed search does not stop the other books
                _auto_add(jid, work.get("title") or bid, "failed")
                continue
            chosen = _pick_audio(found.get("items") if isinstance(found, dict) else None,
                                 set(work.get("keys") or []))
            if chosen is None:
                _auto_add(jid, work.get("title") or bid, "none")
                continue
            try:
                size = int(chosen.get("size") or 0)
                n = int(chosen.get("n", -1))   # 0 is the first result
            except (TypeError, ValueError):
                size, n = 0, -1
            token = str(found.get("token") or "") if isinstance(found, dict) else ""
            if n < 0 or not token:
                _auto_add(jid, work.get("title") or bid, "failed")
                continue
            if not disk_ok(size):
                stopped = "low disk space"
            elif int(ledger["daily"].get(_today(), 0)) >= MAX_GRABS_PER_DAY:
                stopped = "daily limit reached"
            if stopped:
                _auto_add(jid, work.get("title") or bid, "failed")
                break
            item = {"token": token, "n": n, "book_id": bid, "work_key": work.get("work_key") or bid,
                    "query": query, "title": work.get("title") or bid, "size": size}
            about = {"book_id": bid, "title": item["title"]}
            try:
                (grab or _grab)(item)
                _record(item["work_key"], "added", "daily", **about)
                _auto_add(jid, work.get("title") or bid, "grabbed")
            except Exception:  # noqa: BLE001 - one bad grab does not stop the other books
                _record(item["work_key"], "failed", **about)
                _auto_add(jid, work.get("title") or bid, "failed")
        if stopped:
            for bid in ids[processed:]:
                _auto_add(jid, bid, "failed")
    except Exception as e:  # noqa: BLE001 - never leave a job stuck in "running"
        with _LOCK:
            if jid in _AUTO_JOBS:
                _AUTO_JOBS[jid]["error"] = _safe_error(e)
    finally:
        finish()


def _series_norm(text: Any) -> str:  # noqa: ANN401
    words = re.findall(r"[a-z0-9]+", str(text or "").casefold())
    return " ".join(w for w in words if w not in _SERIES_JUNK)


def _series_numbers(rows: list[dict[str, Any]], saved: dict[str, dict[str, Any]] | None,
                    name: str) -> list[int]:
    """Gaps in the shelf's numbered volumes, plus the next volume (bounded, never more than 12)."""
    need = _series_norm(name)
    have: set[int] = set()
    for row in rows:
        rec = (saved or {}).get(str(row.get("id") or ""), {}) or {}
        got = _series_norm(rec.get("series") or row.get("series") or "")
        if not got or not (got == need or need in got or got in need):
            continue
        try:
            n = float(rec.get("number") or row.get("number") or 0)
        except (TypeError, ValueError):
            n = 0.0
        if n < 1:
            m = re.search(r"(?:#|book\s*|vol(?:ume)?\s*)(\d{1,2})\b", str(row.get("title") or ""), re.I)
            n = float(m.group(1)) if m else 0.0
        if 1 <= n <= SERIES_MAX_VOLUMES and float(n).is_integer():
            have.add(int(n))
    top = min(max(have) + 1 if have else 0, SERIES_MAX_VOLUMES)
    return [n for n in range(1, top + 1) if n not in have]


def _series_pick(rows: Any, name: str, author: str, number: int) -> dict[str, Any] | None:  # noqa: ANN401
    """Exact series + author, English EPUB with this volume number, from a LibGen-shaped result list."""
    need, who = _series_norm(name), _series_norm(author)
    author_words = who.split()
    for cand in rows or []:
        if not isinstance(cand, dict):
            continue
        if str(cand.get("format") or cand.get("ext") or "").strip().casefold() != "epub":
            continue
        lang = str(cand.get("language") or "").strip().casefold()
        if lang and lang not in ("en", "eng", "english"):
            continue
        text = " ".join(str(cand.get(k) or "") for k in ("title", "detail", "author"))
        normal = _series_norm(text)
        if need and need not in normal:
            continue
        if author_words and not all(w in normal for w in author_words):
            continue
        if not re.search(r"(?<!\d)0?" + str(number) + r"(?!\d)", text):
            continue
        url = str(cand.get("url") or "")
        if not re.match(r"^https://[a-z0-9.-]+/ads\.php\?md5=[0-9a-f]{32}$", url, re.I):
            continue
        return cand
    return None


def _series_search(query: str) -> list[dict[str, Any]]:
    """The existing LibGen/Anna's result helper; no new search engine."""
    import routes_library
    return routes_library._book_rows(query)


def _grab_series(url: str) -> Any:  # noqa: ANN401
    """The normal e-book grab path (virus scan, file into ~/Books, background rescan)."""
    import routes_library
    return asyncio.run(routes_library._grab_book(_internal_request(), url, internal=True))


def start_series_auto(name: Any, author: Any, *,  # noqa: ANN401
                      search: Callable[[str], list[dict[str, Any]]] | None = None,
                      grab: Callable[[str], Any] | None = None, lib: Any = None,
                      saved: dict[str, dict[str, Any]] | None = None) -> str:
    """Start a background job that fills the gaps of one series and then gets audio for new books."""
    series, writer = _query(name)[:120], _query(author)[:120]
    if len(series) < 2 or len(writer) < 2:
        raise ValueError("enter the series name and author")
    now = time.time()
    with _LOCK:
        _auto_purge(now)
        if _ACTIVE_SERIES:
            raise RuntimeError("a full-series job is already running")
        jid = secrets.token_hex(6)
        _AUTO_JOBS[jid] = {"created": now, "running": True, "done": 0,
                           "total": 0, "items": [], "series": series}
        _ACTIVE_SERIES.add(jid)
    threading.Thread(target=_run_series, args=(jid, series, writer, search, grab, lib, saved),
                     name=f"series-auto-{jid}", daemon=True).start()
    return jid


def _run_series(jid: str, name: str, author: str,
                search: Callable[[str], list[dict[str, Any]]] | None,
                grab: Callable[[str], Any] | None, lib: Any,
                saved: dict[str, dict[str, Any]] | None) -> None:
    def finish() -> None:
        with _LOCK:
            if jid in _AUTO_JOBS:
                _AUTO_JOBS[jid]["running"] = False
            _ACTIVE_SERIES.discard(jid)

    no_audio: list[str] = []   # new books whose audiobook search has not started yet
    source = lib
    try:
        source = lib or _library()
        if saved is None:
            try:
                import book_meta
                saved = book_meta.all()
            except Exception:  # noqa: BLE001 - metadata is decoration
                saved = {}
        base = source.scan("books")
        wanted = _series_numbers(base, saved, name)
        with _LOCK:
            if jid in _AUTO_JOBS:
                _AUTO_JOBS[jid]["total"] = len(wanted)
        known = {str(r.get("id") or "") for r in base}
        seen: set[str] = set()
        stopped = ""
        processed = 0
        for i, number in enumerate(wanted):
            processed = i + 1
            title = f"{name} #{number}"
            key = f"series:{_series_norm(name)}:{number}"
            ledger = _load_ledger()
            if _ledger_blocks(ledger["entries"].get(key), time.time()):
                _auto_add(jid, title, "had")
                continue
            try:
                rows = (search or _series_search)(_query(f"{name} {number} {author}"))
            except Exception:  # noqa: BLE001 - one site failure only skips this volume
                _auto_add(jid, title, "failed")
                continue
            chosen = _series_pick(rows, name, author, number)
            if chosen is None:
                _auto_add(jid, title, "none")
                continue
            digest = re.search(r"md5=([0-9a-f]{32})", str(chosen.get("url") or ""), re.I)
            mark = digest.group(1).lower() if digest else str(chosen.get("url") or "")
            if mark in seen:
                _auto_add(jid, title, "had")
                continue
            if not disk_ok(150 << 20):
                stopped = "low disk space"
            elif int(ledger.get("series_daily", {}).get(_today(), 0)) >= MAX_GRABS_PER_DAY:
                stopped = "daily limit reached"
            if stopped:
                _auto_add(jid, title, "failed")
                break
            try:
                (grab or _grab_series)(str(chosen.get("url") or ""))
                seen.add(mark)
                _record(key, "added", "series_daily", title=title)
                _auto_add(jid, title, "grabbed")
            except Exception:  # noqa: BLE001 - one bad download does not stop the rest
                _record(key, "failed", title=title)
                _auto_add(jid, title, "failed")
                continue
            # A new volume may now be on the shelf: link its audiobook too, if one exists.
            try:
                shelf = {str(r.get("id") or "") for r in source.scan("books", True)} - {""}
                no_audio += sorted(shelf - known)
                known |= shelf
                if no_audio:
                    start_auto(no_audio, lib=source, saved=saved)
                    no_audio = []
            except Exception:  # noqa: BLE001 - audio is a bonus, never a reason to fail the e-book
                pass
        if stopped:
            for number in wanted[processed:]:
                _auto_add(jid, f"{name} #{number}", "failed")
    except Exception as e:  # noqa: BLE001 - never leave a job stuck in "running"
        with _LOCK:
            if jid in _AUTO_JOBS:
                _AUTO_JOBS[jid]["error"] = _safe_error(e)
    finally:
        finish()
    # The audiobook job of an earlier volume can still be running, and only one runs at a time.
    give_up = time.time() + JOB_TTL
    while no_audio and time.time() < give_up:
        try:
            start_auto(no_audio, lib=source, saved=saved)
            return
        except RuntimeError:
            time.sleep(AUDIO_WAIT_S)
        except Exception:  # noqa: BLE001 - audio is a bonus
            return
