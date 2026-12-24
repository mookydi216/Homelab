import json
from pathlib import Path

import extras_format as xf

HERE = Path(__file__).resolve().parent / "extras_builtin"


def test_builtins_are_valid():
    files = sorted(HERE.glob("*.json"))
    assert files
    for f in files:
        errors, _ = xf.validate(json.loads(f.read_text()))
        assert errors == [], (f.name, errors)


def test_unreadable_text_is_refused():
    obj = json.loads((HERE / "tide-pool.json").read_text())
    obj["theme"]["dark"]["text"] = obj["theme"]["dark"]["bg"]
    errors, _ = xf.validate(obj)
    assert any("text on bg" in e for e in errors)


def test_command_line_checks_an_addon():
    import subprocess
    import sys
    r = subprocess.run([sys.executable, xf.__file__, "check", str(HERE / "server-pulse.json")], capture_output=True, text=True)
    assert r.returncode == 0 and "Traceback" not in r.stderr, r.stderr


def test_types_do_not_mix():
    errors, _ = xf.validate({"format": xf.FORMAT, "id": "abc", "type": "looks", "name": "x", "looks": {}, "shortcuts": ["A"]})
    assert any('must not carry "shortcuts"' in e for e in errors)


def test_catalog_skips_broken_and_shared_wins(tmp_path):
    import routes_store as rs
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "broken.json").write_text("{not json")
    mine = json.loads((HERE / "graphite.json").read_text())
    mine["name"] = "Graphite (mine)"
    rs.save(mine, shared)
    cat = rs.catalog(HERE, shared)
    g = [e for e in cat if e["id"] == "graphite"]
    assert len(g) == 1 and g[0]["source"] == "shared" and g[0]["name"] == "Graphite (mine)"
