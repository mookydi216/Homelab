"""python test_machine_fit.py"""
import machine_fit as f
Y = "dns:\n  bind_hosts:\n    - 192.168.8.108\n  port: 53\nhttp:\n  address: 0.0.0.0:3003\n  x:\n    - 192.168.8.108\n"


def test_adguard_address():
    n = f.new_bind(Y, {"127.0.0.1", "192.168.8.106"}, "192.168.8.106")
    assert n == Y.replace("192.168.8.108", "192.168.8.106", 1)          # only the listening address
    assert f.new_bind(Y, {"192.168.8.108"}, "192.168.8.108") == "" and f.new_bind(Y.replace("192.168.8.108", "0.0.0.0"), set(), "1.2.3.4") == "" and f.new_bind(Y, set(), "") == ""


def test_alerts_follow_the_machine():
    al = [{"id": "full:/hdd", "x": ""}, {"id": "full:/", "x": ""}, {"id": "bk:a", "x": ""}, {"id": "drill:b", "x": ""}, {"id": "wan", "x": ""}]
    pen = "/run/media/nobody/Pen/backup"
    assert [a["id"] for a in f.fit_alerts(al, [pen], {"/"})] == ["backup:away:Pen", "full:/", "wan"]
    assert len(f.fit_alerts(al, [pen, "/home"], {"/", "/hdd"})) == 5       # another backup place works: its warnings stay
    assert f.fit_alerts([{"id": "wan", "x": ""}], [pen], {"/"}) == [{"id": "wan", "x": ""}]


def test_containers_are_not_new_devices():
    assert not f.internal_device("192.168.8.1") and not f.internal_device("x")


if __name__ == "__main__":
    for n, t in list(globals().items()):
        if n.startswith("test_"): t(); print("ok", n)
