"""Targeted tests for DL-09: cached categories, hash-only torrent lookup and stable book Grab."""
from __future__ import annotations

import asyncio
import os
import tempfile
import time
from pathlib import Path
from typing import Any

_TMP = Path(tempfile.mkdtemp(prefix="homelab-dl09-"))
_CFG = _TMP / "config.toml"
_CFG.write_text('name = "TestServer"\ntoken = "testtoken"\n', encoding="utf-8")
os.environ.setdefault("HOMELAB_AGENT_CONFIG", str(_CFG))
os.environ["HOMELAB_FILES_INDEX"] = "0"

import routes_downloads as rd  # noqa: E402
import routes_library as rl  # noqa: E402


class FakeQ:
    def __init__(self) -> None:
        self.category_calls = 0
        self.full_scans = 0
        self.hash_queries: list[str] = []
        self.saved: list[tuple[str, str]] = []

    def categories(self) -> dict[str, Any]:
        self.category_calls += 1
        return {"movies": {"save_path": "/downloads/movies"}}

    def save_category(self, name: str, path: str) -> None:
        self.saved.append((name, path))

    def torrents(self, filter_: str = "", category: str | None = None,
                 hashes: str | None = None) -> list[dict[str, Any]]:
        if hashes:
            self.hash_queries.append(hashes)
            return [{"hash": hashes, "name": "The Film (2020)"}]
        self.full_scans += 1
        return [{"hash": "a" * 40, "name": "another torrent"}]

    def files(self, _: str) -> list[dict[str, str]]:
        return [{"name": "film.mkv"}]


def test_settings_reuses_categories_and_setup_refreshes_them(monkeypatch: Any) -> None:
    q = FakeQ()
    monkeypatch.setattr(rd, "_qbit", lambda: q)
    old = rd._CAT_CACHE
    rd._CAT_CACHE = (0.0, {})
    try:
        assert asyncio.run(rd.downloads_settings())["categories_ok"] is True
        assert asyncio.run(rd.downloads_settings())["categories_ok"] is True
        assert q.category_calls == 1, "repeated settings opens reuse one categories() call"

        saved = asyncio.run(rd.downloads_setup())["categories"]
        assert len(q.saved) == 3 and q.category_calls == 2, "setup writes then refreshes just once"
        assert "movies" in saved
        assert asyncio.run(rd.downloads_settings())["categories_ok"] is True
        assert q.category_calls == 2, "the setup refresh is reused by settings"
    finally:
        rd._CAT_CACHE = old


def test_manual_sort_queries_only_the_tapped_hash(monkeypatch: Any) -> None:
    q = FakeQ()
    h = "b" * 40
    seen: dict[str, Any] = {}

    class FakeSorter:
        def handle(self, torrent: dict[str, Any], names: list[str], kind: str,
                   over: dict[str, Any]) -> dict[str, Any]:
            seen["torrent"] = torrent
            return {"hash": h, "state": "unsure"}

    monkeypatch.setattr(rd, "_qbit", lambda: q)
    monkeypatch.setattr(rd, "sorter", FakeSorter())
    out = asyncio.run(rd.downloads_sort(h, {"kind": "movie"}))
    assert out["state"] == "unsure"
    assert q.hash_queries == [h] and q.full_scans == 0
    assert seen["torrent"]["hash"] == h


def _request() -> Any:
    from fastapi import Request
    return Request({"type": "http", "method": "POST", "path": "/", "headers": [], "scheme": "http",
                    "server": ("test", 80), "client": ("test", 1), "query_string": b""})


def test_grab_uses_the_searched_url_without_a_second_search(monkeypatch: Any) -> None:
    rows = [{"url": "https://mirror.test/one", "title": "First"},
            {"url": "https://mirror.test/two", "title": "Second"}]
    grabbed: list[str] = []

    monkeypatch.setattr(rl.finder, "enabled", True)
    monkeypatch.setattr(rl, "_book_rows", lambda q: (_ for _ in ()).throw(AssertionError("searched again")))

    async def fake_grab(_request: Any, url: str) -> dict[str, str]:
        grabbed.append(url)
        return {"url": url}

    monkeypatch.setattr(rl, "_grab_book", fake_grab)
    old = rl._GRAB_URLS.copy()
    rl._GRAB_URLS.clear()
    try:
        rl._remember_rows("Dune", rows)
        for _ in range(2):
            asyncio.run(rl.books_find_grab(_request(), {"q": "dune", "index": 1}))
        assert grabbed == ["https://mirror.test/two", "https://mirror.test/two"]
    finally:
        rl._GRAB_URLS.clear()
        rl._GRAB_URLS.update(old)


def test_expired_grab_token_falls_back_to_a_fresh_search(monkeypatch: Any) -> None:
    rl._remember_rows("Old query", [{"url": "https://mirror.test/old"}])
    rl._GRAB_URLS[rl._query_key("Old query")] = (time.monotonic() - 1, ("https://mirror.test/old",))
    searches: list[str] = []
    grabbed: list[str] = []

    def search(q: str) -> list[dict[str, str]]:
        searches.append(q)
        return rl._remember_rows(q, [{"url": "https://mirror.test/new"}])  # what real _book_rows does

    async def fake_grab(_request: Any, url: str) -> dict[str, str]:
        grabbed.append(url)
        return {"url": url}

    monkeypatch.setattr(rl.finder, "enabled", True)
    monkeypatch.setattr(rl, "_book_rows", search)
    monkeypatch.setattr(rl, "_grab_book", fake_grab)
    asyncio.run(rl.books_find_grab(_request(), {"q": "old query", "index": 0}))
    assert searches == ["old query"] and grabbed == ["https://mirror.test/new"]
    assert rl._cached_grab_urls("old query") == ("https://mirror.test/new",)
