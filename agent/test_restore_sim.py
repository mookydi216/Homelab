import json
import random
import subprocess
from pathlib import Path

import restore_sim as rs


class FakeRestic:
    """Pretends to be backup.Restic; `restore` writes the sample files so the compare step has something to look at."""

    def __init__(self, files, fail=None, short=False):
        self.files, self.fail, self.short = files, fail, short

    @staticmethod
    def _err(r): return r.stderr or "failed"

    def run(self, *a, timeout=0):
        cp = lambda out="", code=0, err="": subprocess.CompletedProcess(a, code, out, err)  # noqa: E731
        if a[0] == "snapshots":
            return cp(json.dumps([{"short_id": "abc12345", "time": "2999-01-01T00:00:00Z"}]) if self.fail != "snapshots" else "[]")
        if a[0] == "check":
            return cp(code=1, err="pack 1 is damaged") if self.fail == "check" else cp()
        if a[0] == "ls":
            return cp("\n".join(json.dumps({"type": "file", "path": p, "size": s}) for p, s in self.files.items()))
        if a[0] == "restore":
            target = Path(a[a.index("--target") + 1])
            for i, x in enumerate(a):
                if x == "--include":
                    p = target / a[i + 1].lstrip("/")
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(b"x" * (self.files[a[i + 1]] - (1 if self.short else 0)))
            return cp()


FILES = {"/data/a.txt": 10, "/data/b.txt": 20}


def docker_ok(*a, **k):
    return subprocess.CompletedProcess(a, 0, "2\n", "")


def test_good_backup_passes_all_steps():
    r = rs.simulate(FakeRestic(FILES), "docker", rng=random.Random(1), run=docker_ok)
    assert r["ok"] and [s["step"] for s in r["steps"]] == ["snapshot", "age", "integrity", "sample", "restore", "compare", "checksum", "container"]
    assert r["files"] == 2 and r["bytes"] == 30


def test_damaged_repository_stops_early():
    r = rs.simulate(FakeRestic(FILES, fail="check"), None)
    assert not r["ok"] and r["steps"][-1]["step"] == "integrity" and "damaged" in r["steps"][-1]["x"]


def test_truncated_restored_file_fails_compare():
    r = rs.simulate(FakeRestic(FILES, short=True), None, rng=random.Random(1))
    assert not r["ok"] and any(s["step"] == "compare" and not s["ok"] for s in r["steps"])


def test_no_snapshots_and_container_failure():
    assert not rs.simulate(FakeRestic(FILES, fail="snapshots"), None)["ok"]
    bad = lambda *a, **k: subprocess.CompletedProcess(a, 125, "", "docker: no image")  # noqa: E731
    r = rs.simulate(FakeRestic(FILES), "docker", run=bad)
    assert not r["ok"] and r["steps"][-1]["step"] == "container"


def test_sample_respects_budget():
    nodes = [{"type": "file", "path": f"/f{i}", "size": 100} for i in range(50)]
    s = rs.pick_sample(nodes, files=10, budget=450, rng=random.Random(2))
    assert len(s) == 4


def test_log_due_and_alerts(tmp_path):
    log = rs.Log(tmp_path / "l.json", every_days=7)
    assert log.due(["a"]) == ["a"]
    log.record("a", {"t": 100, "ok": False, "steps": [{"step": "restore", "ok": False, "x": "boom"}]})
    assert log.due(["a"], now=100 + 3 * 86400) == [] and log.due(["a"], now=100 + 9 * 86400) == ["a"]
    assert "FAILED at restore" in log.alerts()[0]["x"]


def test_checksums_against_the_sources(tmp_path):
    import os
    good, bad, gone = tmp_path / "good.txt", tmp_path / "bad.txt", str(tmp_path / "gone.txt")
    good.write_bytes(b"x" * 10)
    bad.write_bytes(b"y" * 20)  # same size, different bytes, older than the snapshot: the backup is wrong
    for f in (good, bad):
        os.utime(f, (1_000_000, 1_000_000))
    files = {str(good): 10, str(bad): 20, gone: 5}
    r = rs.simulate(FakeRestic(files), None, rng=random.Random(1))
    step = next(x for x in r["steps"] if x["step"] == "checksum")
    assert not step["ok"] and "bad.txt" in step["x"] and r["checksum_same"] == 1 and r["changed_since"] == 1
    bad.write_bytes(b"x" * 20)
    os.utime(bad, (1_000_000, 1_000_000))
    r = rs.simulate(FakeRestic(files), None, rng=random.Random(1))
    assert r["ok"] and r["checksum_same"] == 2 and r["summary"].startswith("passed: 3 files restored, 2 identical")


def test_missing_drive_is_a_warning(tmp_path):
    assert rs.drive_missing("/run/media/nobody/NoSuchPen/homelab-backup") == "the drive NoSuchPen is not plugged in"
    assert rs.drive_missing("/home/x/repo") == "" and rs.drive_missing("s3:https://x") == ""
    log = rs.Log(tmp_path / "l.json", every_days=7)
    log.record("cfg0", {**rs.skipped("the drive BackupPen is not plugged in"), "t": 1000, "name": "Pen"})
    al = log.alerts(now=2000)
    assert al == [{"id": "cfg0:skipped".join(["sim:", ""]), "level": "warning", "x": "Restore test of backup “Pen” could not run: the drive BackupPen is not plugged in"}]
    assert log.due(["cfg0"], now=1000 + 21 * 3600) == ["cfg0"]  # tried again the next day, not in a week
    log.record("cfg0", {"t": 5000, "ok": True, "steps": [{"step": "x", "ok": True, "x": ""}], "files": 3, "checksum_same": 2, "name": "Pen"})
    assert log.alerts(now=6000)[0]["level"] == "info" and "passed" in log.alerts(now=6000)[0]["x"] and log.alerts(now=5000 + 2 * 86400) == []


def test_newest_snapshot_of_this_plan_and_names_with_brackets():
    seen = []

    class Shared(FakeRestic):
        plan = {"id": "p1"}

        def run(self, *a, timeout=0):
            seen.append(a)
            if a[0] == "snapshots":
                return subprocess.CompletedProcess(a, 0, json.dumps([{"short_id": "newer000", "time": "2999-01-02T00:00:00Z"},
                                                                     {"short_id": "older000", "time": "2999-01-01T00:00:00Z"}]), "")
            return super().run(*[x.replace("\\[", "[") for x in a], timeout=timeout)

    r = rs.simulate(Shared({"/data/[G] a.txt": 4}), None, rng=random.Random(1))
    assert r["ok"] and seen[0][-1] == "plan:p1"
    assert [a[1] for a in seen if a[0] in ("ls", "restore")] == ["newer000", "newer000"]
    assert "/data/\\[G] a.txt" in seen[-1]
