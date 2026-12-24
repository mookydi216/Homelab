import mesh_status as m

NOW = 1_000_000.0


def test_row_hidden_without_devices_and_summarises():
    assert m.row([], NOW) is None
    r = m.row([{"id": "a", "name": "T1000", "battery": 41, "last_heard": NOW - 300}, {"id": "b", "name": "Node2", "last_heard": NOW - 9000}], NOW)
    assert r["devices"] == 2 and r["text"].startswith("Mesh: 2 devices · T1000 41 %") and "heard 5 min ago" in r["text"]


def test_alerts_for_silent_or_low_battery():
    a = m.alerts([{"id": "a", "name": "T1000", "battery": 10, "last_heard": NOW - 13 * 3600}, {"id": "b", "name": "ok", "battery": 80, "last_heard": NOW - 60}], NOW)
    assert {x["id"] for x in a} == {"mesh:silent:a", "mesh:batt:a"}


def test_only_own_devices_and_hub_field_names():
    nodes = [{"k": "m:1", "l": "MeshCard", "b": 52, "me": True, "last_heard": NOW - 60},
             {"k": "m:2", "l": "Stranger", "b": 5, "last_heard": NOW - 99999},
             {"k": "m:3", "l": "Fav", "b": 101, "fav": True, "last_heard": NOW - 100000}]
    mine = m.mine(nodes)
    assert [n["k"] for n in mine] == ["m:1", "m:3"]
    r = m.row(mine, NOW)
    assert r["devices"] == 2 and "MeshCard 52 %" in r["text"]
    assert [a["id"] for a in m.alerts(mine, NOW)] == ["mesh:silent:m:3"]       # 101 % = on charge, not low
