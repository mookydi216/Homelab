import home_twin as ht


def _twin():
    return ht.snapshot([{"path": "/fast", "total_gb": 118, "free_gb": 60}, {"path": "/hdd", "total_gb": 1800, "free_gb": 650}],
                       [{"name": "jellyfin", "running": True}], [{"dev": "sdb"}], 60)


def test_move_checks_free_space_limits_and_speed():
    t = _twin()
    ok = ht.what_if(t, {"type": "move", "gb": 10, "from": "/hdd", "to": "/fast"})
    assert ok["ok"] and ok["free_after_gb"] == 50.0 and any("USB 2" in w for w in ok["warnings"])
    big = ht.what_if(t, {"type": "move", "gb": 55, "from": "/hdd", "to": "/fast"})
    assert not big["ok"] and any("only 5 GB" in w for w in big["warnings"]) and any("80 %" in w for w in big["warnings"])
    assert not ht.what_if(t, {"type": "move", "gb": 5, "from": "/x", "to": "/fast"})["ok"]
    assert not ht.what_if(t, {"type": "stop", "container": "nope"})["ok"] and ht.what_if(t, {"type": "stop", "container": "jellyfin"})["ok"]
