"""Smoke test for the manager/lockdown wiring in agent.py. Uses temp config/state (never the live
files). Run with the agent's venv python:  python test_agent_manager.py"""
from __future__ import annotations

import hashlib
import hmac
import os
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
(TMP / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n')
os.environ["HOMELAB_AGENT_CONFIG"] = str(TMP / "config.toml")
os.environ["HOMELAB_ACCESS"] = str(TMP / "access.json")
os.environ["HOMELAB_SECURITY"] = str(TMP / "security.json")
os.environ["HOMELAB_PROFILES"] = str(TMP / "profiles.json")
os.environ["HOMELAB_CLOUD"] = str(TMP / "cloud")

import server_app as agent  # noqa: E402 - the app and its shared state (the routes are in routes_*.py)

agent.load_routes()
import routes_app_updates  # noqa: E402
import routes_terminal  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(agent.app)
H = {"authorization": "Bearer testtoken"}


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemExit(f"FAIL: {msg}")
    print(f"  ok  {msg}")


# enforcement off by default
check(agent.SECURITY_ENFORCE is False, "enforcement defaults OFF")

# health works normally
check(c.get("/v1/health", headers=H).status_code == 200, "GET /v1/health 200 with token")
check(c.get("/v1/health").status_code == 401, "GET /v1/health 401 without token")

# manager state before any device: caller is treated as bootstrap manager
st = c.get("/v1/manager/state", headers=H).json()
check(st["is_manager"] is True, "bootstrap caller is manager before any device")

# enrol first device -> manager, second -> user
r = c.post("/v1/manager/enroll", headers=H, json={"device_id": "dev-A", "name": "Phone"}).json()
check(r["role"] == "manager" and r["token"], "first enrolled device is manager, gets a token")
# once a manager exists, enrolling another device needs the manager's X-Device-Id
check(c.post("/v1/manager/enroll", headers=H, json={"device_id": "dev-X"}).status_code == 403,
      "enrolling without the manager device -> 403")
MGR = {**H, "x-device-id": "dev-A"}
r2 = c.post("/v1/manager/enroll", headers=MGR, json={"device_id": "dev-B", "name": "Watch"}).json()
check(r2["role"] == "user", "second enrolled device (via manager) is a user")

# once devices exist, manager actions need a manager X-Device-Id
check(c.post("/v1/manager/lockdown/enter", headers=H).status_code == 403,
      "manager action without manager device -> 403")
check(c.post("/v1/manager/lockdown/enter", headers={**H, "x-device-id": "dev-B"}).status_code == 403,
      "manager action from a user device -> 403")
check(c.post("/v1/manager/lockdown/enter", headers={**H, "x-device-id": "dev-A"}).status_code == 200,
      "manager device can enter lockdown")
check(agent.security.locked is True, "security is now locked")

# with enforcement OFF, normal endpoints still work during lockdown (no lock-out risk)
check(c.get("/v1/health", headers=H).status_code == 200, "enforce OFF: health still 200 during lockdown")

# lift requires the master code
agent.security.set_master("123456789012")
check(c.post("/v1/manager/lockdown/lift", headers={**H, "x-device-id": "dev-A"},
             json={"code": "000000000000"}).status_code == 403, "wrong master code -> 403")
check(agent.security.locked is True, "still locked after wrong code")
check(c.post("/v1/manager/lockdown/lift", headers={**H, "x-device-id": "dev-A"},
             json={"code": "123456789012"}).status_code == 200, "right master code lifts")
check(agent.security.locked is False, "unlocked after correct code")

# flip enforcement ON and re-lock: non-manager is blocked at the gate
agent.SECURITY_ENFORCE = True
agent.security.enter_lockdown("test")
check(c.get("/v1/health", headers={**H, "x-device-id": "dev-B"}).status_code == 423,
      "enforce ON + lockdown: user device blocked (423)")
check(c.get("/v1/health", headers={**H, "x-device-id": "dev-A"}).status_code == 200,
      "enforce ON + lockdown: manager device passes")
agent.SECURITY_ENFORCE = False
agent.security.server_lift()

# ---- profiles (Pillar 2) ----
check(c.get("/v1/manager/profiles", headers=MGR).json()["profiles"] == [], "no profiles initially")
check(c.post("/v1/manager/profiles", headers=MGR,
             json={"name": "alice", "password": "pw", "perms": ["view", "cloud"], "quota": 1000}
             ).status_code == 200, "manager creates a profile")
plist = c.get("/v1/manager/profiles", headers=MGR).json()["profiles"]
check(len(plist) == 1 and plist[0]["name"] == "alice" and "cloud" in plist[0]["perms"], "profile listed with perms")
check(c.post("/v1/manager/profiles", headers=MGR, json={"name": "alice", "password": "x"}).status_code == 400,
      "duplicate profile -> 400")
check(c.post("/v1/manager/profiles/alice/perms", headers=MGR, json={"perms": ["bogus"]}).status_code == 400,
      "unknown permission -> 400")
check(c.post("/v1/manager/profiles/ghost/perms", headers=MGR, json={"perms": ["view"]}).status_code == 404,
      "perms on missing profile -> 404")
check(c.post("/v1/manager/profiles", headers=H, json={"name": "x", "password": "p"}).status_code == 403,
      "non-manager cannot create a profile")
check(agent.profiles.verify("alice", "pw") and not agent.profiles.verify("alice", "nope"),
      "profile password verifies (and plaintext isn't stored)")

# ---- profile login (challenge-response, no cookie) + cloud (Pillar 3) ----
def profile_session(name: str, password: str) -> str:
    ch = c.post("/v1/profile/challenge", headers=H, json={"name": name}).json()
    key = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(ch["salt"]), ch["iterations"], dklen=32)
    proof = hmac.new(key, b"login" + bytes.fromhex(ch["challenge"]), hashlib.sha256).hexdigest()
    r = c.post("/v1/profile/login", headers=H, json={"cid": ch["cid"], "name": name, "proof": proof})
    return r.json().get("session", "")

# wrong password yields no session
bad = profile_session("alice", "WRONG")
check(bad == "", "wrong profile password -> no session")
sess = profile_session("alice", "pw")
check(bool(sess), "profile login via challenge-response (password never sent)")
PH = {**H, "x-profile-session": sess}

check(c.get("/v1/cloud/list", headers=PH).status_code == 200, "cloud list with profile session")
check(c.get("/v1/cloud/list", headers=H).status_code == 401, "cloud without a profile session -> 401")
check(c.post("/v1/cloud/write?path=notes/a.txt", headers=PH, content=b"hello").status_code == 200, "cloud write")
check(c.get("/v1/cloud/read?path=notes/a.txt", headers=PH).content == b"hello", "cloud read back")
tok = c.request("DELETE", "/v1/cloud?path=notes/a.txt", headers=PH).json()["token"]
check(any(t["token"] == tok for t in c.get("/v1/cloud/trash", headers=PH).json()["trash"]), "delete keeps a copy in trash")
check(c.post("/v1/cloud/restore", headers=PH, json={"token": tok}).status_code == 200, "restore from trash")
check(c.get("/v1/cloud/read?path=notes/a.txt", headers=PH).content == b"hello", "restored file is back")

# quota: alice has quota 1000
check(c.post("/v1/cloud/write?path=big", headers=PH, content=b"x" * 2000).status_code == 413, "over-quota write -> 413")

# a profile without the cloud permission is refused
c.post("/v1/manager/profiles", headers=MGR, json={"name": "guest", "password": "pw", "perms": ["view"]})
gsess = profile_session("guest", "pw")
check(c.get("/v1/cloud/list", headers={**H, "x-profile-session": gsess}).status_code == 403,
      "profile without 'cloud' permission -> 403")

# ---- modules + app update (Pillar 8) ----
check(c.post("/v1/manager/modules", headers=MGR,
             json={"id": "w1", "name": "Weather", "kind": "weather", "config": {"url": "x"},
                   "profiles": ["alice"]}).status_code == 200, "manager adds a module")
check(len(c.get("/v1/manager/modules", headers=MGR).json()["modules"]) == 1, "manager lists all modules")
asess = profile_session("alice", "pw")
amods = c.get("/v1/modules", headers={**H, "x-profile-session": asess}).json()["modules"]
check(any(m["id"] == "w1" for m in amods), "shared module visible to alice")
gmods = c.get("/v1/modules", headers={**H, "x-profile-session": gsess}).json()["modules"]
check(all(m["id"] != "w1" for m in gmods), "module not visible to an unshared profile")
check(c.post("/v1/manager/modules", headers=H, json={"id": "x", "name": "y"}).status_code == 403,
      "non-manager cannot add a module")
check(c.get("/v1/app/latest", headers=H).json()["has_apk"] is False, "app/latest: no apk configured")

# ---- module tiles: the agent fetches the module's own URLs; clients never see them ----
import http.server
import json
import threading
_hits = []
class _Fake(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, ctype, body):
        self.send_response(200); self.send_header("Content-Type", ctype); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        if self.path.startswith("/snap"):
            return self._send("image/png", b"\x89PNG fake")
        self._send("application/json", json.dumps({"main": {"temp": 19.5}, "state": "armed"}).encode())
    def do_POST(self):
        _hits.append(self.path); self._send("application/json", b'{"ok":1}')
_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Fake)
threading.Thread(target=_srv.serve_forever, daemon=True).start()
_u = f"http://127.0.0.1:{_srv.server_address[1]}"
c.post("/v1/manager/modules", headers=MGR, json={"id": "gw", "name": "Garden", "kind": "weather",
       "config": {"url": _u + "/w?key=SECRET", "fields": [{"key": "main.temp", "label": "Temp", "unit": "C"}],
                  "actions": [{"name": "Reset", "url": _u + "/reset"}]}})
c.post("/v1/manager/modules", headers=MGR, json={"id": "cam", "name": "Door", "kind": "camera",
       "config": {"snapshot_url": _u + "/snap"}})
