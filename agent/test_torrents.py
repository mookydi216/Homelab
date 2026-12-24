"""Tests for torrents.py against a small fake qBittorrent Web API - run: python test_torrents.py"""
from __future__ import annotations

import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import torrents as tr

H1 = "a" * 40


class Fake(BaseHTTPRequestHandler):
    sid = "S1"
    calls: list[tuple[str, str]] = []
    prefs = {"max_ratio_enabled": False, "max_ratio": -1, "max_ratio_act": 0, "dl_limit": 0, "up_limit": 0, "save_path": "/downloads"}
    cats = {"movies": {"name": "movies", "savePath": "/movies"}}
    v5 = True

    def log_message(self, *a):  # quiet
        pass

    def _send(self, code, body=b"", ctype="text/plain", cookie=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authed(self):
        return f"SID={Fake.sid}" in (self.headers.get("Cookie") or "")

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def do_GET(self):  # noqa: N802
        Fake.calls.append(("GET", self.path))
        if not self._authed():
            return self._send(403, b"Forbidden")
        p = self.path
        if p == "/api/v2/app/version":
            return self._send(200, b"v5.0.0")
        if p.startswith("/api/v2/torrents/info"):
            return self._send(200, json.dumps([{"hash": H1, "name": "Big Movie", "progress": 0.5, "dlspeed": 2048, "upspeed": 0, "state": "downloading",
                                                "eta": 60, "ratio": 0.1, "category": "movies", "size": 100, "total_size": 100},
                                               {"hash": "b" * 40, "name": "Album", "progress": 1, "state": "uploading", "eta": 8640000, "ratio": 1.5}]).encode(), "application/json")
        if p == "/api/v2/transfer/info":
            return self._send(200, json.dumps({"dl_info_speed": 2048, "up_info_speed": 0, "connection_status": "connected"}).encode(), "application/json")
        if p == "/api/v2/app/preferences":
            return self._send(200, json.dumps(Fake.prefs).encode(), "application/json")
        if p == "/api/v2/torrents/categories":
            return self._send(200, json.dumps(Fake.cats).encode(), "application/json")
        return self._send(404)

    def do_POST(self):  # noqa: N802
        body = self._body()
        Fake.calls.append(("POST", self.path))
        if self.path == "/api/v2/auth/login":
            f = urllib.parse.parse_qs(body.decode())
            if f.get("username") == ["admin"] and f.get("password") == ["pw"] and self.headers.get("Referer"):
                return self._send(200, b"Ok.", cookie=f"SID={Fake.sid}; path=/")
            return self._send(200, b"Fails.")
        if not self._authed():
            return self._send(403, b"Forbidden")
        p = self.path
        if p in ("/api/v2/torrents/stop", "/api/v2/torrents/start") and not Fake.v5:
            return self._send(404)
        if p == "/api/v2/torrents/add":
            Fake.last_add = (self.headers.get("Content-Type"), body)
            return self._send(200, b"Ok.")
        if p == "/api/v2/app/setPreferences":
            Fake.prefs.update(json.loads(urllib.parse.parse_qs(body.decode())["json"][0]))
            return self._send(200)
        if p == "/api/v2/torrents/createCategory":
            f = urllib.parse.parse_qs(body.decode())
            Fake.cats[f["category"][0]] = {"name": f["category"][0], "savePath": f.get("savePath", [""])[0]}
            return self._send(200)
        Fake.last_post = (p, urllib.parse.parse_qs(body.decode()))
        return self._send(200)


def _server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def test_login_list_and_relogin():
    srv, url = _server()
    try:
        q = tr.Qbit(url, "admin", "pw")
        o = q.overview()
        assert o["version"] == "v5.0.0" and o["count"] == 2 and o["downloading"] == 1 and o["seeding"] == 1
        t = o["torrents"][0]
        assert t["hash"] == H1 and t["pct"] == 50.0 and t["dl_kib"] == 2 and t["eta"] == 60 and not t["done"]
        assert o["torrents"][1]["eta"] is None and o["torrents"][1]["done"]
        Fake.sid = "S2"  # the server restarted: the old cookie is refused -> sign in again, once
        logins = sum(1 for c in Fake.calls if c[1] == "/api/v2/auth/login")
        assert q.version() == "v5.0.0"
        assert sum(1 for c in Fake.calls if c[1] == "/api/v2/auth/login") == logins + 1
        bad = tr.Qbit(url, "admin", "nope")
        try:
            bad.version()
            raise AssertionError("wrong password accepted")
        except tr.QbitError:
            pass
    finally:
        srv.shutdown()


def test_active_first_keeps_only_downloads_at_the_top():
    rows = [
        {"name": "seeded", "done": True, "progress": 1, "state": "uploading", "dlspeed": 0},
        {"name": "paused", "progress": 0.4, "state": "pausedDL", "dlspeed": 0},
        {"name": "down", "progress": 0.2, "state": "downloading", "dlspeed": 1024},
        {"name": "queued", "progress": 0, "state": "queuedDL", "dlspeed": 0},
        {"name": "forced", "progress": 0.1, "state": "forcedDL", "dlspeed": 0},
        {"name": "done", "progress": 1, "state": "completed", "dlspeed": 0},
        {"name": "stalled", "progress": 0.6, "state": "stalledDL", "dlspeed": 0},
        {"name": "error", "progress": 0.3, "state": "error", "dlspeed": 0},
        {"name": "odd-but-moving", "progress": 0.5, "state": "custom", "dlspeed": 100},
        {"name": "queued-seed", "done": True, "progress": 1, "state": "queuedUP", "dlspeed": 0},
        {"name": "done-but-moving", "done": True, "progress": 1, "state": "uploading", "dlspeed": 9000},
    ]
    got = [t["name"] for t in tr.active_first(rows)]
    assert got[:4] == ["down", "forced", "stalled", "odd-but-moving"]   # stable inside tier
    assert got[4:8] == ["paused", "queued", "error", "queued-seed"]
    assert got[8:] == ["seeded", "done", "done-but-moving"]
    assert len(got) == len(rows)


def test_queued_is_never_an_active_download():
    assert tr.is_queued_download({"state": "queuedDL"})
    assert tr.is_queued_download({"state": "queuedUP"})
    assert not tr.is_queued_download({"state": "downloading"})
    assert not tr.is_active_download({"state": "queuedDL", "progress": 0})
    assert not tr.is_active_download({"state": "queuedUP", "progress": 1, "done": True})
    assert tr.is_active_download({"state": "stalledDL", "progress": 0.6})


def test_actions_add_settings_categories():
    srv, url = _server()
    try:
        q = tr.Qbit(url, "admin", "pw")
        q.pause(H1)
        assert Fake.last_post == ("/api/v2/torrents/stop", {"hashes": [H1]})
        Fake.v5 = False  # qBittorrent 4: pause/resume
        q.resume(H1)
        assert Fake.last_post[0] == "/api/v2/torrents/resume"
        Fake.v5 = True
        q.delete(H1, files=True)
        assert Fake.last_post == ("/api/v2/torrents/delete", {"hashes": [H1], "deleteFiles": ["true"]})
        q.add(["magnet:?xt=urn:btih:" + H1], ("x.torrent", b"d8:announce..."), category="movies")
        ctype, body = Fake.last_add
        assert ctype.startswith("multipart/form-data") and b"magnet:?xt" in body and b'filename="x.torrent"' in body and b"movies" in body
        s = q.set_settings({"seeding": False, "dl_limit_kib": 500})
        assert s["seeding"] is False and s["dl_limit_kib"] == 500 and Fake.prefs["max_ratio"] == 0
        s = q.set_settings({"seeding": True, "ratio_limit": 2, "ratio_action": "remove"})
        assert s["seeding"] is True and s["ratio_limit"] == 2.0 and s["ratio_action"] == "remove"
        assert q.ensure_default_categories() == {"tv": "/downloads/tv", "anime": "/downloads/anime",
                                                 "music": "/downloads/music", "books": "/downloads/books"}
        assert set(q.categories()) == {"movies", "tv", "anime", "music", "books"}
    finally:
        srv.shutdown()


def test_mass_add():
    """Mass .torrent upload: many files in one call, repeated `torrents` multipart fields."""
    srv, url = _server()
    try:
        q = tr.Qbit(url, "admin", "pw")
        many = [("first.torrent", b"d8:announce1:xe"), ("second.torrent", b"d8:announce2:xe"), ("third.torrent", b"d8:announce3:xe")]
        q.add(category="books", torrents=many)
        ctype, body = Fake.last_add
        assert ctype.startswith("multipart/form-data")
        assert body.count(b'name="torrents"') == 3, body.count(b'name="torrents"')
        for name, data in many:
            assert f'filename="{name}"'.encode() in body and data in body
        assert b"books" in body
        # the old single-file and link-only forms still work
        q.add(["magnet:?xt=urn:btih:" + H1], ("one.torrent", b"d1:xe"))
        assert Fake.last_add[1].count(b'name="torrents"') == 1
        q.add(["magnet:?xt=urn:btih:" + H1])
        assert b"magnet:?xt" in Fake.last_add[1] and b'name="torrents"' not in Fake.last_add[1]
        print("  ok  mass add: 3 files in one call, repeated fields, old forms kept")
    finally:
        srv.shutdown()


def test_hash_check():
    assert tr.short_hashes(H1.upper()) == H1 and tr.short_hashes("all") == "all"
    assert tr.short_hashes(f"{H1}|{'c' * 40}") == f"{H1}|{'c' * 40}"
    for bad in ("", "xyz", "../../app", H1 + "&deleteFiles=true"):
        try:
            tr.short_hashes(bad)
            raise AssertionError(bad)
        except tr.QbitError:
            pass


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} torrent tests passed")
