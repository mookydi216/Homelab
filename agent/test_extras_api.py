"""Route functions of the monitoring / smart-home / AI additions, called directly with their state pointed at a temp folder."""
import asyncio

import pytest
from fastapi import HTTPException

import server_app

server_app.load_routes()
import compute as cm  # noqa: E402
import deps as deps_mod  # noqa: E402
import extras  # noqa: E402
import home as hm  # noqa: E402
import integrations as ig  # noqa: E402
import routes_compute as rc  # noqa: E402
import routes_home as rh  # noqa: E402
import routes_monitor as rm  # noqa: E402
import sentinel as sn  # noqa: E402
import smart  # noqa: E402


class Req:
    def __init__(self, headers=None, body=b""):
        self.headers, self.body_ = headers or {}, body

    async def body(self):
        return self.body_


run = asyncio.run


def test_monitor_routes(tmp_path, monkeypatch):
    monkeypatch.setattr(extras, "deps_map", deps_mod.Deps(tmp_path / "d.json"))
    monkeypatch.setattr(extras, "sentinel", sn.Sentinel(tmp_path / "s.db"))
    monkeypatch.setattr(extras, "SENTINEL_CFG", tmp_path / "sc.json")
    root = tmp_path / "cold"
    root.mkdir()
    (root / "a.bin").write_bytes(b"x" * 100)
    run(rm.deps_set({"service": "web", "needs": ["db"]}))
    assert run(rm.deps_view())["layers"] == [["db"], ["web"]]
    with pytest.raises(HTTPException):
        run(rm.deps_set({"service": "", "needs": []}))
    with pytest.raises(HTTPException):
        run(rm.sentinel_config({"roots": [str(tmp_path / "nope")]}))
    run(rm.sentinel_config({"roots": [str(root)], "hour": 2}))
    assert extras.sentinel.audit()["new"] == 1
    v = run(rm.sentinel_view())
    assert v["status"]["files"] == 1 and v["config"]["hour"] == 2 and v["issues"] == []
    with pytest.raises(HTTPException):
        run(rm.sentinel_resolve({"path": str(root / "a.bin"), "how": "mirror", "source": "/etc/passwd"}))  # only known mirror copies
    # an account without the switch cannot read the charts
    with pytest.raises(HTTPException) as e:
        run(rm.metrics_series(Req({"x-profile-session": "nope"})))
    assert e.value.status_code in (401, 403)
    assert "t" in run(rm.metrics_series(Req(), days=1, points=10))


def test_integrations_home_assistant_routes(tmp_path, monkeypatch):
    monkeypatch.setattr(smart, "integrations", ig.Integrations(tmp_path / "i.json"))
    monkeypatch.setattr(rh, "integrations", smart.integrations)
    h = hm.Home(tmp_path / "h.json", lambda: None, lambda *a, **k: {})
    for mod in (smart, rh):
        monkeypatch.setattr(mod, "home", h)
    monkeypatch.setattr(smart.assistant, "home", h)
    monkeypatch.setattr(rh, "assistant", smart.assistant)
    sent = []
    h.http = lambda method, url, body=None, headers=None: sent.append((method, url, body)) or {}
    out = run(rh.integrations_save("jellyfin", {"url": "http://jf:8096", "api_key": "KEY"}))
    assert out["saved"]["api_key"] == ig.MASK
    assert run(rh.integrations_view())["saved"]["jellyfin"]["api_key"] == ig.MASK
    with pytest.raises(HTTPException):
        run(rh.integrations_save("jellyfin", {"url": "nonsense"}))
    run(rh.home_device_save({"name": "Strip", "type": "wled", "room": "Den", "config": {"url": "http://wled"}}))
    run(rh.home_set(Req(), "strip", {"on": True, "bri": 100}))
    assert sent[-1][1] == "http://wled/json/state" and sent[-1][2]["bri"] == 255
    r = run(rh.assistant_ask(Req(), {"text": "turn off the den lights"}))
    assert r["by"] == "rules" and sent[-1][2] == {"on": False}
    with pytest.raises(HTTPException):
        run(rh.assistant_ask(Req(), {"text": ""}))
    with pytest.raises(HTTPException) as e:
        run(rh.home_list(Req({"x-profile-session": "bad"})))
    assert e.value.status_code in (401, 403)
    with pytest.raises(HTTPException) as e:
        run(rh.dns_stats(Req()))
    assert e.value.status_code == 409  # not connected yet


def test_ai_features_default_off(tmp_path, monkeypatch):
    c = cm.Compute(tmp_path / "c.json")
    monkeypatch.setattr(rc, "compute", c)
    f = run(rc.ai_features())["features"]
    assert all(not v["on"] for v in f.values()) and f["ai_chat"]["where"] == "auto"
    assert run(rc.ai_feature_set("tagging", {"on": True, "where": "server"}))["feature"]["on"] is True
    with pytest.raises(HTTPException):
        run(rc.ai_feature_set("tagging", {"where": "moon"}))
    with pytest.raises(HTTPException):
        run(rc.ai_feature_set("nope", {"on": True}))


def test_voice_devices(tmp_path):
    v = smart.VoiceDevices(tmp_path / "v.json")
    did, key = v.add("kitchen esp32")
    assert v.check(key) == did and v.check("wrong") is None
    assert smart.VoiceDevices(tmp_path / "v.json").check(key) == did
    assert v.remove(did) and v.check(key) is None


def test_data_routes(tmp_path, monkeypatch):
    import clipboard as cbm
    import data_hub as dh
    import memos as mmm
    import photo_index as pix
    import routes_data as rd
    monkeypatch.setattr(dh, "clip", cbm.Clipboard(tmp_path / "c.enc", "t"))
    monkeypatch.setattr(dh, "memos", mmm.Memos(tmp_path / "memos"))
    monkeypatch.setattr(dh, "photos", pix.Index(tmp_path / "p.db"))
    run(rd.clip_add(Req(), {"text": "hello", "from": "phone"}))
    assert run(rd.clip_list(Req()))["items"][0]["x"] == "hello"
    with pytest.raises(HTTPException):
        run(rd.clip_add(Req(), {"text": ""}))
    with pytest.raises(HTTPException) as e:
        run(rd.clip_list(Req({"x-profile-session": "bad"})))
    assert e.value.status_code in (401, 403)
    with pytest.raises(HTTPException):
        run(rd.memo_add(Req(body=b"tiny"), "watch"))
    with pytest.raises(HTTPException) as e:
        run(rd.photos_search(Req(), start="31/12/2024"))
    assert e.value.status_code == 400
    with pytest.raises(HTTPException):
        run(rd.photos_search(Req(), box="1,2,3"))
    assert run(rd.photos_search(Req(), q="dog"))["photos"] == []
    with pytest.raises(HTTPException) as e:
        run(rd.photos_tile(Req(), 3, 99, 0))
    assert e.value.status_code == 400
