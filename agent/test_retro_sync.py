"""Smoke test for retro handheld support (ROM library, pushed files, save sync, streaming info).
Run with the agent's venv python: python test_retro_sync.py"""
from __future__ import annotations

import datetime
import os
import tempfile
from pathlib import Path

TODAY = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
TMP = Path(tempfile.mkdtemp())
(TMP / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n')
os.environ["HOMELAB_AGENT_CONFIG"] = str(TMP / "config.toml")
os.environ["HOMELAB_ACCESS"] = str(TMP / "access.json")
os.environ["HOMELAB_SECURITY"] = str(TMP / "security.json")
os.environ["HOMELAB_PROFILES"] = str(TMP / "profiles.json")
os.environ["HOMELAB_CLOUD"] = str(TMP / "cloud")
RETRO = TMP / "retro"
os.environ["HOMELAB_RETRO"] = str(RETRO)

import server_app as agent  # noqa: E402
agent.load_routes()
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(agent.app)
H = {"authorization": "Bearer testtoken"}


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemExit(f"FAIL: {msg}")
    print(f"  ok  {msg}")


# server time (the R36H-has-no-RTC fix)
r = c.get("/v1/retro/time", headers=H)
check(r.status_code == 200 and "epoch_ms" in r.json(), "GET /v1/retro/time")

# empty library to start
r = c.get("/v1/retro/roms", headers=H)
check(r.status_code == 200 and r.json()["roms"] == [], "empty rom library")
check(r.json()["free_bytes"] > 0, "free_bytes reports real disk space")

# add a rom on disk, it shows up
(RETRO / "roms" / "snes").mkdir(parents=True)
(RETRO / "roms" / "snes" / "game.sfc").write_bytes(b"ROMDATA" * 100)
agent.retro_library.forget_rom_list()  # the list is kept for two minutes; this file came from outside
r = c.get("/v1/retro/roms", headers=H)
roms = r.json()["roms"]
check(len(roms) == 1 and roms[0]["system"] == "snes" and roms[0]["name"] == "game.sfc", "rom appears in listing")

r = c.get("/v1/retro/roms/download", params={"system": "snes", "name": "game.sfc"}, headers=H)
check(r.status_code == 200 and r.content == b"ROMDATA" * 100, "rom downloads whole")

r = c.get("/v1/retro/roms/download", params={"system": "snes", "name": "game.sfc", "offset": 3, "length": 4}, headers=H)
check(r.content == b"DATA", "rom downloads a byte range")

r = c.get("/v1/retro/roms/download", params={"system": "snes", "name": "../../secret"}, headers=H)
check(r.status_code == 404, "path traversal in rom name is rejected")

# rom upload (web UI library management) - two chunks, resumable
payload = b"NEWGAME!" * 500
r = c.post("/v1/retro/roms/upload", params={"system": "gba", "name": "hero.gba", "offset": 0, "total": len(payload)},
          headers=H, content=payload[:2000])
check(r.status_code == 200 and r.json()["have"] == 2000, "rom upload first chunk")
r = c.post("/v1/retro/roms/upload", params={"system": "gba", "name": "hero.gba", "offset": 2000, "total": len(payload)},
          headers=H, content=payload[2000:])
check(r.json()["have"] == len(payload), "rom upload final chunk completes it")
r = c.get("/v1/retro/roms/download", params={"system": "gba", "name": "hero.gba"}, headers=H)
check(r.content == payload, "uploaded rom downloads back whole and correct")
check(any("added rom gba/hero.gba" in e["x"] for e in agent.security.log_tail(10)), "rom upload reaches the activity log")
r = c.delete("/v1/retro/roms", params={"system": "gba", "name": "hero.gba"}, headers=H)
check(r.status_code == 200, "rom delete")
r = c.get("/v1/retro/roms/download", params={"system": "gba", "name": "hero.gba"}, headers=H)
check(r.status_code == 404, "deleted rom is really gone")

# folder-based games (ports/ScummVM): nested files, listed and fetched by their full relative
# path so two games sharing a file BASENAME in different subfolders never collide (T1000E-style
# retro-sync-client audit)
r = c.post("/v1/retro/roms/upload", params={"system": "ports", "name": "GameA/data.dat", "offset": 0, "total": 5}, headers=H, content=b"AAAAA")
check(r.json()["have"] == 5, "nested rom A uploads under its own subfolder")
r = c.post("/v1/retro/roms/upload", params={"system": "ports", "name": "GameB/data.dat", "offset": 0, "total": 6}, headers=H, content=b"BBBBBB")
check(r.json()["have"] == 6, "nested rom B (same basename, different subfolder) uploads independently")
ra = c.get("/v1/retro/roms/download", params={"system": "ports", "name": "GameA/data.dat"}, headers=H)
rb = c.get("/v1/retro/roms/download", params={"system": "ports", "name": "GameB/data.dat"}, headers=H)
check(ra.content == b"AAAAA" and rb.content == b"BBBBBB", "both nested files kept their own distinct bytes - no splicing")
names = {r["name"] for r in c.get("/v1/retro/roms", headers=H).json()["roms"] if r["system"] == "ports"}
check(names == {"GameA/data.dat", "GameB/data.dat"}, "both nested files listed by their full relative path")

# a top-level .sh launcher (owner decision, 2026-11-08: Ports games need this to launch after
# install) is accepted; an equally-unrecognised top-level .txt is still refused
r = c.post("/v1/retro/roms/upload", params={"system": "ports", "name": "launch.sh", "offset": 0, "total": 9}, headers=H, content=b"#!/bin/sh")
check(r.status_code == 200 and r.json()["have"] == 9, "top-level .sh launcher upload is accepted")
check(any(x["system"] == "ports" and x["name"] == "launch.sh" for x in c.get("/v1/retro/roms", headers=H).json()["roms"]),
     "the .sh launcher is listed")
r = c.post("/v1/retro/roms/upload", params={"system": "ports", "name": "readme.txt", "offset": 0, "total": 4}, headers=H, content=b"read")
check(r.status_code == 400, "a top-level .txt is still refused")

# a name with characters that must be query-encoded to survive the trip at all
weird = "Sonic & Knuckles #2.zip"
r = c.post("/v1/retro/roms/upload", params={"system": "genesis", "name": weird, "offset": 0, "total": 4}, headers=H, content=b"WXYZ")
check(r.json()["have"] == 4, "rom name with & and # uploads")
r = c.get("/v1/retro/roms/download", params={"system": "genesis", "name": weird}, headers=H)
check(r.content == b"WXYZ", "rom name with & and # downloads back correctly")

# resume must come from the server's own record of a real .part file, never a client guess
r = c.get("/v1/retro/roms/upload/status", params={"system": "ports", "name": "GameC/never-started.dat"}, headers=H)
check(r.json()["have"] == 0, "upload status is 0 for a file that was never started")
c.post("/v1/retro/roms/upload", params={"system": "ports", "name": "GameC/partial.dat", "offset": 0, "total": 9}, headers=H, content=b"PART")
r = c.get("/v1/retro/roms/upload/status", params={"system": "ports", "name": "GameC/partial.dat"}, headers=H)
check(r.json()["have"] == 4, "upload status reports the real size of an in-progress .part file")

# an empty file must still be created - "uploaded" with nothing sent would never actually exist
r = c.post("/v1/retro/roms/upload", params={"system": "ports", "name": "GameD/empty.dat", "offset": 0, "total": 0}, headers=H, content=b"")
check(r.json()["have"] == 0, "zero-byte rom upload is accepted")
r = c.get("/v1/retro/roms/download", params={"system": "ports", "name": "GameD/empty.dat"}, headers=H)
check(r.status_code == 200 and r.content == b"", "the zero-byte file really exists on the server now")

# pushed files
(RETRO / "pushed").mkdir(parents=True, exist_ok=True)
(RETRO / "pushed" / "retro-sync.py").write_text("print('hi')\n")
r = c.get("/v1/retro/pushed/manifest", headers=H)
check("retro-sync.py" in r.json()["files"], "pushed manifest lists a file")
r = c.get("/v1/retro/pushed/file", params={"name": "retro-sync.py"}, headers=H)
check(r.content == b"print('hi')\n", "pushed file downloads")

# save slots: version only ever increases, never trusts a client clock
r = c.get("/v1/retro/saves/manifest", headers=H)
check(r.json()["slots"] == {}, "no save slots yet")
r = c.post("/v1/retro/saves/put", params={"slot": "snes/game"}, headers={**H, "x-device-id": "r36h-1"}, content=b"save-v1")
check(r.status_code == 200 and r.json()["version"] == 1, "first save push is version 1")
r = c.post("/v1/retro/saves/put", params={"slot": "snes/game"}, headers={**H, "x-device-id": "retroid-1"}, content=b"save-v2")
check(r.json()["version"] == 2, "second push from a different device bumps to version 2")
r = c.get("/v1/retro/saves/get", params={"slot": "snes/game"}, headers=H)
check(r.content == b"save-v2" and r.headers["x-retro-meta"], "pulling a slot returns the newest bytes + meta")
r = c.get("/v1/retro/saves/manifest", headers=H)
check(r.json()["slots"]["snes/game"]["version"] == 2, "manifest reflects the latest version")

r = c.get("/v1/retro/saves/latest", headers=H)
check(r.json()["slot"] == "snes/game" and r.json()["version"] == 2, "latest-save tile points at the newest slot")

r = c.get("/v1/retro/activity", headers=H)
check(r.status_code == 200 and r.json()["days"].get(TODAY, 0) >= 2, "today's save pushes show up in the activity heatmap")

# save history: the version a pull overwrote is still recoverable
r = c.get("/v1/retro/saves/history", params={"slot": "snes/game"}, headers=H)
check(r.json()["versions"] == [1], "v1 is kept as history after v2 overwrote it")
r = c.get("/v1/retro/saves/get_version", params={"slot": "snes/game", "version": 1}, headers=H)
check(r.content == b"save-v1", "an old save version can still be restored")
r = c.get("/v1/retro/saves/get_version", params={"slot": "snes/game", "version": 99}, headers=H)
check(r.status_code == 404, "a never-existed version 404s")
for i in range(3, 10):  # push enough versions to exercise the SAVE_HISTORY trim
    c.post("/v1/retro/saves/put", params={"slot": "snes/game"}, headers={**H, "x-device-id": "r36h-1"}, content=f"save-v{i}".encode())
r = c.get("/v1/retro/saves/history", params={"slot": "snes/game"}, headers=H)
check(len(r.json()["versions"]) == 8, "young versions are all kept (30-day safety net, 2026-12-17)")

# BIOS library: hash-diffed like pushed files, chunk-downloaded like roms
(RETRO / "bios" / "psx").mkdir(parents=True, exist_ok=True)
(RETRO / "bios" / "psx" / "scph1001.bin").write_bytes(b"BIOSDATA" * 50)
r = c.get("/v1/retro/bios/manifest", headers=H)
check("psx/scph1001.bin" in r.json()["files"], "bios manifest lists a file")
r = c.get("/v1/retro/bios/download", params={"name": "psx/scph1001.bin"}, headers=H)
check(r.content == b"BIOSDATA" * 50, "bios file downloads whole")
r = c.get("/v1/retro/bios/download", params={"name": "../../secret"}, headers=H)
check(r.status_code == 404, "path traversal in bios name is rejected")

# bios upload + delete (web UI library management)
bios_payload = b"SATURNBIOS" * 1000
r = c.post("/v1/retro/bios/upload", params={"name": "saturn/sega101.bin", "offset": 0, "total": len(bios_payload)},
          headers=H, content=bios_payload)
check(r.json()["have"] == len(bios_payload), "bios upload completes in one chunk")
r = c.get("/v1/retro/bios/manifest", headers=H)
check("saturn/sega101.bin" in r.json()["files"], "uploaded bios appears in manifest")
r = c.delete("/v1/retro/bios", params={"name": "saturn/sega101.bin"}, headers=H)
check(r.status_code == 200, "bios delete")
r = c.get("/v1/retro/bios/manifest", headers=H)
check("saturn/sega101.bin" not in r.json()["files"], "deleted bios is really gone")

# streaming discovery endpoint doesn't blow up even with no Sunshine installed
r = c.get("/v1/retro/streaming", headers=H)
check(r.status_code == 200 and "ports" in r.json(), "GET /v1/retro/streaming")

# pairing a retro device gets its own device key (same mechanism as phone/watch) - driven straight
# against the Gate ASGI app with a local client IP (TestClient's fake client address reads as
# "external" and the Gate's plain-HTTP pairing endpoints are local-only on purpose).
import asyncio
import hashlib
import hmac
import json as json_mod


def asgi(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    out: dict = {}
    raw = b"" if body is None else json_mod.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]
        elif msg["type"] == "http.response.body":
            out["body"] = out.get("body", b"") + msg.get("body", b"")

    scope = {"type": "http", "method": method, "path": path, "headers": [], "query_string": b"",
             "client": ("127.0.0.1", 1234), "server": ("127.0.0.1", 8791)}
    asyncio.run(agent.secure_app(scope, receive, send))
    return out["status"], json_mod.loads(out["body"])


status, body = asgi("POST", "/local/pairing")
check(status == 200 and "words" in body, "pairing words are issued")
words = body["words"]
key = hashlib.pbkdf2_hmac("sha256", "-".join(words.split()).encode(), agent.secure_app.pairing.salt, 200_000, 32)
proof = hmac.new(key, b"pair-request", hashlib.sha256).hexdigest()
status, body = asgi("POST", "/lan/pair", {"proof": proof, "device": {"k": "retro", "d": "r36h-1", "n": "My R36H"}})
check(status == 200, "a retro device can pair and get its own key")
check("r36h-1" in agent.device_keys.state, "device key store now holds the R36H's id")
check(agent.device_keys.state["r36h-1"]["kind"] == "retro", "its kind is recorded as retro")

print("ALL OK")
