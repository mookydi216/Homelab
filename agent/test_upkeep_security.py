"""2026-12-09 batch: loop watchdog, upkeep jobs, activity log chain, bad-token throttle, config guard."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))


def test_loop_watch_stuck_and_slow() -> None:
    import loop_watch
    w = loop_watch.LoopWatch()
    w.begin(); w.mark("photos"); w.end()
    assert w.alerts() == []
    w.last_done = time.time() - 300
    w.step = "photos"
    a = w.alerts()
    assert a and a[0]["id"] == "loop:stuck" and "photos" in a[0]["x"]
    w.last_done = time.time()
    w.slow = [{"t": int(time.time()), "total": 90.0, "step": "photos", "step_s": 85.0}] * 2
    assert any(x["id"] == "loop:slow:photos" for x in w.alerts())


def test_dead_torrents_rule() -> None:
    import upkeep
    now = time.time()
    rows = [{"name": "dead", "done": False, "num_seeds": 0, "last_activity": 0, "added_on": 0, "state": "stalledDL"},
            {"name": "seeded", "done": False, "num_seeds": 3, "last_activity": 0, "added_on": 0, "state": "stalledDL"},
            {"name": "paused", "done": False, "num_seeds": 0, "last_activity": 0, "added_on": 0, "state": "pausedDL"},
            {"name": "new", "done": False, "num_seeds": 0, "last_activity": 0, "added_on": now, "state": "stalledDL"},
            {"name": "finished", "done": True, "num_seeds": 0, "last_activity": 0, "added_on": 0, "state": "uploading"}]
    assert [t["name"] for t in upkeep.dead(rows, now)] == ["dead"]


def test_cache_trim_oldest_first() -> None:
    import upkeep
    d = Path(tempfile.mkdtemp())
    for i in range(5):
        (d / str(i)).write_bytes(b"x" * 1000)
        os.utime(d / str(i), (i + 1, i + 1))
    r = upkeep.trim(d, 2500)
    assert r["removed"] == 3 and sorted(p.name for p in d.iterdir()) == ["3", "4"]


def test_audit_chain_detects_a_removed_line() -> None:
    import sec_watch
    sec_watch.DIR = Path(tempfile.mkdtemp())
    sec_watch._last_hash = ""
    for i in range(4):
        sec_watch.record("POST", f"/v1/thing/{i}", 200, "dev1", "phone", "10.0.0.2", now=1_800_000_000 + i)
    assert sec_watch.record("GET", "/v1/thing", 200) is None              # reads are not logged
    assert sec_watch.record("POST", "/v1/media/progress", 200) is None    # chatter is not logged
    assert sec_watch.verify() == {"ok": True, "lines": 4, "broken_at": ""}
    f = next(sec_watch.DIR.glob("*.jsonl"))
    lines = f.read_text().splitlines()
    f.write_text("\n".join(lines[:1] + lines[2:]) + "\n")
    v = sec_watch.verify()
    assert not v["ok"] and v["broken_at"].endswith(":2")


def test_throttle_blocks_after_limit() -> None:
    import sec_watch
    t = sec_watch.Throttle(limit=3, window_s=60, block_s=600)
    assert not t.fail("1.2.3.4", 100) and not t.fail("1.2.3.4", 101)
    assert t.fail("1.2.3.4", 102) and t.blocked("1.2.3.4", 103) and not t.blocked("1.2.3.4", 800)
    assert not t.blocked("5.6.7.8", 103)


def test_config_guard_keeps_last_good_and_token() -> None:
    d = Path(tempfile.mkdtemp())
    cfg = d / "config.toml"
    code = "import server_config as c; print(c.TOKEN, c.PORT, bool(c.CONFIG_ERROR))"
    env = {**os.environ, "HOMELAB_AGENT_CONFIG": str(cfg)}
    here = str(Path(__file__).parent)
    cfg.write_text('token = "abc"\nport = 7\n')
    assert subprocess.run([sys.executable, "-c", code], cwd=here, env=env, capture_output=True, text=True).stdout.split() == ["abc", "7", "False"]
    cfg.write_text('token = "abc"\nport = = 7\n')
    out = subprocess.run([sys.executable, "-c", code], cwd=here, env=env, capture_output=True, text=True).stdout.split()
    assert out[-3:] == ["abc", "7", "True"]
    assert cfg.read_text().count("token") == 1    # no new token was appended


def test_config_writes_stay_valid() -> None:
    d = Path(tempfile.mkdtemp())
    cfg = d / "config.toml"
    cfg.write_text('name = "x"\ntoken = ""\n\n[paperless]   # documents\ntoken = "doc"\n')
    code = ("import server_config as c, tomllib\n"
            "c.set_config_value('share', 'C:\\\\Users\\\\d \"q\"')\nc.set_config_value('share', 'C:\\\\Users\\\\d \"q\"')\n"
            "c.set_config_table_value('paperless', 'on', True)\n"
            "t = tomllib.loads(c.CONFIG_PATH.read_text())\n"
            "assert t['share'] == 'C:\\\\Users\\\\d \"q\"' and t['paperless'] == {'token': 'doc', 'on': True}, t\n"
            "assert t['token'] == c.TOKEN; print(c.TOKEN)")
    env = {**os.environ, "HOMELAB_AGENT_CONFIG": str(cfg)}
    runs = [subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parent, env=env, capture_output=True, text=True) for _ in range(2)]
    assert runs[0].stdout.strip() and runs[0].stdout == runs[1].stdout, runs[0].stderr   # the same token on the next start
    assert cfg.stat().st_mode & 0o777 == 0o600


def test_stopped_torrents_are_not_dead() -> None:
    import upkeep
    old = {"name": "x", "num_seeds": 0, "last_activity": 1, "added_on": 1}
    assert [t["state"] for t in upkeep.dead([{**old, "state": s} for s in ("stalledDL", "pausedDL", "stoppedDL")], 1e9)] == ["stalledDL"]



if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("  ok ", name)
    print("upkeep/security tests passed")