vis = c.get("/v1/modules", headers=H).json()["modules"]
check("SECRET" not in json.dumps(vis), "module listing: a non-manager device never gets module URLs")
t = c.get("/v1/modules/gw", headers=H).json()
check(t.get("values") == [{"label": "Temp", "value": 19.5, "unit": "C"}] and "SECRET" not in json.dumps(t),
      f"module tile: reading fetched by the agent, no URL leaked ({t})")
check(c.get("/v1/modules/cam/snapshot", headers=H).content == b"\x89PNG fake", "camera snapshot proxied")
check(c.post("/v1/modules/gw/action/0", headers=H).status_code == 200 and _hits == ["/reset"], "module button pressed")
check(c.post("/v1/modules/gw/action/5", headers=H).status_code == 404, "unknown module button -> 404")
c.post("/v1/manager/modules/gw/profiles", headers=MGR, json={"profiles": ["alice"]})
check(c.get("/v1/modules/gw", headers={**H, "x-profile-session": gsess}).status_code == 404,
      "module tile hidden from a profile it isn't shared with")
_srv.shutdown()

# ---- media (Pillar 4) ----
c.post("/v1/manager/profiles/alice/perms", headers=MGR, json={"perms": ["view", "cloud", "media"]})
r = c.get("/v1/media/info?path=notes/a.txt", headers={**H, "x-profile-session": asess})
check(r.status_code in (503, 415), "media/info reachable with the media permission (415 not a picture / 503 no Pillow)")
check(c.get("/v1/media/info?path=x", headers={**H, "x-profile-session": gsess}).status_code == 403,
      "media without the 'media' permission -> 403")
try:
    import numpy as _np  # noqa: F401
    from PIL import Image as _Im
    _pics = TMP / "cloud" / "alice" / "pics"
    _pics.mkdir(parents=True, exist_ok=True)
    for _i in range(3):
        _Im.new("RGB", (64, 48), (40 * _i, 90, 160)).save(_pics / f"p{_i}.png")
    AS = {**H, "x-profile-session": asess}
    c.post("/v1/manager/profiles/alice/quota", headers=MGR, json={"quota": 0})     # unlimited for this part
    r = c.post("/v1/media/convert", headers=AS, json={"paths": ["pics/p0.png", "pics/p1.png"], "format": "jpeg"})
    check(r.status_code == 200 and [d["dst"] for d in r.json()["done"]] == ["pics/p0.jpg", "pics/p1.jpg"],
          f"batch convert writes new JPEGs beside the originals ({r.text[:120]})")
    r = c.post("/v1/media/convert", headers=AS, json={"paths": ["pics/p0.png"], "format": "jpeg"})
    check(r.json()["done"][0]["dst"] == "pics/p0_1.jpg", "convert never overwrites an existing file")
    r = c.post("/v1/media/stack", headers=AS, json={"paths": ["pics/p0.png", "pics/p1.png", "pics/p2.png"],
                                                   "mode": "mean", "format": "png"})
    check(r.status_code == 200 and r.json()["dst"] == "pics/p0_stack_mean.png" and r.json()["frames"] == 3,
          f"stack 3 photos -> one new picture ({r.text[:120]})")
    check((_pics / "p0_stack_mean.png").exists() and (_pics / "p0.png").exists(), "stack: originals kept")
    check(c.post("/v1/media/stack", headers=AS, json={"paths": ["pics/p0.png"]}).status_code == 400,
          "stack needs at least two photos")
    check(c.post("/v1/media/stack", headers={**H, "x-profile-session": gsess},
                 json={"paths": ["a", "b"]}).status_code == 403, "stack without the media permission -> 403")
    # ---- the full editor: crop / size / colour, preview, never overwriting an earlier copy
    ops = {"crop": {"x": 0, "y": 0, "w": 0.5, "h": 1}, "width": 16, "filter": "sepia", "format": "jpeg"}
    r1 = c.post("/v1/media/edit", headers=AS, json={"path": "pics/p0.png", "ops": ops}).json()
    r2 = c.post("/v1/media/edit", headers=AS, json={"path": "pics/p0.png", "ops": ops}).json()
    check(r1.get("dst") == "pics/p0_edited.jpg" and r2.get("dst") == "pics/p0_edited_1.jpg" and r1["width"] == 16,
          f"edit: crop + resize + filter, a second edit gets a new name ({r1}, {r2})")
    check(c.post("/v1/media/edit", headers=AS, json={"path": "pics/p0.png", "ops": {"crop": {"x": 2}}}).status_code == 400,
          "edit: a bad crop -> 400")
    r = c.post("/v1/media/preview", headers=AS, json={"path": "pics/p1.png", "ops": {"hue": 90}, "size": 128})
    check(r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content[:2] == b"\xff\xd8",
          "preview: a JPEG of the edit, nothing saved")
    r = c.post("/v1/media/convert", headers=AS, json={"paths": ["pics/p2.png"], "ops": {"scale": 50, "quality": 70}})
    check(r.status_code == 200 and r.json()["done"][0]["dst"] == "pics/p2_edited.png",
          f"batch: resize without a format keeps the type ({r.text[:120]})")
except ImportError:
    print("  (numpy/Pillow absent - skipping convert/stack API checks)")

# ---- manager views all clouds ----
mc = c.get("/v1/manager/cloud/list?profile=alice&path=notes", headers=MGR).json()
check(any(e["name"] == "a.txt" for e in mc.get("entries", [])), "manager can view another profile's cloud")
check(c.get("/v1/manager/cloud/list?profile=ghost", headers=MGR).status_code == 404, "manager cloud: missing profile -> 404")
check(c.get("/v1/manager/cloud/list?profile=alice", headers=H).status_code == 403, "non-manager cannot view others' clouds")

# ---- accounts from the phone: delete (optionally with the files) ----
check(set(c.get("/v1/manager/profiles", headers=MGR).json()["presets"]) >= {"cloud", "family", "viewer"},
      "profile list carries the presets and what each permission does")
check(c.post("/v1/manager/profiles", headers=MGR, json={"name": "a/b", "password": "pw"}).status_code == 400,
      "an account name that isn't a safe folder name -> 400")
c.post("/v1/manager/profiles", headers=MGR, json={"name": "temp", "password": "pw", "perms": ["cloud"]})
tsess = profile_session("temp", "pw")
c.post("/v1/cloud/write?path=x.txt", headers={**H, "x-profile-session": tsess}, content=b"x")
check(c.request("DELETE", "/v1/manager/profiles/temp?files=1", headers=MGR).status_code == 200
      and not (TMP / "cloud" / "temp").exists(), "delete an account with its files")
check(c.get("/v1/cloud/list", headers={**H, "x-profile-session": tsess}).status_code == 401,
      "a deleted account's phone session stops working at once")
check(c.request("DELETE", "/v1/manager/profiles/temp", headers=MGR).status_code == 404, "delete a missing account -> 404")

# ---- SSH terminal relay + restart button ----
routes_terminal.term_relay.port = 1  # nothing listens there
check(c.post("/v1/terminal/open", headers={**H, "x-device-id": "dev-B"}).status_code == 403,
      "terminal: a non-manager device -> 403")
check(c.post("/v1/terminal/open", headers={**MGR, "x-device-kind": "desktop"}).status_code == 403,
      "terminal: the desktop app -> 403")
r = c.post("/v1/terminal/open", headers=MGR)
check(r.status_code == 409 and "SSH server" in r.json()["detail"], "terminal: no sshd -> a clear 409")
check(c.get("/v1/terminal/nope/recv?wait=0", headers=MGR).status_code == 409, "terminal: unknown session -> 409")
import service  # noqa: E402
_restarts = []
service.restart_soon = lambda here: _restarts.append(here)
check(c.post("/v1/agent/restart", headers=H).json().get("ok") is True, "restart agent answers before restarting")

# ---- app updates sent from a phone ----
check(c.post("/v1/manager/apps/upload?uid=" + "a" * 16 + "&offset=0&total=4", headers={**H, "x-device-id": "dev-B"},
             content=b"junk").status_code == 403, "app upload: a non-manager device -> 403")
check(c.post("/v1/manager/apps/upload?uid=" + "a" * 16 + "&offset=0&total=4", headers=MGR,
             content=b"junk").json().get("have") == 4, "app upload: a manager phone sends a piece")
r = c.post("/v1/manager/apps/publish", headers=MGR, json={"uid": "a" * 16, "sha256": hashlib.sha256(b"junk").hexdigest()})
check(r.status_code == 400 and "Android" in r.json()["detail"], "app publish: something that isn't an APK -> 400")
check("upd" in c.get("/v1/sync", headers=H).json(), "sync tells devices which app versions the server offers")

# ---- who may approve sign-ins (pen / web / desktop app) ----
check(agent.may_approve("dev-A", "phone") and agent.may_approve("dev-A", ""), "manager phone (or older app) may approve")
check(not agent.may_approve("dev-B", "watch"), "a non-manager watch may not approve once managers exist")
check(not agent.may_approve("dev-A", "desktop") and not agent.may_approve("dev-A", "web"),
      "the desktop app / web UI never approve, even claiming a manager's id")
_saved = agent.security.state["devices"]
agent.security.state["devices"] = {}
check(agent.may_approve("any", "watch") and not agent.may_approve("any", "") and not agent.may_approve("any", "desktop"),
      "no managers yet: only a phone/watch may approve")
agent.security.state["devices"] = _saved
check(c.post("/v1/access/approve", headers={**MGR, "x-device-kind": "desktop"}, json={"aid": "desk:x", "ok": True}).status_code == 403,
      "approve from the desktop app -> 403")
check(c.post("/v1/access/approve", headers={**MGR, "x-device-kind": "phone"}, json={"aid": "desk:x", "ok": True}).status_code == 409,
      "approve from the manager phone reaches the desktop queue (nothing waiting -> 409)")
