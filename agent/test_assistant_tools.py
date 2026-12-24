import anomaly_radar as ar
import skills
import typing_trainer as tt


def _hist(n, load):
    return [{"load": load + (i % 3) * 0.2, "mem_free_pct": 50.0, "fast_free_gb": 20.0, "hdd_free_gb": 600.0} for i in range(n)]


def test_anomaly_needs_history_and_a_real_jump():
    now = {"load": 30.0, "mem_free_pct": 50.0, "fast_free_gb": 20.0, "hdd_free_gb": 600.0}
    assert ar.detect(_hist(10, 2), now) == []                                  # too little history
    got = ar.detect(_hist(80, 2), now)
    assert [g["metric"] for g in got] == ["load"] and "normally" in got[0]["text"]
    assert ar.detect(_hist(80, 2), {**now, "load": 3.0}) == []                 # small wobble is normal
    assert [g["metric"] for g in ar.detect(_hist(80, 2), {**now, "load": 2.0, "fast_free_gb": 2.0})] == ["fast_free_gb"]


def test_skills_only_safe_steps():
    ok = skills.validate({"name": "Weekend Care", "steps": ["restore_drill", "scan_notes"]}, ("restore_drill", "scan_notes", "dub_radar"))
    assert ok["name"] == "weekend care"
    for bad in ({"name": "x", "steps": ["scan_notes"]}, {"name": "ok name", "steps": ["rm_rf"]}, {"name": "ok name", "steps": []}):
        try:
            skills.validate(bad, ("scan_notes",))
            raise AssertionError("should refuse")
        except ValueError:
            pass
    res = skills.run(ok, lambda s: 1 / 0 if s == "scan_notes" else "done")
    assert res[0]["ok"] and not res[1]["ok"]


def test_trainer_snippet_and_score(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("\n".join(f"    value_{i} = compute_something({i}, 'abc')" for i in range(20)))
    s = tt.pick([f], 1)
    assert s["file"] == "a.py" and s["text"].count("\n") == 3
    secret = tmp_path / "s.py"
    secret.write_text("\n".join(f"    password = 'abcdefghijklmnop{i}'" for i in range(20)))
    assert tt.pick([secret], 1)["file"] == ""                                  # secrets are never offered
    r = tt.score("hello world", "hello wprld", 12)
    assert r["errors"] == 1 and r["accuracy"] > 85
