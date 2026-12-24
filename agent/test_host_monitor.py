"""Quick actions, their jobs and the schedules (host_monitor.py) - run: python test_host_monitor.py"""
from __future__ import annotations

import asyncio
import os
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="homelab-monitor-tests-"))
os.environ.update(HOMELAB_AGENT_CONFIG=str(TMP / "config.toml"), HOMELAB_ACCESS=str(TMP / "access.json"),
                  HOMELAB_STORAGE=str(TMP / "storage.json"), HOMELAB_SSH_KEYS=str(TMP / "ssh.json"))

import host_monitor as hm  # noqa: E402
from fastapi import HTTPException  # noqa: E402

hm.ACTIONS_PATH, hm.SCHEDULES_PATH = TMP / "actions.json", TMP / "schedules.json"
hm.jobs = hm.Jobs(TMP / "jobs.json")
hm.scheduler.items = []


async def _finish(action_id: str) -> dict:
    job = hm.jobs.jobs[await hm.jobs.start(action_id)]
    for _ in range(200):
        if job["done"]:
            break
        await asyncio.sleep(0.05)
    return hm.jobs.view(job)


def test_actions_made_on_the_phone_run_and_always_end() -> None:
    plain = hm.save_action({"name": "Hello", "run": "pwd; head -c 100000 /dev/zero | tr '\\0' x"})  # no folder; one very long line
    lost = hm.save_action({"name": "Lost", "run": "true", "cwd": str(TMP / "gone")})
    r = asyncio.run(_finish(plain["id"]))
    assert r["done"] and r["code"] == 0 and r["out"][0] == str(Path.home()), r
    r = asyncio.run(_finish(lost["id"]))
    assert r["done"] and r["code"] == -1 and "Could not run it" in r["out"][-1], r


def test_schedule_an_action_made_on_the_phone() -> None:
    a = hm.save_action({"name": "Later", "run": "true"})
    now = time.strftime("%H:%M")
    item = hm.scheduler.upsert({"what": f"action:{a['id']}", "at": now})
    try:
        hm.scheduler.upsert({"what": "action:rm -rf", "at": now})
        raise AssertionError("accepted")
    except HTTPException:
        pass
    before = len(hm.jobs.jobs)

    async def go() -> None:
        await hm.scheduler.tick()
        await asyncio.sleep(0.5)
    asyncio.run(go())
    assert item["last"] and "failed" not in item["last"] and len(hm.jobs.jobs) == before + 1
    # nothing due: the file is left alone
    hm.scheduler.items[0]["at"], hm.scheduler._minute = "00:00" if now != "00:00" else "12:00", ""
    os.utime(hm.SCHEDULES_PATH, (1, 1))
    asyncio.run(hm.scheduler.tick())
    assert hm.SCHEDULES_PATH.stat().st_mtime == 1


def test_stats_are_whole() -> None:
    s = hm.Stats()
    asyncio.run(s.sample())
    assert {"cpu", "load", "mem", "memt", "disks", "temp", "up", "rx", "tx", "cores"} <= set(s.data)
    assert s.history and s.top_processes()


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} monitor tests passed")