check(c.post("/v1/manager/enroll", headers={**MGR, "x-device-kind": "web"}, json={"device_id": "z"}).status_code == 403,
      "web UI can't change managers")
check(c.post("/v1/manager/devices/dev-B/manager", headers={**MGR, "x-device-kind": "desktop"}, json={"on": True}).status_code == 403,
      "desktop app can't promote a manager")
check(c.get("/v1/manager/ssh", headers={**MGR, "x-device-kind": "desktop"}).status_code != 403,
      "desktop app keeps its SSH-key setup")

# ---- N3: new web UI / pen passwords from a manager phone ----
import webui_server  # noqa: E402

check(c.get("/v1/manager/passwords", headers={**H, "x-device-id": "dev-B"}).status_code == 403,
      "passwords: a non-manager device -> 403")
check(c.post("/v1/manager/passwords/web", headers={**MGR, "x-device-kind": "web"}, json={"password": "x" * 9}).status_code == 403,
      "passwords: the web UI can't change passwords")
check(c.post("/v1/manager/passwords/web", headers=MGR, json={"password": "short"}).status_code == 400,
      "passwords: a too-short web password -> 400")
check(c.post("/v1/manager/passwords/web", headers=MGR, json={"password": "webpass-one"}).json()["web"] is True,
      "passwords: manager sets a web UI password -> web UI on")
_d = __import__("json").loads(agent.WEB_KEY_PATH.read_text())
check("webpass-one" not in agent.WEB_KEY_PATH.read_text() and set(_d) == {"salt", "key", "user"},
      "passwords: only a salted key is stored")
agent.web_ui._sessions["old-browser"] = {"exp": 9e18, "acct": "", "ps": ""}
c.post("/v1/manager/passwords/web", headers=MGR, json={"password": "webpass-two"})
check("old-browser" not in agent.web_ui._sessions, "passwords: a new web password signs old browsers out")
_want = webui_server.derive_key("webpass-two", bytes.fromhex(__import__("json").loads(agent.WEB_KEY_PATH.read_text())["salt"]))
check(agent.web_ui._key == _want, "passwords: the running web UI checks the NEW password at once")
check(c.post("/v1/manager/passwords/pen", headers=MGR, json={"password": "pen-pass-1"}).json()["pen"] is True,
      "passwords: manager sets the pen home password")
check(any(e["k"] == "password" for e in agent.security.log_tail(20)), "passwords: every change is in the security log")
check(c.post("/v1/manager/passwords/web", headers=MGR, json={"password": ""}).json()["web"] is False,
      "passwords: a blank web password turns the web UI off")
check(c.get("/v1/manager/passwords", headers=MGR).json() == {"web": False, "web_user": "admin", "pen": True, "master": True},
      "passwords: state shows what is set, never a password")

# ---- N1: a server update sent from a manager phone ----
import time as _time  # noqa: E402
import zipfile as _zipfile  # noqa: E402

import server_update as _su  # noqa: E402

routes_app_updates.UPDATE_DIR = TMP / "installed"
routes_app_updates.UPDATE_DIR.mkdir()


def _release_zip(version: str) -> bytes:
    import io

    files = {"agent/agent.py": b"print(1)\n", "agent/version.py": f'__version__ = "{version}"\n'.encode()}
    buf = io.BytesIO()
    with _zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(f"homelab-{version}/{name}", data)
        z.writestr(f"homelab-{version}/SHA256SUMS",
                   "".join(f"{hashlib.sha256(d).hexdigest()}  {n}\n" for n, d in files.items()))
    return buf.getvalue()


def _send(data: bytes, uid: str):  # noqa: ANN202
    c.post(f"/v1/manager/apps/upload?uid={uid}&offset=0&total={len(data)}", headers=MGR, content=data)
    return c.post("/v1/manager/server/update", headers=MGR, json={"uid": uid, "sha256": hashlib.sha256(data).hexdigest()})


check(c.get("/v1/manager/server/update", headers=MGR).json()["version"] == agent.__version__,
      "server update: the phone sees the server's version")
check(c.post("/v1/manager/server/update", headers={**H, "x-device-id": "dev-B"}, json={"uid": "b" * 16}).status_code == 403,
      "server update: a non-manager device -> 403")
r = _send(b"not a zip", "c" * 16)
check(r.status_code == 400 and "zip" in r.json()["detail"], "server update: something that isn't a zip -> 400")
r = _send(_release_zip("1.0.0"), "d" * 16)
check(r.status_code == 400 and "older" in r.json()["detail"], "server update: an older release -> 400")
_bad = bytearray(_release_zip("9.9.9"))
_bad[_bad.index(b"print(1)")] = ord("q")  # one changed byte inside the zip
r = _send(bytes(_bad), "e" * 16)
check(r.status_code == 400, "server update: a zip that doesn't match its SHA256SUMS -> 400")
_calls = []
_real_install = _su.install
_su.install = lambda src, here, *a, **k: (_calls.append((src, here)), (_ for _ in ()).throw(_su.UpdateError("test stop")))[1]
# Windows hands the install to a detached helper (`server_update.py --from <src> --to <here>`) instead.
_real_spawn = service.spawn_detached
service.spawn_detached = lambda cmd, cwd: _calls.append((Path(cmd[cmd.index("--from") + 1]), Path(cmd[cmd.index("--to") + 1])))
try:
    r = _send(_release_zip("9.9.9"), "f" * 16)
    check(r.status_code == 200 and r.json()["to"] == "9.9.9", "server update: a good newer release is accepted")
    for _ in range(40):
        if _calls:
            break
        _time.sleep(0.1)
    check(bool(_calls) and _calls[0][1] == routes_app_updates.UPDATE_DIR and _su.read_version(_calls[0][0]) == "9.9.9",
          "server update: the unpacked release is installed into the agent folder")
finally:
    _su.install = _real_install
    service.spawn_detached = _real_spawn
check(any(e["k"] == "server update" for e in agent.security.log_tail(30)), "server update: logged in the security log")

# ---- N5: pairing words from a manager phone/watch ----
r = c.post("/v1/manager/pairing/words", headers={**MGR, "x-device-kind": "phone"})
check(r.status_code == 200 and len(r.json()["words"].split()) == 5 and r.json()["minutes"] == 10,
      "pairing words: a manager phone gets five fresh words")
_w = r.json()["words"]
check(agent.secure_app.pairing.active and agent.secure_app.pairing.words == _w, "pairing words: they are the live words")
check(c.post("/v1/manager/pairing/words", headers={**MGR, "x-device-kind": "watch"}).status_code == 200,
      "pairing words: a manager watch gets them too")
check(c.post("/v1/manager/pairing/words", headers={**H, "x-device-id": "dev-B"}).status_code == 403,
      "pairing words: a non-manager device -> 403")
for _k in ("web", "pen", "finder", "desktop"):
    check(c.post("/v1/manager/pairing/words", headers={**MGR, "x-device-kind": _k}).status_code == 403,
          f"pairing words: the {_k} kind -> 403")
_w = agent.secure_app.pairing.words
check(all(_w not in str(e) for e in agent.security.log_tail(50))
      and any(e["k"] == "pairing" for e in agent.security.log_tail(10)),
      "pairing words: logged in the security log, without the words")
check(c.delete("/v1/manager/pairing/words", headers=MGR).status_code == 200 and not agent.secure_app.pairing.active,
      "pairing words: cancel ends them at once")

# ---- N6: add / remove managers (the watch uses the same route as the phone) ----
W = {**H, "x-device-id": "dev-W", "x-device-kind": "watch"}
agent.security.enroll_device("dev-W", "Watch", "manager")
r = c.post("/v1/manager/devices/dev-B/manager", headers=W, json={"on": True})
check(r.status_code == 200 and agent.security.is_manager("dev-B"), "managers: a manager watch makes a phone manager")
r = c.post("/v1/manager/devices/dev-B/manager", headers=W, json={"on": False})
check(r.status_code == 200 and not agent.security.is_manager("dev-B"), "managers: ... and takes it away again")
check(any(e["k"] == "role" and e["dev"] == "dev-B" for e in agent.security.log_tail(10)),
      "managers: the change is in the security log")
check(c.post("/v1/manager/devices/dev-W/manager", headers={**H, "x-device-id": "dev-B", "x-device-kind": "phone"},
             json={"on": False}).status_code == 403, "managers: a non-manager can't remove a manager")
_others = [d["id"] for d in agent.security.devices() if d["role"] == "manager" and d["id"] != "dev-W"]
for _d in _others:
    agent.security.set_role(_d, "user")
r = c.post("/v1/manager/devices/dev-W/manager", headers=W, json={"on": False})
check(r.status_code == 400 and agent.security.is_manager("dev-W"), "managers: the last manager can't remove itself")
agent.security.enroll_device("dev-D", "Old phone", "manager")
agent.security.set_disabled("dev-D", True)
check(c.post("/v1/manager/devices/dev-W/manager", headers=W, json={"on": False}).status_code == 400,
      "managers: a disabled manager doesn't count as another one")
for _d in _others:
    agent.security.set_role(_d, "manager")

# ---- I4: a device is blocked after too many wrong passwords, until a manager unblocks it ----
check(c.post("/v1/manager/profiles", headers=MGR, json={"name": "bob", "password": "bobpw"}).status_code == 200,
      "blocking: an account to sign in to")


def login(device: str, password: str) -> int:
    hd = {**H, "x-device-id": device}
    ch = c.post("/v1/profile/challenge", headers=hd, json={"name": "bob"}).json()
    key = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(ch["salt"]), ch["iterations"], dklen=32)
    proof = hmac.new(key, b"login" + bytes.fromhex(ch["challenge"]), hashlib.sha256).hexdigest()
    return c.post("/v1/profile/login", headers=hd, json={"cid": ch["cid"], "name": "bob", "proof": proof}).status_code


