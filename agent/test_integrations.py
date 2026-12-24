import pytest

import dns_dash
import integrations as ig
import jellyfin as jf


class FakeHttp:
    """Answers by path prefix from a dict; records calls."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def call(self, path, body=None, method=None, headers=None):
        self.calls.append((method or ("POST" if body is not None else "GET"), path, body, headers))
        for prefix, val in self.routes.items():
            if path.startswith(prefix):
                if isinstance(val, Exception):
                    raise val
                return val
        raise OSError("404 " + path)


def test_store_masks_secrets_and_validates(tmp_path):
    s = ig.Integrations(tmp_path / "i.json")
    pub = s.save("jellyfin", {"url": "http://10.0.0.5:8096/", "api_key": "abc"})
    assert pub["api_key"] == ig.MASK and pub["url"] == "http://10.0.0.5:8096"
    s.save("jellyfin", {"url": "http://10.0.0.5:8096", "api_key": ig.MASK})
    assert s.get("jellyfin")["api_key"] == "abc"
    for kind, bad in (("jellyfin", {"url": "ftp://x"}), ("dns", {"url": "http://x", "flavor": "bind"}), ("mqtt", {"host": ""}), ("zzz", {})):
        with pytest.raises(ValueError):
            s.save(kind, bad)
    assert s.save("mqtt", {"host": "broker", "port": "1884"})["port"] == 1884
    assert ig.Integrations(tmp_path / "i.json").get("mqtt")["host"] == "broker"


def test_jellyfin_overview():
    h = FakeHttp({
        "/System/Info": {"ServerName": "Home", "Version": "10.9", "HasPendingRestart": False},
        "/Items/Counts": {"MovieCount": 5, "SeriesCount": 2, "EpisodeCount": 30},
        "/Library/VirtualFolders": [{"ItemId": "1", "Name": "Movies", "CollectionType": "movies", "Locations": ["/m"]}],
        "/Items/Latest": [{"Id": "u1", "Name": "a", "Type": "Movie", "ProductionYear": 2001}],
        "/Users": [{"Id": "u1", "Policy": {"IsAdministrator": True}}],
        "/Sessions": [{"UserName": "bob", "DeviceName": "TV", "NowPlayingItem": {"Name": "Ep 1", "SeriesName": "Show", "RunTimeTicks": 600_000_000},
                       "PlayState": {"PositionTicks": 100_000_000, "IsPaused": True}}, {"UserName": "idle"}],
    })
    o = jf.Jellyfin("http://x", "k", h).overview()
    assert o["info"]["name"] == "Home" and o["counts"]["movies"] == 5 and o["libraries"][0]["name"] == "Movies"
    assert o["playing"] == [{"user": "bob", "device": "TV", "title": "Ep 1", "series": "Show", "paused": True, "transcoding": False, "pos": 10, "len": 60}]
    assert o["latest"][0]["name"] == "a"


def test_pihole_v6():
    h = FakeHttp({
        "/api/auth": {"session": {"sid": "S"}},
        "/api/stats/summary": {"queries": {"total": 1000, "blocked": 250, "percent_blocked": 25.0, "cached": 300, "forwarded": 450}, "gravity": {"domains_being_blocked": 99000}, "clients": {"active": 7}},
        "/api/stats/top_domains?blocked=true": {"domains": [{"domain": "ads.example", "count": 40}, {"domain": "t.example", "count": 90}]},
        "/api/stats/top_domains": {"domains": [{"domain": "a.com", "count": 5}]},
        "/api/info/metrics": {"dns": {"cache": {"size": 10000, "evicted": 3, "inserted": 800}}},
        "/api/dns/blocking": {"blocking": "enabled"},
    })
    o = dns_dash.PiHole("http://x", "pw", h).overview()
    assert o["queries"] == 1000 and o["percent"] == 25.0 and o["cache"]["hit_pct"] == 40.0 and o["cache"]["size"] == 10000
    assert o["top_blocked"][0] == {"domain": "t.example", "count": 90} and o["enabled"] is True
    assert any(c[3] == {"sid": "S"} for c in h.calls)


def test_pihole_v5_fallback_and_adguard():
    h = FakeHttp({"/api/": OSError("404"), "/admin/api.php?summaryRaw": {"dns_queries_today": 50, "ads_blocked_today": 10, "ads_percentage_today": 20, "domains_being_blocked": 5, "status": "enabled", "queries_cached": 5, "queries_forwarded": 15},
                  "/admin/api.php?topItems": {"top_ads": {"bad.com": 4}, "top_queries": {"ok.com": 9}}})
    o = dns_dash.PiHole("http://x", "pw", h).overview()
    assert o["queries"] == 50 and o["top_blocked"] == [{"domain": "bad.com", "count": 4}] and o["cache"]["hit_pct"] == 25.0
    ag = FakeHttp({"/control/stats": {"num_dns_queries": 200, "num_blocked_filtering": 50, "avg_processing_time": 0.004, "top_blocked_domains": [{"x.com": 7}], "top_queried_domains": [], "dns_queries": [1, 2, 3], "top_clients": [{"a": 1}]},
                   "/control/status": {"protection_enabled": False}, "/control/protection": {}, "/control/dns_info": {"cache_size": 4096}})
    o = dns_dash.AdGuard("http://x", "u", "p", ag).overview()
    assert o["percent"] == 25.0 and o["enabled"] is False and o["cache"]["avg_ms"] == 4.0 and o["top_blocked"][0]["domain"] == "x.com"
    dns_dash.AdGuard("http://x", "u", "p", ag).set_blocking(False, 5)
    assert ag.calls[-1][2] == {"enabled": False, "duration": 300000}


def test_env_import(tmp_path):
    s = ig.Integrations(tmp_path / "i.json")
    text = """# made by the installer
