import sys

import code_check as cc


def test_run_and_compare(tmp_path):
    (tmp_path / "test_ok.py").write_text("def test_a():\n    assert 1\n")
    (tmp_path / "test_bad.py").write_text("def test_b():\n    assert 0\n")
    r = cc.run_all(tmp_path, sys.executable, budget_s=120, per_file_s=60)
    assert r["results"] == {"test_bad.py": "fail", "test_ok.py": "pass"}
    assert cc.compare({"test_bad.py": "fail", "test_ok.py": "pass"}, r["results"]) == []           # a known failure is not news
    assert cc.compare({"test_bad.py": "pass", "test_ok.py": "pass"}, r["results"]) == ["test_bad.py"]
    (tmp_path / "test_ok.py").write_text("def test_a():\n    assert 0\n")
    assert cc.compare(r["results"], cc.run_all(tmp_path, sys.executable, 120, 60, only=["test_ok.py"])["results"]) == ["test_ok.py"]


def test_script_style_files_count_by_their_asserts(tmp_path):
    (tmp_path / "test_script_ok.py").write_text("assert 1 + 1 == 2\nprint('script ok')\n")
    (tmp_path / "test_script_bad.py").write_text("assert 1 + 1 == 3, 'broken'\n")
    r = cc.run_all(tmp_path, sys.executable, budget_s=120, per_file_s=60)
    assert r["results"] == {"test_script_ok.py": "pass", "test_script_bad.py": "fail"}
