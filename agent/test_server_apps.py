"""Tests for server_apps.py (with tiny local HTTP servers) - run: python test_server_apps.py"""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import server_apps


def _serve(code: int) -> tuple[ThreadingHTTPServer, str]:
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def test_probe_and_lan_url():
    ok, url_ok = _serve(200)
    locked, url_locked = _serve(401)
    try:
        assert server_apps.probe(url_ok)[:2] == (True, 200)
        assert server_apps.probe(url_locked)[:2] == (True, 401)  # wants a sign-in: still up
        assert server_apps.probe("http://127.0.0.1:1", 1)[0] is False
    finally:
        ok.shutdown()
        locked.shutdown()
    assert server_apps.lan_url("http://127.0.0.1:2283", "192.168.1.150") == "http://192.168.1.150:2283"
    assert server_apps.lan_url("http://nas.local:8000/", "192.168.1.150") == "http://nas.local:8000"


def test_overview_uses_saved_addresses_and_details():
    up, url = _serve(200)
    try:
        saved = {"immich": {"url": url}, "qbittorrent": {"url": url}, "dns": {"url": url, "flavor": "pihole"}}
        detail = {"immich": lambda: "v3.4.1, 2 people", "qbittorrent": lambda: (_ for _ in ()).throw(OSError("boom"))}
        o = server_apps.overview(saved.get, "192.168.1.150", detail, ollama_url="http://127.0.0.1:1")
        rows = {r["id"]: r for r in o["services"]}
        assert rows["immich"]["up"] and rows["immich"]["state"] == "v3.4.1, 2 people" and rows["immich"]["connected"]
        assert rows["qbittorrent"]["state"].startswith("up, but:")
        assert rows["ollama"]["up"] is False and rows["ollama"]["state"] == "not answering"
        assert rows["adguard"]["connected"] is False  # a Pi-hole is saved as "dns", not AdGuard
        assert o["total"] == len(server_apps.APPS) == 12 and set(rows["immich"]) >= {"id", "name", "up", "url", "state"}
    finally:
        up.shutdown()


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} server apps tests passed")
