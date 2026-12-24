"""Tests for the twentieth batch of TestMode-only improvements. Run: python test_improvements_batch20.py"""
from __future__ import annotations

import extras
import logs
import project_digest
import restore_sim


# --------------------------------------------------------------------------- logs
def test_logs_level_helpers():
    assert logs.log_level("ERROR: disk full") == "error"
    assert logs.log_level("WARNING low space") == "warning"
    assert logs.log_level("INFO started") == "info"
    assert logs.log_level("just a line") == "message"
    assert logs.level_mark("error") == "[!]"
    assert logs.level_mark("message") == "[ ]"
    line = logs.log_line("ERROR password=supersecret12345")
    assert line.startswith("[!]") and "supersecret12345" not in line


def test_logs_summary_find():
    rows = ["ERROR boom", "WARNING careful", "INFO ok", "INFO fine", "hello"]
    s = logs.log_summary(rows)
    assert s["lines"] == 5 and s["error"] == 1 and s["warning"] == 1 and s["info"] == 2 and s["message"] == 1
    assert "5 lines, 1 error" == s["text"]
    found = logs.find_lines(["ERROR disk 99%", "INFO all good"], ["disk"])
    assert len(found) == 1 and "disk" in found[0]
    assert len(logs.find_lines(rows, [])) == len(rows)


# --------------------------------------------------------------------------- extras
def test_extras_alert_helpers():
    alerts_ = [{"id": "a", "x": "Drive is full"}, {"id": "b", "x": "Backup overdue"}]
    assert extras.alert_line(alerts_[0]) == "Drive is full"
    assert extras.alert_line({}) == "alert"
    text = extras.alerts_text(alerts_)
    assert "Drive is full" in text and "Backup overdue" in text
    assert extras.alerts_text([]) == "all clear"
    assert "+1 more" in extras.alerts_text(alerts_ + [{"x": "third"}], limit=2)


def test_extras_jobs_sentinel_schedule():
    js = extras.jobs_summary({"sentinel": True, "sim": False})
    assert js["running"] == ["sentinel"] and js["count"] == 1 and "sentinel running" == js["text"]
    assert extras.jobs_summary({})["text"] == "no jobs running"
    assert extras.running_word("sentinel", {"sentinel": True}) == "running"
    assert extras.running_word("sim", {}) == "idle"
    sched = extras.sentinel_schedule({"hour": 3, "gb_per_run": 20, "max_minutes": 90, "roots": ["/a", "/b"]})
    assert "2 roots" in sched and "03:00" in sched and "20 GB" in sched and "90 min" in sched


# --------------------------------------------------------------------------- project_digest
def test_project_digest_state_lines():
    assert project_digest.digest_state({"summary": "x"}) == "fresh"
    assert project_digest.digest_state({"summary": "x", "stale": True}) == "stale"
    assert project_digest.digest_state({}) == "no card"
    assert project_digest.digest_state({"error": "boom"}) == "error"
    line = project_digest.digest_line({"name": "app", "summary": "A nice app"})
    assert "app" in line and "no card" in line or "fresh" in line
    s = project_digest.digest_summary([
        {"summary": "x"}, {"summary": "x", "stale": True}, {}, {"error": "boom"}
    ])
    assert s["projects"] == 4 and s["fresh"] == 1 and s["stale"] == 1 and s["no card"] == 1 and s["error"] == 1
    assert "1 stale" in s["text"]


def test_project_digest_job_filter():
    assert project_digest.job_line({"running": False}) == "idle"
    assert "failed:" in project_digest.job_line({"running": True, "error": "timeout"})
    jl = project_digest.job_line({"running": True, "kind": "local", "done": 2, "total": 5, "current": "app"})
    assert "local" in jl and "2/5" in jl and "app" in jl
    rows = [{"name": "a", "summary": "x"}, {"name": "b", "stale": True, "summary": "y"}]
    assert [r["name"] for r in project_digest.by_state(rows, "stale")] == ["b"]
    assert [r["name"] for r in project_digest.by_state(rows, "fresh")] == ["a"]


# --------------------------------------------------------------------------- restore_sim
def test_restore_sim_word_lines():
    assert restore_sim.sim_word({"ok": True}) == "passed"
    assert restore_sim.sim_word({"ok": False, "steps": [{"ok": False, "step": "x", "x": "e"}]}) == "failed"
    assert restore_sim.sim_word({"skipped": True}) == "not run"
    line = restore_sim.sim_line({"name": "photos", "ok": True, "files": 5, "checksum_same": 5})
    assert "photos" in line and "passed" in line and "5 files" in line
    assert restore_sim.step_line({"ok": True, "step": "verify"}) == "[ok] verify"
    assert restore_sim.step_line({"ok": False, "step": "restore", "x": "denied"}) == "[X] restore - denied"


def test_restore_sim_summary_age():
    results = [{"ok": True}, {"ok": False, "steps": []}, {"skipped": True}]
    s = restore_sim.sim_summary(results)
    assert s == {"total": 3, "passed": 1, "failed": 1, "skipped": 1, "text": "1 passed, 1 failed, 1 skipped"}
    assert restore_sim.sim_summary([])["text"] == "no restore tests"
    now = 1_700_000_000
    assert restore_sim.result_age({"t": now}, now=now) == "today"
    assert restore_sim.result_age({"t": now - 3 * 86400}, now=now) == "3 days ago"
    assert restore_sim.result_age({}) == "never"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL {fn.__name__}: {type(e).__name__}: {e}")
            raise
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} improvement tests passed")
