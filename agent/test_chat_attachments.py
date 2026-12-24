"""Bounded 1 GB chat attachments: server-chosen ids, contiguous chunks, verified final file."""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

import chat_attachments as ca


def test_chunked_upload_is_verified_and_device_scoped(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(ca, "BASE", tmp_path / "attachments")
    payload = b"hello chat attachment" * 100
    digest = hashlib.sha256(payload).hexdigest()
    started = ca.start("phone-1", "notes.txt", len(payload), "text/plain")
    aid = started["aid"]
    assert started["chunk"] == ca.CHUNK and len(aid) == 24

    cut = len(payload) // 2
    assert ca.chunk("phone-1", aid, 0, payload[:cut], len(payload)) == {
        "aid": aid, "have": cut, "done": False}
    out = ca.chunk("phone-1", aid, cut, payload[cut:], len(payload), True, digest)
    assert out == {"aid": aid, "have": len(payload), "done": True}

    info = ca.info("phone-1", aid)
    assert info["done"] and info["sha256"] == digest and info["have"] == len(payload)
    assert (tmp_path / "attachments" / ca._dev_key("phone-1") / aid / "file.bin").read_bytes() == payload
    assert not (tmp_path / "attachments" / ca._dev_key("phone-1") / aid / "file.part").exists()

    try:
        ca.info("phone-2", aid)
    except ValueError as e:
        assert "unknown attachment" in str(e)
    else:
        raise AssertionError("another device must not see this upload")


def test_limits_and_contiguous_offsets(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(ca, "BASE", tmp_path / "attachments")
    try:
        ca.start("phone-1", "huge.bin", ca.MAX_BYTES + 1, "application/octet-stream")
    except ValueError as e:
        assert "1 GB" in str(e)
    else:
        raise AssertionError("over-1 GB files must be refused")

    aid = ca.start("phone-1", "a.bin", 6, "application/octet-stream")["aid"]
    ca.chunk("phone-1", aid, 0, b"abc", 6)
    for bad in (lambda: ca.chunk("phone-1", aid, 2, b"x", 6),
                lambda: ca.chunk("phone-1", aid, 3, b"toolongtoolong", 6),
                lambda: ca.chunk("phone-1", aid, 3, b"def", 9)):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("invalid chunk was accepted")
    # A wrong checksum must not leave a completed file behind.
    try:
        ca.chunk("phone-1", aid, 3, b"def", 6, True, "0" * 64)
    except ValueError as e:
        assert "checksum" in str(e)
    else:
        raise AssertionError("bad checksum was accepted")
    assert not (tmp_path / "attachments" / ca._dev_key("phone-1") / aid / "file.bin").exists()


def test_sweep_expires_old_uploads_and_caps_device_bytes(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(ca, "BASE", tmp_path / "attachments")
    monkeypatch.setattr(ca, "DONE_TTL", 10)
    monkeypatch.setattr(ca, "PART_TTL", 20)
    monkeypatch.setattr(ca, "MAX_DEVICE_BYTES", 8)
    aid = ca.start("phone-1", "old.bin", 4, "application/octet-stream")["aid"]
    ca.chunk("phone-1", aid, 0, b"abcd", 4, True, hashlib.sha256(b"abcd").hexdigest())
    newer = ca.start("phone-1", "new.bin", 4, "application/octet-stream")["aid"]
    ca.chunk("phone-1", newer, 0, b"wxyz", 4, True, hashlib.sha256(b"wxyz").hexdigest())
    folder = tmp_path / "attachments" / ca._dev_key("phone-1")
    meta = folder / newer / "meta.json"
    import json
    doc = json.loads(meta.read_text())
    doc["finished"] = time.time()
    meta.write_text(json.dumps(doc))

    # With two 4-byte files against an 8-byte cap nothing is removed; age out the first one and it goes.
    assert ca.sweep() == 0
    doc = json.loads((folder / aid / "meta.json").read_text())
    doc["finished"] -= 60
    (folder / aid / "meta.json").write_text(json.dumps(doc))
    assert ca.sweep() >= 1
    assert not (folder / aid).exists()
    assert (folder / newer / "file.bin").exists()


def test_large_chat_uploads_follow_the_tunnel_rules(monkeypatch):
    import tunnel_guard

    default = {k for k, (_, on) in tunnel_guard.CATEGORIES.items() if on}   # books + documents, not "big"
    monkeypatch.setattr(tunnel_guard, "allowed", default)
    path = "/v1/ai/chat/attachment/abc/chunk"
    assert tunnel_guard.refuse("POST", path, b"", 900 * 1024)
    assert tunnel_guard.request_kinds(path) == {"big"}
    monkeypatch.setattr(tunnel_guard, "allowed", default | {"big"})
    assert tunnel_guard.refuse("POST", path, b"", 900 * 1024) == ""


def test_routes_accept_one_chunk_through_the_sealed_api(monkeypatch, tmp_path: Path):
    (tmp_path / "config.toml").write_text('name = "T"\ntoken = "tok"\n')
    monkeypatch.setenv("HOMELAB_AGENT_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("HOMELAB_ACCESS", str(tmp_path / "a.json"))
    monkeypatch.setenv("HOMELAB_SECURITY", str(tmp_path / "s.json"))
    monkeypatch.setenv("HOMELAB_PROFILES", str(tmp_path / "p.json"))
    monkeypatch.setenv("HOMELAB_CLOUD", str(tmp_path / "cloud"))
    monkeypatch.setenv("HOMELAB_FILES_INDEX", "0")
    import server_app as agent
    agent.load_routes()
    import routes_home
    monkeypatch.setattr(routes_home.chat_attachments, "BASE", tmp_path / "attachments")
    from fastapi.testclient import TestClient

    c = TestClient(agent.app)
    h = {"authorization": "Bearer tok", "x-device-id": "phone-1"}
    r = c.post("/v1/ai/chat/attachment", headers=h,
               json={"name": "clip.bin", "size": 3, "mime": "application/octet-stream"})
    assert r.status_code == 200, r.text
    aid = r.json()["aid"]
    payload = b"abc"
    r = c.post(f"/v1/ai/chat/attachment/{aid}/chunk", headers=h,
               params={"offset": 0, "total": 3, "final": 1, "sha256": hashlib.sha256(payload).hexdigest()},
               content=payload)
    assert r.status_code == 200, r.text
    assert r.json()["done"] is True
    assert c.get(f"/v1/ai/chat/attachment/{aid}", headers=h).json()["have"] == 3
    assert c.post("/v1/ai/chat/attachment", headers={"authorization": "Bearer tok"},
                  json={"name": "x", "size": 1}).status_code == 400


def test_sweep_leaves_a_folder_that_is_still_being_made(monkeypatch, tmp_path: Path):
    import os
    monkeypatch.setattr(ca, "BASE", tmp_path / "attachments")
    half = tmp_path / "attachments" / ca._dev_key("phone-1") / ("a" * 24)
    half.mkdir(parents=True)
    assert ca.sweep() == 0 and half.is_dir()          # another upload started between mkdir and its meta.json
    old = time.time() - ca.PART_TTL - 60
    os.utime(half, (old, old))
    assert ca.sweep() == 1 and not half.exists()


def test_cap_skips_an_unfinished_upload_and_a_slow_upload_lives(monkeypatch, tmp_path: Path):
    import json
    monkeypatch.setattr(ca, "BASE", tmp_path / "attachments")
    slow = ca.start("phone-1", "slow.bin", 8, "")["aid"]
    ca.chunk("phone-1", slow, 0, b"abcd", 8)
    meta = tmp_path / "attachments" / ca._dev_key("phone-1") / slow / "meta.json"
    doc = json.loads(meta.read_text())
    meta.write_text(json.dumps({**doc, "created": time.time() - ca.PART_TTL - 60}))
    done = ca.start("phone-1", "done.bin", 4, "")["aid"]
    ca.chunk("phone-1", done, 0, b"wxyz", 4, True)
    monkeypatch.setattr(ca, "MAX_DEVICE_BYTES", 5)
    assert ca.sweep() == 1
    assert ca.info("phone-1", slow)["have"] == 4 and not (meta.parent.parent / done).exists()
