"""Tests for the security center (security_center.py, routes_security_center.py) - run: python test_security_center.py"""
from __future__ import annotations

import datetime as dt
import os
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
(TMP / "config.toml").write_text('name = "T"\ntoken = "tok"\n')
os.environ.update(HOMELAB_AGENT_CONFIG=str(TMP / "config.toml"), HOMELAB_ACCESS=str(TMP / "a.json"), HOMELAB_SECURITY=str(TMP / "s.json"),
                  HOMELAB_PROFILES=str(TMP / "p.json"), HOMELAB_CLOUD=str(TMP / "cloud"), HOMELAB_FILES_INDEX="0")

import security_center as sc  # noqa: E402

NOW = dt.datetime(2026, 11, 15, 10, 0).timestamp()  # a Sunday, 10:00


def center() -> sc.Center:
    return sc.Center(Path(tempfile.mkdtemp()) / "sc.json")


def test_parse_ssh():
    t = NOW - 3600
    old = NOW - 3 * 86400
    log = "\n".join([
        f"{t} host sshd-session[1]: Invalid user admin from 203.0.113.5 port 4000",
        f"{t} host sshd-session[1]: Failed password for invalid user admin from 203.0.113.5 port 4000 ssh2",  # same attempt
        f"{t} host sshd-session[2]: Failed password for owner from 192.168.1.20 port 5000 ssh2",
        f"{old} host sshd-session[3]: Invalid user d from 127.0.0.1 port 51660",
        f"{NOW - 9 * 86400} host sshd-session[4]: Invalid user x from 1.2.3.4 port 1",  # older than 7 days
        f"{t} host sshd-session[5]: Accepted publickey for owner from 192.168.1.152 port 53456 ssh2",
        "-- Boot 085b --",
    ])
    s = sc.parse_ssh(log, NOW)
    assert s["d1"] == 2 and s["d7"] == 3 and s["ips"]["203.0.113.5"] == 1 and s["users"]["owner"] == 1
    it = sc.ssh_items(s, warn_24h=10, lan_prefix="192.168.1.")[0]
    assert it["sev"] == "info" and "2 failed SSH logins in 24 h" in it["text"]
    assert sc.ssh_items(s, warn_24h=2)[0]["sev"] == "warn"
    assert sc.ssh_items(sc.parse_ssh("", NOW))[0]["sev"] == "ok"
    assert sc.ssh_items(s, error="no access")[0]["sev"] == "info"


def test_parse_clam_and_items():
    out = "/x/a.txt: OK\n/x/eicar.com: Eicar-Test-Signature FOUND\n\n----------- SCAN SUMMARY -----------\nScanned files: 12\nInfected files: 1\n"
    r = sc.parse_clam(out)
    assert r["infected"] == 1 and r["files"] == 12 and r["found"] == [{"path": "/x/eicar.com", "sig": "Eicar-Test-Signature"}]
    assert sc.clam_items({"t": NOW - 3600, **r}, True, True, NOW)[0]["sev"] == "bad"
    assert sc.clam_items({"t": NOW - 3600, "infected": 0, "files": 5, "found": []}, True, True, NOW)[0]["sev"] == "ok"
    assert sc.clam_items({"t": NOW - 10 * 86400, "infected": 0, "found": []}, True, True, NOW)[0]["sev"] == "warn"
    assert sc.clam_items(None, False, True, NOW)[0]["sev"] == "info"


def test_expiry_and_tailscale():
    assert sc.expiry_item("x", "C", "cert", NOW + 60 * 86400, now=NOW)["sev"] == "ok"
    assert sc.expiry_item("x", "C", "cert", NOW + 10 * 86400, now=NOW)["sev"] == "warn"
    assert sc.expiry_item("x", "C", "cert", NOW + 86400, now=NOW)["sev"] == "bad"
    assert "EXPIRED" in sc.expiry_item("x", "C", "cert", NOW - 86400, now=NOW)["text"]
    assert sc.expiry_item("x", "C", "cert", None, "timeout", now=NOW)["sev"] == "warn"
    assert sc.tailscale_items({})[0]["sev"] == "info"
    assert sc.tailscale_items({"BackendState": "NeedsLogin", "AuthURL": "https://login.tailscale.com/a/1"})[0]["action"]["to"].startswith("url:")
    assert sc.tailscale_items({"BackendState": "Running", "Self": {}})[0]["sev"] == "ok"
    soon = dt.datetime.fromtimestamp(NOW + 5 * 86400, dt.timezone.utc).isoformat().replace("+00:00", "Z")
    it = sc.tailscale_items({"BackendState": "Running", "Self": {"KeyExpiry": soon}}, now=NOW)[0]
    assert it["sev"] == "warn" and "key expiry off" in it["text"]


