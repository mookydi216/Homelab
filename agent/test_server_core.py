"""Faults found in the review of 2026-12-23 stay fixed (offline, temp folders) - run: python test_server_core.py"""
from __future__ import annotations

import asyncio
import gzip
import io
import os
import socket
import tempfile
import threading
import time
import urllib.error
import zipfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="core-"))
DATA, PRIVATE = TMP / "data", TMP / "private"
DATA.mkdir()
(TMP / "config.toml").write_text(f'name = "T"\ntoken = "tok"\n[locked]\ndir = "{PRIVATE.as_posix()}"\n[files]\nroots = [{{name = "Data", path = "{DATA.as_posix()}"}}]\n')
os.environ.update(HOMELAB_AGENT_CONFIG=str(TMP / "config.toml"), HOMELAB_ACCESS=str(TMP / "a.json"), HOMELAB_SECURITY=str(TMP / "s.json"),
                  HOMELAB_PROFILES=str(TMP / "p.json"), HOMELAB_CLOUD=str(TMP / "cloud"), HOMELAB_FILES_INDEX="0")

import server_app as agent  # noqa: E402

agent.load_routes()
import access  # noqa: E402
import cloud  # noqa: E402
import dns_dash  # noqa: E402
import file_index  # noqa: E402
import file_manager as fm  # noqa: E402
import file_versions as fv  # noqa: E402
import mqtt_client  # noqa: E402
import peer_sync  # noqa: E402
import routes_files  # noqa: E402
import terminal  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(agent.app)
H = {"authorization": "Bearer tok"}


def new_dir() -> Path:
    return Path(tempfile.mkdtemp(dir=TMP))


def refused(kind, fn, *a, **k):
    try:
        fn(*a, **k)
    except kind as e:
        return e
    raise AssertionError(f"{getattr(fn, '__name__', fn)}{a} was not refused")


def test_pen_approval_uses_the_state_of_now():
    p = new_dir() / "access.json"
    a = access.Access(p)
    a.set_password("old")
    other = access.Access(p)          # `agent.py password` while a request waits for approval
    other.set_password("new")
    new_pw = other.state["pw"]
    a._store_device("fp1", "00", "Pen")
    assert access.Access(p).state["pw"] == new_pw and access.Access(p).device("fp1")

    async def connect() -> None:
        a._verify_sig = lambda *x: True
        a._check_pw = lambda *x: True
        cid = a.new_challenge()["cid"]
        aid = a.connect(cid, "fp1", "", "", "shell")["await"]
        a.set_disabled("fp1", True)
        a.resolve_approval(aid, True)
        await a.wait_approval(aid)
    refused(PermissionError, asyncio.run, connect())
    assert not a.sessions()


def test_cloud_list_delete_restore():
    s = cloud.CloudStore(str(new_dir()))
    s.write("al", "a.txt", b"1")
    (s.root / "al" / "dead").symlink_to("nowhere")
    assert [e["name"] for e in s.list("al")] == ["a.txt"]
    t = s.delete("al", "x/../a.txt")
    s.write("al", "a.txt", b"newer")
    s.restore("al", t)
    assert s.read("al", "a.txt") == b"newer" and s.read("al", "a (2).txt") == b"1"
    s.mkdir("al", "album/empty")
    s.restore("al", s.delete("al", "album"))
    assert (s.root / "al" / "album" / "empty").is_dir()
    long = "ж" * 125 + ".txt"         # 254 bytes: allowed as a file name
    s.write("al", long, b"2")
    s.restore("al", s.delete("al", long))
    assert s.read("al", long) == b"2"
    refused(cloud.CloudError, s.delete, "al", "")
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("ok.txt", "x")
        f.writestr("../../out.txt", "x")
    refused(cloud.PathUnsafe, s.unzip_into, "al", "z", z.getvalue())
    assert not (s.root / "al" / "z" / "ok.txt").exists()
    script = s.root / "al" / "run.sh"
    script.write_text("a")
    script.chmod(0o755)
    s.write("al", "run.sh", b"b")
    assert script.stat().st_mode & 0o777 == 0o755 and not list(script.parent.glob("*.tmp"))