check([login("dev-L", "nope") for _ in range(4)] == [401] * 4, "blocking: 4 wrong passwords -> 401 each")
check(login("dev-L", "bobpw") == 200, "blocking: a right one before the limit still works (and clears the count)")
check([login("dev-L", "nope") for _ in range(5)] == [401, 401, 401, 401, 423], "blocking: the 5th wrong one blocks the device")
check(login("dev-L", "bobpw") == 423, "blocking: the 6th try is refused even with the right password")
check(login("dev-OTHER", "bobpw") == 200, "blocking: other devices are unaffected")
check(any(e["k"] == "blocked" and e["dev"] == "dev-L" for e in agent.security.log_tail(10)), "blocking: in the security log")
check(any(a["id"].startswith("blk:") for a in agent.current_alerts()), "blocking: an alert for the managers")
check([b["id"] for b in c.get("/v1/manager/state", headers=MGR).json()["blocked"]] == ["dev-L"],
      "blocking: the manager screen lists the blocked device")
check(agent.security_mod.Security(agent.SECURITY_PATH).is_blocked("dev-L"),
      "blocking: the block survives an agent restart")
check(c.post("/v1/manager/devices/dev-L/unblock", headers={**H, "x-device-id": "dev-B"}).status_code == 403,
      "blocking: a non-manager can't unblock")
check(c.post("/v1/manager/devices/dev-L/unblock", headers=MGR).status_code == 200 and login("dev-L", "bobpw") == 200,
      "blocking: a manager unblocks it and the right password works again")
check(c.post("/v1/manager/devices/dev-L/unblock", headers=MGR).status_code == 404, "blocking: unblocking a device that isn't blocked -> 404")
agent.security.enter_lockdown("test")
_lift = lambda code: c.post("/v1/manager/lockdown/lift", headers=MGR, json={"code": code}).status_code  # noqa: E731
check([_lift("000000000000") for _ in range(3)] == [403, 403, 423], "blocking: the 3rd wrong master code blocks the device")
check(_lift("123456789012") == 423 and agent.security.locked, "blocking: then even the right master code is refused")
agent.security.server_lift()
check(not agent.security.locked, "blocking: lockdown lift on the PC always works")
agent.security.unblock("dev-A")

# ---- I10: files copied straight into an account's cloud folder are counted ----
check(c.post("/v1/manager/profiles", headers=MGR, json={"name": "carol", "password": "carolpw", "perms": ["cloud"]}).status_code == 200,
      "cloud usage: an account")
_root = agent.cloud.profile_root("carol")
_root.mkdir(parents=True, exist_ok=True)
(_root / "copied-on-the-pc.bin").write_bytes(b"x" * 12345)
check(next(p for p in agent.profiles.list() if p["name"] == "carol")["used"] == 0, "cloud usage: not counted yet")
check(agent.recount_cloud_usage() >= 1, "cloud usage: the recount finds a change")
check(next(p for p in agent.profiles.list() if p["name"] == "carol")["used"] == 12345, "cloud usage: now counted")
(_root / "copied-on-the-pc.bin").unlink()
agent.recount_cloud_usage()
check(next(p for p in agent.profiles.list() if p["name"] == "carol")["used"] == 0, "cloud usage: a file deleted on the PC is uncounted")
check(agent.recount_cloud_usage() == 0, "cloud usage: nothing changed -> nothing written")

# ---- I11: empty the trash, and warnings when an account's cloud is nearly full ----
agent.profiles.set_quota("carol", 100_000)
(_root / "keep.bin").write_bytes(b"k" * 50_000)
(_root / "old.bin").write_bytes(b"o" * 35_000)
agent.recount_cloud_usage()
check(any(a["id"] == "q80:carol" for a in agent.current_alerts()), "storage: an 80% warning at 85% full")
_sess = profile_session("carol", "carolpw")
SH = {**H, "x-profile-session": _sess}
check(c.request("DELETE", "/v1/cloud?path=old.bin", headers=SH).status_code == 200, "storage: a file goes to the trash")
check(c.get("/v1/cloud/trash", headers=SH).json()["bytes"] == 35_000, "storage: the trash says how much it holds")
(_root / "more.bin").write_bytes(b"m" * 11_000)
agent.recount_cloud_usage()
check(any(a["id"] == "q95:carol" for a in agent.current_alerts()), "storage: a 95% warning (the trash still counts)")
r = c.post("/v1/cloud/trash/empty", headers=SH)
check(r.status_code == 200 and r.json()["freed"] == 35_000 and r.json()["used"] == 61_000, "storage: emptying frees the space at once")
check(not any(a["id"].startswith(("q80:carol", "q95:carol")) for a in agent.current_alerts()), "storage: the warning clears")
check(c.post("/v1/manager/profiles/carol/trash/empty", headers={**H, "x-device-id": "dev-B"}).status_code == 403,
      "storage: a non-manager can't empty someone's trash")
check(c.post("/v1/manager/profiles/ghost/trash/empty", headers=MGR).status_code == 404, "storage: no such account -> 404")
check(c.post("/v1/manager/profiles/carol/trash/empty", headers=MGR).json()["freed"] == 0, "storage: a manager can empty it too")
check(next(p for p in c.get("/v1/manager/profiles", headers=MGR).json()["profiles"] if p["name"] == "carol")["trash"] == 0,
      "storage: the account list shows the trash size")

# ---- I13: videos - thumbnails, conversion jobs, and big files read in pieces ----
import routes_cloud as _rc  # noqa: E402

check(c.post("/v1/manager/profiles", headers=MGR, json={"name": "dave", "password": "davepw", "perms": ["cloud", "media"]}
             ).status_code == 200, "videos: an account")
DH = {**H, "x-profile-session": profile_session("dave", "davepw")}
_droot = agent.cloud.profile_root("dave")
_droot.mkdir(parents=True, exist_ok=True)
(_droot / "big.bin").write_bytes(bytes(range(256)) * 40_000)  # ~10 MB
r = c.get("/v1/cloud/read?path=big.bin&offset=5000000&length=100", headers=DH)
check(r.status_code == 200 and r.content == (bytes(range(256)) * 40_000)[5_000_000:5_000_100], "videos: a piece of a big file")
check(len(c.get("/v1/cloud/read?path=big.bin&offset=0&length=99999999", headers=DH).content) == 4 * 1024 * 1024,
      "videos: one piece is at most 4 MB")
if _rc.FFMPEG and _rc.FFPROBE:
    import subprocess as _sp  # noqa: E402
    _sp.run([_rc.FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=10", "-t", "2",
             "-c:v", "libx264", "-preset", "ultrafast", str(_droot / "trip.mov")], check=True)
    r = c.get("/v1/media/thumb?path=trip.mov&size=200", headers=DH)
    check(r.status_code == 200 and r.content[:2] == b"\xff\xd8", "videos: a thumbnail from a frame")
    check(c.post("/v1/media/video/convert", headers=DH, json={"path": "trip.mov", "max_height": 123}).status_code == 400,
          "videos: only the offered sizes")
    check(c.post("/v1/media/video/convert", headers=DH, json={"path": "big.bin"}).status_code == 415, "videos: not a video -> 415")
    r = c.post("/v1/media/video/convert", headers=DH, json={"path": "trip.mov", "max_height": 720})
    check(r.status_code == 200 and r.json()["job"], "videos: a conversion starts")
    _jid = r.json()["job"]
    for _ in range(300):
        _j = c.get(f"/v1/media/video/jobs/{_jid}", headers=DH).json()
        if _j["state"] != "running":
            break
        _time.sleep(0.1)
    check(_j["state"] == "done" and _j["dst"] == "trip 720p.mp4" and (_droot / "trip 720p.mp4").exists(),
          "videos: converted to a new file next to it")
    check(c.get(f"/v1/media/video/jobs/{_jid}", headers=SH).status_code == 404, "videos: another account can't see the job")
    check(any(i["p"] == "trip 720p.mp4" for i in c.get("/v1/media/library", headers=DH).json()["items"]),
          "videos: the new file is in the gallery")
else:
    print("  --  (ffmpeg not installed: video conversion checks skipped)")

# ---- I14: the agent's log in the app, secrets masked ----
(TMP / "agent.log").write_text("==== agent starting ====\n  MASTER CONTROL CODE (write it down NOW): 123456789012\n"
                               "oops: token testtoken leaked\nHomelab agent 'TestServer' on port 8791\n")
r = c.get("/v1/manager/logs?lines=50", headers=MGR)
_lines = r.json()["agent"] if r.status_code == 200 else []
check(r.status_code == 200 and any("port 8791" in ln for ln in _lines), "logs: a manager reads the newest lines")
check(not any("123456789012" in ln or "testtoken" in ln for ln in _lines), "logs: the master code and the token are masked")
check(r.json()["security"] and all("x" in e for e in r.json()["security"]), "logs: the security log comes too")
check(c.get("/v1/manager/logs", headers={**H, "x-device-id": "dev-B"}).status_code == 403, "logs: not for other devices")
check(c.get("/v1/manager/logs", headers={**MGR, "x-device-kind": "web"}).status_code == 403, "logs: not for the web UI")

# ---- F1: push alerts through UnifiedPush, the agent being its own push server ----
PH = {**H, "x-device-id": "dev-A", "x-device-kind": "phone"}
st = c.get("/v1/push", headers=PH).json()
check(st["on"] is True and st["registered"] is False, "push: on by default, this phone not registered yet")
r = c.post("/v1/push/register", headers=PH, json={"endpoint": "http://127.0.0.1:8791/push/upPhoneTopic1?up=1"})
check(r.status_code == 200 and r.json()["kind"] == "own", "push: a phone registers an endpoint on this server")
check(c.post("/v1/push/register", headers=PH, json={"endpoint": "https://10.0.0.7/up"}).status_code == 400,
      "push: an endpoint inside the home network is refused")
check(c.post("/v1/push/register", headers={**H, "x-device-id": "d", "x-device-kind": "web"},
             json={"endpoint": "http://127.0.0.1/push/upX"}).status_code == 403, "push: not for the web UI")
