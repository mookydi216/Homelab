"""Tests for modules.py — run: python test_modules.py"""
from __future__ import annotations

import tempfile
from pathlib import Path

from modules import Modules


def _new() -> Modules:
    return Modules(Path(tempfile.mkdtemp()) / "modules.json")


def test_add_and_list():
    m = _new()
    m.add("weather1", "Garden weather", "weather", {"url": "http://192.168.1.50/metrics"})
    assert m.all()[0]["id"] == "weather1"
    assert m.all()[0]["kind"] == "weather"


def test_unknown_kind_becomes_custom():
    m = _new()
    r = m.add("x", "X", "flux-capacitor")
    assert r["kind"] == "custom"


def test_visibility_manager_vs_profile():
    m = _new()
    m.add("cam", "Front door", "camera", {"rtsp": "..."}, profiles=["alice"])
    m.add("pub", "Public link", "link", {"url": "..."})  # no profiles = everyone
    # manager sees both, with full detail
    mgr = m.visible_to(None, is_manager=True)
    assert {x["id"] for x in mgr} == {"cam", "pub"}
    assert "profiles" in mgr[0]
    # alice sees cam (shared) + pub (everyone)
    alice = {x["id"] for x in m.visible_to("alice")}
    assert alice == {"cam", "pub"}
    # bob sees only the public one
    bob = {x["id"] for x in m.visible_to("bob")}
    assert bob == {"pub"}
    # non-managers don't get the share list or internals leaked
    assert all("profiles" not in x for x in m.visible_to("bob"))


def test_disabled_hidden_from_profiles_not_manager():
    m = _new()
    m.add("alarm", "Siren", "alarm", profiles=["alice"])
    m.enable("alarm", False)
    assert m.visible_to("alice") == []
    assert len(m.visible_to(None, is_manager=True)) == 1  # manager still manages it


def test_set_profiles_and_config_and_remove():
    m = _new()
    m.add("s", "Sensor")
    m.set_profiles("s", ["alice", "bob"])
    m.set_config("s", {"pin": 17})
    assert m.all()[0]["profiles"] == ["alice", "bob"]
    assert m.all()[0]["config"] == {"pin": 17}
    m.remove("s")
    assert m.all() == []


def test_missing_and_persistence():
    d = Path(tempfile.mkdtemp()) / "modules.json"
    a = Modules(d)
    a.add("m1", "M1", "sensor", {"k": 1}, profiles=["x"])
    try:
        a.enable("ghost", True); assert False
    except KeyError:
        pass
    b = Modules(d)
    assert b.all()[0]["id"] == "m1" and b.all()[0]["config"] == {"k": 1}



def test_tiles_and_privacy():
    import tempfile
    import os
    from modules import Modules, extract_values, tile
    m = Modules(os.path.join(tempfile.mkdtemp(), "m.json"))
    m.add("w", "Garden", "weather", {"url": "http://10.0.0.9/x?key=SECRET", "fields": [
        "main.temp", {"key": "wind.speed", "label": "Wind", "unit": "m/s"}, "missing.key"],
        "actions": [{"name": "Reset", "url": "http://10.0.0.9/r"}]})
    m.add("l", "Router", "link", {"url": "http://router.lan"})
    seen = {x["id"]: x for x in m.visible_to("bob")}
    assert "SECRET" not in repr(seen) and "config" not in seen["w"]          # no URLs/keys to clients
    assert seen["w"]["actions"] == ["Reset"] and seen["l"]["link"] == "http://router.lan"
    assert m.get_visible("w", "bob")["config"]["url"].endswith("SECRET")       # the agent still has it
    m.set_profiles("w", ["alice"])
    assert m.get_visible("w", "bob") is None and m.get_visible("w", "bob", is_manager=True)
    data = {"main": {"temp": 21.5}, "wind": {"speed": 3}, "name": "x", "nested": {"a": 1}}
    vals = extract_values(data, m.all()[0]["config"]["fields"])
    assert vals == [{"label": "temp", "value": 21.5, "unit": ""}, {"label": "Wind", "value": 3, "unit": "m/s"}]
    assert [v["label"] for v in extract_values(data)] == ["name"]               # plain top-level values only
    m.add("a", "Alarm", "alarm", {"url": "u", "state_key": "status.mode"})
    assert tile(m.get_visible("a", None, True), {"status": {"mode": "armed"}})["state"] == "armed"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} module tests passed")
