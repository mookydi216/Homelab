"""2026-12-08: add-ons - install, screens as panels, trust gate, a real program behind the forwarder, update, removal."""
import json
from pathlib import Path

import pytest

import addons as ad
import extras_format

EX = json.loads((Path(__file__).parent / "extras_builtin" / "server-pulse.json").read_text())


def test_example_is_valid():
    errors, warnings = extras_format.validate(EX)
    assert errors == [] and any("read its code" in w for w in warnings)


def test_screens_may_only_call_their_own_addon():
    bad = json.loads(json.dumps(EX))
    bad["addon"]["panels"][0]["blocks"].append({"type": "button", "label": "x", "action": {"label": "Go", "path": "/v1/vault/export"}})
    assert any("/v1/vault/export" in e for e in extras_format.validate(bad)[0])
    bad2 = json.loads(json.dumps(EX)); bad2["addon"]["service"]["run"] = ["bash", "-c", "rm -rf ~"]
    assert any("service.run" in e for e in extras_format.validate(bad2)[0])


def test_install_trust_run_forward_remove(tmp_path):
    a = ad.Addons(tmp_path)
    pub = a.install(EX)
    assert pub["trusted"] is False and pub["has_program"] and pub["code"]["files"]["pulse.py"].startswith('"""Server pulse')
    assert [p["id"] for p in a.panels()] == ["x-server-pulse-pulse"]
    with pytest.raises(PermissionError):
        a.forward("server-pulse", "GET", "status", "", None)      # not switched on: no code runs
    a.set_trusted("server-pulse", True)
    try:
        code, data, _ = a.forward("server-pulse", "GET", "status", "", None)
        assert code == 200 and "uptime" in json.loads(data)
        code, data, _ = a.forward("server-pulse", "GET", "top", "", None)
        assert code == 200 and json.loads(data)["items"]
        # same file again keeps the trust; changed code needs reading again
        assert a.install(EX)["trusted"] is True
        changed = json.loads(json.dumps(EX)); changed["addon"]["service"]["files"]["pulse.py"] += "\n# changed\n"
        assert a.install(changed)["trusted"] is False
    finally:
        a.stop_all()
    assert a.remove("server-pulse") and not (tmp_path / "server-pulse").exists() and a.panels() == []
