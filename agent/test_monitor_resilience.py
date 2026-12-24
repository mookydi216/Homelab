"""Owner report 2026-11-27: a slow job on one domain must not make the agent look offline.

The maintenance loop and the shared /v1/sync overview have reserved pools and loop-side deadlines.
A timed-out worker is never cancelled - it finishes in its own pool while the reply uses cached data.
"""

import asyncio
import concurrent.futures
import threading
import time


class Req:
    headers: dict = {}


def test_maintenance_offload_has_a_loop_side_deadline_without_cancelling_the_worker():
    import server_app

    started = threading.Event()
    calls: list[int] = []

    def slow() -> str:
        calls.append(1)
        started.set()
        time.sleep(0.25)
        return "done"

    async def scenario():
        old = server_app.EXECUTORS.get("maintenance")
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="test-maint")
        server_app.EXECUTORS["maintenance"] = pool
        server_app._MAINTENANCE_INFLIGHT.clear()
        try:
            loop = asyncio.get_running_loop()
            t0 = loop.time()
            first = asyncio.create_task(server_app._bounded_offload("test", slow, 0.05, None))
            while not started.is_set():
                await asyncio.sleep(0)
            tick_after = loop.time() - t0
            timed_out = await first
            reused = await server_app._bounded_offload("test", slow, 0.5, None)
            return tick_after, timed_out, reused, loop.time() - t0
        finally:
            server_app._MAINTENANCE_INFLIGHT.clear()
            if old is None:
                server_app.EXECUTORS.pop("maintenance", None)
            else:
                server_app.EXECUTORS["maintenance"] = old
            pool.shutdown(wait=True)

    tick_after, timed_out, reused, total = asyncio.run(scenario())
    assert tick_after < 0.10, f"maintenance work blocked the event loop for {tick_after:.3f}s"
    assert timed_out is None, "a slow tick uses the fallback instead of holding the loop"
    assert reused == "done" and total >= 0.20, "the same worker finishes; it is not cancelled on timeout"
    assert len(calls) == 1, "the second caller reuses the single-flight worker"


def test_sync_wait_reserves_room_for_the_overview_build():
    import routes_status as rs

    recorded: list[float] = []

    async def fake_wait(_quiet: bool, _since: int, timeout: float) -> None:
        recorded.append(timeout)

    async def fake_overview(_budget: float = 10.0) -> dict:
        return {}

    old_wait, old_shared = rs.hub.wait, rs._overview_shared
    rs.hub.wait, rs._overview_shared = fake_wait, fake_overview
    try:
        asyncio.run(rs.sync(Req(), e=rs.hub.epoch, s=rs.hub.all, q=0, wait=55))
    finally:
        rs.hub.wait, rs._overview_shared = old_wait, old_shared
    assert recorded and recorded[0] <= 55 - rs._SYNC_BUILD_BUDGET_S + 0.01


def test_overview_deadline_serves_last_snapshot_and_leaves_build_running():
    import routes_status as rs

    calls: list[int] = []

    def slow_overview() -> dict:
        calls.append(1)
        time.sleep(0.20)
        return {"fresh": True}

    old_overview, old_ov = rs.overview, rs._OV
    rs.overview = slow_overview
    rs._OV = ((-99, -99), time.monotonic(), {"cached": True})  # stale key: force a fresh build

    async def scenario():
        result = await rs._overview_shared(0.05)
        inflight = rs._OV_INFLIGHT
        if inflight is not None:
            await inflight[1]
        return result

    try:
        assert asyncio.run(scenario()) == {"cached": True}
    finally:
        rs.overview = old_overview
        rs._OV = old_ov
        rs._OV_INFLIGHT = None
    assert calls == [1], "the shielded build was not cancelled when the caller timed out"
