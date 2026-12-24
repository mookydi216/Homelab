"""A small graphical UI for the pen, served to the local browser.

Why a browser and not a desktop toolkit: every computer already has a browser, so there is
nothing to install on the borrowed PC, and it looks the same everywhere. The server binds to
127.0.0.1 only, and every request must carry a random key printed into the page, so no other
page or process on the machine can drive it.

Run it with pen.py (the launcher starts this by default). Closing the window leaves the
server running in the terminal; click Quit in the page, or close the terminal, to stop and
wipe the pen's temp folder.
"""

from __future__ import annotations

import atexit
import base64
import json
import os
import secrets
import shutil
import signal
import sys
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

# The embeddable Python shipped on the pen uses a pythonNNN._pth that disables the default
# path setup, so the folder holding this script is NOT on sys.path and the sibling modules
# below (channel, core, identity, vault) fail with ModuleNotFoundError. Put it back.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from channel import AgentError
from core import PenCore
from identity import BadPassphrase

HERE = Path(__file__).resolve().parent
PEN_DIR = Path(os.environ.get("PEN_HOME", HERE))
KEY = secrets.token_urlsafe(18)

TEMP = Path(tempfile.mkdtemp(prefix="homelab-pen-"))
atexit.register(lambda: shutil.rmtree(TEMP, ignore_errors=True))

core = PenCore(PEN_DIR)

# A single background job (setup or connect) with a progress record the page polls.
_job_lock = threading.Lock()
_progress: dict[str, Any] = {"phase": "idle", "msg": "", "data": None}


def _load_workspace_cfg() -> dict[str, Any]:
    import tomllib
    p = PEN_DIR / "workspace.toml"
    if p.exists():
        try:
            return tomllib.loads(p.read_text())
        except Exception:  # noqa: BLE001
            return {}
    return {}


core.workspace.cfg = _load_workspace_cfg()


def _set(phase: str, msg: str = "", data: Any = None) -> None:
    with _job_lock:
        _progress.update(phase=phase, msg=msg, data=data)


def _run_setup(p: dict[str, Any]) -> None:
    try:
        _set("pairing", "Pairing with the agent…")
        core.setup(p["base"].strip(), p["words"], p["pen_pass"], p.get("name", "My Pen").strip() or "My Pen",
                   p["home_pass"], on_wait=lambda: _set("waiting", "Approve the enrolment on your phone/watch…"))
        _set("done", "This pen is enrolled. You can connect now.")
    except Exception as e:  # noqa: BLE001
        _set("error", _explain(e))


def _run_connect(p: dict[str, Any]) -> None:
    try:
        _set("connecting", "Connecting…")
        out = core.connect(p.get("level", "files"), p["pen_pass"], p["home_pass"],
                           on_wait=lambda: _set("waiting", "Approve the connection on your phone/watch…"))
        _set("done", f"Connected · {out['level']} · via {out.get('route', '')}", out)
    except Exception as e:  # noqa: BLE001
        _set("error", _explain(e))


def _explain(e: Exception) -> str:
    if isinstance(e, BadPassphrase):
        return "Wrong pen passphrase."
    if isinstance(e, AgentError):
        return e.detail or str(e)
    return str(e)


