"""Scoped, in-process recovery for one feature at a time.

Owner request 2026-11-26: a failed books/manga/downloads/etc. route must be able to clear and
rebuild only that part of the agent. Nothing here exits the process, restarts systemd, cancels
unrelated HTTP calls, or touches device/security state. Handlers are idempotent and every failure
is contained to the domain being reset.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable

DOMAINS = ("books", "movies", "manga", "downloads", "sync", "arr", "cloud", "jellyfin")

_LOCK = threading.RLock()
_HANDLERS: dict[str, Callable[[], dict[str, Any]]] = {}
_HISTORY: dict[str, dict[str, Any]] = {}
_DOMAIN_LOCKS = {d: threading.Lock() for d in DOMAINS}


def register(domain: str, handler: Callable[[], dict[str, Any]]) -> None:
    """Register one domain handler. Registering twice replaces the old handler."""
    if domain not in DOMAINS:
        raise KeyError(domain)
    with _LOCK:
        _HANDLERS[domain] = handler


def reset(domain: str) -> dict[str, Any]:
    """Run one domain's recovery. Always returns a small report; never raises for handler faults."""
    if domain not in DOMAINS:
        raise KeyError(domain)
    with _DOMAIN_LOCKS[domain]:
        handler = _HANDLERS.get(domain)
        if handler is None:
            raise RuntimeError(f"no recovery handler registered for {domain}")
        started = time.monotonic()
        try:
            result = dict(handler() or {})
        except Exception as exc:  # noqa: BLE001 - the fault stays inside this domain
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        result.setdefault("ok", True)
        result["domain"] = domain
        result["at"] = int(time.time())
        result["ms"] = round((time.monotonic() - started) * 1000, 1)
        result.setdefault("cleared", [])
        result.setdefault("errors", [])
        with _LOCK:
            _HISTORY[domain] = dict(result)
        return dict(result)


def status() -> dict[str, Any]:
    with _LOCK:
        return {"domains": list(DOMAINS), "last": {k: dict(v) for k, v in _HISTORY.items()}}


def _add(out: dict[str, Any], name: str, ok: bool = True, error: str = "") -> None:
    (out["cleared"] if ok else out["errors"]).append(name if ok else f"{name}: {error}")


def _under(key: Any, roots: list[Path]) -> bool:
    """True when a cache key refers to a file under one of these roots."""
    if not roots:
        return False
    try:
        p = Path(str(key)).resolve()
    except Exception:  # noqa: BLE001 - malformed cache keys are just not ours
        return False
    return any(p == r or r in p.parents for r in roots)


def _prune(d: dict[str, Any], roots: list[Path], out: dict[str, Any], name: str) -> None:
    try:
        keys = [k for k in list(d) if _under(k[0] if isinstance(k, tuple) else k, roots)]
        for k in keys:
            d.pop(k, None)
        _add(out, f"{name}:{len(keys)}")
    except Exception as exc:  # noqa: BLE001
        _add(out, name, False, str(exc))


def _library_roots(kind: str) -> list[Path]:
    import server_app

    return [Path(str(p)).resolve() for p in (server_app.library.dirs.get(kind) or [])]


def _reset_library_kind(kind: str) -> dict[str, Any]:
    out: dict[str, Any] = {"cleared": [], "errors": []}
    try:
        import server_app

        lib = server_app.library
        for store, label in (("_cache", "cache"), ("_paths", "paths")):
            d = getattr(lib, store, {})
            if kind in d:
                d.pop(kind, None)
                _add(out, f"library.{label}.{kind}")
    except Exception as exc:  # noqa: BLE001
        _add(out, "library index", False, str(exc))
    try:
        import routes_library as rl

        roots = _library_roots(kind)
        _prune(getattr(rl, "_PAGE_IDX", {}), roots, out, "page-index")
        _prune(getattr(rl, "_PAGE_ZIPS", {}), roots, out, "open-zips")
        _prune(getattr(rl, "_COVER_INFO", {}), roots, out, "cover-info")
        _prune(getattr(rl, "_COVER_LOCKS", {}), roots, out, "cover-locks")
    except Exception as exc:  # noqa: BLE001
        _add(out, "library page/cover caches", False, str(exc))
    return out


