"""Tests for the AdGuard Home controls in dns_dash.py - run: python test_adguard.py"""
from __future__ import annotations

import dns_dash


class FakeHttp:
    """Answers by exact path, then by prefix; records calls; keeps the custom rules and lists like AdGuard does."""

    def __init__(self):
        self.calls = []
        self.rules = ["||old.example^", ""]
        self.filters = [{"id": 1, "url": "https://l.example/a.txt", "name": "A", "enabled": True, "rules_count": 9, "last_updated": "t"}]
        self.allow = [{"id": 7, "url": "https://l.example/ok.txt", "name": "OK", "enabled": False, "rules_count": 1}]

    def call(self, path, body=None, method=None, headers=None):
        m = method or ("POST" if body is not None else "GET")
        self.calls.append((m, path, body))
        if path == "/control/status":
            return {"version": "v0.107", "running": True, "protection_enabled": True, "protection_disabled_duration": 0, "dns_addresses": ["192.168.1.150"]}
        if path == "/control/safesearch/status":
            return {"enabled": False, "bing": True, "google": True}
        if path in ("/control/parental/status", "/control/safebrowsing/status"):
            return {"enabled": path.startswith("/control/parental")}
        if path == "/control/filtering/status":
            return {"enabled": True, "interval": 24, "filters": self.filters, "whitelist_filters": self.allow, "user_rules": list(self.rules)}
        if path == "/control/filtering/set_rules":
            self.rules = body["rules"]
            return {}
        if path.startswith("/control/querylog"):
            return {"oldest": "2026-11-11T10:00:00Z", "data": [
                {"time": "t1", "question": {"name": "ads.tracker.com.", "type": "A"}, "client": "192.168.1.5", "client_info": {"name": "phone"},
                 "reason": "FilteredBlackList", "rules": [{"text": "||tracker.com^", "filter_list_id": 1}], "elapsedMs": "0.5"},
                {"time": "t2", "question": {"name": "ok.com", "type": "AAAA"}, "client": "192.168.1.9", "reason": "NotFilteredNotFound"},
                {"time": "t3", "question": {"name": "google.com", "type": "A"}, "client": "192.168.1.5", "reason": "FilteredSafeSearch"}]}
        if path == "/control/clients":
            return {"clients": [{"name": "Phone", "ids": ["192.168.1.5"], "filtering_enabled": True}], "auto_clients": [{"name": "tv", "ip": "192.168.1.7", "source": "ARP"}]}
        if path == "/control/filtering/refresh":
            return {"updated": 2}
        return {}


def _ag():
    h = FakeHttp()
    return dns_dash.AdGuard("http://x", "u", "p", h), h


def test_status_and_pause():
    ag, h = _ag()
    s = ag.status()
    assert s["protection"] is True and s["safe_search"] is False and s["parental"] is True and s["safe_browsing"] is False
    assert s["filter_lists"] == 1 and s["custom_rules"] == 1 and s["version"] == "v0.107"
    ag.set_blocking(False, 30)
    assert h.calls[-1] == ("POST", "/control/protection", {"enabled": False, "duration": 1_800_000})
    ag.set_blocking(True)
    assert h.calls[-1][2] == {"enabled": True}


def test_querylog():
    ag, h = _ag()
    q = ag.querylog(limit=10, blocked=True)
    assert "response_status=blocked" in h.calls[-1][1] and "limit=10" in h.calls[-1][1]
    e = q["entries"]
    assert e[0] == {"time": "t1", "domain": "ads.tracker.com", "type": "A", "client": "192.168.1.5", "client_name": "phone", "blocked": True,
                    "reason": "FilteredBlackList", "rule": "||tracker.com^", "ms": 0.5, "upstream": "", "status": ""}
    assert e[1]["blocked"] is False and e[2]["blocked"] is False  # safe search rewrites, it does not block
    assert [x["time"] for x in ag.querylog(client="phone")["entries"]] == ["t1"]
    assert [x["time"] for x in ag.querylog(client="192.168.1.5")["entries"]] == ["t1", "t3"]


def test_features():
    ag, h = _ag()
    ag.set_feature("safe_search", True)
    assert h.calls[-1] == ("PUT", "/control/safesearch/settings", {"enabled": True, "bing": True, "google": True})
    ag.set_feature("parental", False)
    assert h.calls[-1][:2] == ("POST", "/control/parental/disable")
    ag.set_feature("safe_browsing", True)
    assert h.calls[-1][:2] == ("POST", "/control/safebrowsing/enable")
    try:
        ag.set_feature("nope", True)
        raise AssertionError
    except ValueError:
        pass


def test_filters_and_rules():
    ag, h = _ag()
    f = ag.filters()
    assert [x["allowlist"] for x in f["lists"]] == [False, True] and f["rules"] == ["||old.example^"]
    ag.filter_enable("https://l.example/ok.txt", True)
    assert h.calls[-1] == ("POST", "/control/filtering/set_url", {"url": "https://l.example/ok.txt", "whitelist": True,
                                                                   "data": {"name": "OK", "url": "https://l.example/ok.txt", "enabled": True}})
    ag.filter_add("https://new.example/list.txt")
    assert h.calls[-1][2] == {"name": "new.example", "url": "https://new.example/list.txt", "whitelist": False}
    ag.filter_remove("https://l.example/a.txt")
    assert h.calls[-1][2] == {"url": "https://l.example/a.txt", "whitelist": False}
    for bad in (lambda: ag.filter_add("file:///etc/passwd"), lambda: ag.rule_add("a\nb"), lambda: ag.domain("bad domain", "allow"),
                lambda: ag.domain("x.com", "explode")):
        try:
            bad()
            raise AssertionError
        except ValueError:
            pass
    try:
        ag.filter_remove("https://unknown")
        raise AssertionError
    except KeyError:
        pass
    assert ag.filters_update() == {"updated": 2}
    assert ag.rule_add("||ads.example^") == ["||old.example^", "||ads.example^"]
    assert ag.rule_remove("||old.example^") == ["||ads.example^"]
    assert ag.domain("Tracker.COM.", "allow") == ["||ads.example^", "@@||tracker.com^"]
    assert ag.domain("tracker.com", "block") == ["||ads.example^", "||tracker.com^"]  # replaces the allow rule
    assert ag.domain("tracker.com", "clear") == ["||ads.example^"]


def test_clients():
    ag, _ = _ag()
    c = ag.clients()
    assert c["clients"][0]["name"] == "Phone" and c["auto"] == [{"name": "tv", "ip": "192.168.1.7", "source": "ARP"}]


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} AdGuard tests passed")
