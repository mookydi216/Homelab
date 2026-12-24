import shutil

import pytest

import config_history as ch

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def test_hide_secrets():
    t = 'name = "x"\ntoken = "abc123"\napi_key: sk-live\nport = 5\n'
    h = ch.hide_secrets(t)
    assert "abc123" not in h and "sk-live" not in h and "port = 5" in h and 'name = "x"' in h


def test_hide_secrets_in_json_and_inline_tables():
    t = '{\n  "api_token": "abc123",\n  "port": 5\n}\nenv = { AWS_ACCESS_KEY_ID = "id9", AWS_SECRET_ACCESS_KEY = "k3y", B2_ACCOUNT_KEY = "b2k" }\n'
    h = ch.hide_secrets(t)
    assert "abc123" not in h and "k3y" not in h and "b2k" not in h and '"port": 5' in h and 'AWS_ACCESS_KEY_ID = "id9"' in h



def test_snapshot_history_restore(tmp_path):
    repo, cfg = tmp_path / "hist", tmp_path / "config.toml"
    cfg.write_text('mode = "a"\ntoken = "s3cr3t"\n')
    assert ch.snapshot(repo, [cfg])
    assert ch.snapshot(repo, [cfg]) == []                       # nothing changed: no commit
    cfg.write_text('mode = "b"\ntoken = "s3cr3t"\n')
    assert ch.snapshot(repo, [cfg], "changed mode")
    h = ch.history(repo, cfg)
    assert [x["message"] for x in h][0] == "changed mode" and len(h) == 2
    old = ch.restore_text(repo, cfg, h[1]["rev"])
    assert 'mode = "a"' in old and "s3cr3t" not in old
    assert 'mode = "b"' in ch.diff_text(repo, cfg, h[1]["rev"])
    with pytest.raises(ValueError):
        ch.restore_text(repo, cfg, "../etc")
