from pathlib import Path

import second_opinion as so

HOME = str(Path.home())


def test_rules_hold_dangerous_plans():
    assert so.review({"kind": "move", "path": "/hdd/home/someone/Movies/film.mkv", "gb": 4})["go"]
    assert not so.review({"kind": "delete", "path": HOME + "/Books/x.epub"})["go"]                      # no trash step
    assert so.review({"kind": "delete", "path": HOME + "/Books/x.epub", "to_trash": True})["go"]
    for bad in ("/etc/passwd", HOME + "/.ssh/id_ed25519", "/fast/homelab-agent/secrets/key", HOME + "/../etc/shadow", "/tmp/x", "/fast", "/run/media/someone/drive/a"):
        assert not so.review({"kind": "move", "path": bad})["go"], bad
    assert not so.review({"kind": "move", "path": "/hdd/a", "gb": 250})["go"]
    assert not so.review({"kind": "delete"})["go"]


def test_this_computers_own_home_is_known():
    from pathlib import Path
    home = str(Path.home())
    assert so.review({"kind": "move", "path": home + "/Movies/film.mkv"})["go"]
    for bad in ("", "/.ssh/id", "/.config/x", "/homelab/agent/config.toml"):
        assert not so.review({"kind": "move", "path": home + bad})["go"], bad
