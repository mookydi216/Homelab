import pytest

import errands as er


def test_plan_runs_only_after_approval_and_stops_on_failure():
    p = er.make_plan("quiet_night")
    assert p["state"] == "planned" and all(s["state"] == "pending" for s in p["steps"])
    seen = []

    def qh(name):
        seen.append(name)
        if name == "queue:dub_radar":
            raise RuntimeError("Sonarr down")
        return "ok"
    out = er.run_plan(p, {"queue:*": qh})
    assert [s["state"] for s in out["steps"]] == ["done", "failed", "pending", "pending"] and out["state"] == "stopped" and seen == ["queue:restore_drill", "queue:dub_radar"]
    with pytest.raises(ValueError):
        er.run_plan(out, {})                       # a run plan cannot run twice


def test_simple_handlers_and_unknown_template():
    p = er.make_plan("gaming")
    out = er.run_plan(p, {"gpu_block_on": lambda: "blocked", "gaming_play": lambda: "waking"})
    assert out["state"] == "done" and out["steps"][1]["result"] == "waking"
    with pytest.raises(KeyError):
        er.make_plan("rm -rf")
