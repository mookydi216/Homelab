"""Speed test: browser-like user agent, falls back to the next server, clean error when all fail."""
import io
import urllib.error
import urllib.request

import host_monitor as h


class Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


def make(monkeypatch_calls, behaviours):
    def fake(req, timeout=0):
        monkeypatch_calls.append((req.full_url, req.get_header("User-agent")))
        b = behaviours[len(monkeypatch_calls) - 1]
        if isinstance(b, Exception):
            raise b
        return Resp(b)
    return fake


def test_falls_back_and_sends_a_browser_agent():
    calls, real = [], urllib.request.urlopen
    urllib.request.urlopen = make(calls, [urllib.error.HTTPError("u", 403, "Forbidden", {}, None), b"x" * 2_000_000])
    try:
        n = h.Network(); n.save = lambda: None
        r = n.speedtest()
    finally:
        urllib.request.urlopen = real
    assert r["down"] > 0 and len(calls) == 2 and all(c[1].startswith("Mozilla") for c in calls)


def test_all_servers_failing_is_one_clear_error():
    calls, real = [], urllib.request.urlopen
    urllib.request.urlopen = make(calls, [OSError("down")] * 3)
    try:
        n = h.Network(); n.save = lambda: None
        try:
            n.speedtest()
            assert False
        except RuntimeError as e:
            assert "could not reach" in str(e)
    finally:
        urllib.request.urlopen = real