def _start_job(target: Any, payload: dict[str, Any]) -> dict[str, Any]:
    with _job_lock:
        if _progress["phase"] in ("starting", "pairing", "connecting", "waiting"):
            return {"ok": False, "error": "A request is already in progress."}
        _progress.update(phase="starting", msg="", data=None)
    threading.Thread(target=target, args=(payload,), daemon=True).start()
    return {"ok": True}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a: Any) -> None:  # quiet
        pass

    def _authed(self, q: dict[str, list[str]]) -> bool:
        return (self.headers.get("X-Pen-Key") == KEY) or (q.get("k", [""])[0] == KEY)

    def _send(self, code: int, ctype: str, body: bytes, extra: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _download(self, name: str, data: bytes) -> None:
        # headers carry Latin-1 only: the real name goes in percent form
        self._send(200, "application/octet-stream", data,
                   {"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe="")})

    def _json(self, obj: Any, code: int = 200) -> None:
        self._send(code, "application/json", json.dumps(obj).encode())

    def _body(self) -> dict[str, Any]:
        n = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    # ---------------------------------------------------------------- GET

    def do_GET(self) -> None:
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if not self._authed(q):                # the page itself too: the key is written in it
            self._json({"error": "bad key"}, 403)
            return
        if u.path == "/":
            self._send(200, "text/html; charset=utf-8", PAGE.replace("__KEY__", KEY).encode())
            return
        try:
            if u.path == "/api/state":
                self._json(self._state())
            elif u.path == "/api/progress":
                with _job_lock:
                    self._json(dict(_progress))
            elif u.path == "/api/dashboard":
                self._json(core.dashboard())
            elif u.path == "/api/health":
                self._json(core.health())
            elif u.path == "/api/audit":
                self._json({"log": core.audit(60)})
            elif u.path == "/api/shares":
                self._json({"shares": core.shares()})
            elif u.path == "/api/files":
                self._json(core.list_dir(q["share"][0], q.get("path", [""])[0]))
            elif u.path == "/api/download":
                data = core.download(q["share"][0], q["path"][0])
                self._download(os.path.basename(q["path"][0]) or "file", data)
            elif u.path == "/api/vault/list":
                self._json({"items": core.vault.list()})
            elif u.path == "/api/vault/get":
                data = core.vault.get(q["id"][0])
                self._download(next((e["name"] for e in core.vault.list() if e["id"] == q["id"][0]), "file"), data)
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:  # noqa: BLE001 - a lost network too: the page shows the reason
            self._json({"error": _explain(e)}, 400)

    # ---------------------------------------------------------------- POST

    def do_POST(self) -> None:
        u = urlparse(self.path)
        if not self._authed(parse_qs(u.query)):
            self._json({"error": "bad key"}, 403)
            return
        try:
            b = self._body()
            if u.path == "/api/discover":
                info = core.discover(b.get("base", "").strip())
                self._json({"ok": bool(info), "info": info or {}})
            elif u.path == "/api/scan":
                self._json({"found": core.scan()})
            elif u.path == "/api/profile/deploy":
                self._json(core.deploy_profile(b.get("dest", "")))
            elif u.path == "/api/profile/wipe":
                self._json({"wiped": core.wipe_profile()})
            elif u.path == "/api/setup":
                self._json(_start_job(_run_setup, b))
            elif u.path == "/api/connect":
                self._json(_start_job(_run_connect, b))
            elif u.path == "/api/unlock":
                core.unlock(b.get("pen_pass", ""))
                self._json({"ok": True})
            elif u.path == "/api/disconnect":
                core.disconnect()
                _set("idle")
                self._json({"ok": True})
            elif u.path == "/api/shell":
                self._json(core.run_cmd(b.get("cmd", "")))
            elif u.path == "/api/upload":
                core.upload(b["share"], b["path"], base64.b64decode(b["data"]))
                self._json({"ok": True})
            elif u.path == "/api/vault/create":
                core.vault.create(b.get("pass", ""))
                self._json({"ok": True})
            elif u.path == "/api/vault/unlock":
                core.vault.unlock(b.get("pass", ""))
                self._json({"ok": True})
            elif u.path == "/api/vault/add":
                core.vault.add(os.path.basename(b["name"]), base64.b64decode(b["data"]))
                self._json({"ok": True})
            elif u.path == "/api/vault/remove":
                core.vault.remove(b["id"])
                self._json({"ok": True})
            elif u.path == "/api/workspace":
                msgs: list[str] = []
                if b.get("kind") == "linux":
                    core.workspace.linux_vm(log=msgs.append, confirm=lambda q: True)
                else:
                    core.workspace.rustdesk(log=msgs.append)
                self._json({"ok": True, "msg": " ".join(msgs)})
            elif u.path == "/api/quit":
                self._json({"ok": True})
                threading.Thread(target=_shutdown, daemon=True).start()
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:  # noqa: BLE001
            self._json({"error": _explain(e)}, 400)

    def _state(self) -> dict[str, Any]:
        preseed = {}
        try:
            preseed = json.loads((PEN_DIR / "preseed.json").read_text())
        except (OSError, ValueError):
            pass
        return {
            "setup": core.identity.exists,
            "unlocked": core.identity.unlocked,
            "connected": core.connected,
            "level": core.level,
            "name": core.identity.public.get("name", "") if core.identity.exists else "",
            "vault": core.vault.exists,
            "vault_unlocked": core.vault.unlocked,
            "preseed": preseed,
        }


_server: ThreadingHTTPServer | None = None


def _shutdown() -> None:
    try:
        core.wipe_profile()  # remove anything we deployed to this borrowed PC
    except Exception:  # noqa: BLE001
        pass
    core.disconnect()
    if _server:
        _server.shutdown()


def _app_browsers() -> list[str]:
    """Installed Chromium-family browsers that support --app= (a chromeless, app-like window)."""
    out: list[str] = []
    if sys.platform == "win32":
        bases = [os.environ.get("PROGRAMFILES", ""), os.environ.get("PROGRAMFILES(X86)", ""),
                 os.environ.get("LOCALAPPDATA", "")]
        rels = [r"\Google\Chrome\Application\chrome.exe", r"\Microsoft\Edge\Application\msedge.exe",
                r"\BraveSoftware\Brave-Browser\Application\brave.exe"]
        for base in bases:
            for rel in rels:
                if base and os.path.exists(base + rel):
                    out.append(base + rel)
    elif sys.platform == "darwin":
        for app in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"):
            if os.path.exists(app):
                out.append(app)
    else:
        for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge", "brave-browser"):
            found = shutil.which(name)
            if found:
                out.append(found)
    return out


def _open_browser(url: str) -> None:
    """Prefer a chromeless 'app window' (looks like a native app); fall back to a normal browser."""
    import subprocess
    profile = str(TEMP / "appwin")  # own profile so it opens clean and leaves nothing behind
    for exe in _app_browsers():
        try:
            subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
                              "--no-default-browser-check", "--new-window"])
            return
        except Exception:  # noqa: BLE001
            continue
    try:
        if webbrowser.open(url):
            return
    except Exception:  # noqa: BLE001
        pass
    try:
        if sys.platform == "win32":
            os.startfile(url)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", url])
        else:
            subprocess.Popen(["xdg-open", url])
    except Exception:  # noqa: BLE001
        print("  (Could not open the browser automatically - paste the address above.)", flush=True)


def main() -> None:
    global _server
    _server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = _server.server_address[1]
    url = f"http://127.0.0.1:{port}/?k={KEY}"
    bar = "=" * 64
    print(f"\n{bar}\n  Homelab Pen is ready. If your browser didn't open, paste this address:\n\n"
          f"      {url}\n\n  Keep this window open while you use the pen. Close it (or click Quit)\n"
          f"  to stop and wipe the pen's temporary files.\n{bar}\n", flush=True)
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):       # SIGHUP: the terminal window was closed
        try:
            # on a thread: shutdown() waits for serve_forever(), which runs right here
            signal.signal(getattr(signal, name), lambda *_: threading.Thread(target=_shutdown, daemon=True).start())
        except (AttributeError, ValueError, OSError):
            pass
    _open_browser(url)
    try:
        _server.serve_forever()
    finally:
        shutil.rmtree(TEMP, ignore_errors=True)
        print("Pen closed — temp folder wiped.")


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Homelab Pen</title>
<style>
:root{--bg:#0f1115;--card:#1a1d24;--line:#2a2f3a;--fg:#e8eaed;--dim:#9aa3af;--accent:#3ddc84;--accent2:#2e7d32;--bad:#e57373;--warn:#ffb300}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,Segoe UI,Roboto,sans-serif}
.wrap{max-width:560px;margin:0 auto;padding:16px}
h1{font-size:20px;margin:8px 0 2px}.sub{color:var(--dim);font-size:13px;margin-bottom:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin:12px 0}
label{display:block;font-size:13px;color:var(--dim);margin:10px 0 4px}
input,select{width:100%;padding:10px;border-radius:9px;border:1px solid var(--line);background:#12151b;color:var(--fg);font-size:15px}
.row{display:flex;gap:8px;align-items:center}.row>*{flex:1}
button{border:0;border-radius:10px;padding:11px 14px;font-size:15px;font-weight:600;cursor:pointer;background:var(--accent);color:#06240f}
button.sec{background:#2a2f3a;color:var(--fg)}button.ghost{background:transparent;color:var(--dim);font-weight:500}
button:disabled{opacity:.5;cursor:default}
.pill{display:inline-block;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:600}
.on{background:rgba(61,220,132,.16);color:var(--accent)}.off{background:#262a32;color:var(--dim)}
.banner{padding:10px 12px;border-radius:10px;margin:10px 0;font-size:14px;display:none}
.banner.show{display:block}.banner.err{background:rgba(229,115,115,.15);color:var(--bad)}
.banner.ok{background:rgba(61,220,132,.14);color:var(--accent)}.banner.wait{background:rgba(255,179,0,.14);color:var(--warn)}
.muted{color:var(--dim);font-size:13px}.hide{display:none}
table{width:100%;border-collapse:collapse;font-size:14px}td{padding:6px 4px;border-bottom:1px solid var(--line)}
.eye{flex:0 0 auto;max-width:44px}
a.dl{color:var(--accent);text-decoration:none}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:8px}
</style>
<style id="looks">
/* ---- Looks: the same five themes as the phone/watch apps (design/theme-*.png). Each theme sets
   both naming schemes in use (web UI: --panel/--txt/--mut/--acc/--ok, pen: --card/--fg/--dim/--accent). */
:root[data-look]{--panel2:var(--surf2)}
:root[data-look]{--panel:var(--surf);--card:var(--surf);--txt:var(--text);--fg:var(--text);--mut:var(--mute);--dim:var(--mute);
  --acc:var(--a1);--accent:var(--a1);--acc2:var(--a2);--accent2:var(--a2);--ok:var(--good)}
:root[data-look=basic]{--bg:#121417;--surf:#1b1e23;--surf2:#2a2f36;--line:#2c3138;--text:#eceef1;--mute:#98a0aa;
  --a1:#4c8dff;--a2:#7aa7ff;--good:#3ecf8e;--warn:#f5a524;--bad:#f0605d}
@media (prefers-color-scheme: light){:root[data-look=basic]{--bg:#f5f6f8;--surf:#fff;--surf2:#e6e9ee;--line:#d9dde3;
  --text:#15181c;--mute:#5f6874;--a1:#2f6fe0;--a2:#5a8cf0;--good:#1f9d63;--warn:#c77d00;--bad:#d23f3b}}
:root[data-look=forest]{--bg:#161a13;--surf:#20251b;--surf2:#2a3022;--line:#3d4632;--text:#e6e1cc;--mute:#9b9a80;
  --a1:#a8b86a;--a2:#c9a54e;--good:#8fb35a;--warn:#d9a441;--bad:#c8553d;--deco:#262d20}
:root[data-look=sand]{--bg:#e6dfcb;--surf:#f1ecdd;--surf2:#ddd4bb;--line:#b9ad8a;--text:#2b2a1f;--mute:#6f6a52;
  --a1:#56662b;--a2:#9a4e24;--good:#4f7a2a;--warn:#b07a12;--bad:#a3361f;--deco:#d3c9ab}
:root[data-look=tactical]{--bg:#0a0c09;--surf:#10140e;--surf2:#1c2318;--line:#2d3826;--text:#d6e4c4;--mute:#7c8c6c;
  --a1:#ff8a1f;--a2:#b4e04e;--good:#a5d84a;--warn:#ff8a1f;--bad:#ff4b3a;--deco:#1a2116}
:root[data-look=hightech]{--bg:#070b14;--surf:#111a2d;--surf2:#1a2740;--line:#20345a;--text:#e6f1ff;--mute:#7d93b5;
  --a1:#22d3ee;--a2:#a78bfa;--good:#34d399;--warn:#fbbf24;--bad:#fb7185}
/* backdrops */
:root[data-look=forest] body,:root[data-look=sand] body{background-color:var(--bg);background-attachment:fixed;
  background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='520' height='520' fill='none' stroke='%23888' stroke-opacity='.16' stroke-width='1.2'%3E%3Cellipse cx='380' cy='300' rx='150' ry='90'/%3E%3Cellipse cx='380' cy='300' rx='110' ry='62'/%3E%3Cellipse cx='382' cy='300' rx='70' ry='36'/%3E%3Cellipse cx='384' cy='301' rx='32' ry='14'/%3E%3Cpath d='M-10 110C80 60 150 150 250 100S420 40 530 90'/%3E%3Cpath d='M-10 150C90 100 150 195 260 140S420 85 530 130'/%3E%3Cellipse cx='90' cy='420' rx='90' ry='50'/%3E%3Cellipse cx='90' cy='420' rx='50' ry='26'/%3E%3C/svg%3E")}
:root[data-look=tactical] body{background-color:var(--bg);background-attachment:fixed;
  background-image:repeating-linear-gradient(0deg,rgba(180,224,78,.03) 0 1px,transparent 1px 3px),
  linear-gradient(var(--deco) 1px,transparent 1px),linear-gradient(90deg,var(--deco) 1px,transparent 1px);
  background-size:auto,34px 34px,34px 34px}
:root[data-look=hightech] body{background-color:var(--bg);background-attachment:fixed;
  background-image:radial-gradient(rgba(125,147,181,.22) 1px,transparent 1px),
  radial-gradient(120% 60% at 85% 0%,rgba(34,211,238,.14),transparent 60%),radial-gradient(90% 50% at 0% 100%,rgba(167,139,250,.14),transparent 60%);
  background-size:18px 18px,auto,auto}
/* lettering + shape */
:root[data-look=forest] body,:root[data-look=sand] body{font-family:Bahnschrift,"DIN Alternate","Roboto Condensed",system-ui,sans-serif}
:root[data-look=forest] :is(h1,h2,h3,header,.name,.title,button,.tab,label),:root[data-look=sand] :is(h1,h2,h3,header,.name,.title,button,.tab,label){letter-spacing:.08em}
:root[data-look=tactical] body,:root[data-look=tactical] :is(input,button,textarea,select){font-family:Consolas,"Cascadia Mono","DejaVu Sans Mono",monospace}
:root[data-look=tactical] :is(h1,h2,h3,header,.name,.title,button,.tab,label){letter-spacing:.12em;text-transform:uppercase}
:root[data-look=hightech] body{font-family:"Segoe UI Variable Display","Segoe UI",Inter,system-ui,sans-serif}
:root:is([data-look=forest],[data-look=sand],[data-look=tactical]) *:not(.dot):not(.look-dot){border-radius:2px!important}
:root[data-look=tactical] :is(.card,.panel,section,.box){box-shadow:inset 3px 0 0 var(--a2)}
:root[data-look=hightech] :is(.card,.panel,section,.box,header){box-shadow:0 0 0 1px rgba(34,211,238,.10),0 10px 30px rgba(0,0,0,.35)}
:root[data-look] .tabs{background:var(--surf2)}
:root[data-look=hightech] button.bad{background:transparent;color:var(--bad);border-color:var(--bad)}
:root[data-look=hightech] button:not(.tab):not(.ic):not(.bad){background-image:linear-gradient(90deg,#22d3ee,#a78bfa);color:#04101c;border-color:transparent}
:root[data-look] :is(input,textarea,select){background:var(--surf2);color:var(--text);border-color:var(--line)}
/* the picker */
#look{position:fixed;right:10px;bottom:10px;z-index:99;display:flex;gap:6px;align-items:center;padding:6px 8px;
  background:var(--surf,#222);border:1px solid var(--line,#444);border-radius:20px;font:12px system-ui,sans-serif;color:var(--mute,#aaa);opacity:.85}
#look:hover{opacity:1}
#look .look-dot{width:16px;height:16px;border-radius:50%;cursor:pointer;border:2px solid transparent}
#look .look-dot.sel{border-color:var(--text,#fff)}
</style>
<script>
(function(){var L=["basic","forest","sand","tactical","hightech"],N={basic:"Basic",forest:"Forest",sand:"Sand",tactical:"Tactical",hightech:"High-tech"},
 C={basic:"#4c8dff",forest:"#a8b86a",sand:"#c8b88a",tactical:"#ff8a1f",hightech:"#22d3ee"},cur="basic";
 try{cur=localStorage.getItem("look")||"basic"}catch(e){}
 if(L.indexOf(cur)<0)cur="basic";document.documentElement.setAttribute("data-look",cur);
 addEventListener("DOMContentLoaded",function(){var b=document.createElement("div");b.id="look";b.title="Look";
  b.appendChild(document.createTextNode("Look"));
  L.forEach(function(k){var d=document.createElement("span");d.className="look-dot"+(k==cur?" sel":"");d.title=N[k];d.style.background=C[k];
   d.onclick=function(){cur=k;document.documentElement.setAttribute("data-look",k);try{localStorage.setItem("look",k)}catch(e){}
    b.querySelectorAll(".look-dot").forEach(function(x){x.classList.toggle("sel",x===d)})};b.appendChild(d)});
  document.body.appendChild(b)})})();
</script>
</head><body><div class="wrap">
<h1>Homelab Pen</h1><div class="sub">Portable · nothing is installed on this computer · temp files wiped on quit</div>
<div id="banner" class="banner"></div>

<!-- SETUP -->
<div id="setupCard" class="card hide">
  <b>Set up this pen</b>
  <div class="muted">One time. On the agent: run its pairing command and set a home password.</div>
  <label>Agent address on your Wi-Fi</label>
  <div class="row"><input id="s_base" placeholder="http://192.168.1.50:8791"><button class="sec eye" onclick="discover()">Find</button></div>
  <div style="margin-top:8px"><button class="sec" onclick="scan()">Scan my Wi-Fi for the agent</button></div>
  <div id="found" class="muted"></div>
  <label>The five pairing words</label><input id="s_words" placeholder="apple river …">
  <label>Name for this pen</label><input id="s_name" value="My Pen">
  <label>Choose a password (unlocks the pen and your home — memorise it)</label>
  <div class="row"><input id="s_pw" type="password"><button class="sec eye" onclick="tog('s_pw')">👁</button></div>
  <div class="muted">Use the same password you set on the agent (<code>agent.py password</code>).</div>
  <div style="margin-top:12px"><button onclick="doSetup()">Enrol this pen</button></div>
</div>

<!-- CONNECT -->
<div id="connectCard" class="card hide">
  <div class="row"><b style="flex:1">Connect</b><span id="penName" class="pill off"></span></div>
  <label>Access level</label>
  <select id="c_level"><option value="view">View only</option><option value="files" selected>Files</option><option value="shell">Terminal</option></select>
  <label>Password</label>
  <div class="row"><input id="c_pw" type="password"><button class="sec eye" onclick="tog('c_pw')">👁</button></div>
  <div style="margin-top:12px"><button onclick="doConnect()">Connect</button></div>
</div>

<!-- CONNECTED -->
<div id="liveCard" class="card hide">
  <div class="row"><b style="flex:1">Connected</b><span id="lvl" class="pill on"></span></div>
  <div class="grid" style="margin-top:10px">
    <button class="sec" onclick="dash()">Dashboard</button>
    <button class="sec" onclick="showFiles()">Files</button>
    <button class="sec" onclick="wsp('linux')">Linux VM</button>
    <button class="sec" onclick="wsp('rustdesk')">RustDesk</button>
    <button class="sec" onclick="health()">Diagnostics</button>
    <button class="sec" onclick="audit()">Audit log</button>
  </div>
  <div id="dashBox" class="muted" style="margin-top:10px"></div>
  <div id="filesBox" class="hide" style="margin-top:10px"></div>
  <div style="margin-top:12px"><button class="ghost" onclick="disconnect()">Disconnect</button></div>
</div>

<!-- VAULT -->
<div class="card">
  <div class="row"><b style="flex:1">Vault — files on the pen</b><span id="vState" class="pill off">locked</span></div>
  <div id="vaultUnlock">
    <label>Vault passphrase</label>
    <div class="row"><input id="v_pp" type="password"><button class="sec eye" onclick="tog('v_pp')">👁</button>
      <button onclick="vUnlock()">Open</button></div>
    <div class="muted" id="vHint"></div>
  </div>
  <div id="vaultBox" class="hide">
    <table id="vTable"></table>
    <label>Add a file</label><input id="vFile" type="file" onchange="vAdd()">
    <div class="muted" style="margin-top:10px">Profile sync: copy these files onto this computer for the session, wiped on quit.</div>
    <div class="row" style="margin-top:6px"><input id="v_dest" placeholder="folder on this PC (e.g. C:\\Users\\you\\Desktop\\profile)">
      <button class="sec" onclick="pDeploy()">Deploy here</button><button class="sec" onclick="pWipe()">Wipe</button></div>
  </div>
</div>

<div style="margin:16px 0;text-align:center"><button class="ghost" onclick="quit()">Quit & wipe temp</button></div>
</div>
<script>
const KEY="__KEY__";
const $=id=>document.getElementById(id);
function tog(id){const e=$(id);e.type=e.type==="password"?"text":"password"}
function banner(msg,kind){const b=$("banner");b.textContent=msg;b.className="banner show "+(kind||"");if(!msg)b.className="banner"}
async function api(path,opt){opt=opt||{};opt.headers=Object.assign({"X-Pen-Key":KEY,"Content-Type":"application/json"},opt.headers||{});const r=await fetch(path,opt);const t=await r.text();let j={};try{j=t?JSON.parse(t):{}}catch(e){}if(!r.ok)throw new Error(j.error||("HTTP "+r.status));return j}
const esc=s=>String(s).replace(/[&<>"']/g,c=>"&#"+c.charCodeAt(0)+";"),js=s=>esc(JSON.stringify(s));   // js(): a value inside onclick="…"
function dl(path){window.location=path+(path.includes("?")?"&":"?")+"k="+encodeURIComponent(KEY)}

async function refresh(){
  const s=await api("/api/state");
  $("setupCard").classList.toggle("hide", s.setup);
  if(!s.setup && s.preseed){ if(s.preseed.base && !$("s_base").value)$("s_base").value=s.preseed.base;
    if(s.preseed.name && ($("s_name").value===""||$("s_name").value==="My Pen"))$("s_name").value=s.preseed.name; }
  $("connectCard").classList.toggle("hide", !s.setup || s.connected);
  $("liveCard").classList.toggle("hide", !s.connected);
  if(s.setup){$("penName").textContent=s.name||"this pen"}
  if(s.connected){$("lvl").textContent=s.level}
  $("vState").textContent=s.vault_unlocked?"open":(s.vault?"locked":"none");
  $("vState").className="pill "+(s.vault_unlocked?"on":"off");
  $("vaultUnlock").classList.toggle("hide", s.vault_unlocked);
  $("vaultBox").classList.toggle("hide", !s.vault_unlocked);
  $("vHint").textContent=s.vault?"":"No vault yet — type a new passphrase and Open to create one.";
  if(s.vault_unlocked)vList();
}
async function discover(){
  banner("Looking…","wait");try{const r=await api("/api/discover",{method:"POST",body:JSON.stringify({base:$("s_base").value})});
  $("found").textContent=r.ok?("Found: "+(r.info.name||"agent")+" · "+(r.info.fp||"")+(r.info.salt?"":" (pairing not open — run its pair command)")):"No agent answered there.";banner("")}catch(e){banner(e.message,"err")}}
async function poll(onDone){
  const p=await api("/api/progress");
  if(p.phase==="waiting")banner(p.msg,"wait");
  else if(p.phase==="pairing"||p.phase==="connecting"||p.phase==="starting")banner(p.msg||"Working…","wait");
  else if(p.phase==="error"){banner(p.msg,"err");return}
  else if(p.phase==="done"){banner(p.msg,"ok");onDone&&onDone();await refresh();return}
  setTimeout(()=>poll(onDone),700);
}
async function doSetup(){banner("Starting…","wait");try{const pw=$("s_pw").value;await api("/api/setup",{method:"POST",body:JSON.stringify({
  base:$("s_base").value,words:$("s_words").value,name:$("s_name").value,pen_pass:pw,home_pass:pw})});poll()}catch(e){banner(e.message,"err")}}
async function doConnect(){banner("Starting…","wait");try{const pw=$("c_pw").value;await api("/api/connect",{method:"POST",body:JSON.stringify({
  level:$("c_level").value,pen_pass:pw,home_pass:pw})});poll()}catch(e){banner(e.message,"err")}}
async function disconnect(){await api("/api/disconnect",{method:"POST"});banner("Disconnected.","ok");$("dashBox").textContent="";$("filesBox").classList.add("hide");refresh()}
async function dash(){try{const o=await api("/api/dashboard");const h=o.h||{};$("filesBox").classList.add("hide");
  $("dashBox").innerHTML=`<b>${o.n||"home"}</b> — CPU ${h.cpu??"?"}% · RAM ${h.mem??"?"}% · up ${Math.floor((h.up||0)/3600)}h`;}catch(e){banner(e.message,"err")}}
let curShare="",curPath="";
async function showFiles(){$("dashBox").textContent="";const box=$("filesBox");box.classList.remove("hide");box.innerHTML="Loading…";
  try{const r=await api("/api/shares");const shares=r.shares||[];
    if(!shares.length){box.innerHTML="<span class='muted'>No shared folders are configured on the agent ([[shares]] in config.toml).</span>";return}
    let head="<div class='row' style='flex-wrap:wrap'>";
    for(const s of shares){head+=`<button class="sec" onclick="browse(${js(s.name)},'')">${esc(s.name)}${s.writable?"":" (ro)"}</button>`}
    head+="</div><div id='fList'></div>";box.innerHTML=head;browse(shares[0].name,"");
  }catch(e){box.innerHTML=`<span class='muted'>${e.message}</span>`}}
async function browse(share,path){curShare=share;curPath=path;const box=document.getElementById("fList")||$("filesBox");
  try{const r=await api("/api/files?share="+encodeURIComponent(share)+"&path="+encodeURIComponent(path));
    let html=`<div class="row"><b style="flex:1">${esc(share)}/${esc(path)}</b>`+(path?`<button class="sec" onclick="browse(curShare,${js(path.split('/').slice(0,-1).join('/'))})">Up</button>`:"")+`</div><table>`;
    for(const e of r.entries){const at=js((path?path+'/':'')+e.n);html+=`<tr><td>${e.dir?"📁":"📄"} ${e.dir?`<a href='#' onclick="browse(curShare,${at});return false">${esc(e.n)}</a>`:esc(e.n)}</td><td style="text-align:right">${e.dir?"":`<a class='dl' href='#' onclick="dl('/api/download?share='+encodeURIComponent(curShare)+'&path='+encodeURIComponent(${at}));return false">download</a>`}</td></tr>`}
    html+="</table>";box.innerHTML=html;}catch(e){box.innerHTML=`<span class='muted'>${e.message}</span>`}
}
async function scan(){banner("Scanning your Wi-Fi…","wait");try{const r=await api("/api/scan",{method:"POST",body:JSON.stringify({})});
  if(!r.found.length){$("found").textContent="No agent found on this network.";banner("");return}
  let h="Found: ";h+=r.found.map(f=>`<a href='#' onclick="$('s_base').value=${js(f.base)};banner('Address filled in — now enter the pairing words.','ok');return false">${esc(f.name)}</a>`).join(" · ");
  $("found").innerHTML=h;banner("")}catch(e){banner(e.message,"err")}}
async function health(){$("filesBox").classList.add("hide");try{const r=await api("/api/health");
  let h="<b>Diagnostics</b><table>";for(const t of r.tools){h+=`<tr><td>${t.ok?"✅":"⚠️"} ${t.feature}</td><td class="muted" style="text-align:right">${t.ok?"ok":("<code>"+t.fix+"</code>")}</td></tr>`}h+="</table>";
  $("dashBox").innerHTML=h;}catch(e){banner(e.message,"err")}}
async function audit(){$("filesBox").classList.add("hide");try{const r=await api("/api/audit");
  let h="<b>Recent activity</b><table>";for(const e of r.log){const d=new Date(e.t*1000).toLocaleString();h+=`<tr><td>${e.k} <span class='muted'>${e.x||""}</span></td><td class='muted' style='text-align:right'>${e.name||""} · ${d}</td></tr>`}if(!r.log.length)h+="<tr><td class='muted'>nothing yet</td></tr>";h+="</table>";
  $("dashBox").innerHTML=h;}catch(e){banner(e.message,"err")}}
async function pDeploy(){const dest=$("v_dest").value.trim();if(!dest){banner("Enter a folder first.","err");return}
  try{const r=await api("/api/profile/deploy",{method:"POST",body:JSON.stringify({dest})});banner(`Deployed ${r.count} file(s) to ${r.dest} — wiped on quit.`,"ok")}catch(e){banner(e.message,"err")}}
async function pWipe(){try{const r=await api("/api/profile/wipe",{method:"POST"});banner(`Wiped ${r.wiped} file(s).`,"ok")}catch(e){banner(e.message,"err")}}
async function wsp(kind){banner("Launching "+kind+"…","wait");try{const r=await api("/api/workspace",{method:"POST",body:JSON.stringify({kind})});banner(r.msg||"Launched.","ok")}catch(e){banner(e.message,"err")}}
async function vUnlock(){try{const s=await api("/api/state");const pass=$("v_pp").value;
  if(!s.vault){await api("/api/vault/create",{method:"POST",body:JSON.stringify({pass})})}
  else{await api("/api/vault/unlock",{method:"POST",body:JSON.stringify({pass})})}banner("Vault open.","ok");refresh()}catch(e){banner(e.message,"err")}}
async function vList(){try{const r=await api("/api/vault/list");let h="";for(const e of r.items){h+=`<tr><td>${esc(e.name)}</td><td class="muted">${e.size} B</td><td style="text-align:right"><a class='dl' href='#' onclick="dl('/api/vault/get?id=${e.id}');return false">get</a> · <a class='dl' href='#' onclick="vRemove('${e.id}');return false">remove</a></td></tr>`}$("vTable").innerHTML=h||"<tr><td class='muted'>empty</td></tr>"}catch(e){}}
async function vAdd(){const f=$("vFile").files[0];if(!f)return;
  try{const data=await new Promise((ok,no)=>{const r=new FileReader();r.onload=()=>ok(r.result.slice(r.result.indexOf(",")+1));r.onerror=()=>no(r.error);r.readAsDataURL(f)});
    await api("/api/vault/add",{method:"POST",body:JSON.stringify({name:f.name,data})});$("vFile").value="";vList()}catch(e){banner(e.message,"err")}}
async function vRemove(id){await api("/api/vault/remove",{method:"POST",body:JSON.stringify({id})});vList()}
async function quit(){try{await api("/api/quit",{method:"POST"})}catch(e){}document.body.innerHTML="<div class='wrap'><h1>Pen closed</h1><div class='sub'>Temp files wiped. You can close this tab.</div></div>"}
refresh();
</script></body></html>"""


if __name__ == "__main__":
    main()
