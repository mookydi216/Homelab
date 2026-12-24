"""Duress passcode and stolen-session detection in the web UI (stdlib + the agent modules)."""
import asyncio
import json

import profiles as pm
import session_guard
from test_webui_approval import TOK, login_proof
from webui_server import WebUI


class Accts:
    enabled = True
    iterations = pm.PBKDF2_ITERATIONS

    def __init__(self, p):
        self.p = p
    def any(self): return True
    def has(self, n): return self.p.exists(n)
    def salt(self, n): return self.p.login_salt(n)["salt"] if self.p.exists(n) else None
    def verify(self, n, proof, ch): return self.p.verify_proof(n, proof, ch)
    def verify_duress(self, n, proof, ch): return self.p.verify_duress_proof(n, proof, ch)
    def perms(self, n): return self.p.perms(n)
    def session(self, n, old): return old or "ps-" + n
    def end(self, t): pass


async def call(ui, path, body=None, method="POST", bearer="", ua=b"Mozilla/5.0 Chrome/120", ip=b"203.0.113.9"):
    out = {}
    headers = [(b"user-agent", ua), (b"cf-ray", b"x"), (b"cf-connecting-ip", ip), (b"cf-ipcountry", b"PT")]
    if bearer:
        headers.append((b"authorization", f"Bearer {bearer}".encode()))
    raw = json.dumps(body or {}).encode()

    async def receive(): return {"type": "http.request", "body": raw, "more_body": False}
    async def send(m):
        if m["type"] == "http.response.start": out["status"] = m["status"]
        else: out["body"] = m.get("body", b"")
    async def call_api(m, p, q, b, ps=""): return 200, "application/json", json.dumps({"api": p, "ps": ps}).encode()
    scope = {"type": "http", "method": method, "path": path, "headers": headers, "client": ("127.0.0.1", 1), "scheme": "http"}
    await ui.handle(scope, receive, send, call_api)
    return out["status"], json.loads(out["body"] or b"{}")


def setup(tmp_path):
    p = pm.Profiles(tmp_path / "p.json")
    p.create("anna", "real", ["cloud"])
    p.set_duress("anna", "fake")
    seen = {"duress": [], "cut": []}
    ui = WebUI("", TOK, "PC", approval=False, accounts=Accts(p), guard=session_guard.Guard(),
               on_duress=lambda a, ip: seen["duress"].append((a, ip)), on_anomaly=lambda w, ip, why: seen["cut"].append((w, why)))
    return ui, seen


async def login(ui, pw):
    _, c = await call(ui, "/ui/challenge", {"account": "anna"})
    proof = login_proof(pw, bytes.fromhex(c["salt"]), bytes.fromhex(c["challenge"]), c["it"], label="login")
    return await call(ui, "/ui/login", {"cid": c["cid"], "proof": proof})


def test_duress_login_gets_an_empty_account_and_fires_the_callback(tmp_path):
    async def run():
        ui, seen = setup(tmp_path)
        st, j = await login(ui, "fake")
        assert st == 200 and j["session"] and seen["duress"] == [("anna", "203.0.113.9")]
        st, body = await call(ui, "/ui/api/cloud/list", method="GET", bearer=j["session"])
        assert st == 200 and body["entries"] == [] and "api" not in body  # never reaches the real API
        st, caps = await call(ui, "/ui/caps", method="GET", bearer=j["session"])
        assert caps["account"] == "anna"
        st, j2 = await login(ui, "real")
        assert st == 200 and len(seen["duress"]) == 1  # the real password does not trigger it
        st, body = await call(ui, "/ui/api/cloud/list", method="GET", bearer=j2["session"])
        assert body["api"] == "/v1/cloud/list"
    asyncio.run(run())


def test_session_replayed_from_another_browser_is_cut(tmp_path):
    async def run():
        ui, seen = setup(tmp_path)
        _, j = await login(ui, "real")
        tok = j["session"]
        assert (await call(ui, "/ui/api/cloud/list", method="GET", bearer=tok))[0] == 200
        st, _ = await call(ui, "/ui/api/cloud/list", method="GET", bearer=tok, ua=b"python-requests/2", ip=b"198.51.100.4")
        assert st == 401 and seen["cut"] and seen["cut"][0][0] == "anna"
        assert (await call(ui, "/ui/api/cloud/list", method="GET", bearer=tok))[0] == 401  # gone for the real browser too
    asyncio.run(run())
