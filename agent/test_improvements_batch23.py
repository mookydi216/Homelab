"""Tests for the twenty-third batch of TestMode-only improvements. Run: python test_improvements_batch23.py"""
from __future__ import annotations

import peer_sync
import push
import server_apps
import shared_grants


# --------------------------------------------------------------------------- peer_sync
def test_peer_sync_size_file_pull_lines():
    assert peer_sync.peer_size_text(512) == "512 B"
    assert peer_sync.peer_size_text(2 * 1024 * 1024) == "2.0 MB"
    assert peer_sync.file_line({"p": "photos/a.jpg", "s": 1024}) == "photos/a.jpg - 1 KB"
    line = peer_sync.pull_line({"copied": 3, "already_there": 2, "failed": 1, "bytes": 2 * 1024 * 1024})
    assert "3 copied" in line and "2 already there" in line and "1 failed" in line and "2.0 MB" in line


def test_peer_sync_code_offer_state():
    assert peer_sync.code_mask("abcdefghijklmnop") == "abcdefgh…"
    assert peer_sync.code_mask("short") == "short"
    assert peer_sync.code_mask("") == "none"
    now = 1_700_000_000
    assert peer_sync.offer_state(now + 100, now=now) == "open"
    assert peer_sync.offer_state(now - 100, now=now) == "expired"
    assert peer_sync.offer_state(0) == "closed"


# --------------------------------------------------------------------------- shared_grants
def test_shared_grants_mode_grant_lines():
    assert shared_grants.mode_word("rw") == "read and write"
    assert shared_grants.mode_word("r") == "read only"
    line = shared_grants.grant_line({"path": "docs/notes", "to": "alice", "mode": "rw"})
    assert line == "notes → alice - read and write"
    assert "Cloud" in shared_grants.grant_line({"path": "", "to": "bob", "mode": "r"})


def test_shared_grants_summaries_age():
    gs = [{"mode": "rw", "owner": "a"}, {"mode": "r", "owner": "b"}, {"mode": "rw", "owner": "a"}]
    given = shared_grants.given_summary(gs)
    assert given["given"] == 3 and given["writable"] == 2 and given["read_only"] == 1
    assert "3 folders shared out (2 writable)" in given["text"]
    recv = shared_grants.received_summary(gs)
    assert recv["received"] == 3 and recv["owners"] == ["a", "b"]
    assert "2 accounts" in recv["text"]
    now = 1_700_000_000
    assert shared_grants.grant_age({"t": now}, now=now) == "today"
    assert shared_grants.grant_age({"t": now - 3 * 86400}, now=now) == "3 days ago"
    assert shared_grants.grant_age({}) == "unknown"


# --------------------------------------------------------------------------- server_apps
def test_server_apps_state_lines():
    assert server_apps.app_state_word({"up": False}) == "not answering"
    assert server_apps.app_state_word({"up": True}) == "running"
    assert server_apps.app_state_word({"up": True, "state": "2 users signed in"}) == "2 users signed in"
    line = server_apps.app_line({"name": "Jellyfin", "up": True, "ms": 42})
    assert "Jellyfin" in line and "running" in line and "42 ms" in line
    assert server_apps.connected_word({"connected": True}) == "connected"
    assert server_apps.connected_word({}) == "not connected"
    assert server_apps.ping_text(42) == "42 ms"
    assert server_apps.ping_text(2400) == "2.4 s"


def test_server_apps_summary():
    s = server_apps.apps_summary({"up": 3, "total": 5})
    assert s == {"up": 3, "total": 5, "text": "3 of 5 apps up"}
    assert "1 app up" in server_apps.apps_summary({"up": 1, "total": 1})["text"]


# --------------------------------------------------------------------------- push
def test_push_kind_device_lines():
    assert server_apps is not None  # sanity: module under test family imports
    assert push.push_kind_word("own") == "this server"
    assert push.push_kind_word("external") == "public push server"
    assert push.push_kind_word("") == "unknown"
    line = push.device_line({"name": "Phone", "kind": "own"})
    assert line == "Phone - this server"
    assert "abc" in push.device_line({"id": "abc", "kind": "external"})
    assert push.event_line({"topic": "sync", "message": "files changed"}) == "sync - files changed"
    assert push.event_line({"topic": "sync"}) == "sync"


def test_push_summary_sent():
    ds = [{"kind": "own"}, {"kind": "own"}, {"kind": "external"}]
    s = push.push_summary(ds)
    assert s == {"devices": 3, "own": 2, "external": 1, "text": "3 devices (2 on this server)"}
    assert "1 device (1 on this server)" in push.push_summary([{"kind": "own"}])["text"]
    assert push.sent_word(0) == "no push notices sent"
    assert push.sent_word(1) == "1 push notice sent"
    assert push.sent_word(3) == "3 push notices sent"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL {fn.__name__}: {type(e).__name__}: {e}")
            raise
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} improvement tests passed")
