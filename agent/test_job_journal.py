"""Tests for job_journal - run: pytest -q test_job_journal.py"""
from __future__ import annotations

import json
import time

import job_journal as jj


def _fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(jj, "PATH", tmp_path / "jobs.json")
    monkeypatch.setattr(jj, "_MEM", None)
    monkeypatch.setattr(jj, "_LAST_WRITE", 0.0)
    monkeypatch.setattr(jj, "_TIMER", None)


def test_long_job_survives_past_30_minutes_while_it_keeps_updating(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    jj.save("oc", "a", {"started": time.time() - 50 * 60, "text": "hi", "done": True})
    monkeypatch.setattr(jj, "_MEM", None)   # as after a restart
    assert "a" in jj.load("oc")


def test_streaming_saves_are_coalesced_and_finished_job_is_written_at_once(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    writes = []
    real = jj._write
    monkeypatch.setattr(jj, "_write", lambda d: (writes.append(1), real(d)))
    for i in range(20):
        jj.save("chat", "b", {"started": time.time(), "text": "x" * i})
    assert len(writes) == 1
    jj.save("chat", "b", {"started": time.time(), "text": "done", "done": True})
    assert len(writes) == 2 and json.loads((tmp_path / "jobs.json").read_text())["chat:b"]["text"] == "done"


def test_long_step_lists_are_capped(tmp_path, monkeypatch):
    _fresh(tmp_path, monkeypatch)
    jj.save("oc", "c", {"started": time.time(), "steps": list(range(1000)), "done": True})
    assert len(jj.load("oc")["c"]["steps"]) == jj.MAX_LIST


def test_restored_jobs_are_copies(tmp_path, monkeypatch):
    import threading
    _fresh(tmp_path, monkeypatch)
    jj.save("chat", "a", {"started": time.time(), "text": "x", "done": True})
    got = jj.load("chat")["a"]
    got["stop"] = threading.Event()          # what localai does on restore
    jj.save("chat", "b", {"started": time.time(), "text": "y", "done": True})   # must still write
    assert "b" in jj.load("chat")
