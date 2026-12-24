"""The file manager API end to end through the app (temp config, temp folders) - run: python test_routes_files.py"""
from __future__ import annotations

import base64
import io
import os
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
DATA, MEDIA = TMP / "data", TMP / "media"
(DATA / "docs").mkdir(parents=True)
MEDIA.mkdir()
(DATA / "docs" / "readme.txt").write_text("hello world")
(TMP / "secret.txt").write_text("nope")
(TMP / "config.toml").write_text(f'name = "T"\ntoken = "tok"\n[files]\nroots = [{{name = "Data", path = "{DATA.as_posix()}"}}, {{name = "Media", path = "{MEDIA.as_posix()}"}}]\n')
os.environ.update(HOMELAB_AGENT_CONFIG=str(TMP / "config.toml"), HOMELAB_ACCESS=str(TMP / "a.json"), HOMELAB_SECURITY=str(TMP / "s.json"),
                  HOMELAB_PROFILES=str(TMP / "p.json"), HOMELAB_CLOUD=str(TMP / "cloud"), HOMELAB_FILES_INDEX="0")

import server_app as agent  # noqa: E402

agent.load_routes()
import routes_files  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(agent.app)
H = {"authorization": "Bearer tok"}


def test_needs_auth_and_manager():
    for m, path in (("get", "/v1/files/roots"), ("get", "/v1/files/list?root=data"), ("get", "/v1/files/search?q=x"), ("post", "/v1/files/write?root=data&path=x"),
                    ("post", "/v1/files/delete"), ("post", "/v1/files/delete-permanent"), ("get", "/v1/media-normalize/status"), ("post", "/v1/media-normalize/run"),
                    ("get", "/v1/torrents"), ("get", "/v1/adguard/status"), ("get", "/v1/immich/people"),
                    ("get", "/v1/paperless/search?q=x"), ("get", "/v1/services"), ("post", "/v1/alerts/restore")):
        assert getattr(c, m)(path).status_code == 401, path
    # the web UI / pen / desktop are never managers
    assert c.get("/v1/files/roots", headers={**H, "x-device-kind": "web"}).status_code == 403
    assert c.get("/v1/files/roots", headers={**H, "x-device-kind": "pen"}).status_code == 403


def test_roots_list_stat():
    r = c.get("/v1/files/roots", headers=H).json()
    assert [x["id"] for x in r["roots"]] == ["data", "media"] and r["roots"][0]["total"] > 0 and r["disks"][0]["free"] > 0
    assert set(r["roots"][0]) >= {"id", "name", "path_hint", "total", "free", "used", "kind", "writable", "disk"}
    ls = c.get("/v1/files/list", params={"root": "data", "path": "docs"}, headers=H).json()
    assert ls["path"] == "docs" and ls["entries"][0]["name"] == "readme.txt" and ls["entries"][0]["kind"] == "document"
    assert c.get("/v1/files/list", params={"root": "data", "path": "../secret.txt"}, headers=H).status_code == 400
    assert c.get("/v1/files/list", params={"root": "zzz"}, headers=H).status_code == 404
    assert c.get("/v1/files/stat", params={"root": "data", "path": "docs/readme.txt"}, headers=H).json()["size"] == 11


def test_pen_share_requests_still_reach_the_pen():
    r = c.get("/v1/files/list", params={"share": "x"}, headers=H)  # the pen's route: wants a pen session
    assert r.status_code in (401, 503), r.text  # (the new API would answer 422: no root)
    assert c.post("/v1/files/mkdir", json={"share": "x", "path": "y"}, headers=H).status_code in (401, 503)


