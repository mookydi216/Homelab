"""Tailscale address helper.

Run: python test_tailscale.py
"""

from __future__ import annotations

import tailscale as ts


def test_fixed_and_off() -> None:
    assert ts.resolve("", 8791) == ""
    assert ts.resolve("off", 8791) == ""
    assert ts.resolve("http://pc.tail1.ts.net:8791/", 8791) == "http://pc.tail1.ts.net:8791"
    assert ts.resolve("https://pc.tail1.ts.net", 8791) == "https://pc.tail1.ts.net"
    assert ts.resolve("100.101.102.103:8791", 8791) == "http://100.101.102.103:8791"


def test_auto_uses_magicdns_name_only_when_running() -> None:
    ts._CACHE.clear()
    up = {"BackendState": "Running", "Self": {"DNSName": "pc.tail1.ts.net."}}
    assert ts.resolve("auto", 8791, status=lambda: up, now=lambda: 0.0) == "http://pc.tail1.ts.net:8791"
    ts._CACHE.clear()
    assert ts.resolve("auto", 8791, status=lambda: {"BackendState": "Stopped", "Self": {"DNSName": "pc.tail1.ts.net."}}, now=lambda: 0.0) == ""


def test_auto_falls_back_to_tailnet_ip_without_magicdns() -> None:
    ts._CACHE.clear()
    up = {"BackendState": "Running", "TailscaleIPs": ["100.64.0.10", "fd7a:115c:a1e0::ca30:4244"], "Self": {}}
    assert ts.resolve("auto", 8791, status=lambda: up, now=lambda: 0.0) == "http://100.64.0.10:8791"
    ts._CACHE.clear()
    v6only = {"BackendState": "Running", "TailscaleIPs": ["fd7a:115c:a1e0::5"]}
    assert ts.resolve("auto", 8791, status=lambda: v6only, now=lambda: 0.0) == "http://[fd7a:115c:a1e0::5]:8791"
    ts._CACHE.clear()
    stopped = {"BackendState": "Stopped", "TailscaleIPs": ["100.64.0.10"]}
    assert ts.resolve("auto", 8791, status=lambda: stopped, now=lambda: 0.0) == ""
    ts._CACHE.clear()


def test_auto_is_cached_and_survives_a_missing_binary() -> None:
    ts._CACHE.clear()
    calls: list[int] = []

    def boom() -> dict:
        calls.append(1)
        raise FileNotFoundError("tailscale")

    assert ts.resolve("auto", 8791, status=boom, now=lambda: 0.0) == ""
    assert ts.resolve("auto", 8791, status=boom, now=lambda: 30.0) == ""   # cached: not asked again
    assert len(calls) == 1
    assert ts.resolve("auto", 8791, status=boom, now=lambda: 100.0) == ""
    assert len(calls) == 2


def test_tailnet_ip() -> None:
    assert ts.is_tailnet_ip("100.64.0.1") and ts.is_tailnet_ip("100.127.255.254") and ts.is_tailnet_ip("fd7a:115c:a1e0::1")
    assert not ts.is_tailnet_ip("100.128.0.1") and not ts.is_tailnet_ip("192.168.1.5") and not ts.is_tailnet_ip("nope")


def test_info_running_and_login() -> None:
    ts._INFO.clear()
    up = {"BackendState": "Running", "TailscaleIPs": ["100.101.1.2", "fd7a:115c:a1e0::5"],
          "Self": {"DNSName": "homeserver.tail1.ts.net."}}
    i = ts.info(status=lambda: up, now=lambda: 0.0)
    assert i["running"] and i["ip"] == "100.101.1.2" and i["ip6"].startswith("fd7a") and i["name"] == "homeserver.tail1.ts.net"
    assert ts.service_url(i, 8096) == "http://100.101.1.2:8096"  # the IP: --accept-dns=false devices
    ts._INFO.clear()
    i = ts.info(status=lambda: {"BackendState": "NeedsLogin", "AuthURL": "https://login.tailscale.com/a/x"}, now=lambda: 0.0)
    assert not i["running"] and i["login_url"] == "https://login.tailscale.com/a/x" and ts.service_url(i, 1) == ""
    ts._INFO.clear()

    def boom() -> dict:
        raise FileNotFoundError("tailscale")

    assert ts.info(status=boom, now=lambda: 0.0)["state"] == "NotInstalled"
    ts._INFO.clear()


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"  ok  {t.__name__}")
    print(f"\n{len(tests)}/{len(tests)} tailscale tests passed")
