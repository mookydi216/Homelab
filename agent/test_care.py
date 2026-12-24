"""python test_care.py - server care, container care, dead links (no Docker, no internet)."""
import json, os, sqlite3, subprocess, sys, tempfile, time
from pathlib import Path
import container_care as cc, link_check as lc, server_care as sc


def tmp(): return Path(tempfile.mkdtemp(prefix="care-"))


def test_safe_mode_after_three_failed_starts():
    sc.TRIES = tmp() / "t.json"
    assert [sc.starting() for _ in range(4)] == [False, False, False, True] and "failed" in sc.WHY
    assert sc.routes(("routes_status", "routes_manga")) == ("routes_status",)
    sc.survived(); sc.SAFE = False; assert not sc.starting() and sc.routes(("routes_manga",)) == ("routes_manga",)
    sc.ask_safe(True); assert sc.starting(); sc.ask_safe(False); sc.SAFE = False; assert not sc.starting()
    try:
        with sc.step("routes_x"): raise RuntimeError
    except RuntimeError: pass
    assert json.loads(sc.TRIES.read_text())["step"] == "routes_x"


def test_database_check():
    d = tmp(); p = d / "a.db"; c = sqlite3.connect(p); c.execute("create table t(x)"); c.executemany("insert into t values(?)", [("y" * 500,)] * 400); c.commit(); c.close()
    assert sc.check_db(p) == "" and sc.check_db(p, True) == ""
    b = bytearray(p.read_bytes()); b[4096 * 3:4096 * 6] = b"\x5a" * 4096 * 3; p.write_bytes(b); assert sc.check_db(p)


def test_old_copies_keep_the_newest():
    d = tmp()
    for n in ("a.py.before-x", "a.py.before-y", "b.py.before-z", "a.py"): (d / n).write_text("1"); time.sleep(.02)
    assert [p.name for p in sc.old_copies(d, time.time() + 40 * 86400)] == ["a.py.before-x"] and sc.old_copies(d) == []


def test_keys_in_code():
    f = sc.find_keys
    assert f("a.py", 'x = "ghp_' + "a1" * 20 + '"') and f("a.py", 'password = "hT7fk2Lq99"') and f("a/b.keystore", "") and f("x-token.txt", "")
    assert f("k.txt", "-----BEGIN OPENSSH PRIVATE KEY-----")
    for ok in ('password = os.environ["PASSWORD1"]', 'label = "Password"', 'password = "changeme123"', 'api_key = "${API_KEY_1}"', 'token = "hT7fk2Lq99"  # keys-ok', 'kind="password", "value12"'): assert not f("a.py", ok), ok
    assert "hT7fk" not in str(f("a.py", 'password = "hT7fk2Lq99"'))


def test_git_hook():
    d = tmp(); g = lambda *a: subprocess.run(["git", "-C", str(d), *a], capture_output=True, check=True)  # noqa: E731
    g("init", "-q"); (d / "a.py").write_text('old = 1\n'); g("add", "."); assert sc.hook(str(d)) == 0
    (d / "a.py").write_text('old = 1\nsecret = "hT7fk2Lq99"\n'); g("add", "."); assert sc.hook(str(d)) == 1


def test_lock_file():
    d = tmp(); c = {"name": "x", "service": "x", "dir": str(d)}; o = {**c, "service": "y"}
    cc.write_lock(c, "r@sha256:1"); cc.write_lock(o, "r@sha256:2"); assert cc.locked(c) == "r@sha256:1" and cc.locked(o) == "r@sha256:2"
    cc.write_lock(c, ""); assert cc.locked(c) == "" and cc.locked(o); cc.write_lock(o, ""); assert not cc.lock_file(c).exists()
    cc.lock_file(c).write_text("services: {}\n")
    try: cc.write_lock(c, "r@sha256:1"); raise SystemExit("own file was changed")
    except ValueError: pass


def test_release_notes():
    rel = [{"tag_name": f"v{n}", "name": "", "published_at": "2026-01-02T", "body": "## New\n**Fix** [a](http://x) <img src=x>"} for n in ("1.3", "1.2", "1.1")]
    r = cc.notes("a/b", "1.1-ls5", "1.3", lambda u: rel); assert [x["title"] for x in r] == ["v1.3", "v1.2"] and r[0]["text"].split() == ["New", "Fix", "a"]
    h = cc.count_holes({"matches": [{"vulnerability": {"id": "C1", "severity": "Critical", "fix": {"versions": ["2"]}}, "artifact": {"name": "a", "version": "1"}}] * 2 + [{"vulnerability": {"id": "L", "severity": "Low"}, "artifact": {"name": "a"}}]})
    assert (h["critical"], h["high"], h["fixable"]) == (1, 0, 1)


def test_dead_links():
    d = tmp(); (d / "_owner").mkdir(); (d / "_owner/a1.json").write_text(json.dumps({"id": "a1", "url": "https://me.org/p", "title": "T"}))
    (d / "_owner/a1.html").write_text('<a href="/x">x</a><a class=q href=\'https://gone.org/#a\'>y</a><a href="mailto:a@b">z</a><a href="https://me.org/p#top">t</a>')
    look = lambda u: "gone (404)" if "gone" in u else ""  # noqa: E731
    r = lc.check(d, {}, 1000.0, look); assert r["checked"] == 3 and list(r["bad"]) == ["https://gone.org/"] and r["rows"] == []     # only once so far
    assert lc.check(d, r["bad"], 1000.0 + 86400, look)["rows"][0]["kind"] == "Link in: T" and lc.check(d, r["bad"], 90000.0, lambda u: "")["bad"] == {}

    (d / "_owner/a1.html").write_text('<a href="http://[oops">x</a><a href="https://gone.org/">y</a>'); (d / "_owner/a2.json").write_text("[]"); (d / "_owner/a2.html").write_text("")
    assert lc.check(d, {}, 1000.0, look)["checked"] == 2 and lc.probe("http://[oops") == ""       # mistyped addresses are skipped


def test_update_that_hangs_goes_back():
    c, ups, was = {"name": "web", "image": "i", "dir": str(tmp()), "service": "web"}, [], (cc._get, cc._image, cc._docker, cc._up)
    cc._get, cc._image = lambda n: c, lambda ref: {"id": "sha256:1", "digest": "r@sha256:old", "version": "1", "made": "", "source": ""}
    cc._docker = lambda *a, **k: "" if a[0] == "ps" else "[]"
    def up(_c):
        ups.append(cc.locked(c))
        if len(ups) == 1: raise subprocess.TimeoutExpired("docker", 600)
    cc._up = up
    try: cc._switch("web", "r@sha256:new", "ok"); raise SystemExit("no error")
    except ValueError as e: assert "old version is running again" in str(e)
    finally: cc._get, cc._image, cc._docker, cc._up = was
    assert ups == ["r@sha256:new", "r@sha256:old"]


if __name__ == "__main__":
    for n, t in list(globals().items()):
        if n.startswith("test_"): t(); print("ok", n)
