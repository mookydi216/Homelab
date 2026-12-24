"""2026-12-06: splat jobs - upload pieces, frame picking, one job at a time, failure reasons."""
from __future__ import annotations

import time
import zipfile
from pathlib import Path
from typing import Any

import pytest

import splat_jobs as sj


def test_upload_pieces_and_refuse_other_files(tmp_path: Path) -> None:
    jobs = sj.SplatJobs(tmp_path)
    j = jobs.create("Mug")
    jobs.add_piece(j["id"], "a.jpg", 0, b"abc", False)
    jobs.add_piece(j["id"], "a.jpg", 1, b"def", True)
    assert (tmp_path / j["id"] / "input" / "a.jpg").read_bytes() == b"abcdef"
    assert jobs.get(j["id"])["files"] == ["a.jpg"]
    with pytest.raises(ValueError):
        jobs.add_piece(j["id"], "evil.sh", 0, b"x", True)
    with pytest.raises(KeyError):
        jobs.get("../etc")


def test_frames_are_capped_and_zipped_and_too_few_is_a_clear_error(tmp_path: Path) -> None:
    jobs = sj.SplatJobs(tmp_path)
    j = jobs.create("Few")
    for i in range(5):
        jobs.add_piece(j["id"], f"p{i}.jpg", 0, b"x" * (100 + i), True)
    with pytest.raises(RuntimeError, match="at least 12"):
        jobs.make_frames(j["id"])
    sj.MAX_FRAMES, old = 20, sj.MAX_FRAMES
    try:
        k = jobs.create("Many")
        for i in range(50):
            jobs.add_piece(k["id"], f"p{i:02d}.jpg", 0, b"x" * (100 + i % 7), True)
        z = jobs.make_frames(k["id"])
        with zipfile.ZipFile(z) as zf:
            names = zf.namelist()
        assert len(names) == 20 and all(n.startswith("images/") for n in names)
        assert jobs.get(k["id"])["frames"] == 20
    finally:
        sj.MAX_FRAMES = old


def test_job_runs_worker_and_reports_failure(tmp_path: Path) -> None:
    jobs = sj.SplatJobs(tmp_path)
    j = jobs.create("Chair")
    for i in range(14):
        jobs.add_piece(j["id"], f"p{i}.jpg", 0, b"y" * 50, True)

    def worker(jid: str) -> None:
        (tmp_path / jid / "splat.ply").write_bytes(b"p" * 5000)

    jobs.worker = worker
    jobs.start(j["id"])
    for _ in range(100):
        if jobs.get(j["id"])["state"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert jobs.get(j["id"])["state"] == "done"
    k = jobs.create("Broken")
    for i in range(14):
        jobs.add_piece(k["id"], f"p{i}.jpg", 0, b"y" * 50, True)

    def bad(jid: str) -> Any:
        raise RuntimeError("the gaming PC is off")

    jobs.worker = bad
    jobs.start(k["id"])
    for _ in range(100):
        if jobs.get(k["id"])["state"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert jobs.get(k["id"])["state"] == "failed" and "off" in jobs.get(k["id"])["error"]


def test_cancelled_while_waiting_for_its_turn_stays_cancelled(tmp_path: Path) -> None:
    jobs = sj.SplatJobs(tmp_path)
    j = jobs.create("Vase")
    jobs.add_piece(j["id"], "a.jpg", 0, b"y", True)
    ran: list[str] = []
    jobs.worker = ran.append
    with jobs._turn:
        jobs.start(j["id"])
        jobs.cancel(j["id"])
    time.sleep(0.2)
    with jobs._turn:
        assert jobs.get(j["id"])["state"] == "cancelled" and not ran
    jobs.update(j["id"], state="done")
    assert jobs.cancel(j["id"])["state"] == "done"           # a finished splat is not lost by a late tap
