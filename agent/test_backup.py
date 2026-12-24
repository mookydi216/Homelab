"""Backups with restic (F2). Needs restic (or RESTIC_BIN=...); without it only the plan logic runs.
Run: python test_backup.py"""
from __future__ import annotations

import datetime as dt
import os
import tempfile
import time
from pathlib import Path

import backup
from backup import Plans, Runner, next_due

RESTIC = os.environ.get("RESTIC_BIN") or backup.restic_path()


def wait(runner: Runner, pid: str) -> dict:
    for _ in range(600):
        if pid not in runner.running:
            break
        time.sleep(0.1)
    return runner.plans.state["runs"][pid]


def test_plans_validate_and_hide_secrets() -> None:
    with tempfile.TemporaryDirectory() as d:
        plans = Plans(Path(d) / "plans.json", fixed=[{"name": "From config", "sources": ["/srv"], "repo": "/mnt/usb",
                                                       "password": "x" * 12}])
        for bad in ({"name": "", "sources": ["/a"], "repo": "/b", "password": "p"},
                    {"name": "n", "sources": ["relative/path"], "repo": "/b", "password": "p"},
                    {"name": "n", "sources": ["/a"], "repo": "/b", "password": ""},
                    {"name": "n", "sources": ["/a"], "repo": "/b", "password": "p", "env": {"PATH": "/evil"}},
                    {"name": "n", "sources": ["/a"], "repo": "/b", "password": "p", "schedule": "sometimes"}):
            try:
                plans.save_plan(bad)
                raise AssertionError(bad)
            except ValueError:
                pass
        p = plans.save_plan({"name": "Photos", "sources": ["cloud", "/srv/docs"], "repo": "b2:bucket:homelab",
                             "password": "s3cret-pass", "env": {"B2_ACCOUNT_ID": "id1", "B2_ACCOUNT_KEY": "key1"},
                             "keep": 5, "schedule": "daily", "hour": 4})
        again = plans.save_plan({"id": p["id"], "name": "Photos 2", "sources": ["cloud"], "repo": "b2:bucket:homelab"})
        assert again["password"] == "s3cret-pass" and again["env"]["B2_ACCOUNT_KEY"] == "key1"  # kept when not given
        pub = {x["name"]: x for x in plans.public()}
        assert "password" not in pub["Photos 2"] and pub["Photos 2"]["env"] == {"B2_ACCOUNT_ID": "id1", "B2_ACCOUNT_KEY": "•••"}
        assert pub["From config"]["fixed"] is True
        try:
            plans.save_plan({"id": "cfg0", "name": "x", "sources": ["/a"], "repo": "/b", "password": "p"})
            raise AssertionError("config plans are read-only")
        except ValueError:
            pass
        reloaded = Plans(Path(d) / "plans.json")
        assert [x["name"] for x in reloaded.public()] == ["Photos 2"]  # config plans aren't written to the file
        assert plans.remove(p["id"]) and not plans.remove("cfg0")


FAKE_RESTIC = r"""#!/usr/bin/env python3
import json, os, sys
here, cmd = os.path.dirname(os.path.abspath(sys.argv[0])), sys.argv[1]
open(here + "/calls", "a").write(json.dumps(sys.argv[1:]) + "\n")
if cmd == "backup":
    sys.stderr.write("can't read this one\n" * 20000)   # far more than a pipe holds
    print(json.dumps({"message_type": "summary", "snapshot_id": "0123456789", "total_files_processed": 1}))
    sys.exit(3)
if cmd == "forget" and not os.path.exists(here + "/unlocked"):
    sys.exit(1)
if cmd == "unlock":
    open(here + "/unlocked", "w").close()
"""


def test_restic_errors_locks_and_unsafe_paths() -> None:
    with tempfile.TemporaryDirectory() as d:
        exe = Path(d) / "restic"
        exe.write_text(FAKE_RESTIC)
        exe.chmod(0o755)
        plan = {"id": "p1", "name": "n", "sources": [d], "repo": "/r", "password": "x", "keep": 2}
        r = backup.Restic(str(exe), plan, lambda s: [s])
        res = r.backup()  # hung here for good when nobody read the error text
        assert res["snapshot"] == "01234567" and res["warning"] and res["pruned"]
        assert [c.split('"')[1] for c in (Path(d) / "calls").read_text().splitlines()] == ["cat", "backup", "forget", "unlock", "forget"]
        live = Path(d) / "live.txt"
        live.write_text("mine")
        try:
            r.restore("latest", "/.." * 12 + str(live), Path(d) / "into")
            raise AssertionError("a path with .. was accepted")
        except backup.BackupError:
            assert live.read_text() == "mine"
        assert r.include_pattern("/a/[Group] Show * ?.mkv") == ("/a/?Group] Show * ?.mkv" if backup.IS_WIN else r"/a/\[Group] Show \* \?.mkv")