check(c.get("/v1/push", headers=PH).json()["registered"] is True, "push: now registered")
agent.push_devices._last = 0
check(c.post("/v1/manager/push/test", headers=MGR).json()["sent"] == 1, "push: the test push goes out")
check(json.loads(list(agent.push_server._cache["upPhoneTopic1"])[-1]["message"]) == {"homelab": "test"},
      "push: it carries only 'something changed'")
check(c.request("DELETE", "/v1/push/register", headers=PH).json()["ok"] is True, "push: unregister")

# ---- F2: backups with restic, restored into an account's cloud ----

_src = TMP / "to-back-up"
(_src / "docs").mkdir(parents=True)
(_src / "docs" / "taxes.txt").write_text("2025 taxes")
check(c.post("/v1/manager/backups", headers={**H, "x-device-id": "dev-B"}, json={}).status_code == 403, "backups: managers only")
check(c.post("/v1/manager/backups", headers=MGR, json={"name": "x", "sources": ["not/absolute"], "repo": "/r", "password": "p"}
             ).status_code == 400, "backups: a bad plan -> 400")
r = c.post("/v1/manager/backups", headers=MGR, json={"name": "Docs", "sources": [str(_src)], "repo": str(TMP / "repo"),
                                                     "password": "backup-pass-1", "keep": 3, "schedule": "manual"})
check(r.status_code == 200, "backups: a plan is saved")
_pid = r.json()["id"]
_listed = c.get("/v1/manager/backups", headers=MGR).json()
check(all("password" not in p for p in _listed["plans"]) and "backup-pass-1" not in json.dumps(_listed),
      "backups: the password never comes back")
if _listed["available"]:
    check(c.post(f"/v1/manager/backups/{_pid}/run", headers=MGR).json()["started"] is True, "backups: run now")
    for _ in range(300):
        if _pid not in agent.backup_runner.running:
            break
        _time.sleep(0.1)
    _plan = next(p for p in c.get("/v1/manager/backups", headers=MGR).json()["plans"] if p["id"] == _pid)
    check(_plan["last"].get("ok") is True and _plan["last"].get("snapshot"), "backups: the run succeeded")
    _snaps = c.get(f"/v1/manager/backups/{_pid}/snapshots", headers=MGR).json()["snapshots"]
    check(len(_snaps) == 1, "backups: one snapshot")
    _top = c.get(f"/v1/manager/backups/{_pid}/snapshots/{_snaps[0]['id']}", headers=MGR).json()["entries"]
    check([e["name"] for e in _top if e["name"] != "rebuild-lists.json"] == ["to-back-up"], "backups: browse the snapshot (starts at the backed-up folder)")
    _ls = lambda p: c.get(f"/v1/manager/backups/{_pid}/snapshots/{_snaps[0]['id']}?path={p}", headers=MGR).json()["entries"]  # noqa: E731
    _docs = _ls(_top[0]["path"])[0]
    _file = _ls(_docs["path"])[0]
    check(_file["name"] == "taxes.txt", "backups: down into a folder")
    r = c.post(f"/v1/manager/backups/{_pid}/restore", headers=MGR,
               json={"snapshot": _snaps[0]["id"], "path": _file["path"], "account": "dave"})
    check(r.status_code == 200 and r.json()["job"], "backups: a restore starts")
    for _ in range(300):
        _j = c.get(f"/v1/manager/backups/jobs/{r.json()['job']}", headers=MGR).json()
        if _j["state"] != "running":
            break
        _time.sleep(0.1)
    check(_j["state"] == "done" and (agent.cloud.profile_root("dave") / _j["dst"]).read_text() == "2025 taxes",
          "backups: the file is back, in the account's cloud")
    check(c.post(f"/v1/manager/backups/{_pid}/restore", headers=MGR, json={"snapshot": "x", "path": "/a", "account": "ghost"}
                 ).status_code == 404, "backups: restoring into a missing account -> 404")
else:
    print("  --  (restic not installed: backup runs skipped)")
check(c.request("DELETE", f"/v1/manager/backups/{_pid}", headers=MGR).json()["ok"] is True, "backups: forget the plan")

# ---- F3: share links - an account shares its own files, a manager sees and removes any ----
c.post("/v1/cloud/write?path=share/pic.jpg", headers=SH, content=b"JPG")
r = c.post("/v1/cloud/share", headers=SH, json={"path": "share", "days": 3, "password": "pw", "upload": True})
check(r.status_code == 200 and r.json()["dir"] and r.json()["password"] and "pw" not in r.text, "share: a folder link")
_share = r.json()["token"]
check(c.post("/v1/cloud/share", headers=SH, json={"path": "../alice", "days": 1}).status_code == 400, "share: outside the cloud -> 400")
check(c.post("/v1/cloud/share", headers=SH, json={"path": ".trash", "days": 1}).status_code == 400, "share: the trash -> 400")
check(c.post("/v1/cloud/share", headers=SH, json={"path": "nope.txt"}).status_code == 404, "share: missing file -> 404")
check(c.post("/v1/cloud/share", headers=SH, json={"path": "share/pic.jpg", "days": 99}).status_code == 400, "share: too long -> 400")
check(c.post("/v1/cloud/share", headers=H, json={"path": "share"}).status_code == 401, "share: needs a profile session")
check([x["token"] for x in c.get("/v1/cloud/shares", headers=SH).json()["shares"]] == [_share], "share: listed for its owner")
_pub = TestClient(agent.secure_app)
check(_pub.get(f"/s/{_share}").status_code == 200 and b"type=password" in _pub.get(f"/s/{_share}").content,
      "share: the public page asks for the password")
check(any(x["token"] == _share for x in c.get("/v1/manager/shares", headers=MGR).json()["shares"]), "share: a manager sees it")
check(c.get("/v1/manager/shares", headers=H).status_code == 403, "share: the list of all links is manager-only")
check(c.request("DELETE", f"/v1/manager/shares/{_share}", headers=MGR).json()["ok"] is True, "share: a manager removes it")
check(_pub.get(f"/s/{_share}").status_code == 404, "share: a removed link is gone")
_s2 = c.post("/v1/cloud/share", headers=SH, json={"path": "share/pic.jpg", "days": 1}).json()["token"]
check(_pub.get(f"/s/{_s2}/f/").content == b"JPG", "share: a file link downloads")
check(c.request("DELETE", f"/v1/cloud/shares/{_s2}", headers=SH).json()["ok"] is True, "share: its owner revokes it")
check(c.request("DELETE", f"/v1/cloud/shares/{_s2}", headers=SH).status_code == 404, "share: revoking twice -> 404")

# ---- F4: shared albums - carol shares a folder with dave (read) and erin (write) ----
for _n in ("dave", "erin"):
    c.post("/v1/manager/profiles", headers=MGR, json={"name": _n, "password": _n + "pw", "perms": ["cloud", "media"]})
DH = {**H, "x-profile-session": profile_session("dave", "davepw")}
EH = {**H, "x-profile-session": profile_session("erin", "erinpw")}
c.post("/v1/cloud/write?path=Trip/beach.jpg", headers=SH, content=b"JPEG")
c.post("/v1/cloud/write?path=private.txt", headers=SH, content=b"mine")
r = c.post("/v1/albums", headers=SH, json={"path": "Trip", "name": "Summer"})
check(r.status_code == 200 and r.json()["role"] == "owner", "albums: carol makes an album of a folder")
_aid = r.json()["id"]
check(c.post("/v1/albums", headers=SH, json={"path": "private.txt"}).status_code == 404, "albums: only folders")
check(c.get(f"/v1/albums/{_aid}/media", headers=DH).status_code == 404, "albums: not shared yet -> 404")
check(c.put(f"/v1/albums/{_aid}/members", headers=SH, json={"name": "ghost", "role": "read"}).status_code == 404,
      "albums: no such account -> 404")
check(c.put(f"/v1/albums/{_aid}/members", headers=SH, json={"name": "dave", "role": "read"}).status_code == 200
      and c.put(f"/v1/albums/{_aid}/members", headers=SH, json={"name": "erin", "role": "write"}).status_code == 200,
      "albums: shared with dave (read) and erin (write)")
check(c.put(f"/v1/albums/{_aid}/members", headers=EH, json={"name": "dave", "role": "write"}).status_code == 403,
      "albums: only the owner changes members")
_d = c.get("/v1/albums", headers=DH).json()["albums"]
check([(a["name"], a["role"], a["path"]) for a in _d] == [("Summer", "read", "")], "albums: dave sees it, not carol's folder name")
check([i["p"] for i in c.get(f"/v1/albums/{_aid}/media", headers=DH).json()["items"]] == ["beach.jpg"], "albums: dave lists the photos")
check(c.get(f"/v1/albums/{_aid}/read?path=beach.jpg", headers=DH).content == b"JPEG", "albums: dave opens a photo")
check(c.get(f"/v1/albums/{_aid}/read?path=../private.txt", headers=DH).status_code == 404, "albums: nothing outside the folder")
check(c.post(f"/v1/albums/{_aid}/add?name=x.jpg", headers=DH, content=b"x").status_code == 403, "albums: read-only can't add")
r = c.post(f"/v1/albums/{_aid}/add?name=beach.jpg", headers=EH, content=b"ERIN")
check(r.status_code == 200 and r.json()["name"] == "beach (2).jpg", "albums: erin adds a photo, never over carol's")
check(c.get("/v1/cloud/read?path=Trip/beach (2).jpg", headers=SH).content == b"ERIN", "albums: it lands in carol's cloud")
check(c.get("/v1/cloud/read?path=Trip/beach.jpg", headers=SH).content == b"JPEG", "albums: carol's photo untouched")
check(c.post(f"/v1/albums/{_aid}/add?name=..%2F..%2Fdave%2Fx.jpg", headers=EH, content=b"x").json()["name"] == "x.jpg"
      and not (agent.CLOUD_ROOT / "dave" / "x.jpg").exists(), "albums: an added file keeps only its name")
