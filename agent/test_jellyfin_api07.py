"""API-07: bounded Jellyfin browsing uses recent rows when the server is busy, without changing response shapes."""
from __future__ import annotations

import asyncio
import time

import pytest
from fastapi import HTTPException
from starlette.requests import Request

import jellyfin as jf
import routes_jellyfin as rj


def _request() -> Request:
    return Request({"type": "http", "headers": [], "query_string": b""})


def test_short_client_deadline_is_configurable():
    assert jf.Jellyfin("http://jf", "k").http.timeout == 60
    assert jf.Jellyfin("http://jf", "k", timeout=9).http.timeout == 9


def test_items_cold_timeout_is_504_and_stale_rows_are_served(monkeypatch):
    parent = "a" * 32
    monkeypatch.setattr(rj, "_raw", {})
    monkeypatch.setattr(rj, "_BROWSE_TIMEOUT", 0.05)

    class Slow:
        def __init__(self):
            self.calls = 0

        def items(self, *a):
            self.calls += 1
            time.sleep(0.2)
            return {"items": [{"id": f"new{self.calls}", "type": "Movie"}], "total": 1, "start": 0}

    slow = Slow()
    monkeypatch.setattr(rj, "client", lambda timeout=None: slow)
    key = rj._items_key(parent, "", "", 0, 50, "SortName", False)

    with pytest.raises(HTTPException) as err:
        asyncio.run(rj.jf_items(_request(), parent=parent))
    assert err.value.status_code == 504

    stale = {"items": [{"id": "old", "type": "Movie"}], "total": 1, "start": 0}
    rj._raw[key] = (time.monotonic(), stale)
    out = asyncio.run(rj.jf_items(_request(), parent=parent))
    assert out == stale, "a busy Jellyfin must not blank an already-loaded shelf"
    assert slow.calls == 1, "the stale hit must not make another upstream call"

    def fresh(*a):
        return {"items": [{"id": "fresh", "type": "Series"}], "total": 1, "start": 0}

    slow.items = fresh
    rj._raw.clear()
    out = asyncio.run(rj.jf_items(_request(), parent=parent))
    assert out["items"][0]["id"] == "fresh"
    assert key in rj._raw
