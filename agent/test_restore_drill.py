import hashlib
import json

import restore_drill as rd


def test_rotation():
    assert rd.next_set(["b", "a", "c"], "") == "a" and rd.next_set(["a", "b", "c"], "c") == "a" and rd.next_set([], "x") == ""


def test_verify_passes_and_catches_damage(tmp_path):
    (tmp_path / "a.txt").write_text("hello")
    (tmp_path / "cfg.toml").write_text("x = 1\n")
    manifest = {"files": {"a.txt": hashlib.sha256(b"hello").hexdigest(), "cfg.toml": hashlib.sha256(b"x = 1\n").hexdigest()}}
    assert rd.verify(tmp_path, manifest)["ok"]
    (tmp_path / "a.txt").write_text("HELLO")
    r = rd.verify(tmp_path, manifest)
    assert not r["ok"] and r["bad"] == ["a.txt"]
    (tmp_path / "a.txt").write_text("hello")
    (tmp_path / "broken.json").write_text("{nope")
    assert rd.verify(tmp_path, manifest)["parse_errors"] == ["broken.json"]
    manifest["files"]["gone.bin"] = "0"
    assert "gone.bin" in rd.verify(tmp_path, manifest)["bad"] and json.dumps(manifest)
