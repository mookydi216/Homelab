"""2026-12-06 (P8): the server says "home" only for a request from its own LAN (or a live LAN neighbour)."""
from types import SimpleNamespace

import routes_status


def req(ip: str):  # noqa: ANN201
    return SimpleNamespace(client=SimpleNamespace(host=ip), headers={})


def test_lan_client_is_home_and_tunnel_or_tailscale_is_not(monkeypatch) -> None:  # noqa: ANN001
    import subprocess

    def fake_run(cmd, **k):  # noqa: ANN001, ANN003, ANN202
        if cmd[:2] == ["ip", "-4"]:
            return SimpleNamespace(stdout="2: enp0s31f6    inet 192.168.1.150/24 brd 192.168.1.255 scope global enp0s31f6\n")
        return SimpleNamespace(stdout="192.168.1.50 dev enp0s31f6 lladdr aa:bb REACHABLE\n" if cmd[-1] == "192.168.1.50" else "")
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert routes_status._phone_home(req("192.168.1.23"), "")
    assert not routes_status._phone_home(req("100.70.1.2"), "")
    assert not routes_status._phone_home(req("127.0.0.1"), "10.0.0.5")
    assert routes_status._phone_home(req("100.70.1.2"), "192.168.1.50")
    assert not routes_status._phone_home(req("100.70.1.2"), "192.168.1.99")