def test_cloud_routes_say_what_is_wrong():
    agent.profiles.create("bea", "pw", ["cloud"])
    agent._profile_sessions["s1"] = {"name": "bea", "expires": time.time() + 99}
    h = {**H, "x-profile-session": "s1"}
    assert c.get("/v1/cloud/list", params={"path": "../x"}, headers=h).status_code == 400
    assert c.delete("/v1/cloud", params={"path": "nothing"}, headers=h).status_code == 404
    assert c.post("/v1/cloud/unzip", params={"path": ""}, content=b"not a zip", headers=h).status_code == 400
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("a.txt", "x" * 500)
    assert c.post("/v1/cloud/unzip", params={"path": "in"}, content=z.getvalue(), headers=h).json() == {"files": 1, "bytes": 500}
    assert agent.profiles.list()[0]["used"] == 500
    agent._profile_challenges["old"] = (b"", time.time() - 1)
    c.post("/v1/profile/challenge", json={"name": "bea"}, headers=H)
    assert "old" not in agent._profile_challenges


def manager() -> tuple[fm.FileManager, Path]:
    d = new_dir()
    root = fm.Root("r", "R", d)
    return fm.FileManager(lambda: [root]), d


def test_links_and_long_paths():
    f, d = manager()
    (d / "real.txt").write_text("keep me")
    for act in (lambda: f.delete("r", "link"), lambda: f.delete_permanent("r", "link"), lambda: f.rename("r", "link", "other")):
        (d / "link").symlink_to("real.txt")
        act()
        assert (d / "real.txt").read_text() == "keep me" and not os.path.lexists(d / "link")
    deep = "/".join(["a folder with quite a long name"] * 9)
    f.mkdir("r", deep)
    (d / deep / "x.txt").write_text("x")
    t = f.delete("r", f"{deep}/x.txt")["token"]
    assert f.trash("r")["items"][0]["path"] and f.restore("r", t)["path"] == f"{deep}/x.txt" and (d / deep / "x.txt").exists()
    long = "ж" * 125 + ".txt"
    (d / long).write_text("y")
    assert f.restore("r", f.delete("r", long)["token"])["path"] == long


def test_tree_tools():
    f, d = manager()
    (d / "a").mkdir()
    (d / "a" / "one.bin").write_bytes(b"z" * 3000)
    (d / "two.bin").write_bytes(b"z" * 3000)
    (d / "l").symlink_to("two.bin")
    g = f.duplicates("r")
    assert g["scanned"] == 2 and [x["path"] for x in g["groups"][0]["files"]] == ["a/one.bin", "two.bin"] and g["wasted"] == 3000
    assert f.duplicates("r", limit=1)["scanned"] == 1
    big = f.largest("r", limit=1)
    assert big["count"] == 1 and big["bytes"] == 3000
    info = f.folder_info("r", "")
    assert (info["size"], info["files"], info["dirs"]) == (6000, 2, 1)


def test_index_keeps_a_folder_it_cannot_read_now():
    d, e = new_dir(), new_dir()
    for r in (d, e):
        (r / "top.txt").write_text("1")
    (d / "sub").mkdir()
    (d / "sub.txt").write_text("1")
    (d / "sub" / "x.txt").write_text("1")
    roots = [fm.Root("d", "D", d), fm.Root("e", "E", e)]
    ix = file_index.FileIndex(TMP / "ix.db", lambda: roots)
    ix.scan()
    assert {(x["root"], x["path"]) for x in ix.largest_dirs()} == {("d", "/"), ("d", "sub"), ("e", "/")}
    real = os.scandir

    def broken(p):
        if str(p).endswith("sub"):
            raise OSError("I/O error")
        return real(p)
    file_index.os.scandir = broken
    try:
        ix.scan(full=True)
    finally:
        file_index.os.scandir = real
    assert ix.search("x.txt")["total"] == 1
    (d / "sub" / "x.txt").unlink()
    (d / "sub").rmdir()
    ix.scan()
    assert ix.search("x.txt")["total"] == 0 and ix.search("sub.txt")["total"] == 1


def test_search_in_the_gaming_pc_only():
    (DATA / "holiday.txt").write_text("x")
    routes_files.index.scan(full=True)
    real = routes_files.gpc.search
    routes_files.gpc.search = lambda *a, **k: ([], 0, 0)
    try:
        everywhere = c.get("/v1/files/search", params={"q": "holiday"}, headers=H).json()
        only_pc = c.get("/v1/files/search", params={"q": "holiday", "root": "gpc:games"}, headers=H).json()
    finally:
        routes_files.gpc.search = real
    assert everywhere["total"] == 1 and only_pc["total"] == 0 and only_pc["results"] == [] and only_pc.keys() == everywhere.keys()


