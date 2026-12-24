"""Sending a game to the gaming PC (fake ssh / scp) and the game list. python test_game_transfer.py"""
import base64
import subprocess
import tempfile
import time
from pathlib import Path

import game_store
import game_transfer as g

D = Path(tempfile.mkdtemp(prefix="game-transfer-"))
g.ALLOWED = [D]


def _send(scp):
    seen = []

    def run(cmd, **k):
        seen.append(cmd)
        if cmd[0] == "scp":
            return scp(cmd)
        return subprocess.CompletedProcess(cmd, 0, "5\n", "")
    src = D / "Baldur's Gate: $(x)"
    src.mkdir(exist_ok=True)
    (src / "a.bin").write_bytes(b"12345")
    t = g.Transfers(lambda: "pc", run=run)
    t.start(src)
    for _ in range(100):
        if t.list()[0]["state"] in ("done", "failed"):
            break
        time.sleep(.02)
    return t.list()[0], seen


def test_names_with_quotes_arrive():
    job, seen = _send(lambda c: subprocess.CompletedProcess(c, 0, "", ""))
    assert job["state"] == "done" and job["dest"] == "E:/Games/Homelab/Baldur's Gate_ $(x)", job
    script = base64.b64decode(seen[0][-1].split()[-1]).decode("utf-16-le")
    assert "'E:/Games/Homelab/Baldur''s Gate_ $(x)'" in script and "$(x)" not in seen[0][-1]


def test_a_timeout_ends_the_job():
    def slow(c):
        raise subprocess.TimeoutExpired(c, 1)
    assert _send(slow)[0]["state"] == "failed"


def test_game_title_can_change_but_an_id_alone_keeps_it():
    s = game_store.GameStore(D / "games.json")
    gid = s.upsert("Portl")["id"]
    assert s.upsert("Portal", id=gid)["title"] == "Portal"
    assert s.upsert(gid, id=gid, status="ready")["title"] == "Portal"


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f()
            print("ok", n)
