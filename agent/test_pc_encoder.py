"""Tests for pc_encoder + the /ui/up upload endpoint - run: pytest -q test_pc_encoder.py"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

import media_library
import pc_encoder


class FakePC:
    def __init__(self, tickets, out: Path, fail: str = ""):
        self.cfg = {"host": "192.168.1.159", "token": "t"}
        self.tickets, self.out, self.fail, self.calls = tickets, out, fail, []
        self.polls = 0

    def http(self, method, url, body, token, timeout):
        return {"paired": True, "version": "1.3", "encode": True}

    def helper(self, method, path, body=None, timeout=4):
        self.calls.append((method, path, body))
        if path == "/encode":
            assert body["input"].startswith("http://") and "/ui/m/" in body["input"] and "/ui/up/" in body["upload"]
            return {"job": "abcdef012345"}
        self.polls += 1
        if self.polls < 2:
            return {"state": "encoding"}
        if self.fail:
            return {"state": "failed", "error": self.fail}
        tok = body if body else None
        up = [b for m, p, b in self.calls if p == "/encode"][0]["upload"].rsplit("/", 1)[1]
        self.out.write_bytes(b"x" * 10)
        self.tickets.get(up)["received"] = 10
        return {"state": "done"}

    def mark_used(self):
        pass


def _enc(tmp_path, fail=""):
    src = tmp_path / "film.mkv"
    src.write_bytes(b"s" * 100)
    out = tmp_path / "film.homelab-normalizing.mkv"
    t = media_library.Tickets()
    pc = FakePC(t, out, fail)
    e = pc_encoder.PcEncoder(pc, t, sleep=lambda s: None)
    e._lan_ip = lambda: "192.168.1.150"
    return e, src, out, pc, t


def test_encode_round_trip(tmp_path):
    e, src, out, pc, t = _enc(tmp_path)
    assert e.available()
    e.encode(src, out, {"codec": "hevc", "quality": 24}, 3600)
    assert out.read_bytes() == b"x" * 10
    body = pc.calls[0][2]
    assert body["codec"] == "hevc" and body["ext"] == ".mkv"


def test_encode_failure_raises(tmp_path):
    e, src, out, pc, t = _enc(tmp_path, fail="ffmpeg exit 1")
    with pytest.raises(RuntimeError, match="ffmpeg exit 1"):
        e.encode(src, out, {"codec": "hevc"}, 3600)
    up = pc.calls[0][2]["upload"].rsplit("/", 1)[1]
    assert t.get(up) is None                       # a late upload is refused


def _upload_app(tickets):
    import webui_server
    srv = webui_server.WebUI.__new__(webui_server.WebUI)
    srv.tickets = tickets
    return srv


async def _put(srv, tok, client, body=b"hello", headers=None):
    sent = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(m):
        sent.append(m)
    scope = {"type": "http", "method": "PUT", "path": f"/ui/up/{tok}", "client": (client, 5000),
             "headers": headers or []}
    await srv._upload(scope, receive, send, tok)
    return sent[0]["status"]


def test_upload_only_from_the_pc_and_only_once(tmp_path):
    t = media_library.Tickets()
    dest = tmp_path / "out.mkv"
    tok = t.issue(dest, "upload", "out.mkv", upload=True, max_bytes=100, from_ip="192.168.1.159")
    srv = _upload_app(t)
    assert asyncio.run(_put(srv, tok, "127.0.0.1")) == 403              # loopback = tunnel side
    assert asyncio.run(_put(srv, tok, "192.168.1.60")) == 404           # not the PC
    assert asyncio.run(_put(srv, tok, "192.168.1.159")) == 200 and dest.read_bytes() == b"hello"
    assert asyncio.run(_put(srv, tok, "192.168.1.159")) == 404           # one time only
    tok2 = t.issue(dest, "upload", "out.mkv", upload=True, max_bytes=3, from_ip="192.168.1.159")
    assert asyncio.run(_put(srv, tok2, "192.168.1.159")) == 413          # over the size cap