def test_write_read_range_thumb():
    blob = bytes(range(256)) * 20
    r = c.post("/v1/files/write", params={"root": "media", "path": "up/blob.bin", "offset": 0, "total": len(blob)}, content=blob[:3000], headers=H)
    assert r.json() == {"root": "media", "path": "up/blob.bin", "size": 3000, "complete": False}  # not scanned before the last piece
    bad = c.post("/v1/files/write", params={"root": "media", "path": "up/blob.bin", "offset": 100}, content=b"x", headers=H)
    assert bad.status_code == 409 and bad.json()["size"] == 3000
    r = c.post("/v1/files/write", json={"root": "media", "path": "up/blob.bin", "offset": 3000, "total": len(blob), "data": base64.b64encode(blob[3000:]).decode()}, headers=H).json()
    assert r["size"] == len(blob) and r["complete"] is True and "ok" in r["scan"] and (MEDIA / "up" / "blob.bin").read_bytes() == blob
    piece = c.get("/v1/files/read", params={"root": "media", "path": "up/blob.bin", "offset": 10, "length": 5}, headers=H)
    assert piece.content == blob[10:15] and piece.headers["x-file-size"] == str(len(blob))
    rng = c.get("/v1/files/read", params={"root": "media", "path": "up/blob.bin"}, headers={**H, "range": "bytes=100-199"})
    assert rng.status_code == 206 and rng.content == blob[100:200] and rng.headers["content-range"] == f"bytes 100-199/{len(blob)}"
    assert c.get("/v1/files/read", params={"root": "media", "path": "up/blob.bin"}, headers=H).content == blob
    assert c.post("/v1/files/write", params={"root": "data", "path": "../escape.txt"}, content=b"x", headers=H).status_code == 400
    try:
        from PIL import Image
    except ImportError:
        return
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (200, 30, 30)).save(buf, "JPEG")
    c.post("/v1/files/write", params={"root": "media", "path": "pic.jpg"}, content=buf.getvalue(), headers=H)
    t = c.get("/v1/files/thumb", params={"root": "media", "path": "pic.jpg", "size": 128}, headers=H)
    assert t.status_code == 200 and t.headers["content-type"] == "image/jpeg" and max(Image.open(io.BytesIO(t.content)).size) == 128
    assert c.get("/v1/files/thumb", params={"root": "data", "path": "docs/readme.txt"}, headers=H).status_code == 415


def test_ops_and_search():
    assert c.post("/v1/files/mkdir", json={"root": "data", "path": "new/sub"}, headers=H).json() == {"root": "data", "path": "new/sub"}
    assert c.post("/v1/files/rename", json={"root": "data", "path": "docs/readme.txt", "name": "README.md"}, headers=H).json()["path"] == "docs/README.md"
    assert c.post("/v1/files/copy", json={"root": "data", "from": "docs/README.md", "to_root": "media", "to": ""}, headers=H).json() == {"root": "media", "path": "README.md"}
    mv = c.post("/v1/files/move", json={"root": "media", "from": "README.md", "to_root": "data", "to": "new/sub"}, headers=H)
    assert mv.json() == {"root": "data", "path": "new/sub/README.md"} and not (MEDIA / "README.md").exists()
    assert c.post("/v1/files/copy", json={"root": "data", "from": "docs/README.md", "to": "docs"}, headers=H).status_code == 409
    d = c.post("/v1/files/delete", json={"root": "data", "paths": ["docs/README.md"]}, headers=H).json()
    tok = d["deleted"][0]["token"]
    assert not (DATA / "docs" / "README.md").exists()
    assert c.get("/v1/files/trash", params={"root": "data"}, headers=H).json()["items"][0]["path"] == "docs/README.md"
    assert c.post("/v1/files/restore", json={"root": "data", "token": tok}, headers=H).json()["path"] == "docs/README.md"
    routes_files.index.scan(full=True)
    s = c.get("/v1/files/search", params={"q": "readme"}, headers=H).json()
    assert s["total"] >= 1 and {r["root"] for r in s["results"]} >= {"data"}
    assert c.get("/v1/files/search", params={"q": "", "kind": "document", "root": "data"}, headers=H).json()["results"][0]["name"] == "README.md"
    st = c.get("/v1/files/stats", headers=H).json()
    assert st["files"] >= 3 and "document" in st["kinds"]
    assert c.get("/v1/files/recent", params={"limit": 2}, headers=H).json()["results"]
    assert c.get("/v1/files/roots", headers=H).json()["roots"][0]["used"] is not None
    assert c.post("/v1/files/content-search", params={"q": "bill"}, headers=H).json() == {"configured": False, "q": "bill", "count": 0, "hits": []}


class FakeScanner:
    """Stands in for ClamAV: anything holding the EICAR marker is infected."""
    available = True

    async def scan_file(self, path, runner):
        data = Path(path).read_bytes()
        if b"EICAR" in data:
            return {"ok": False, "infected": "Eicar-Test-Signature", "detail": "infected"}
        return {"ok": True, "infected": None, "detail": "clean"}