def test_versions():
    fv.BOX, fv.MIN_FREE = new_dir() / "ver", 0
    d = new_dir()
    p = d / "note.txt"
    p.write_text("first")
    assert fv.keep(p)
    vid = fv.search("note.txt")[0]["id"]
    p.write_text("")                                  # emptied by a crash: must be possible to bring back
    fv.restore(vid)
    assert p.read_text() == "first"
    p.write_text("second")
    real, db = gzip.open, fv._db()

    def full(*a, **k):
        raise OSError("disk full")
    fv.gzip.open = full
    try:
        assert not fv.keep(p, db=db)
    finally:
        fv.gzip.open = real
    q = d / "other.txt"
    q.write_text("q")
    assert fv.keep(q, db=db)                          # its commit must not mark note.txt as seen
    assert db.execute("SELECT COUNT(*) FROM seen WHERE path=? AND size=6", (str(p),)).fetchone()[0] == 0
    db.close()
    assert fv.scan([d])["line"] == "1 new copies" and not list(fv.BOX.glob("**/*.tmp"))


def test_locked_upload_keeps_its_type_and_leaves_nothing_plain():
    h = {**H, "x-device-id": "ph", "x-device-kind": "phone"}
    assert c.post("/v1/locked/setup", json={"password": "long enough"}, headers=h).status_code == 200
    left = PRIVATE / "locked-broken"
    left.write_text("plain")
    os.utime(left, (1, 1))
    url = "/v1/locked/upload"
    assert c.post(url, params={"name": "trip.mp4", "part": 0}, content=b"abc", headers=h).json() == {"ok": True, "next": 1}
    assert not left.exists()
    assert c.post(url, params={"name": "trip.mp4", "part": 5}, content=b"abc", headers=h).status_code == 409
    row = c.post(url, params={"name": "trip.mp4", "part": 1, "last": 1}, content=b"def", headers=h).json()
    assert (row["name"], row["ext"], row["kind"], row["size"]) == ("trip.mp4", "mp4", "video", 6)
    assert c.get(f"/v1/locked/file/{row['id']}", headers=h).content == b"abcdef" and not list(PRIVATE.glob("locked-*"))


def test_peer_resume_only_the_same_version():
    class P:
        def __init__(self, data: bytes, mtime: int, stop: int = 10**9) -> None:
            self.data, self.mtime, self.stop = data, mtime, stop

        def files(self, cat):
            return [{"p": "f.bin", "s": len(self.data), "m": self.mtime}]

        def piece(self, cat, rel, off, n):
            if off >= self.stop:
                raise peer_sync.PeerError("link gone")
            return self.data[off:off + 4]
    d = new_dir()
    assert peer_sync.pull_category(P(b"a" * 20, 1000, stop=8), "c", d)["failed"] == 1
    assert peer_sync.pull_category(P(b"b" * 24, 2000), "c", d)["copied"] == 1
    assert (d / "f.bin").read_bytes() == b"b" * 24


def test_mqtt_pings_a_busy_broker_and_retries_soon():
    srv = socket.create_server(("127.0.0.1", 0))
    got = bytearray()

    def broker() -> None:
        s, _ = srv.accept()
        s.recv(200)
        s.sendall(b"\x20\x02\x00\x00")
        s.settimeout(0.01)
        end = time.time() + 1.5
        while time.time() < end:
            s.sendall(mqtt_client.packet(0x30, mqtt_client.enc_str("t") + b"1"))
            try:
                got.extend(s.recv(100))
            except OSError:
                pass
        s.close()
    threading.Thread(target=broker, daemon=True).start()
    m = mqtt_client.Mqtt("127.0.0.1", srv.getsockname()[1], keepalive=1)
    refused(OSError, m._session)
    assert m.latest["t"][0] == "1" and got.count(b"\xc0\x00") >= 2
    srv.close()


def test_pihole_signs_in_again_by_itself():
    class Http:
        good = "s1"

        def call(self, path, body=None, method=None, headers=None):
            if path == "/api/auth":
                return {"session": {"sid": self.good}}
            if (headers or {}).get("sid") != self.good:
                raise urllib.error.HTTPError(path, 401, "expired", None, None)
            return {"ok": True}
    h = Http()
    p = dns_dash.PiHole("http://x", "pw", h)
    assert p._v6("/a") == {"ok": True}
    h.good = "s2"
    assert p._v6("/a") == {"ok": True}