def test_devices_known_and_alerts():
    c = center()
    c.baseline(now=NOW - 86400)
    seen = {"aa:aa:aa:aa:aa:01": {"n": "printer", "ip": "192.168.1.10", "first": NOW - 30 * 86400, "last": NOW},
            "aa:aa:aa:aa:aa:02": {"n": "", "ip": "192.168.1.66", "first": NOW - 600, "last": NOW}}
    d = c.devices(seen, [{"ip": "192.168.1.66", "name": "android-phone"}, {"ip": "192.168.1.99", "name": "tv", "source": "rdns"}], now=NOW)
    assert [u["mac"] for u in d["unknown"]] == ["aa:aa:aa:aa:aa:02", "aa:aa:aa:aa:aa:01"]
    assert d["unknown"][0]["new"] and d["unknown"][0]["name"] == "android-phone" and not d["unknown"][1]["new"]
    assert d["dns_only"] == [{"ip": "192.168.1.99", "name": "tv", "source": "rdns"}]
    al = c.device_alerts(seen, now=NOW)
    assert [a["id"] for a in al] == ["sec:dev:aa:aa:aa:aa:aa:02"]   # the old one was there before: no alert
    c.mark_known("AA:AA:AA:AA:AA:02", "Anna's phone", now=NOW)
    assert c.device_alerts(seen, now=NOW) == []
    d = c.devices(seen, now=NOW)
    assert d["known"][0]["name"] == "Anna's phone"
    assert sc.Center(c.path).state["known"]["aa:aa:aa:aa:aa:02"]["name"] == "Anna's phone"
    try:
        c.mark_known("nope")
        raise AssertionError("bad MAC accepted")
    except ValueError:
        pass


def test_arrival_alarm():
    c = center()
    mac = "aa:aa:aa:aa:aa:03"
    home = {mac: {"n": "teen-phone", "ip": "192.168.1.77", "first": NOW - 86400, "last": NOW}}
    away = {mac: {"n": "teen-phone", "ip": "192.168.1.77", "first": NOW - 86400, "last": NOW - 3600}}
    assert c.arrival_alerts(home, now=NOW) == []                 # nothing armed
    c.set_arrival(mac, True)
    assert c.arrival_settings() == {mac: True}
    c.arrival_seen(mac, True, now=NOW)                           # already home when armed: no alert
    assert c.arrival_alerts(home, now=NOW) == []
    assert c.arrival_alerts(away, now=NOW) == []                 # leaving is quiet, just updates presence
    got = c.arrival_alerts(home, now=NOW + 60)                   # came back -> one phone/watch warning
    assert len(got) == 1 and got[0]["id"].startswith(f"sec:arrive:{mac}:") and "teen-phone" in got[0]["x"]
    assert c.arrival_alerts(home, now=NOW + 120) == []           # don't repeat while still home
    c.set_arrival(mac, False)
    assert c.arrival_settings() == {mac: False} and c.arrival_alerts(home, now=NOW + 180) == []


