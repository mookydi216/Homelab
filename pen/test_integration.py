"""Integration test: starts a throwaway agent and drives the pen client through
enrol, the three-factor connect, files (with traversal + session checks), the terminal,
copy-resistance and disconnect. Run:  python test_integration.py
"""
import base64
import hashlib
import hmac
import os
import sys
import tempfile
import threading
import time
import subprocess
HERE=os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE); sys.path.insert(0, os.path.join(HERE,"..","agent"))
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from channel import Agent, AgentError
from identity import Identity
import access as A

import socket as _s
_sock=_s.socket(); _sock.bind(("127.0.0.1",0)); PORT=_sock.getsockname()[1]; _sock.close()
d = tempfile.mkdtemp()
cfg = os.path.join(d, "config.toml")
acc = os.path.join(d, "access.json")
share = os.path.join(d, "share"); os.makedirs(share)
TOKEN = "integration-token-xyz"
open(cfg, "w").write(f'''
name = "TestBox"
port = {PORT}
tunnel = "none"
claude = false
auto_apps = false
shell = true
shell_cmd = "/bin/bash"
shell_cwd = "{d}"
token = "{TOKEN}"
[[shares]]
name = "Share"
path = "{share}"
writable = true
''')
# pre-set the home password
A.Access(acc).set_password("homepw")

env = dict(os.environ, HOMELAB_AGENT_CONFIG=cfg, HOMELAB_ACCESS=acc,
           PATH=os.environ["PATH"])
