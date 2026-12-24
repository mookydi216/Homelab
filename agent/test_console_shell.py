"""Control from the phone, end to end: the real gate, the console's real program and a real SSH client in the phone's place.

Needs sshd and ssh on this machine. Run: python test_console_shell.py [path to retro-sync-client.py]
"""

from __future__ import annotations

import base64
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

if len(sys.argv) > 2 and sys.argv[1] == "--phone":       # ssh's ProxyCommand: what Terminal.kt does
    import importlib.util
    spec = importlib.util.spec_from_file_location("rsc", sys.argv[2])
    rsc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rsc)
    base, token, device, console, pub = sys.argv[3:8]

    class St:
        data = {"token": token, "device_id": device, "device_name": "phone"}

    def kept() -> object:
        k = rsc._Kept(St, base)
        k.who["k"] = "phone"
        return k

    sid = kept().call("POST", "/v1/retro/shell/open", {"device": console, "key": Path(pub).read_text().strip().rsplit(" ", 1)[0]})["sid"]

    def up() -> None:
        line = kept()
        while data := os.read(0, 65536):
            line.call("POST", f"/v1/terminal/{sid}/send", {"d": base64.b64encode(data).decode()})

    def bye(*_: object) -> None:                         # ssh is done with us; the app says goodbye as well
        kept().call("DELETE", f"/v1/terminal/{sid}")
        os._exit(0)

    signal.signal(signal.SIGHUP, bye)
    signal.signal(signal.SIGTERM, bye)
    threading.Thread(target=up, daemon=True).start()
    down = kept()
    while True:
        r = down.call("GET", f"/v1/terminal/{sid}/recv?wait=20")
        os.write(1, base64.b64decode(r["d"]))
        if r["eof"]:
            os._exit(0)

CLIENT = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "retro" / "pushed" / "retro-sync-client.py").resolve()
TMP = Path(tempfile.mkdtemp())
(TMP / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n')
for k, v in {"HOMELAB_AGENT_CONFIG": "config.toml", "HOMELAB_ACCESS": "access.json", "HOMELAB_SECURITY": "security.json",
             "HOMELAB_PROFILES": "profiles.json", "HOMELAB_CLOUD": "cloud", "HOMELAB_RETRO": "retro",
             "HOMELAB_DEVICE_KEYS": "device-keys.json"}.items():
    os.environ[k] = str(TMP / v)

import json  # noqa: E402
import socket  # noqa: E402

import uvicorn  # noqa: E402

import server_app as agent  # noqa: E402
agent.load_routes()
import routes_terminal  # noqa: E402

assert str(TMP) in str(agent.DEVICE_KEYS_PATH), agent.DEVICE_KEYS_PATH    # never the real server's keys


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemExit(f"FAIL: {msg}")
    print(f"  ok  {msg}", flush=True)


with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]
srv = uvicorn.Server(uvicorn.Config(agent.secure_app, "127.0.0.1", PORT, log_level="error", lifespan="off"))
threading.Thread(target=srv.run, daemon=True).start()
BASE = f"http://127.0.0.1:{PORT}"
ptok = agent.device_keys.mint("phone-1", "phone", "Phone")
ctok = agent.device_keys.mint("retro-1", "retro", "R36H")
otok = agent.device_keys.mint("retro-2", "retro", "Other")

con = TMP / "console"
con.mkdir()
(con / "retro-sync-client.py").write_bytes(CLIENT.read_bytes())
STATE = con / "retro-sync-state.json"
STATE.write_text(json.dumps({"device_id": "retro-1", "device_name": "R36H", "token": ctok, "servers": [BASE],
                             "learned_urls": [BASE], "last_learn": time.time(), "phone_control": True}))
subprocess.run(["ssh-keygen", "-q", "-t", "ecdsa", "-N", "", "-f", str(TMP / "key")], check=True)
subprocess.run(["ssh-keygen", "-q", "-t", "ecdsa", "-N", "", "-f", str(TMP / "wrong")], check=True)
env = {**os.environ, "HOME": str(con)}
run = "import importlib.util as u,sys; s=u.spec_from_file_location('c','retro-sync-client.py'); m=u.module_from_spec(s); s.loader.exec_module(m); m._shell_wait()"
console = subprocess.Popen([sys.executable, "-c", run], cwd=con, env=env)


