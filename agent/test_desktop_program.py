"""python test_desktop_program.py - the desktop program's folder sync, uploads and downloads against a pretend server"""
import http.client
import json
import os
import sys
import tempfile
import threading
import urllib.parse
from pathlib import Path

os.environ["HOME"] = os.environ["APPDATA"] = tempfile.mkdtemp(prefix="desktop-test-")      # before the import: it reads its settings then
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))
import homelab_desktop as d  # noqa: E402

GOT: dict[str, bytes] = {}


def fake_call(sid, method, path, body=b"", session=None, timeout=30.0):
    u = urllib.parse.urlparse(path)
    q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
    if u.path == "/v1/sync/check":
        items = json.loads(body)["items"]
        return 200, "application/json", json.dumps({"missing": [i["p"] for i in items if len(GOT.get(i["p"], b"x" * 99)) != i["size"]]}).encode()
    if u.path == "/v1/sync/chunk":
        at = int(q["offset"])
        GOT[q["path"]] = GOT.get(q["path"], b"")[:at] + body
        return 200, "application/json", json.dumps({"have": at + len(body)}).encode()
    return 200, "image/png", b"picture"


d.call = fake_call
d.CFG["servers"] = [{"id": "s", "name": "pc", "token": "t", "lan": "http://127.0.0.1:1", "url": "https://tunnel", "sync_key": "sk_x"}]


def test_folder_sync_and_its_status():
    root = Path(tempfile.mkdtemp())
    (root / "a.txt").write_bytes(b"hello")
    (root / "empty.txt").write_bytes(b"")
    (root / ".hidden").write_bytes(b"no")
    f = {"server": "s", "local": str(root), "remote": "PC/x", "every_min": 60, "last": 0, "result": ""}
    d.start_folder(f)
    assert GOT == {"PC/x/a.txt": b"hello", "PC/x/empty.txt": b""}, GOT
    assert f["result"] == "Uploaded 2 of 2" and f["last"] and not d.FOLDER_STATUS
    d.start_folder(f)
    assert f["result"] == "Up to date · 2 files"
    gone = {**f, "local": str(root / "nope"), "last": 0}
    d.start_folder(gone)                       # says why, is tried again soon, and does not stay "Starting…"
    assert gone["result"].startswith("Folder not found") and gone["last"] == 0 and not d.FOLDER_STATUS


def test_pairing_again_keeps_the_sync_key():
    d.add_server("http://10.0.0.2:8791", "same-token", "pc", "https://t")
    sid = d.fingerprint("same-token")
    d.server(sid)["sync_key"] = "sk_1"
    d.add_server("http://10.0.0.3:8791", "same-token", "")
    s = d.server(sid)
    assert (s["sync_key"], s["url"], s["lan"]) == ("sk_1", "https://t", "http://10.0.0.3:8791")


def test_web_side():
    httpd = d.ThreadingHTTPServer(("127.0.0.1", 0), d.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def ask(method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
        c.request(method, path + ("&" if "?" in path else "?") + "k=" + d.KEY, body)
        r = c.getresponse()
        return r.status, r.headers, r.read()

    name = "日本 \"x\".jpg"
    st, h, out = ask("GET", "/api/raw?srv=s&dl=1&p=%2Fv1%2Fx&name=" + urllib.parse.quote(name))
    assert (st, out) == (200, b"picture") and urllib.parse.unquote(h["Content-Disposition"]).endswith(name)
    big = os.urandom(d.CHUNK + 5)
    assert ask("POST", "/api/upload?srv=s&path=big.bin", big)[0] == 200 and GOT["big.bin"] == big
    assert not list(d.CONF_DIR.glob("upload-*"))
    assert ask("GET", "/api/state?k=%C3%A9")[0] == 403
    httpd.shutdown()


def test_an_action_is_not_sent_twice():
    import importlib.util
    spec = importlib.util.spec_from_file_location("fresh", d.__file__)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.CFG["servers"] = [dict(d.CFG["servers"][0], tun_checked=9e12)]
    tried = []

    def exchange(base, *a, **k):
        tried.append(base)
        if len(tried) == 1:
            raise TimeoutError("timed out")
        return 200, "application/json", b"{}"
    m.exchange, m.hello = exchange, lambda *a: {"app": "x-watch"}
    try:
        m.call("s", "POST", "/v1/power/off")
        raise AssertionError("must say it is unsure")
    except m.AgentError as e:
        assert e.code == 504 and len(tried) == 1
    tried.clear()
    assert m.call("s", "GET", "/v1/overview")[0] == 200 and len(tried) == 2


if __name__ == "__main__":
    for n, t in list(globals().items()):
        if n.startswith("test_"):
            t()
            print("ok", n)
