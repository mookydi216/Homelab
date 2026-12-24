"""Find my phone: phones share their location only with consent, lost mode and locate-now are per phone,
and only manager phones / watches / accounts with the `phones` switch can see or act on phones."""
import asyncio
import json

import pytest
from fastapi import HTTPException

import locator as loc

T0 = 1_800_000_000.0


def test_store_consent_lost_and_locate(tmp_path):
    lc = loc.Locator(tmp_path / "l.json")
    lc.report("w1", {"lat": 41.1, "lon": -8.6, "batt": 80}, "Watch", now=T0)
    d = lc.report("p1", {"lat": 41.2, "lon": -8.5, "batt": 50, "consent": True}, "Ana's phone", now=T0, kind="phone")
    assert d["sharing"] and d["lost"] is None and not d["locate"] and d["interval"] == loc.DEFAULT_INTERVAL_S
    v = lc.view(now=T0)
    assert [w["id"] for w in v["watches"]] == ["w1"] and "phones" not in v  # phones only when allowed
    v = lc.view(now=T0, with_phones=True)
    assert [p["id"] for p in v["phones"]] == ["p1"] and v["watch"]["id"] == "w1"
    # phones never touch the watch's shared settings
    lc.request_locate(now=T0)
    lc.report("p1", {"lat": 41.2, "lon": -8.5, "consent": True}, now=T0 + 1, kind="phone")
    assert lc.locate_pending(now=T0 + 2)
    # lost mode: message, fast reports, survives a restart
    lost = lc.set_lost("p1", True, "  Call   Ana  912 ", by="Watch", now=T0)
    assert lost == {"on": True, "msg": "Call Ana 912", "by": "Watch", "t": int(T0)}
    d = lc.phone_directives("p1", now=T0)
    assert d["lost"] == lost and d["interval"] == loc.DEFAULT_BOOST_INTERVAL_S and d["min_move"] == 0
    assert loc.Locator(tmp_path / "l.json").phone_directives("p1", now=T0)["lost"] == lost
    lc.request_phone_locate("p1", now=T0)
    assert lc.phone_directives("p1", now=T0 + 5)["locate"] and not lc.phone_directives("p1", now=T0 + loc.LOCATE_TTL_S + 1)["locate"]
    lc.report("p1", {"lat": 41.3, "lon": -8.5, "consent": True}, now=T0 + 6, kind="phone")
    assert not lc.phone_directives("p1", now=T0 + 7)["locate"]  # answered
    assert lc.set_lost("p1", False) is None and lc.phone_directives("p1")["lost"] is None
    # switching sharing off deletes the position at once
    d = lc.report("p1", {"lat": 1, "lon": 1}, now=T0 + 9, kind="phone")
    assert d["sharing"] is False and not lc.is_phone("p1") and lc.view(with_phones=True)["phones"] == []


class Req:
    def __init__(self, kind="phone", did="mgr", body=None, session=""):
        self.headers = {"x-device-kind": kind, "x-device-id": did, **({"x-profile-session": session} if session else {})}
        self._body = body or {}
        self.url = type("U", (), {"path": "/v1/locator"})()

    async def json(self):
        return self._body


@pytest.fixture
def api(tmp_path, monkeypatch):
    import server_app
    server_app.load_routes()
    import routes_find_watch as rf

    lc = loc.Locator(tmp_path / "l.json")
    monkeypatch.setattr(rf, "locator", lc)
    managers = {"mgr"}
    monkeypatch.setattr(rf.security, "devices", lambda: [{"id": "mgr"}, {"id": "other"}])
    monkeypatch.setattr(rf.security, "is_manager", lambda d: d in managers)
    rang = []

    async def fake_ring(device, name, caller="", reason="ring"):
        rang.append((device, name, reason))
        return False
    monkeypatch.setattr(rf, "start_ring", fake_ring)
    return rf, lc, rang


def test_routes_who_may_find_phones(api):
    rf, lc, rang = api
    run = asyncio.run
    out = run(rf.locator_report(Req("phone", "p1", {"lat": 41.2, "lon": -8.5, "consent": True})))
    assert out["sharing"] and lc.is_phone("p1")
    run(rf.locator_report(Req("watch", "w1", {"lat": 41.1, "lon": -8.6})))
    assert "phones" in run(rf.locator_view(Req("phone", "mgr")))           # a manager phone
    assert "phones" in run(rf.locator_view(Req("watch", "w1")))            # a watch
    assert "phones" not in run(rf.locator_view(Req("phone", "other")))     # a plain phone
    assert "phones" not in run(rf.locator_view(Req("finder", "f")))        # the Watch Finder key, never
    with pytest.raises(HTTPException) as e:
        run(rf.phone_lost(Req("phone", "other", {"on": True}), "p1"))
    assert e.value.status_code == 403
    with pytest.raises(HTTPException) as e:
        run(rf.phone_lost(Req("watch", "w1", {"on": True}), "w1"))         # a watch is not a phone
    assert e.value.status_code == 404
    r = run(rf.phone_lost(Req("watch", "w1", {"on": True, "message": "Ring me", "ring": True}), "p1"))
    assert r["lost"]["msg"] == "Ring me" and rang == [("p1", "watch", "lost")]
    # the phone's long-poll returns at once while it is lost
    d = run(rf.locator_wait(Req("phone", "p1"), timeout=5))
    assert d["lost"]["on"] and d["interval"] == loc.DEFAULT_BOOST_INTERVAL_S
    run(rf.phone_lost(Req("phone", "mgr", {"on": False}), "p1"))
    assert run(rf.phone_locate(Req("phone", "mgr"), "p1"))["ok"] and lc.phone_directives("p1")["locate"]
    # only the phone itself or a finder-of-phones may delete its entry
    with pytest.raises(HTTPException):
        run(rf.locator_forget(Req("phone", "other"), "p1"))
    assert run(rf.locator_forget(Req("phone", "p1"), "p1"))["ok"] and not lc.is_phone("p1")


def test_account_with_phones_switch(api, monkeypatch):
    rf, lc, _ = api
    lc.report("p1", {"lat": 1, "lon": 2, "consent": True}, kind="phone")
    monkeypatch.setattr(rf, "profile_session", lambda r: r.headers["x-profile-session"])

    def needs(name, perm):
        if name != "ana":
            raise HTTPException(403, "no")
    monkeypatch.setattr(rf, "_needs", needs)
    assert "phones" in asyncio.run(rf.locator_view(Req("web", "", session="ana")))
    assert "phones" not in asyncio.run(rf.locator_view(Req("web", "", session="bob")))
    json.dumps(asyncio.run(rf.locator_view(Req("web", "", session="ana"))))  # serialisable