export IMMICH_URL=http://127.0.0.1:2283
IMMICH_API_KEY="k1"
QBIT_URL=http://127.0.0.1:8085
QBIT_USER=admin
QBIT_PASSWORD='p w'
PAPERLESS_URL=http://127.0.0.1:8000  # local
PAPERLESS_TOKEN=t1
ADGUARD_URL=http://127.0.0.1:3003
ADGUARD_USER=admin
ADGUARD_PASSWORD=ap
"""
    assert ig.import_env(s, text) == {"immich": "saved", "qbittorrent": "saved", "paperless": "saved", "dns": "saved"}
    assert s.get("qbittorrent") == {"url": "http://127.0.0.1:8085", "user": "admin", "password": "p w"}
    assert s.get("dns")["flavor"] == "adguard" and s.get("paperless")["url"] == "http://127.0.0.1:8000"
    assert s.public()["immich"]["api_key"] == ig.MASK and s.public()["paperless"]["token"] == ig.MASK
    other = ig.Integrations(tmp_path / "i.json")  # another process (the CLI) changes the file: the server sees it
    other.save("immich", {"url": "http://10.0.0.2:2283"})
    assert s.get("immich")["url"] == "http://10.0.0.2:2283" and s.get("immich")["api_key"] == "k1"
    assert ig.import_env(s, "QBIT_USER=x\n") == {}  # no address, nothing saved
    assert ig.import_env(s, "IMMICH_URL=ftp://x\n")["immich"].startswith("the address")


def test_env_import_arr_and_mqtt(tmp_path):
    s = ig.Integrations(tmp_path / "i.json")
    text = "RADARR_URL=http://127.0.0.1:7878\nRADARR_API_KEY=rk\nPROWLARR_URL=http://127.0.0.1:9696\nPROWLARR_API_KEY=pk\n" \
           "MQTT_HOST=127.0.0.1\nMQTT_PORT=1883\nMQTT_USER=homelab\nMQTT_PASSWORD=mp\n"
    assert ig.import_env(s, text) == {"radarr": "saved", "prowlarr": "saved", "mqtt": "saved"}
    assert s.get("radarr") == {"url": "http://127.0.0.1:7878", "api_key": "rk"}
    assert s.get("mqtt")["port"] == 1883 and s.get("mqtt")["user"] == "homelab" and s.public()["mqtt"]["password"] == ig.MASK
    assert ig.import_env(s, "MQTT_USER=x\n") == {}  # no host, nothing saved
    assert ig.import_env(s, "RING_RTSP_URL=rtsp://127.0.0.1:8554\nRING_RTSP_USER=rtsp\nRING_RTSP_PASSWORD=x\n") == {"ringmqtt": "saved"}
    assert s.public()["ringmqtt"] == {"rtsp": "rtsp://127.0.0.1:8554", "user": "rtsp", "password": ig.MASK}