def _books() -> dict[str, Any]:
    out = _reset_library_kind("books")
    try:
        import server_app

        lib = server_app.library
        for name in ("_audio_idx", "_fuzzy", "_fuzzy_audio"):
            d = getattr(lib, name, None)
            if hasattr(d, "clear"):
                d.clear()
                _add(out, f"library.{name}")
    except Exception as exc:  # noqa: BLE001
        _add(out, "audiobook index", False, str(exc))
    try:
        import routes_library as rl

        d = getattr(rl, "_AUDIO_BOOK", None)
        if hasattr(d, "clear"):
            d.clear()
            _add(out, "audio-book map")
    except Exception as exc:  # noqa: BLE001
        _add(out, "audio-book map", False, str(exc))
    return out


def _movies() -> dict[str, Any]:
    return _reset_library_kind("movies")


def _manga() -> dict[str, Any]:
    out: dict[str, Any] = {"cleared": [], "errors": []}
    try:
        import manga

        for name, empty in (("_REC_CACHE", {"t": 0.0, "key": "", "items": []}),
                            ("_FEED_CACHE", {}), ("_FEED_REFRESHING", set())):
            obj = getattr(manga, name, None)
            if isinstance(obj, dict):
                obj.clear()
                if empty:
                    obj.update(empty)
                _add(out, f"manga.{name}")
        manga._rate_next = 0.0
        _add(out, "manga.rate-limit")
        jobs = getattr(manga, "_CHECK_JOBS", {})
        scope = getattr(manga, "_CHECK_SCOPE", {})
        for jid, job in list(jobs.items()):
            if not job.get("running"):
                jobs.pop(jid, None)
                _add(out, "manga.finished-check")
                for sid, current in list(scope.items()):
                    if current == jid:
                        scope.pop(sid, None)
    except Exception as exc:  # noqa: BLE001
        _add(out, "manga caches", False, str(exc))
    try:
        import routes_manga

        jobs = getattr(routes_manga, "_IMPORT_JOBS", {})
        for jid, job in list(jobs.items()):
            if not job.get("running"):
                jobs.pop(jid, None)
                _add(out, "manga.finished-import")
    except Exception as exc:  # noqa: BLE001
        _add(out, "manga imports", False, str(exc))
    return out


def _downloads() -> dict[str, Any]:
    out: dict[str, Any] = {"cleared": [], "errors": []}
    try:
        import jsonfile
        import routes_downloads

        s = routes_downloads.sorter
        with s._lock:
            loaded = jsonfile.load(s.path, {}) or {}
            loaded.setdefault("enabled", True)
            loaded.setdefault("items", {})
            s.data = loaded
        _add(out, "download-sorter state reloaded")
    except Exception as exc:  # noqa: BLE001
        _add(out, "download-sorter state", False, str(exc))
    return out


def _sync() -> dict[str, Any]:
    out: dict[str, Any] = {"cleared": [], "errors": []}
    try:
        import data_hub

        data_hub._state["scan"] = 0.0
        data_hub._state["tag"] = 0.0
        _add(out, "sync scan/tag schedule")
    except Exception as exc:  # noqa: BLE001
        _add(out, "sync schedule", False, str(exc))
    return out


def _arr() -> dict[str, Any]:
    out: dict[str, Any] = {"cleared": [], "errors": []}
    try:
        import arr

        arr.Arr._idx_cache = (0.0, [])
        _add(out, "arr indexer cache")
    except Exception as exc:  # noqa: BLE001
        _add(out, "arr indexer cache", False, str(exc))
    try:
        import routes_arr

        getattr(routes_arr, "_ANIME_CACHE", {}).clear()
        _add(out, "arr anime cache")
    except Exception as exc:  # noqa: BLE001
        _add(out, "arr anime cache", False, str(exc))
    return out


def _cloud() -> dict[str, Any]:
    out: dict[str, Any] = {"cleared": [], "errors": []}
    try:
        import server_app

        for p in server_app.profiles.list():
            server_app.cloud.forget_used(str(p.get("name", "")))
        _add(out, "cloud usage caches")
    except Exception as exc:  # noqa: BLE001
        _add(out, "cloud usage caches", False, str(exc))
    return out


def _jellyfin() -> dict[str, Any]:
    out: dict[str, Any] = {"cleared": [], "errors": []}
    try:
        import routes_jellyfin

        getattr(routes_jellyfin, "_cache", {}).update(sig="", obj=None)
        _add(out, "jellyfin client cache")
    except Exception as exc:  # noqa: BLE001
        _add(out, "jellyfin client cache", False, str(exc))
    return out


def register_defaults() -> None:
    for domain, handler in (("books", _books), ("movies", _movies), ("manga", _manga),
                            ("downloads", _downloads), ("sync", _sync), ("arr", _arr),
                            ("cloud", _cloud), ("jellyfin", _jellyfin)):
        register(domain, handler)


register_defaults()