def test_upload_virus_scan():
    saved = routes_files.scanner
    routes_files.scanner = FakeScanner()
    try:
        ok = c.post("/v1/files/write", params={"root": "data", "path": "clean.txt"}, content=b"fine", headers=H).json()
        assert ok["complete"] is True and ok["scan"] == {"ok": True, "detail": "clean"}
        part = c.post("/v1/files/write", params={"root": "data", "path": "bad.bin", "final": 0}, content=b"X5O!P%@AP-", headers=H).json()
        assert part["complete"] is False and "scan" not in part and (DATA / "bad.bin").exists()
        bad = c.post("/v1/files/write", params={"root": "data", "path": "bad.bin", "offset": 10, "final": 1}, content=b"EICAR-STANDARD", headers=H)
        j = bad.json()
        assert bad.status_code == 422 and j["infected"] == "Eicar-Test-Signature" and j["quarantined"]
        assert not (DATA / "bad.bin").exists() and (DATA / ".trash" / j["quarantined"]).is_dir()  # moved to the trash, like the cloud
    finally:
        routes_files.scanner = saved


def test_paperless_hits_and_download_pieces():
    import routes_paperless

    class FakePl:
        def metadata(self, did):
            return {"original_size": 7, "original_checksum": "x"}

        def fetch_to(self, did, original, cache):
            cache.mkdir(parents=True, exist_ok=True)
            f = cache / f"{did}.bin"
            f.write_bytes(bytes(range(200)) * 30000)  # 6 MB: more than one 4 MB piece
            return f, "application/pdf", "Bill 2026.pdf"

    (DATA / "inbox").mkdir(exist_ok=True)
    (DATA / "inbox" / "Bill.PDF").write_bytes(b"1234567")
    (MEDIA / "bill.pdf").write_bytes(b"other size")
    routes_files.index.scan(full=True)
    hits = routes_paperless.attach_files(FakePl(), [{"id": 3, "file_name": "bill.pdf", "file": None}, {"id": 4, "file_name": "nothing.pdf", "file": None}])
    assert hits[0]["file"] == {"root": "data", "path": "inbox/Bill.PDF", "size": 7} and hits[1]["file"] is None
    saved = routes_paperless.client
    routes_paperless.client = lambda: FakePl()
    try:
        whole = c.get("/v1/paperless/doc/3/download", headers=H)
        assert whole.status_code == 200 and len(whole.content) == 6_000_000 and whole.headers["content-type"] == "application/pdf"
        r = c.get("/v1/paperless/doc/3/download", params={"offset": 4 * 1024 * 1024, "length": 4 * 1024 * 1024}, headers=H)
        assert r.status_code == 200 and len(r.content) == 6_000_000 - 4 * 1024 * 1024 and r.headers["x-file-size"] == "6000000"
        assert r.headers["x-file-name"] == "Bill%202026.pdf"
        assert c.get("/v1/paperless/doc/3/download", params={"offset": 0}).status_code == 401
    finally:
        routes_paperless.client = saved


def test_media_normalize_status_is_manager_only_and_readable():
    r = c.get("/v1/media-normalize/status", headers=H)
    assert r.status_code == 200 and "enabled" in r.json() and "target" in r.json()
    assert c.get("/v1/media-normalize/status", headers={**H, "x-device-kind": "web"}).status_code == 403


def test_permanent_delete_is_direct_and_never_goes_to_trash():
    (DATA / "delete-now.txt").write_bytes(b"bye" * 10)
    (DATA / "keep-folder").mkdir(exist_ok=True)
    (DATA / "keep-folder" / "child.txt").write_bytes(b"x")
    r = c.post("/v1/files/delete-permanent", json={"root": "data", "paths": ["delete-now.txt", "keep-folder"]}, headers=H)
    assert r.status_code == 200 and r.json()["deleted"][0]["permanent"] is True
    assert not (DATA / "delete-now.txt").exists() and not (DATA / "keep-folder").exists()
    assert all(i["path"] not in ("delete-now.txt", "keep-folder") for i in c.get("/v1/files/trash", params={"root": "data"}, headers=H).json()["items"])
    assert c.post("/v1/files/delete-permanent", json={"root": "data", "path": ""}, headers=H).status_code == 400
    assert c.post("/v1/files/delete-permanent", json={"root": "data", "path": ".trash"}, headers=H).status_code == 400


def test_tunnel_rules_for_files():
    import tunnel_guard as g
    assert g.refuse("GET", "/v1/files/thumb", b"root=media&path=pic.jpg") == ""  # a thumbnail is light
    assert g.refuse("GET", "/v1/files/read", b"root=media&path=film.mkv")  # videos stay off the tunnel
    assert g.refuse("GET", "/v1/files/read", b"root=data&path=book.pdf") == ""
    assert not g.answer_too_big(5 * 1024 * 1024, "/v1/paperless/doc/3/download", b"")  # a document, like a book


if __name__ == "__main__":
    fns = [v for k, v in globals().items() if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} file API tests passed")