agent.profiles.set_quota("carol", agent.cloud.used_bytes("carol") + 10)
check(c.post(f"/v1/albums/{_aid}/add?name=big.jpg", headers=EH, content=b"x" * 100).status_code == 413,
      "albums: counted against the owner's storage limit")
agent.profiles.set_quota("carol", 0)
check(any(a["id"] == _aid for a in c.get("/v1/manager/albums", headers=MGR).json()["albums"])
      and c.get("/v1/manager/albums", headers=H).status_code == 403, "albums: managers see all albums")
check(c.request("DELETE", f"/v1/albums/{_aid}", headers=DH).json()["ok"] and c.get("/v1/albums", headers=DH).json()["albums"] == [],
      "albums: dave leaves")
c.request("DELETE", "/v1/manager/profiles/erin", headers=MGR)
check(agent.albums.role(_aid, "erin") == "", "albums: a deleted account leaves the album")
check(c.request("DELETE", f"/v1/albums/{_aid}", headers=SH).json()["ok"] and c.get("/v1/albums", headers=SH).json()["albums"] == []
      and agent.cloud.read("carol", "Trip/beach.jpg") == b"JPEG", "albums: carol stops sharing; her files stay")

# ---- F5: a Home Assistant module - the token stays on the PC, only chosen entities ----
from test_homeassistant import TOKEN as _HA_TOKEN, FakeHA  # noqa: E402
_ha = FakeHA()
r = c.post("/v1/manager/modules", headers=MGR, json={"id": "home", "name": "Home", "kind": "homeassistant",
           "config": {"url": _ha.url, "token": _HA_TOKEN, "entities": ["light.kitchen", "sensor.outside"]}, "profiles": ["dave"]})
check(r.status_code == 200 and _HA_TOKEN not in r.text, "ha: a manager adds it (the token isn't sent back)")
check(_HA_TOKEN not in c.get("/v1/manager/modules", headers=MGR).text and _HA_TOKEN not in c.get("/v1/modules", headers=MGR).text,
      "ha: not in the manager's lists either")
_ents = c.get("/v1/manager/modules/home/ha/entities", headers=MGR).json()
check("switch.heater" in [e["id"] for e in _ents["entities"]] and _ents["chosen"] == ["light.kitchen", "sensor.outside"],
      "ha: the manager picks from every entity")
check(c.get("/v1/manager/modules/home/ha/entities", headers=H).status_code == 403, "ha: picking is manager-only")
_t = c.get("/v1/modules/home", headers=DH).json()
check([(e["id"], e["state"]) for e in _t["entities"]] == [("light.kitchen", "off"), ("sensor.outside", "12.5")]
      and _HA_TOKEN not in json.dumps(_t) and _ha.url not in json.dumps(_t), "ha: dave's tile shows the states, not the address")
check(c.post("/v1/modules/home/ha", headers=DH, json={"entity": "light.kitchen", "op": "toggle"}).status_code == 403,
      "ha: an account without 'actions' can't switch")
r = c.post("/v1/modules/home/ha", headers=MGR, json={"entity": "light.kitchen", "op": "toggle"})
check(r.status_code == 200 and r.json()["entities"][0]["state"] == "on", "ha: the light toggles")
check(c.post("/v1/modules/home/ha", headers=MGR, json={"entity": "switch.heater", "op": "toggle"}).status_code == 404,
      "ha: only entities on the tile")
check(c.post("/v1/manager/modules/home/config", headers=MGR, json={"config": {"url": _ha.url, "token": "•••",
      "entities": ["switch.heater"]}}).status_code == 200
      and [e["id"] for e in c.get("/v1/modules/home", headers=MGR).json()["entities"]] == ["switch.heater"],
      "ha: new entities, the saved token kept")
_ha.close()

# ---- F6: find my phone - the watch rings a phone; the phone hears it on its next sync ----
agent.seen.touch("phone-1", name="Pixel", kind="phone")
agent.seen.touch("watch-1", name="Galaxy Watch", kind="watch")
WH = {**H, "x-device-id": "watch-1", "x-device-kind": "watch"}
PHN = {**H, "x-device-id": "phone-1", "x-device-kind": "phone"}
check([p["id"] for p in c.get("/v1/ring", headers=WH).json()["phones"]] == ["phone-1"], "ring: the watch sees the phones")
check(c.post("/v1/ring/watch-1", headers=WH).status_code == 404, "ring: only phones can be rung")
check(c.post("/v1/ring/phone-1", headers={**H, "x-device-id": "pen-1", "x-device-kind": "pen"}).status_code == 403,
      "ring: not from the pen / desktop / web")
_sy = c.get("/v1/sync?q=1", headers=PHN).json()
check("ring" not in _sy, "ring: nothing waiting")
check(c.post("/v1/ring/phone-1", headers=WH).json()["ok"], "ring: the watch rings the phone")
check(c.post("/v1/ring/phone-1", headers=WH).status_code == 429, "ring: not twice in a row")
check("ring" not in c.get(f"/v1/sync?q=1&e={_sy['e']}&s={_sy['s']}", headers=WH).json(), "ring: other devices don't ring")
_r2 = c.get(f"/v1/sync?q=1&e={_sy['e']}&s={_sy['s']}", headers=PHN)
check(_r2.status_code == 200 and _r2.json()["ring"]["from"] == "Galaxy Watch", "ring: the phone's sync says who rings")
check(c.get(f"/v1/sync?q=1&e={_r2.json()['e']}&s={_r2.json()['s']}", headers=PHN).status_code == 204, "ring: only once")
agent.rings["phone-1"] = {"from": "x", "t": 0, "until": 0}
check("ring" not in c.get("/v1/sync?q=1", headers=PHN).json(), "ring: an old ring is dropped")

# ---- F8: alert rules from the phone ----
r = c.get("/v1/manager/alerts", headers=MGR)
check(r.status_code == 200 and r.json()["rules"]["disk_percent"] == 90, "alerts: the rules start from config.toml")
check(c.get("/v1/manager/alerts", headers=H).status_code == 403, "alerts: managers only")
agent.stats.data["disks"] = [{"m": "/mnt/big", "p": 93}]
agent.stats.data["temp"] = 70
check(any(a["id"] == "d:/mnt/big" for a in agent.current_alerts()), "alerts: 93% full is over 90")
r = c.put("/v1/manager/alerts", headers=MGR, json={"disks": {"/mnt/big": 97}, "temp_c": 65,
          "telegram": {"on": True, "token": "123456:ABCdefGhIJKlmnoPQRstuVWxyz_12345", "chat_id": "7"}})
check(r.status_code == 200 and "ABCdef" not in r.text, "alerts: saved (the bot token isn't sent back)")
_ids = {a["id"] for a in agent.current_alerts()}
check("d:/mnt/big" not in _ids and "temp" in _ids, "alerts: the new limits apply at once")
check(c.put("/v1/manager/alerts", headers=MGR, json={"temp_c": 999}).status_code == 400, "alerts: a bad limit -> 400")
check(c.post("/v1/manager/alerts/test/fax", headers=MGR).status_code == 400, "alerts: unknown channel -> 400")
c.put("/v1/manager/alerts", headers=MGR, json={"telegram": {"on": False}, "temp_c": 85, "disks": {}})
agent.stats.data["disks"], agent.stats.data["temp"] = [], None

# ---- I2: with the Homelab Tunnel service, the agent only reads the address it reports ----
import asyncio  # noqa: E402
import http.server as _hs  # noqa: E402
import threading as _th  # noqa: E402


class _Metrics(_hs.BaseHTTPRequestHandler):
    def log_message(self, *a): pass  # noqa: E704

    def do_GET(self):  # noqa: N802
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"hostname": "same-name.trycloudflare.com"}')


_srv = _hs.HTTPServer(("127.0.0.1", 0), _Metrics)
_th.Thread(target=_srv.serve_forever, daemon=True).start()
try:
    asyncio.run(asyncio.wait_for(agent.tunnel.follow_service(f"127.0.0.1:{_srv.server_port}"), 1.5))
except (TimeoutError, asyncio.TimeoutError):
    pass
_srv.shutdown()
check(agent.tunnel.url == "https://same-name.trycloudflare.com"
      and agent.TUNNEL_URL_PATH.read_text().strip() == agent.tunnel.url,
      "tunnel service: the agent publishes the address the service reports")

# ---- F9a: a cloud account signs in to the web UI and reaches only its own cloud ----
agent.profiles.create("webby", "webby-pass", ["view", "cloud", "media"])
agent.cloud.write("webby", "hello.txt", b"hi from the web")
_web = TestClient(agent.secure_app)
_TUN = {"cf-ray": "x", "cf-connecting-ip": "203.0.113.7"}
_ch = _web.post("/ui/challenge", headers=_TUN, json={"account": "webby"}).json()
check(_ch["label"] == "login" and _ch["it"] == agent.profiles_mod.PBKDF2_ITERATIONS, "web account: the challenge asks for the account proof")
_pr = webui_server.login_proof("webby-pass", bytes.fromhex(_ch["salt"]), bytes.fromhex(_ch["challenge"]), _ch["it"], "login")
_r = _web.post("/ui/login", headers=_TUN, json={"cid": _ch["cid"], "proof": _pr})
check(_r.status_code == 202 and any("account webby" in a["x"] for a in agent.web_ui.pending_alerts()),
      "web account: a manager must approve, and sees the account's name")
agent.web_ui.resolve(_r.json()["pending"], True)
_tok = _web.post("/ui/login/wait", headers=_TUN, json={"rid": _r.json()["pending"]}).json()["session"]
_WH = {**_TUN, "authorization": f"Bearer {_tok}"}
check(_web.get("/ui/caps", headers=_WH).json()["account"] == "webby", "web account: caps name the account")
check([e["name"] for e in _web.get("/ui/api/cloud/list", headers=_WH).json()["entries"]] == ["hello.txt"],
      "web account: lists its own cloud")