def test_weekly_report_schedule():
    c = center()
    assert c.report_due(NOW)                                   # Sunday 10:00 >= 09:00
    assert not c.report_due(NOW - 2 * 3600)                    # Sunday 08:00
    assert not c.report_due(NOW - 86400)                       # Saturday
    rep = c.make_report([sc.item("a", "A", "ok", "fine")], now=NOW)
    assert rep["problems"] == 0 and "everything OK" in rep["text"]
    assert not c.report_due(NOW + 3600)                        # once a day
    assert c.report_alerts(NOW + 3600)[0]["id"] == f"sec:weekly:{rep['day']}"
    assert c.report_alerts(NOW + 13 * 3600) == []
    rep = c.make_report([sc.item("a", "A", "warn", "Backup is old"), sc.item("b", "B", "bad", "Drive failing")], now=NOW + 7 * 86400)
    assert rep["problems"] == 2 and rep["text"].startswith("Weekly security check: 2 problems - Drive failing; Backup is old")
    c.update_settings({"report_day": 0, "report_hour": 8})
    monday = NOW + 86400
    assert c.report_due(monday) and not c.report_due(NOW + 14 * 86400)
    try:
        c.update_settings({"report_hour": 30})
        raise AssertionError("bad hour accepted")
    except ValueError:
        pass


def test_scan_schedule_and_run():
    c = center()
    sat3 = dt.datetime(2026, 11, 14, 3, 30).timestamp()
    assert c.scan_due(sat3) and not c.scan_due(sat3 - 3600) and not c.scan_due(NOW + 86400)
    res = c.run_scan(lambda paths: {"t": int(sat3), "paths": paths, "found": [{"path": "/d/x.exe", "sig": "Win.Trojan"}], "infected": 1,
                                    "files": 3, "error": "", "secs": 1})
    assert res["paths"] == ["~/Downloads"] and not c.scanning
    assert not c.scan_due(sat3 + 3600)
    assert c.scan_alerts()[0]["id"].startswith("sec:clam:")
    d = Path(tempfile.mkdtemp())
    (d / "ok.txt").write_text("hello")
    real = sc.clam_scan([str(d)], timeout=120)
    assert real["error"] in ("", "ClamAV is not installed") or "clamd" in real["error"].lower(), real
    if not real["error"]:
        assert real["infected"] == 0


# --------------------------------------------------------------------------- the route

import server_app as agent  # noqa: E402

agent.load_routes()
import routes_security_center as rsc  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(agent.app)
H = {"authorization": "Bearer tok", "x-device-id": "phone1", "x-device-kind": "phone"}


def test_route():
    rsc.tunnel_items = lambda: [sc.item("tunnel", "Tunnel", "ok", "tunnel fine")]
    rsc.tls_items = lambda: []
    rsc.CHECKS = tuple((n, rsc.tunnel_items if n == "Tunnel" else rsc.tls_items if n == "Certificates" else f) for n, f in rsc.CHECKS)
    rsc.network.known.clear()
    rsc.network.known["bb:bb:bb:bb:bb:01"] = {"n": "", "ip": "192.168.1.77", "first": 4102444800, "last": 4102444800}
    r = c.get("/v1/security/center?fresh=1", headers=H)
    assert r.status_code == 200, r.text
    j = r.json()
    areas = {i["area"] for i in j["items"]}
    assert {"Network", "SSH logins", "Virus scan", "Bit rot", "Tunnel", "Tailscale", "Lockdown", "Drives", "Backups"} <= areas, areas
    assert all(i["sev"] in sc.SEV_ORDER for i in j["items"]) and j["worst"] in sc.SEV_ORDER
    assert any(i["id"] == "dev:bb:bb:bb:bb:bb:01" for i in j["items"])
    assert any(a["id"] == "sec:dev:bb:bb:bb:bb:bb:01" for a in agent.active_alerts())
    assert c.post("/v1/security/devices/bb:bb:bb:bb:bb:01/known", headers=H, json={"name": "TV"}).json()["ok"]
    assert not any(a["id"].startswith("sec:dev:") for a in agent.active_alerts())
    assert c.post("/v1/security/devices/zz/known", headers=H, json={}).status_code == 400
    rep = c.post("/v1/security/report", headers=H).json()
    assert rep["text"].startswith("Weekly security check")
    assert any(a["id"].startswith("sec:weekly:") for a in agent.active_alerts())
    s = c.post("/v1/security/settings", headers=H, json={"report_hour": 7, "clam_paths": ["/tmp"]}).json()
    assert s["report_hour"] == 7 and s["clam_paths"] == ["/tmp"]
    assert c.post("/v1/security/settings", headers=H, json={"report_day": 9}).status_code == 400


if __name__ == "__main__":
    fns = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} security center tests passed")