def ssh(cmd: str, key: str = "key", pub: str = "key", tty: bool = True, target: str = "retro-1", data: bytes | None = None) -> tuple[int, bytes]:
    proxy = f"{sys.executable} {Path(__file__).resolve()} --phone {CLIENT} {BASE} {ptok} phone-1 {target} {TMP / (pub + '.pub')}"
    p = subprocess.run(["ssh", *(["-tt"] if tty else ["-T"]), "-F", "none", "-i", str(TMP / key), "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
                        "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={TMP / 'known'}", "-o", f"ProxyCommand={proxy}",
                        "-o", "BatchMode=yes", f"{os.environ.get('USER') or 'd'}@console", cmd], input=data if data is not None else b"",
                       capture_output=True, timeout=90)
    return p.returncode, p.stdout + (p.stderr if p.returncode else b"")


try:
    for _ in range(100):
        if routes_terminal.consoles.user("retro-1"):
            break
        time.sleep(0.1)
    check(routes_terminal.consoles.user("retro-1") != "", "the console waits at the server")
    code, out = ssh("tty; echo hello-$((40+2))")
    check(code == 0 and b"/dev/pts/" in out and b"hello-42" in out, f"a real terminal on the console {out[-200:]!r}")
    big = os.urandom(3 << 20)
    code, out = ssh("cat", tty=False, data=big)
    check(code == 0 and out == big, "3 MB there and back, not one byte wrong")
    t = time.monotonic()
    code, out = ssh("for i in 1 2 3; do echo $i; sleep 0.2; done", tty=False)
    check(out == b"1\n2\n3\n", f"output in order ({time.monotonic() - t:.1f} s)")
    code, out = ssh("echo no", key="wrong")
    check(code != 0 and b"Permission denied" in out, "another key is refused")
    code, out = ssh("echo no", target="retro-2")
    check(code != 0, "a console that is not waiting cannot be opened")

    import importlib.util
    sp = importlib.util.spec_from_file_location("rsc", CLIENT)
    rsc = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(rsc)

    def as_(token: str, dev: str, kind: str = "retro") -> object:
        k = rsc._Kept(type("S", (), {"data": {"token": token, "device_id": dev, "device_name": "x"}}), BASE)
        k.who["k"] = kind
        return k

    def refused(who: object, *a: object) -> int:
        try:
            who.call(*a)
        except rsc.AgentError as e:
            return e.code
        return 0

    sid = routes_terminal.term_relay.open_line("retro-1")
    check(refused(as_(otok, "retro-2"), "GET", f"/v1/retro/shell/{sid}/recv?wait=0") == 410, "another console cannot take over a session")
    check(refused(as_(ptok, "phone-1", "phone"), "GET", "/v1/retro/shell/wait?user=ark&wait=0") == 403, "a phone cannot pose as a console")
    key = (TMP / "key.pub").read_text().strip().rsplit(" ", 1)[0]
    check(refused(as_(ptok, "phone-1", "phone"), "POST", "/v1/retro/shell/open", {"device": "retro-1", "key": key + "\nssh-rsa x"}) == 400,
          "a second key cannot be slipped in")
    line = as_(ctok, "retro-1")
    a = line.call("POST", f"/v1/retro/shell/{sid}/send", {"at": 0, "d": base64.b64encode(b"abc").decode()})
    b = line.call("POST", f"/v1/retro/shell/{sid}/send", {"at": 0, "d": base64.b64encode(b"abcde").decode()})
    check((a["got"], b["got"]) == (3, 5) and bytes(routes_terminal.term_relay.items[sid].buf) == b"abcde", "a repeated request does not double anything")
    routes_terminal.term_relay.items[sid].used -= 601
    check(refused(line, "GET", f"/v1/retro/shell/{sid}/recv?wait=0") == 410 and sid not in routes_terminal.term_relay.items,
          "a phone that vanished frees its place")

    if agent.security.devices() == []:
        agent.security.enroll_device("phone-1", "Phone", "manager")
    ph2 = agent.device_keys.mint("phone-2", "phone", "Guest")
    check(refused(as_(ph2, "phone-2", "phone"), "POST", "/v1/retro/shell/open", {"device": "retro-1", "key": key}) == 403,
          "only a manager's phone may open it")
    check(refused(as_(ctok, "retro-1"), "POST", "/v1/retro/shell/open", {"device": "retro-1", "key": key}) == 403, "a console may not open one")

    t = time.monotonic()
    while list((con / ".local/share/homelab-shell").glob("*.keys")) and time.monotonic() - t < 70:
        time.sleep(0.5)
    check(not list((con / ".local/share/homelab-shell").glob("*.keys")), f"nothing is left on the console ({time.monotonic() - t:.0f} s)")
    d = json.loads(STATE.read_text())
    d["phone_control"] = False
    STATE.write_text(json.dumps(d))
    routes_terminal.consoles.off("retro-1")
    code, out = ssh("echo no")
    check(code != 0, "switched off: no way in")
finally:
    console.terminate()
print("all ok")
os._exit(0)