check(_web.get("/ui/api/cloud/read?path=hello.txt", headers=_WH).content == b"hi from the web", "web account: downloads its file")
check(_web.post("/ui/api/cloud/write?path=up.txt", headers=_WH, content=b"uploaded").status_code == 200
      and agent.cloud.read("webby", "up.txt") == b"uploaded", "web account: uploads into its cloud")
for _no in ("/ui/api/overview", "/ui/api/manager/state", "/ui/api/manager/profiles", "/ui/api/webfiles"):
    check(_web.get(_no, headers=_WH).status_code == 403, f"web account: {_no} is refused")
agent.profiles.remove("webby")
check(_web.get("/ui/api/cloud/list", headers=_WH).status_code == 401, "web account: a deleted account is signed out")

# ---- R2/R5: the manager signs in with a username; the same login is a personal cloud account ----
_r = c.post("/v1/manager/passwords/web", headers=MGR, json={"password": "boss-pass-1", "user": "Boss"})
check(_r.status_code == 200 and _r.json()["web_user"] == "Boss", "owner: manager sets web password + username")
check(agent.profiles.exists("Boss") and "ai_full" in agent.profiles.perms("Boss") and agent.profiles.verify("Boss", "boss-pass-1"),
      "owner: a personal cloud account with the same name and password exists")
_ch = _web.post("/ui/challenge", headers=_TUN, json={"account": "boss"}).json()  # case-insensitive
check(_ch["label"] == "web-login", "owner: the manager's name opens the PC-password sign-in")
check(_web.post("/ui/challenge", headers=_TUN, json={}).status_code == 400, "owner: no username -> refused")
_pr = webui_server.login_proof("boss-pass-1", bytes.fromhex(_ch["salt"]), bytes.fromhex(_ch["challenge"]), _ch["it"], "web-login")
_r = _web.post("/ui/login", headers=_TUN, json={"cid": _ch["cid"], "proof": _pr})
agent.web_ui.resolve(_r.json()["pending"], True)
_tok = _web.post("/ui/login/wait", headers=_TUN, json={"rid": _r.json()["pending"]}).json()["session"]
_BH = {**_TUN, "authorization": f"Bearer {_tok}"}
_caps = _web.get("/ui/caps", headers=_BH).json()
check(_caps.get("mine", {}).get("account") == "Boss" and "cloud" in _caps["mine"]["perms"], "owner: caps offer 'my cloud'")
agent.cloud.write("Boss", "mine.txt", b"owner file")
check([e["name"] for e in _web.get("/ui/api/cloud/list", headers=_BH).json()["entries"]] == ["mine.txt"],
      "owner: the PC-password session reaches the manager's own cloud")
check(_web.get("/ui/api/manager/state", headers=_BH).status_code != 403, "owner: the PC session keeps its full reach")

# ---- R6: a receive link, end to end through the agent ----
agent.profiles.create("recv", "recv-pass", ["view", "cloud"])
_rs = profile_session("recv", "recv-pass")
_RH = {**H, "x-profile-session": _rs}
check(c.post("/v1/cloud/receive", headers=_RH, json={"days": 3}).status_code == 403, "receive link: needs the 'receive' permission")
agent.profiles.set_perms("recv", ["view", "cloud", "receive"])
_rl = c.post("/v1/cloud/receive", headers=_RH, json={"days": 3, "folder": "Inbox", "max_files": 5})
check(_rl.status_code == 200 and _rl.json()["kind"] == "drop" and _rl.json()["path"] == "Inbox", "receive link: made")
_tok = _rl.json()["token"]
check(any(s["kind"] == "drop" for s in c.get("/v1/cloud/shares", headers=_RH).json()["shares"]), "receive link: listed with the other links")
_sent = asyncio.run(agent.drops.receive("recv", _tok, "Inbox", "tool.exe", (agent.drops.incoming_dir("recv") / "t.part"), "8.8.8.8")) \
    if (agent.drops.incoming_dir("recv") / "t.part").write_bytes(b"MZ\x90\x00x") else None
check(any("tool.exe" in a["x"] and a["id"].startswith("access:drop:") for a in agent.current_alerts()),
      "receive link: a held file shows as an approval request with its name")
check(c.get("/v1/cloud/receive/waiting", headers=_RH).json()["waiting"][0]["name"] == "tool.exe", "receive link: owner sees what waits")
_aid = next(a["aid"] for a in agent.current_alerts() if a["id"].startswith("access:drop:"))
check(agent.resolve_other_approval(_aid, True) and agent.cloud.read("recv", "Inbox/tool.exe").startswith(b"MZ"),
      "receive link: Approve files it")

# ---- R13: pictures in notes ----
_png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
_r = c.post("/v1/notes/image", headers=H, content=_png)
check(_r.status_code == 200 and _r.json()["name"].endswith(".png"), "notes: a picture is stored")
_nm = _r.json()["name"]
check(c.get(f"/v1/notes/image/{_nm}", headers=H).content == _png, "notes: and read back")
check(c.post("/v1/notes/image", headers=H, content=b"MZ not a picture").status_code == 400, "notes: only real pictures are kept")
check(c.get("/v1/notes/image/..%2F..%2Fconfig.toml", headers=H).status_code in (404, 400), "notes: no path tricks")
c.post("/v1/notes", headers=H, json={"id": "withpic", "body": f"# Trip\n\nlook ![](nimg:{_nm})"})
_l = [n for n in c.get("/v1/notes", headers=H).json()["notes"] if n["id"] == "withpic"][0]
check(_l["image"] == _nm and "nimg" not in _l["preview"], "notes: the list shows the first picture, not its markup")
c.delete("/v1/notes/withpic", headers=H)
check(c.get(f"/v1/notes/image/{_nm}", headers=H).status_code == 404, "notes: deleting a note deletes its pictures")

# ---- phone notes app: pin and colour live in a hidden first line ----
c.post("/v1/notes", headers=H, json={"id": "meta1", "body": "# Shopping\n- [ ] milk", "pin": True, "color": 3})
_g = c.get("/v1/notes/meta1", headers=H).json()
check(_g["body"] == "# Shopping\n- [ ] milk" and _g["pin"] is True and _g["color"] == 3, "notes: pin and colour are kept, the text stays clean")
c.post("/v1/notes", headers=H, json={"id": "meta1", "body": "# Shopping\n- [x] milk"})
_g = c.get("/v1/notes/meta1", headers=H).json()
check(_g["pin"] is True and _g["color"] == 3, "notes: a save that sends no pin/colour (the web UI) keeps them")
c.post("/v1/notes", headers=H, json={"id": "plain1", "body": "Plain"})
_ls = c.get("/v1/notes", headers=H).json()["notes"]
check(_ls[0]["id"] == "meta1" and _ls[0]["title"] == "Shopping", "notes: pinned notes come first and the hidden line is not the title")
c.delete("/v1/notes/meta1", headers=H); c.delete("/v1/notes/plain1", headers=H)

# ---- saved pages: the share-menu "save this link" ----
check(c.get("/v1/pages", headers=H).json() == {"pages": []}, "pages: none yet")
_r = c.post("/v1/pages", headers=H, json={"url": "http://127.0.0.1:8791/"})
check(_r.status_code == 400 and "private" in _r.json()["detail"], "pages: a private address is refused")
check(c.post("/v1/pages", headers=H, json={"url": "file:///etc/passwd"}).status_code == 400, "pages: only web links")
check(c.get("/v1/pages/0123456789ab", headers=H).status_code == 404, "pages: unknown page")

# ---- R23: the media library routes ----
import media_library as _ml
_lib_dir = Path(tempfile.mkdtemp())
(_lib_dir / "m").mkdir(); (_lib_dir / "m" / "Film.2020.mp4").write_bytes(b"0" * 5000)
(_lib_dir / "b").mkdir(); (_lib_dir / "b" / "Novel.epub").write_bytes(b"PK\x03\x04")
agent.library.dirs = {"movies": [(_lib_dir / "m").resolve()], "music": [], "books": [(_lib_dir / "b").resolve()]}
agent.library._cache.clear()
check(c.get("/v1/library", headers=H).json() == {"movies": True, "music": False, "books": True, "manga": False, "youtube": False}, "library: says which kinds exist")
_it = c.get("/v1/library/movies", headers=H).json()["items"]
check(len(_it) == 1 and _it[0]["title"] == "Film (2020)", "library: lists movies")
_pl = c.post(f"/v1/library/movies/{_it[0]['id']}/play", headers=H).json()
check(_pl["url"].startswith("/ui/m/") and _pl["size"] == 5000, "library: play hands out a streaming ticket")
check(c.get(f"/v1/library/movies/{_it[0]['id']}/read?offset=4990&length=100", headers=H).content == b"0" * 10, "library: read in pieces for the apps")
check(c.get("/v1/library/movies/../../config.toml/read", headers=H).status_code in (404, 400, 422), "library: no path in an id")
agent.profiles.create("viewerx", "viewerx-pw", ["stream"])
_vs = profile_session("viewerx", "viewerx-pw")
_VH = {**H, "x-profile-session": _vs}
check(c.get("/v1/library/movies", headers=_VH).status_code == 200 and c.get("/v1/library/books", headers=_VH).status_code == 403,
      "library: an account needs the right switch (stream / books)")
check(c.get("/v1/library", headers=_VH).json() == {"movies": True, "music": False, "books": False, "manga": False, "youtube": False}, "library: an account only sees what it may open")

