"""Task 6 (2026-11-22): MangaDex feeds are paged, and Get all chapters is a manual per-series action.

Run with the agent's venv python: python test_manga_paging.py
Pytest runs the same script in a subprocess so the temporary agent config cannot leak into other tests.
"""
from __future__ import annotations

import subprocess
import sys


def test_manga_paging_script() -> None:
    """TEST-01: keep the standalone script, but make pytest collection side-effect free."""
    subprocess.run([sys.executable, __file__], check=True, timeout=120)


def main() -> None:
    import os
    import tempfile
    import threading
    import time
    from pathlib import Path

    TMP = Path(tempfile.mkdtemp())
    (TMP / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n')
    os.environ["HOMELAB_AGENT_CONFIG"] = str(TMP / "config.toml")
    os.environ["HOMELAB_ACCESS"] = str(TMP / "access.json")
    os.environ["HOMELAB_SECURITY"] = str(TMP / "security.json")
    os.environ["HOMELAB_PROFILES"] = str(TMP / "profiles.json")
    os.environ["HOMELAB_CLOUD"] = str(TMP / "cloud")

    import server_app as agent  # noqa: PLC0415
    agent.load_routes()
    import manga  # noqa: PLC0415
    from fastapi.testclient import TestClient  # noqa: PLC0415

    MID = "d773c8be-8e82-4ff1-a4e9-46171395319b"

    def check(cond: bool, msg: str) -> None:
        if not cond:
            raise SystemExit(f"FAIL: {msg}")
        print(f"  ok  {msg}")

    c = TestClient(agent.app)
    H = {"authorization": "Bearer testtoken"}

    manga._st["following"][MID] = {"title": "Youjo Senki", "chapters": [], "files": {}, "status": "to_read"}
    manga.disk_chapters = lambda title: []
    calls = []

    def fake_get(path, params=None):  # noqa: ANN001, ANN202
        params = params or {}
        offset, take = int(params.get("offset", 0)), int(params.get("limit", 100))
        calls.append((path, offset, take))
        total = 129   # the real live count for this series on 2026-11-22
        data = [{"id": f"chapter-{i}", "attributes": {"chapter": str(i), "translatedLanguage": "en",
                 "title": "", "publishAt": "2026-01-01", "pages": 10}} for i in range(offset, min(offset + take, total))]
        return {"data": data, "total": total}

    manga._get = fake_get
    manga._FEED_CACHE.clear()
    all_chapters = manga.chapters(MID, 0)
    check(len(all_chapters) == 129, "the whole feed is fetched, not just the first 20")
    check([c[1] for c in calls] == [0, 100], "MangaDex pages are requested with an advancing offset")

    calls.clear()
    manga._FEED_CACHE.clear()
    recent = manga.chapters(MID, 20)
    check(len(recent) == 20 and [c[1] for c in calls] == [0], "a 20-chapter preview makes one bounded call")

    started = []
    manga.start_download_all = lambda mid: started.append(mid) or {"started": True, "mid": mid}
    r = c.post(f"/v1/manga/{MID}/download-all", headers=H)
    check(r.status_code == 200 and started == [MID], "the per-series Get all chapters route starts a backfill")
    check(c.post("/v1/manga/00000000-0000-0000-0000-000000000000/download-all", headers=H).status_code in (200, 400),
          "an unknown series is handled without crashing")

    # A check returns a job at once; repeated taps join the same job instead of starting overlapping scans.
    gate = threading.Event()
    # "Check now" for all series now runs the full restart-safe catch-up; patch that entry point.
    real_manual = manga._manual_full_check

    def slow_check():  # noqa: ANN202
        gate.wait(3)
        return {"checked": 1, "new": 0}

    manga._manual_full_check = slow_check
    try:
        first = c.post("/v1/manga/check", headers=H).json()
        second = c.post("/v1/manga/check", headers=H).json()
        check(bool(first.get("job")) and first["job"] == second.get("job"), "check starts one background job")
        check(second.get("already_running") is True, "a second check joins the running job")
        status = c.get(f"/v1/manga/check/{first['job']}", headers=H).json()
        check(status.get("running") is True, "the job status is pollable while it runs")
        gate.set()
        deadline = time.time() + 5
        while time.time() < deadline:
            status = c.get(f"/v1/manga/check/{first['job']}", headers=H).json()
            if status.get("done"):
                break
            time.sleep(0.02)
        check(status.get("done") is True and status.get("checked") == 1, "poll reports the finished check")
    finally:
        gate.set()
        manga._manual_full_check = real_manual
    print("manga paging tests passed")


if __name__ == "__main__":
    main()