def test_terminal_closes_its_socket_at_the_end():
    async def go() -> None:
        async def handler(r, w):
            w.write(b"bye")
            w.close()
        srv = await asyncio.start_server(handler, "127.0.0.1", 0)
        relay = terminal.Relay(srv.sockets[0].getsockname()[1])
        sid = await relay.open()
        s, eof = relay.get(sid), False
        while not eof:
            eof = (await relay.recv(sid, 2))["eof"]
        assert s.writer.is_closing()
        srv.close()
    asyncio.run(go())


def test_a_disabled_manager_manages_nothing():
    import security
    s = security.Security(new_dir() / "s.json")
    s.enroll_device("one", "One")
    s.enroll_device("two", "Two", role="manager")
    s.set_disabled("two", True)
    assert s.is_manager("one") and not s.is_manager("two")


def test_moving_keeps_a_different_file_of_the_same_size():
    import sync_dest
    src, dst = new_dir() / "a", new_dir() / "b"
    src.mkdir()
    dst.mkdir()
    (src / "n.txt").write_text("mine")
    (dst / "n.txt").write_text("your")
    sync_dest.move_tree(src, dst)
    assert sorted(f.read_text() for f in dst.rglob("*") if f.is_file()) == ["mine", "your"]


def test_activity_log_has_accounts_that_start_with_x():
    import sec_watch
    assert not sec_watch.quiet("DELETE", "/v1/manager/profiles/xavier")
    assert sec_watch.quiet("POST", "/x")


def test_notes_and_downloads_take_odd_text():
    import routes_web_ui
    notes = routes_web_ui.NOTES_DIR
    assert str(TMP) in str(notes)      # never the real notes
    nid = c.post("/v1/notes", json={"body": "# fine"}, headers=H).json()["id"]
    (notes / "other.md").write_bytes(b"caf\xe9 from another editor")
    listed = c.get("/v1/notes", headers=H)
    assert listed.status_code == 200 and {"other", nid} <= {n["id"] for n in listed.json()["notes"]}
    r = c.post("/v1/notes", content=b'{"id":"%s","body":"half \\ud83d"}' % nid.encode(), headers=H | {"content-type": "application/json"})
    assert r.status_code == 400 and c.get(f"/v1/notes/{nid}", headers=H).json()["body"] == "# fine"


def test_half_an_upload_is_not_passed_on():
    import webui_server
    async def go(msgs):
        it = iter(msgs)
        async def receive():
            return next(it)
        return await webui_server.WebUI("pw", "tok", "T")._read(receive)
    part = {"type": "http.request", "body": b"half", "more_body": True}
    assert refused(ValueError, lambda: asyncio.run(go([part, {"type": "http.disconnect"}]))).status == 0
    assert asyncio.run(go([part, {"type": "http.request", "body": b"!"}])) == b"half!"


def test_a_proof_with_odd_letters_is_a_wrong_password():
    import json
    import webui_server
    async def go():
        ui, sent = webui_server.WebUI("pw", "tok", "T"), []
        ui._challenges["c"] = (b"x" * 32, time.time(), "")
        async def receive():
            return {"type": "http.request", "body": json.dumps({"cid": "c", "proof": "\u00e9"}).encode()}
        async def send(m):
            sent.append(m)
        await ui._login({"headers": []}, receive, send)
        return sent[0]["status"], len(ui._fails)
    assert asyncio.run(go()) == (401, 1)


def test_imported_identity_is_private():
    import cli_admin
    target = new_dir() / "tokens.json"
    target.write_text("old")
    target.chmod(0o600)
    cli_admin._FLEET_PATHS = {"t": target}
    cli_admin._take_identity({"t": b"new"})
    assert target.read_text() == "new" and len(list(target.parent.iterdir())) == 2
    assert os.name == "nt" or all(f.stat().st_mode & 0o077 == 0 for f in target.parent.iterdir())
    target.unlink()
    cli_admin._write_identity({"t": b"new"})
    assert os.name == "nt" or target.stat().st_mode & 0o077 == 0


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
        except BaseException as e:  # noqa: BLE001 - show them all
            failed += 1
            print(f"FAIL {t.__name__}: {type(e).__name__} {str(e)[:120]}")
    print(f"{len(tests) - failed}/{len(tests)} server core tests passed", flush=True)
    os._exit(1 if failed else 0)
