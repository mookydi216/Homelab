"""Fast, offline tests for the pen's crypto, vault and identity, plus the client/agent
channel round-trip. Run:  python test_pen.py   (needs the `cryptography` package).

The live three-factor + files + terminal flow is covered by test_integration.py, which
starts a throwaway agent.
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "agent"))

import channel as cli            # noqa: E402
import secure                    # noqa: E402  (the agent side)
from identity import Identity, BadPassphrase, verify  # noqa: E402
from vault import Vault, VaultLocked  # noqa: E402


def test_channel_roundtrip():
    import json
    srv, cl = secure.Channel("tok"), cli.Channel("tok")
    assert srv.fingerprint == cl.fingerprint
    nonce, env = cl.seal_request("POST", "/v1/x", json.dumps({"a": 1}).encode())
    n2, head, body = srv.open_request(env)
    assert head["m"] == "POST" and head["p"] == "/v1/x" and json.loads(body) == {"a": 1}
    reply = srv.seal_response(n2, 200, "application/json", b'{"ok":1}')
    s, ct, data = cl.open_response(nonce, reply)
    assert s == 200 and data == b'{"ok":1}'
    # gzip path
    big = b"z" * 4000
    nonce, env = cl.seal_request("GET", "/v1/big", big)
    _, _, body = srv.open_request(env)
    assert body == big
    # a different token must not open it
    try:
        secure.Channel("other").open_request(env)
        raise AssertionError("wrong token opened")
    except Exception:
        pass


def test_vault():
    d = tempfile.mkdtemp()
    v = Vault(os.path.join(d, "vault"))
    v.create("pass one")
    fid = v.add("notes.txt", b"secret")
    v.add("../escape/x", b"y")  # name sanitised
    assert {e["name"] for e in v.list()} == {"notes.txt", "x"}
    assert v.get(fid) == b"secret"
    out = v.extract(fid, d)
    assert open(out, "rb").read() == b"secret"
    v.lock()
    v2 = Vault(os.path.join(d, "vault"))
    try:
        v2.unlock("wrong"); raise AssertionError("wrong pass accepted")
    except VaultLocked:
        pass
    v2.unlock("pass one")
    v2.change_passphrase("pass one", "pass two")
    v3 = Vault(os.path.join(d, "vault"))
    try:
        v3.unlock("pass one"); raise AssertionError("old pass still works")
    except VaultLocked:
        pass
    v3.unlock("pass two")
    assert v3.get(fid) == b"secret"
    raw = open(os.path.join(d, "vault", fid), "rb").read()
    assert b"secret" not in raw  # ciphertext is opaque


def test_identity():
    d = tempfile.mkdtemp()
    idn = Identity(d)
    idn.create("pen pass", "token", "https://u", "Pen")
    fp = idn.public["fp"]
    chal = os.urandom(32)
    assert verify(idn.pub_raw, chal, idn.sign(chal))
    idn.lock()
    i2 = Identity(d)
    try:
        i2.unlock("nope"); raise AssertionError("wrong passphrase accepted")
    except BadPassphrase:
        pass
    i2.unlock("pen pass")
    assert i2.token == "token" and i2.public["fp"] == fp
    assert b"token" not in open(os.path.join(d, "device.bin"), "rb").read()


def test_deploy_never_touches_files_that_were_there():
    from pathlib import Path
    from core import PenCore
    c = PenCore(Path(tempfile.mkdtemp()))
    c.vault.create("p")
    c.vault.add("notes.txt", b"mine")
    pc = Path(tempfile.mkdtemp())
    (pc / "notes.txt").write_bytes(b"theirs")
    try:
        c.deploy_profile(str(pc)); raise AssertionError("overwrote a file")
    except ValueError:
        pass
    assert c.wipe_profile() == 0 and (pc / "notes.txt").read_bytes() == b"theirs"
    assert c.deploy_profile(str(pc / "new"))["count"] == c.deploy_profile(str(pc / "new"))["count"] == 1
    assert c.wipe_profile() == 1 and not list((pc / "new").iterdir())


def test_page_needs_the_key_and_ctrl_c_ends_it():
    import re
    import signal
    import subprocess
    import urllib.error
    import urllib.request
    env = {**os.environ, "PEN_HOME": tempfile.mkdtemp(), "PATH": "/nonexistent", "BROWSER": "true"}
    p = subprocess.Popen([sys.executable, os.path.join(HERE, "webui.py")], env=env, stdout=subprocess.PIPE, text=True)
    try:
        url = next(m.group(0) for line in p.stdout if (m := re.search(r"http://127\S+", line)))
        assert b"Homelab Pen" in urllib.request.urlopen(url, timeout=10).read()
        try:
            urllib.request.urlopen(url.split("?")[0], timeout=10); raise AssertionError("gave the key away")
        except urllib.error.HTTPError as e:
            assert e.code == 403
        p.send_signal(signal.SIGINT)
        assert "wiped" in p.communicate(timeout=10)[0]
    finally:
        p.kill()


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok:", fn.__name__)
    print(f"\n{len(fns)} tests passed")
