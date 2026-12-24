"""The last fixes of the December review: backup lists, the restore drill, the camera's Wi-Fi, the pen vault, the SafeBox copy."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

T = Path(tempfile.mkdtemp(prefix="hl-left-"))
os.environ.setdefault("HOMELAB_FILES_INDEX", "0")
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "pen")]


def test_one_snapshot_is_listed_once():
    import backup
    calls = []
    rows = [{"struct_type": "node", "name": n, "path": p, "type": t, "size": 1, "mtime": ""}
            for n, p, t in (("a", "/a", "dir"), ("x", "/a/x", "file"), ("b", "/b", "dir"), ("y", "/b/y", "file"))]
    r = backup.Restic.__new__(backup.Restic)
    r.plan = {"repo": "/r", "sources": []}
    r.run = lambda *a, **k: calls.append(a) or SimpleNamespace(returncode=0, stdout="\n".join(map(json.dumps, rows)), stderr="")
    assert [e["name"] for e in r.ls("0123abcd")] == ["a", "b"] and [e["name"] for e in r.ls("0123abcd", "/a")] == ["x"]
    assert len(calls) == 1
    r.ls("latest"), r.ls("latest")
    assert len(calls) == 3   # "latest" is asked every time


def test_vault_survives_a_pulled_pen():
    import vault
    for stop in ("before", "after"):
        d = T / f"vault-{stop}"
        v = vault.Vault(d)
        v.create("one")
        ids = [v.add(f"{i}.txt", b"text %d" % i) for i in range(3)]
        real, n = os.replace, [0]

        def cut(a, b, stop=stop, n=n):
            if str(b).endswith("vault.json.new") and stop == "before":
                raise OSError("pulled out")
            if stop == "after" and not str(b).endswith((".new", ".tmp")):
                n[0] += 1
                if n[0] == 2:
                    raise OSError("pulled out")
            real(a, b)
        vault.os.replace = cut
        try:
            v.change_passphrase("one", "two")
            raise AssertionError("was not cut off")
        except OSError:
            pass
        finally:
            vault.os.replace = real
        w = vault.Vault(d)
        w.unlock("one" if stop == "before" else "two")
        assert [w.get(i) for i in ids] == [b"text 0", b"text 1", b"text 2"], stop
        assert not list(d.glob("*.new"))
    w.change_passphrase("two", "three")
    w = vault.Vault(d)
    w.unlock("three")
    assert w.get(ids[1]) == b"text 1"


def test_safebox_copy_says_when_it_failed():
    home, bin_ = T / "home", T / "bin"
    (home / "SafeBox").mkdir(parents=True), (home / ".cache").mkdir(), bin_.mkdir()
    for name, body in {"mountpoint": "exit 0", "ionice": 'shift; shift; shift; shift; exec "$@"', "rsync": "exit $RSYNC_RC",
                       "inotifywait": 'kill $PPID; exit 1'}.items():
        (bin_ / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_ / name).chmod(0o755)
    (bin_ / "ionice").write_text('#!/bin/sh\nwhile [ "$1" != rsync ]; do shift; done\nexec "$@"\n')
    mark = home / ".cache" / "safebox-last-sync"
    for rc, kept in (("11", False), ("24", True), ("0", True)):
        mark.unlink(missing_ok=True)
        subprocess.run(["bash", str(HERE.parent / "tools/safebox-mirror.sh")], timeout=20, capture_output=True,
                       env={"HOME": str(home), "PATH": f"{bin_}:/usr/bin:/bin", "RSYNC_RC": rc})
        assert mark.exists() is kept, rc


def test_drill_and_camera():
    code = f"""
import os, sys, time, pathlib
import server_app
import routes_restore_drill as d
src = pathlib.Path({str(T)!r}) / "broken.json"; src.write_text("not json")
got = pathlib.Path({str(T)!r}) / "got"; got.mkdir(); (got / "broken.json").write_text("not json")
assert d._same_on_disk(got / "broken.json", [{{"path": str(src)}}])
(got / "broken.json").write_text("other"); assert not d._same_on_disk(got / "broken.json", [{{"path": str(src)}}])
import routes_camera as c, routes_net
from fastapi import HTTPException
n = []
def wifi(*a):
    n.append(a)
    if len(n) < 3: raise HTTPException(504, "slow")
    return {{}}
routes_net._wifi = wifi
real = c._back_in; c._back_in = lambda s, tries=10: real(0.05 if s == 60 else s, tries)
c._back_in(0.05); time.sleep(1)
assert len(n) == 3 and c._cam_wifi["until"] == 0.0, n
print("fine")
"""
    env = {**os.environ, "HOME": str(T / "h2"), "HOMELAB_CONFIG": str(T / "config.toml")}
    (T / "h2").mkdir()
    (T / "config.toml").write_text('token = "test-token-0123456789abcdef"\ntunnel = "none"\n')
    r = subprocess.run([sys.executable, "-c", code], cwd=HERE, env=env, capture_output=True, text=True, timeout=120)
    assert "fine" in r.stdout, (r.stdout + r.stderr)[-1500:]


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            t = time.time()
            f()
            print("ok", k, f"{time.time() - t:.1f}s")
