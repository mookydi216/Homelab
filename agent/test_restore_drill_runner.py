"""A3 weekly restore drill runner: fake restic, tmp state + scratch (never the live config dir)."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="homelab-drill-tests-"))
_TMP.joinpath("config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n', encoding="utf-8")
for k, v in {"HOMELAB_AGENT_CONFIG": "config.toml", "HOMELAB_ACCESS": "access.json", "HOMELAB_SECURITY": "security.json",
             "HOMELAB_PROFILES": "profiles.json", "HOMELAB_CLOUD": "cloud"}.items():
    os.environ.setdefault(k, str(_TMP / v))
os.environ.setdefault("HOMELAB_FILES_INDEX", "0")

import routes_restore_drill as rdr  # noqa: E402


class _Proc:
    def __init__(self, out="", rc=0):
        self.stdout, self.stderr, self.returncode = out, "", rc


class _FakeRestic:
    def __init__(self, good=True):
        self.good = good

    def snapshots(self):
        return [{"id": "abcd1234"}]

    def run(self, *a, timeout=0):
        nodes = [{"struct_type": "node", "type": "file", "name": "a.json", "path": "/x/a.json", "size": 8},
                 {"struct_type": "node", "type": "file", "name": "b.txt", "path": "/x/b.txt", "size": 3},
                 {"struct_type": "node", "type": "file", "name": "huge.bin", "path": "/x/huge.bin", "size": 9_999_999}]
        return _Proc("\n".join(json.dumps(n) for n in nodes))

    def restore(self, snap, path, into):
        into.mkdir(parents=True, exist_ok=True)
        p = into / Path(path).name
        p.write_text('{"a":1}\n' if path.endswith(".json") else "abc" if self.good else "x")
        return p


def _setup(monkeypatch, good):
    monkeypatch.setattr(rdr, "STATE", _TMP / "drill-state.json")
    monkeypatch.setattr(rdr, "SCRATCH", _TMP / "scratch")
    monkeypatch.setattr(rdr.backup_runner, "restic", lambda pid: _FakeRestic(good))
    monkeypatch.setattr(rdr.backup_plans, "public", lambda: [{"id": "p1"}, {"id": "p2"}])
    (_TMP / "drill-state.json").unlink(missing_ok=True)


def test_good_drill_passes_rotates_and_cleans_up(monkeypatch):
    _setup(monkeypatch, True)
    r = rdr.run()
    assert r["ok"] and r["plan"] == "p1" and r["files"] == 2          # the 9 MB file is skipped
    assert rdr.run()["plan"] == "p2" and rdr.run()["plan"] == "p1"     # rotation
    assert not (_TMP / "scratch" / __import__("datetime").date.today().isoformat()).exists()
    assert rdr._alerts() == []


def test_bad_restore_raises_an_alert_until_a_good_one(monkeypatch):
    _setup(monkeypatch, False)
    r = rdr.run("p1")
    assert not r["ok"] and "b.txt" in " ".join(r["bad"])
    assert rdr._alerts() and rdr._alerts()[0]["id"] == "drill:p1"
    monkeypatch.setattr(rdr.backup_runner, "restic", lambda pid: _FakeRestic(True))
    assert rdr.run("p1")["ok"] and rdr._alerts() == []