py = sys.executable
proc = subprocess.Popen([py, os.path.join(HERE,"..","agent","agent.py")], env=env,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
base = f"http://127.0.0.1:{PORT}"

def fail(msg):
    print("FAIL:", msg); proc.terminate(); sys.exit(1)

try:
    # wait for the agent
    ag = Agent(base, TOKEN)
    for _ in range(60):
        try:
            ag.call("GET", "/v1/sync?e=&s=0"); break
        except Exception:
            time.sleep(0.5)
    else:
        fail("agent did not start")

    idn = Identity(os.path.join(d, "pen"))
    idn.create("penpass", TOKEN, "", "Travel Pen")

    def pw_proof(ch_info, challenge_b):
        salt = bytes.fromhex(ch_info["pw_salt"])
        key = Scrypt(salt=salt, length=32, n=ch_info["n"], r=ch_info["r"], p=ch_info["p"]).derive(b"homepw")
        return hmac.new(key, b"connect"+challenge_b, hashlib.sha256).hexdigest()

    def challenge():
        c = ag.call("GET", "/v1/access/challenge")
        return c, base64.b64decode(c["challenge"])

    # Only a phone/watch may approve, so the approver is a simulated phone ("k" in the sealed header).
    phone = Agent(base, TOKEN)
    def _phone_seal(method, path, body=b""):
        import json as _j
        header = _j.dumps({"m": method, "p": path, "t": int(time.time() * 1000),
                           "d": "test-phone", "n": "Test phone", "k": "phone"}).encode()
        plain = b"\x00" + header + b"\n" + body
        nonce = os.urandom(12)
        return nonce, bytes([1]) + nonce + phone.channel.aead.encrypt(nonce, plain, b"req")
    phone.channel.seal_request = _phone_seal

    def approve_async(find_kind):
        def worker():
            for _ in range(60):
                ov = phone.call("GET", "/v1/sync?e=&s=0")
                pend = [a for a in ov.get("al", []) if a["id"].startswith("access:")]
                if pend:
                    phone.call("POST", "/v1/access/approve", {"aid": pend[0]["aid"], "ok": True}); return
                time.sleep(0.2)
        t = threading.Thread(target=worker); t.start(); return t

    # ---- enroll (needs pw + sig + approval) ----
    c, chb = challenge()
    sig = base64.b64encode(idn.sign(chb)).decode()
    r = ag.call("POST", "/v1/access/enroll",
                {"cid": c["cid"], "pub": idn.public["pub"], "name": "Travel Pen",
                 "pw": pw_proof(c, chb), "sig": sig})
    aid = r["await"]; t = approve_async("enroll")
    out = ag.call("POST", "/v1/access/await", {"aid": aid}, timeout=30); t.join()
    if out.get("fp") != idn.public["fp"]: fail(f"enroll fp {out}")
    print("  enrol: approved + device stored")

    # ---- wrong home password must be refused ----
    c, chb = challenge()
    sig = base64.b64encode(idn.sign(chb)).decode()
    try:
        ag.call("POST", "/v1/access/connect",
                {"cid": c["cid"], "fp": idn.public["fp"], "pw": "deadbeef", "sig": sig, "level": "files"})
        fail("wrong password accepted")
    except AgentError as e:
        if e.code != 403: fail(f"wrong pw code {e.code}")
    print("  wrong home password: refused (403)")

    # ---- connect (files level) ----
    c, chb = challenge()
    sig = base64.b64encode(idn.sign(chb)).decode()
    r = ag.call("POST", "/v1/access/connect",
                {"cid": c["cid"], "fp": idn.public["fp"], "pw": pw_proof(c, chb), "sig": sig, "level": "files"})
    t = approve_async("files")
    sess = ag.call("POST", "/v1/access/await", {"aid": r["await"]}, timeout=30); t.join()
    SESS = sess["sess"]
    print(f"  connect: session granted (level={sess['level']})")

    # ---- files need a session; without one -> 401 ----
    try:
        ag.call("GET", "/v1/files/list?share=Share&path="); fail("files without session worked")
    except AgentError as e:
        if e.code != 401: fail(f"no-session code {e.code}")
    # with the session:
    ag.call("POST", "/v1/files/put", {"sess": SESS, "share": "Share", "path": "hello.txt",
                                      "data": base64.b64encode(b"from the pen").decode()})
    lst = ag.call("GET", f"/v1/files/list?share=Share&path=&sess={SESS}")
    names = [e["n"] for e in lst["entries"]]
    if "hello.txt" not in names: fail(f"put/list {names}")
    got = ag.call("GET", f"/v1/files/get?share=Share&path=hello.txt&sess={SESS}")
    if got != b"from the pen": fail(f"get {got!r}")
    # path traversal must be blocked
    try:
        ag.call("GET", f"/v1/files/get?share=Share&path=../../etc/hostname&sess={SESS}"); fail("traversal allowed")
    except AgentError as e:
        if e.code not in (403, 404): fail(f"traversal code {e.code}")
    print("  files: put/list/get OK, traversal blocked, session required")

    # ---- shell needs a 'shell' session; a 'files' session is not enough ----
    try:
        ag.call("POST", "/v1/shell/run", {"sess": SESS, "cmd": "echo hi"}); fail("files session ran shell")
    except AgentError as e:
        if e.code != 401: fail(f"shell-level code {e.code}")
    # connect again at shell level
    c, chb = challenge(); sig = base64.b64encode(idn.sign(chb)).decode()
    r = ag.call("POST", "/v1/access/connect",
                {"cid": c["cid"], "fp": idn.public["fp"], "pw": pw_proof(c, chb), "sig": sig, "level": "shell"})
    t = approve_async("shell")
    sh = ag.call("POST", "/v1/access/await", {"aid": r["await"]}, timeout=30); t.join()
    run = ag.call("POST", "/v1/shell/run", {"sess": sh["sess"], "cmd": "echo hello-from-shell"})
    if "hello-from-shell" not in run["out"]: fail(f"shell out {run}")
    print("  terminal: level-gated, runs when granted")

    # ---- a copied pen with no passphrase cannot connect ----
    # simulate: an attacker has the files but not 'penpass'. They cannot unlock -> cannot sign.
    stolen = Identity(os.path.join(d, "pen"))
    try:
        stolen.unlock("guess"); fail("stolen pen unlocked with a guess")
    except Exception:
        pass
    # and an un-enrolled key is refused even with the right password
    other = Identity(os.path.join(d, "pen2")); other.create("x", TOKEN, "", "Rogue")
    c, chb = challenge(); sig = base64.b64encode(other.sign(chb)).decode()
    try:
        ag.call("POST", "/v1/access/connect",
                {"cid": c["cid"], "fp": other.public["fp"], "pw": pw_proof(c, chb), "sig": sig, "level": "view"})
        fail("un-enrolled device connected")
    except AgentError as e:
        if e.code != 403: fail(f"un-enrolled code {e.code}")
    print("  copy resistance: locked blob won't unlock, un-enrolled key refused")

    # ---- disconnect revokes the session ----
    ag.call("POST", "/v1/access/disconnect", {"sess": SESS})
    try:
        ag.call("GET", f"/v1/files/list?share=Share&path=&sess={SESS}"); fail("session lived after disconnect")
    except AgentError as e:
        if e.code != 401: fail(f"disconnect code {e.code}")
    print("  disconnect: session revoked")

    print("\nINTEGRATION OK")
finally:
    proc.terminate()
    try: proc.wait(timeout=5)
    except Exception: proc.kill()
    import shutil; shutil.rmtree(d, ignore_errors=True)
