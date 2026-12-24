"""Tests for alert_dismiss.py - run: python test_alert_dismiss.py"""
from __future__ import annotations

import tempfile
from pathlib import Path

import alert_dismiss


def test_dismiss_prune_restore():
    path = Path(tempfile.mkdtemp()) / "dismissed-alerts.json"
    d = alert_dismiss.Dismissed(path)
    alerts = [{"id": "d:/", "x": "Disk / is 95% full"}, {"id": "temp", "x": "hot"}]
    ids = [a["id"] for a in alerts]
    assert d.dismiss("d:/", ids) and not d.dismiss("gone", ids)
    assert d.visible(alerts) == [alerts[1]] and d.hidden(alerts) == 1
    assert alert_dismiss.Dismissed(path).ids == {"d:/"}  # kept on disk, for every device
    d.prune(ids)
    assert d.ids == {"d:/"}  # still active: stays hidden
    d.prune(["temp"])  # the disk problem went away ...
    assert d.ids == set()
    assert d.visible(alerts) == alerts  # ... so when it comes back it shows again
    d.dismiss("temp", ids)
    d.dismiss("d:/", ids)
    assert d.restore("temp") == 1 and d.ids == {"d:/"} and d.restore("temp") == 0   # Undo after a swipe: only that one
    d.dismiss("temp", ids)
    assert d.restore() == 2 and d.visible(alerts) == alerts and alert_dismiss.Dismissed(path).ids == set()


def test_manager_only():
    assert alert_dismiss.manager_only("access:web:abc") and alert_dismiss.manager_only("blk:1234")
    assert not alert_dismiss.manager_only("d:/") and not alert_dismiss.manager_only("c:jellyfin:down")


def test_routes_and_first_push():
    """Through the app: dismiss hides an alert for /v1/sync with a count, restore brings it back, and the monitor's
    view (active_alerts, which drives pushes) still sees every alert, so a NEW id always pushes."""
    import os
    tmp = Path(tempfile.mkdtemp())
    (tmp / "config.toml").write_text('name = "T"\ntoken = "tok"\n')
    os.environ.update(HOMELAB_AGENT_CONFIG=str(tmp / "config.toml"), HOMELAB_ACCESS=str(tmp / "a.json"), HOMELAB_SECURITY=str(tmp / "s.json"),
                      HOMELAB_PROFILES=str(tmp / "p.json"), HOMELAB_CLOUD=str(tmp / "cloud"), HOMELAB_FILES_INDEX="0")
    import server_app as agent
    agent.load_routes()
    from fastapi.testclient import TestClient

    agent.emergency_events.clear()
    agent._emergency("duress", "test duress")
    agent._emergency("disk", "a disk test alert")
    c, H = TestClient(agent.app), {"authorization": "Bearer tok"}
    ids = [a["id"] for a in agent.current_alerts()]
    disk = next(i for i in ids if i.startswith("disk:"))
    assert c.post(f"/v1/alerts/{disk}/dismiss", headers=H, json={}).status_code == 200
    assert c.post(f"/v1/alerts/{disk}/dismiss", json={}).status_code == 401
    assert c.post("/v1/alerts/nope:1/dismiss", headers=H, json={}).status_code == 404
    sync = c.get("/v1/sync", headers=H).json()
    assert disk not in [a["id"] for a in sync["al"]] and sync["dismissed"] == 1
    assert disk in [a["id"] for a in agent.active_alerts()]  # pushes and email still see it
    # an alert id with a slash in it (disk alerts are "d:/mount")
    agent.emergency_events.append({"id": "d:/mnt/big", "x": "slash", "t": agent.time.time()})
    assert c.post("/v1/alerts/d:/mnt/big/dismiss", headers=H, json={}).json()["dismissed"] == 2
    assert c.post("/v1/alerts/restore", headers=H, json={}).json() == {"ok": True, "restored": 2}
    assert c.get("/v1/sync", headers=H).json()["dismissed"] == 0
    # once a manager device exists, a plain device may not hide access/security alerts
    agent.security.enroll_device("mgr-1", "Phone")  # the first device becomes the manager
    duress = next(i for i in ids if i.startswith("duress:"))
    assert c.post(f"/v1/alerts/{duress}/dismiss", headers={**H, "x-device-id": "other"}, json={}).status_code == 403
    assert c.post(f"/v1/alerts/{duress}/dismiss", headers={**H, "x-device-id": "mgr-1"}, json={}).status_code == 200
    assert c.post(f"/v1/alerts/{disk}/dismiss", headers={**H, "x-profile-session": "x"}, json={}).status_code == 403


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} alert dismiss tests passed")