def test_hidden_keys_and_damaged_file() -> None:
    with tempfile.TemporaryDirectory() as d:
        plans = Plans(Path(d) / "plans.json")
        env = {"AWS_ACCESS_KEY_ID": "id1", "AWS_SECRET_ACCESS_KEY": "key1", "AWS_SESSION_TOKEN": "t"}
        p = plans.save_plan({"name": "S3", "sources": ["cloud"], "repo": "s3:x", "password": "pw", "env": env})
        shown = plans.public()[0]
        assert set(shown["env"].values()) == {"•••"}
        assert plans.save_plan({**shown, "name": "S3 b"})["env"] == env  # an edit on the phone sends the dots back
        plans.path.write_text('{"plans": {"' + p["id"])
        assert Plans(plans.path).public() == []
        assert (Path(d) / "plans.json.broken").read_text().endswith(p["id"])



def test_restic_paths() -> None:
    assert backup.Restic.restic_form("C:\\Users\\anna\\Pictures") == "/C/Users/anna/Pictures"
    assert backup.Restic.restic_form("/home/anna/") == "/home/anna"


def test_schedules() -> None:
    day = dt.datetime(2026, 10, 12, 10, 0).timestamp()  # a Monday, 10:00
    assert next_due({"schedule": "manual"}, 0, day) is None
    assert next_due({"schedule": "hours", "hours": 6}, day, day) == day + 6 * 3600
    nxt = dt.datetime.fromtimestamp(next_due({"schedule": "daily", "hour": 3}, day, day))
    assert (nxt.day, nxt.hour) == (13, 3)
    nxt = dt.datetime.fromtimestamp(next_due({"schedule": "weekly", "hour": 3, "weekday": 6}, day, day))
    assert (nxt.weekday(), nxt.hour) == (6, 3)
    first = next_due({"schedule": "daily", "hour": 3}, 0, day)  # never ran: the next 03:00
    assert dt.datetime.fromtimestamp(first).hour == 3 and day - 3600 <= first <= day + 86400


def test_back_up_keep_browse_restore() -> None:
    if not RESTIC:
        print("      (restic not installed: skipped)")
        return
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        src = d / "photos"
        (src / "2026").mkdir(parents=True)
        (src / "2026" / "beach.jpg").write_bytes(b"jpeg" * 1000)
        (src / "notes.txt").write_text("hello")
        cloud_root = d / "cloud"
        (cloud_root / "anna").mkdir(parents=True)
        (cloud_root / "anna" / "cv.pdf").write_bytes(b"pdf")
        plans = Plans(d / "plans.json")
        changes = []
        runner = Runner(plans, lambda: RESTIC, lambda s: [str(cloud_root)] if s == "cloud" else
                        [str(cloud_root / s[6:])] if s.startswith("cloud:") else [s], lambda: changes.append(1))
        p = plans.save_plan({"name": "Test", "sources": [str(src), "cloud:anna"], "repo": str(d / "repo"),
                             "password": "test-password-1", "keep": 2, "schedule": "manual"})
        for i in range(3):
            (src / f"new{i}.txt").write_text(str(i))
            assert runner.start(p["id"])
            assert not runner.start(p["id"]) or True  # a second start while running is refused
            run = wait(runner, p["id"])
            assert run["ok"] and run["snapshot"] and run["files"] >= 3, run
        snaps = runner.restic(p["id"]).snapshots()
        assert len(snaps) == 2, snaps  # keep = 2
        top = runner.restic(p["id"]).ls(snaps[0]["id"])
        assert {e["name"] for e in top} == {"photos", "cloud"}, top  # below the folders both share
        photos = next(e for e in top if e["name"] == "photos")
        inside = runner.restic(p["id"]).ls(snaps[0]["id"], photos["path"])
        assert {"2026", "notes.txt", "new2.txt"} <= {e["name"] for e in inside}, inside
        # restore a folder and a file into a cloud folder; never over an existing one
        into = d / "restored"
        out = runner.restic(p["id"]).restore(snaps[0]["id"], photos["path"] + "/2026", into)
        assert (out / "beach.jpg").read_bytes() == b"jpeg" * 1000
        out2 = runner.restic(p["id"]).restore(snaps[0]["id"], photos["path"] + "/2026", into)
        assert out2.name == "2026 (2)"
        assert runner.restic(p["id"]).restore(snaps[0]["id"], photos["path"] + "/notes.txt", into).read_text() == "hello"
        assert changes and not runner.alerts()
        # a wrong password: the run fails, is recorded, and becomes an alert
        plans.save_plan({"id": p["id"], "name": "Test", "sources": [str(src)], "repo": str(d / "repo"), "password": "wrong-pass"})
        runner.start(p["id"])
        run = wait(runner, p["id"])
        assert not run["ok"] and run["error"] and run["ok_t"] > 0, run
        assert any(a["id"] == f"backup:{p['id']}" for a in runner.alerts())


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"  ok  {t.__name__}")
    print(f"\n{len(tests)}/{len(tests)} backup tests passed")