# ---- round 2: books state, Claude chat levels, screens, camera, DNS blocker, web session ----
import asyncio as _aio
import socket as _sock
import struct as _st
import routes_chat, routes_dns, routes_screen
check(c.put("/v1/books/state", headers=H, json={"pos": {"b1": {"f": 0.4}}, "marks": {}, "prefs": {"dark": "on"}}).status_code == 200, "books: state saved")
check(c.get("/v1/books/state", headers=H).json()["pos"]["b1"]["f"] == 0.4, "books: state comes back")
agent.profiles.create("reader1", "reader1-pw", ["books"])
agent.profiles.create("nobooks", "nobooks-pw", ["view"])
_RH = {**H, "x-profile-session": profile_session("reader1", "reader1-pw")}
_NH = {**H, "x-profile-session": profile_session("nobooks", "nobooks-pw")}
check(c.get("/v1/books/state", headers=_RH).json() == {}, "books: each account has its own state")
check(c.get("/v1/books/state", headers=_NH).status_code == 403, "books: needs the books switch")
check(c.put("/v1/books/state", headers=H, json={"x": "y" * 600_000}).status_code == 413, "books: state size capped")
check(c.get("/v1/books/find?q=dune", headers=H).status_code == 404, "books: search is off unless the owner turns it on")

class _Fake:
    def __init__(self, lv, cwd, cut): self.lv, self.cwd, self.cut, self.sent = lv, cwd, cut, []
    async def connect(self): pass
    async def disconnect(self): pass
    async def interrupt(self): pass
    async def query(self, t): self.sent.append(t)
    async def receive_messages(self):
        await _aio.sleep(3600)
        yield None
routes_chat.hub.factory = lambda lv, cwd, cut: _Fake(lv, cwd, cut)
agent.profiles.create("basicai", "basicai-pw", ["ai"])
agent.profiles.create("fullai", "fullai-pw", ["ai_full"])
_BH = {**H, "x-profile-session": profile_session("basicai", "basicai-pw")}
_FH = {**H, "x-profile-session": profile_session("fullai", "fullai-pw")}
check(c.get("/v1/chat", headers=_NH).status_code == 403, "chat: needs the ai switch")
check(c.get("/v1/chat", headers=_BH).json()["level"] == "basic" and c.get("/v1/chat", headers=_FH).json()["level"] == "full", "chat: basic and full levels")
check(c.get("/v1/chat", headers=H).json()["level"] == "full", "chat: the owner is full")
check(c.post("/v1/chat", headers=_BH, json={"x": "hello"}).status_code == 200 and c.get("/v1/chat", headers=_BH).json()["m"][0]["x"] == "hello", "chat: a message is kept")
check(c.post("/v1/chat/perm", headers=_FH, json={"a": "allow"}).status_code == 403, "chat: an account cannot approve its own tools")
check(c.get("/v1/manager/chat", headers={**H, "x-device-id": "dev-A"}).json() == {"waiting": []}, "chat: a manager sees nothing waiting")

check(set(c.get("/v1/screen", headers=H).json()) >= {"pc", "vm", "browser", "tor"}, "screen: the owner sees every screen")
check(c.get("/v1/screen", headers=_NH).json() == {}, "screen: an account sees none without the switches")
import socket as _sock
_busy = _sock.socket().connect_ex(("127.0.0.1", 5900)) == 0   # a real VNC server running on this machine
if not _busy:
    check(c.post("/v1/screen/pc/ticket", headers=H).status_code == 409, "screen: no ticket when nothing listens")
_ls = _sock.socket(); _ls.bind(("127.0.0.1", 0)); _ls.listen(1); routes_screen.PC_PORT = _ls.getsockname()[1]
_tk = c.post("/v1/screen/pc/ticket", headers=H).json()["ticket"]
check(agent.screen_tickets.take(_tk) == ("127.0.0.1", routes_screen.PC_PORT) and agent.screen_tickets.take(_tk) is None, "screen: tickets are single use")
_ls.close()
check(c.post("/v1/screen/pc/start", headers=H).status_code == 404 and c.post("/v1/screen/nope/ticket", headers=H).status_code == 404, "screen: only the VM and browser start")

agent.profiles.create("camx", "camx-pw", ["camera"])
_CH = {**H, "x-profile-session": profile_session("camx", "camx-pw")}
check(c.get("/v1/camera", headers=_NH).status_code == 403, "camera: needs the camera switch")
check(c.get("/v1/camera", headers=_CH).json()["connected"] is False, "camera: reports not connected without gphoto2")

def _dnsq(name):
    return _st.pack(">HHHHHH", 7, 0x0100, 1, 0, 0, 0) + b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0" + _st.pack(">HH", 1, 1)
routes_dns.dns.blocked = {"ads.example"}
_a = c.post("/v1/dns", headers=H, content=_dnsq("x.ads.example")).content
check(_a[:2] == b"\x00\x07" and _a[-4:] == bytes(4), "dns: a blocked name gets 0.0.0.0")
check(c.post("/v1/dns", headers=H, content=b"x" * 2000).status_code == 400, "dns: oversized packets refused")
check(c.get("/v1/manager/dns", headers={**H, "x-device-id": "dev-B"}).status_code == 403, "dns: numbers are for managers")
_ds = c.post("/v1/manager/dns", headers=MGR, json={"deny": {"domain": "bad.test", "add": True}}).json()
check("bad.test" in _ds["deny"], "dns: a manager can add a rule")
_ws = c.post("/v1/websession", headers=MGR)
check(_ws.status_code == 200 and _ws.json()["session"] and _ws.json()["account"] == "", "websession: a manager phone gets a web session")
check(c.post("/v1/websession", headers={**H, "x-device-id": "dev-B"}).status_code == 403, "websession: a non-manager device does not")

# ---- account notes: each account has its own, behind the `notes` switch ----
c.post("/v1/notes", headers=H, json={"id": "owner-only", "body": "# Owner secret"})
agent.profiles.create("noter1", "noter1-pw", ["notes"])
agent.profiles.create("noter2", "noter2-pw", ["notes"])
_N1 = {**H, "x-profile-session": profile_session("noter1", "noter1-pw")}
_N2 = {**H, "x-profile-session": profile_session("noter2", "noter2-pw")}
check(c.get("/v1/notes", headers=_NH).status_code == 403, "notes: an account needs the notes switch")
check(c.post("/v1/notes", headers=_N1, json={"id": "mine", "body": "# Mine\n\nhello"}).status_code == 200, "notes: an account saves a note")
check([n["id"] for n in c.get("/v1/notes", headers=_N1).json()["notes"]] == ["mine"], "notes: it sees only its own (not the owner's)")
check(c.get("/v1/notes", headers=_N2).json()["notes"] == [], "notes: another account sees none of them")
check(c.get("/v1/notes/mine", headers=_N2).status_code == 404 and c.get("/v1/notes/owner-only", headers=_N1).status_code == 404, "notes: no peeking across accounts")
check("mine" not in [n["id"] for n in c.get("/v1/notes", headers=H).json()["notes"]], "notes: the owner's list stays separate")
_ni = c.post("/v1/notes/image", headers=_N1, content=b"\x89PNG\r\n\x1a\n" + b"0" * 40).json()["name"]
check(c.get(f"/v1/notes/image/{_ni}", headers=_N1).status_code == 200 and c.get(f"/v1/notes/image/{_ni}", headers=_N2).status_code == 404, "notes: pictures are private too")
c.delete("/v1/notes/mine", headers=_N1); c.delete("/v1/notes/owner-only", headers=H)

# ---- quick actions: add / change / remove from a manager phone ----
check(c.get("/v1/manager/actions", headers={**H, "x-device-id": "dev-B"}).status_code == 403, "actions: managers only")
_a1 = c.post("/v1/manager/actions", headers=MGR, json={"name": "Say hi", "run": "echo hi", "confirm": True}).json()["action"]
check(_a1["id"].startswith("c") and _a1["confirm"] is True, "actions: a manager adds one")
check(any(a["id"] == _a1["id"] for a in c.get("/v1/manager/actions", headers=MGR).json()["actions"]), "actions: it is listed with its command")
check(c.post("/v1/manager/actions", headers=MGR, json={"id": _a1["id"], "name": "Say hello", "run": "echo hello"}).json()["action"]["name"] == "Say hello", "actions: and changed")
check(c.post("/v1/manager/actions", headers=MGR, json={"name": "", "run": "x"}).status_code == 400, "actions: needs a name")
check(c.post("/v1/manager/actions", headers=MGR, json={"id": "0", "name": "x", "run": "x"}).status_code == 400, "actions: config.toml ones are not edited here")
check(any(a["id"] == _a1["id"] and a["n"] == "Say hello" for a in agent.action_list()), "actions: they show in every device's list")
check(c.post(f"/v1/actions/{_a1['id']}", headers=H).status_code == 200, "actions: and can be run")
check(c.delete(f"/v1/manager/actions/{_a1['id']}", headers=MGR).status_code == 200 and c.delete(f"/v1/manager/actions/{_a1['id']}", headers=MGR).status_code == 404, "actions: removed")

# tunnel rules + device names from the "More" panels (path-only / form routes)
check(c.post("/v1/manager/tunnel-rules/photos/on", headers={**H, "x-device-id": "dev-B"}).status_code == 403, "tunnel panel: managers only")
_t = c.post("/v1/manager/tunnel-rules/photos/on", headers=MGR).json()
check(any(k["id"] == "photos" and k["allowed"] for k in _t["kinds"]), "tunnel panel: a kind switches on")
check(not any(k["id"] == "photos" and k["allowed"] for k in c.post("/v1/manager/tunnel-rules/photos/off", headers=MGR).json()["kinds"]), "tunnel panel: and off")
check(c.post("/v1/manager/tunnel-rules/nope/on", headers=MGR).status_code == 400, "tunnel panel: unknown kind refused")
check(c.post("/v1/manager/device-name", headers=MGR, json={"id": "phone-1", "name": "Mum's phone"}).json()["name"] == "Mum's phone", "device name form: names a device")
check(c.post("/v1/manager/device-name", headers=MGR, json={"id": "no-such-device", "name": "x"}).status_code == 404, "device name form: unknown device -> 404")
check(c.post("/v1/manager/device-name", headers=MGR, json={"name": "x"}).status_code == 400, "device name form: needs an id")

print("\nALL manager + profile + cloud + modules + media smoke tests passed")
