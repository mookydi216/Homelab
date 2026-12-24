"""Web-UI sign-in: the password never travels (challenge-response proof), a manager phone/watch must
approve (also from a browser on the PC itself, unless web_local_skip), the result is a memory-only
session token (no cookie), plain HTTP from another device is refused, and pages carry a CSP nonce.
Run with the agent venv (stdlib only)."""

import asyncio
import hashlib
import hmac
import json
import os
import re

import webui_server
from webui_server import WEBUI_SHORTCUTS, WebUI, account_api_allowed, login_proof, webui_shortcuts

pinged = []
TOK = "tok" * 10


def make(**kw) -> WebUI:
    return WebUI("pw123", TOK, "PC", approval=True, on_pending=lambda: pinged.append(1), **kw)


async def req(ui: WebUI, path: str, body: dict | None = None, remote: bool = True, method: str = "POST",
              bearer: str = "", lan: bool = False) -> tuple[int, dict, dict, bytes]:
    out: dict = {"headers": {}}
    headers = [(b"user-agent", b"Mozilla/5.0 (Windows NT 10.0) Chrome/120 Safari/537")]
    if remote:
        headers += [(b"cf-ray", b"x"), (b"cf-connecting-ip", b"203.0.113.9")]
    if bearer:
        headers.append((b"authorization", f"Bearer {bearer}".encode()))
    raw = json.dumps(body or {}).encode()

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]
            out["headers"] = dict(msg["headers"])
        else:
            out["body"] = msg.get("body", b"")

    async def call_api(m, p, q, b):
        return 200, "application/json", json.dumps({"api": p}).encode()

    client = ("192.168.1.50", 5555) if lan else ("127.0.0.1", 5555)
    scope = {"type": "http", "method": method, "path": path, "headers": headers, "client": client, "scheme": "http"}
    await ui.handle(scope, receive, send, call_api)
    try:
        j = json.loads(out["body"] or b"{}")
    except ValueError:
        j = {}
    return out["status"], j, out["headers"], out["body"]


async def proof_for(ui: WebUI, password: str = "pw123", **kw) -> dict:
    _, c, _, _ = await req(ui, "/ui/challenge", {"account": "admin"}, **kw)
    return {"cid": c["cid"], "proof": login_proof(password, bytes.fromhex(c["salt"]), bytes.fromhex(c["challenge"]), c["it"])}


def test_remote_login_needs_approval_then_gets_session_no_cookie():
    async def run():
        ui = make()
        st, j, h, _ = await req(ui, "/ui/login", await proof_for(ui))
        assert st == 202 and len(j["code"]) == 4 and b"set-cookie" not in h
        assert pinged
        alerts = ui.pending_alerts()
        assert len(alerts) == 1 and alerts[0]["aid"] == "web:" + j["pending"]
        assert j["code"] in alerts[0]["x"] and "203.0.113.9" in alerts[0]["x"] and "Chrome on Windows" in alerts[0]["x"]
        waiter = asyncio.create_task(req(ui, "/ui/login/wait", {"rid": j["pending"]}))
        await asyncio.sleep(0.05)
        assert ui.resolve(j["pending"], True)
        st2, j2, h2, _ = await waiter
        assert st2 == 200 and j2["session"] and b"set-cookie" not in h2
        assert ui.pending_alerts() == []
        assert not ui.resolve(j["pending"], True)  # single use
        # the session opens the API proxy and caps; nothing without it
        assert (await req(ui, "/ui/api/overview", method="GET"))[0] == 401
        st3, j3, _, _ = await req(ui, "/ui/api/overview", method="GET", bearer=j2["session"])
        assert st3 == 200 and j3 == {"api": "/v1/overview"}
        assert (await req(ui, "/ui/caps", method="GET"))[0] == 401
        assert (await req(ui, "/ui/caps", method="GET", bearer=j2["session"]))[1]["name"] == "PC"
        # logout ends it
        await req(ui, "/ui/logout", bearer=j2["session"])
        assert (await req(ui, "/ui/api/overview", method="GET", bearer=j2["session"]))[0] == 401
    asyncio.run(run())


def test_password_never_sent_and_challenge_single_use():
    async def run():
        ui = make()
        assert (await req(ui, "/ui/login", {"password": "pw123"}))[0] == 410  # the old way no longer works
        p = await proof_for(ui)
        assert (await req(ui, "/ui/login", p))[0] == 202
        assert (await req(ui, "/ui/login", p))[0] == 410  # replaying the same proof
    asyncio.run(run())


def test_denied():
    async def run():
        ui = make()
        _, j, _, _ = await req(ui, "/ui/login", await proof_for(ui))
        ui.resolve(j["pending"], False)
        st, j2, _, _ = await req(ui, "/ui/login/wait", {"rid": j["pending"]})
        assert st == 403 and "session" not in j2
    asyncio.run(run())


def test_wrong_password_never_creates_a_request():
    async def run():
        ui = make()
        pinged.clear()
        st, _, _, _ = await req(ui, "/ui/login", await proof_for(ui, "nope"))
        assert st == 401 and ui.pending_alerts() == [] and not pinged
    asyncio.run(run())


def test_expired_request():
    async def run():
        ui = make()
        _, j, _, _ = await req(ui, "/ui/login", await proof_for(ui))
        ui._pending[j["pending"]]["created"] -= webui_server.APPROVAL_SECONDS + 1
        st, _, _, _ = await req(ui, "/ui/login/wait", {"rid": j["pending"]})
        assert st == 410 and ui.pending_alerts() == []
    asyncio.run(run())


def test_local_browser_also_needs_approval():
    async def run():
        ui = make()
        st, j, _, _ = await req(ui, "/ui/login", await proof_for(ui, remote=False), remote=False)
        assert st == 202 and j["pending"]
    asyncio.run(run())


def test_local_skip_is_opt_in():
    async def run():
        ui = make(local_skip=True)
        st, j, _, _ = await req(ui, "/ui/login", await proof_for(ui, remote=False), remote=False)
        assert st == 200 and j["session"]
        st, _, _, _ = await req(ui, "/ui/login", await proof_for(ui))
        assert st == 202  # the tunnel never skips
    asyncio.run(run())


def test_plain_http_from_another_device_refused():
    async def run():
        ui = make()
        for path, m in (("/", "GET"), ("/ui/challenge", "POST"), ("/ui/app", "GET"), ("/ui/api/overview", "GET")):
            st, _, _, body = await req(ui, path, method=m, remote=False, lan=True)
            assert st == 403 and b"https" in body, path
    asyncio.run(run())


def test_pages_have_nonce_csp_and_app_shell_has_no_data():
    async def run():
        ui = WebUI("pw123", TOK, "PC", caps=lambda: {"claude": 1, "secret_flag": 1})
        st, _, h, body = await req(ui, "/ui/app", method="GET")
        csp = h[b"content-security-policy"].decode()
        nonce = csp.split("'nonce-")[1].split("'")[0]
        assert st == 200 and "unsafe-inline" not in csp.split("script-src")[1].split(";")[0]
        assert body.count(b"<script>") == 0 and body.count(f'nonce="{nonce}"'.encode()) >= 1
        assert b"secret_flag" not in body
        _, _, h2, _ = await req(ui, "/", method="GET")
        assert h2[b"content-security-policy"] != h[b"content-security-policy"]  # fresh nonce per page
    asyncio.run(run())


class FakeAccounts:
    """Stands in for server_app.WebAccounts: one account 'ann' with password 'annpw'."""
    iterations = 1000

    def __init__(self, perms=("view", "cloud", "media")):
        self.enabled = True
        self.salt_ = os.urandom(16)
        self.key = hashlib.pbkdf2_hmac("sha256", b"annpw", self.salt_, self.iterations, 32)
        self.people = {"ann": list(perms)}
        self.live: dict = {}

    def any(self):
        return bool(self.people)

    def salt(self, name):
        return self.salt_.hex() if name in self.people else None

    def verify(self, name, proof, ch):
        return name in self.people and hmac.compare_digest(
            hmac.new(self.key, b"login" + ch, hashlib.sha256).hexdigest(), proof)

    def perms(self, name):
        return self.people.get(name, [])

    def session(self, name, old):
        if name not in self.people:
            return ""
        if old not in self.live:
            old = f"ps-{len(self.live)}"
        self.live[old] = name
        return old

    def end(self, tok):
        self.live.pop(tok, None)


async def account_proof(ui: WebUI, name: str, password: str, **kw) -> dict:
    _, c, _, _ = await req(ui, "/ui/challenge", {"account": name}, **kw)
    return {"cid": c["cid"], "proof": login_proof(password, bytes.fromhex(c["salt"]), bytes.fromhex(c["challenge"]),
                                                  c["it"], c["label"])}


async def account_session(ui: WebUI) -> str:
    _, j, _, _ = await req(ui, "/ui/login", await account_proof(ui, "ann", "annpw"))
    assert "account ann" in ui.pending_alerts()[0]["x"]  # the manager sees whose sign-in it is
    waiter = asyncio.create_task(req(ui, "/ui/login/wait", {"rid": j["pending"]}))
    await asyncio.sleep(0.05)
    ui.resolve(j["pending"], True)
    st, j2, _, _ = await waiter
    assert st == 200 and j2["account"] == "ann"
    return j2["session"]


def test_account_sign_in_needs_approval_and_reaches_only_its_own_areas():
    async def run():
        acc = FakeAccounts()
        ui = make(accounts=acc)
        seen = []

        async def call_api(m, p, q, b, ps=""):
            seen.append((p, ps))
            return 200, "application/json", b"{}"

        tok = await account_session(ui)
        _, caps, _, _ = await req(ui, "/ui/caps", method="GET", bearer=tok)
        assert caps["account"] == "ann" and caps["perms"] == ["view", "cloud", "media"] and "claude" not in caps

        async def api(path, method="GET"):
            out = {}

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(msg):
                if msg["type"] == "http.response.start":
                    out["status"] = msg["status"]
            scope = {"type": "http", "method": method, "path": path, "client": ("127.0.0.1", 1), "scheme": "http",
                     "headers": [(b"cf-ray", b"x"), (b"authorization", f"Bearer {tok}".encode())]}
            await ui.handle(scope, receive, send, call_api)
            return out["status"]

        for ok in ("/ui/api/cloud/list", "/ui/api/cloud", "/ui/api/media/thumb", "/ui/api/albums", "/ui/api/modules"):
            assert await api(ok) == 200, ok
        assert all(ps == "ps-0" for _, ps in seen)  # the account's own profile session, set server-side
        for no in ("/ui/api/overview", "/ui/api/manager/profiles", "/ui/api/power/shutdown", "/ui/api/webfiles",
                   "/ui/api/cloudx", "/ui/api/cloud/../manager/state", "/ui/api/terminal/open", "/ui/api/sync/keys"):
            assert await api(no) == 403, no
        acc.people["ann"] = ["cloud"]  # without "view" the module tiles are closed too
        assert await api("/ui/api/modules") == 403
        # the account is deleted: the browser is signed out at its next call
        del acc.people["ann"]
        assert await api("/ui/api/cloud/list") == 401
        assert (await req(ui, "/ui/caps", method="GET", bearer=tok))[0] == 401
    asyncio.run(run())


def test_permission_switches_open_only_their_own_part():
    from webui_server import account_api_allowed as ok
    assert ok("/v1/sync", ["pc"]) and not ok("/v1/sync", ["cloud"]) and not ok("/v1/sync", ["location"])
    assert ok("/v1/locator", ["location"]) and not ok("/v1/locator", ["pc"])
    assert not ok("/v1/locator/boost", ["location"], "POST")  # watching, not steering
    assert not ok("/v1/processes/4/kill", ["pc"], "POST") and not ok("/v1/power/off", ["pc"], "POST")
    assert not ok("/v1/sync", ["pc"], "POST")
    assert not ok("/v1/sync/../claude", ["pc"]) and not ok("/v1/claude", ["pc", "location"])
    assert ok("/v1/cloud/list", ["cloud"])  # the old switches are unchanged


def test_account_wrong_password_and_unknown_name_look_alike():
    async def run():
        ui = make(accounts=FakeAccounts())
        _, c1, _, _ = await req(ui, "/ui/challenge", {"account": "nobody"})
        _, c2, _, _ = await req(ui, "/ui/challenge", {"account": "nobody"})
        assert c1["salt"] == c2["salt"] and c1["label"] == "login"  # stable made-up salt
        assert (await req(ui, "/ui/login", await account_proof(ui, "ann", "wrong")))[0] == 401
        assert (await req(ui, "/ui/login", await account_proof(ui, "nobody", "annpw")))[0] == 401
        # an account proof is no good as the PC password, and the reverse
        p = await account_proof(ui, "ann", "annpw")
        assert (await req(ui, "/ui/login", {"cid": (await proof_for(ui))["cid"], "proof": p["proof"]}))[0] == 401
        assert ui.pending_alerts() == []
    asyncio.run(run())


def test_accounts_only_pc_without_web_password():
    async def run():
        acc = FakeAccounts()
        ui = WebUI("", TOK, "PC", accounts=acc)
        assert ui.claims("/") and ui.claims("/ui/challenge")
        _, _, _, body = await req(ui, "/", method="GET")
        assert b'data-mode="accounts"' in body
        # the PC sign-in is off: an empty password must not open it
        assert (await req(ui, "/ui/login", await proof_for(ui, "")))[0] == 401
        acc.enabled = False  # web_accounts = false
        assert not ui.claims("/")
        assert not WebUI("", TOK, "PC").claims("/")
        # no accounts helper: a made-up name still gets a challenge (nothing leaks), and the sign-in fails
        _u = make()
        _st, _c, _, _ = await req(_u, "/ui/challenge", {"account": "ann"})
        assert _st == 200 and _c["label"] == "login"
        assert (await req(_u, "/ui/login", {"cid": _c["cid"], "proof": "00"}))[0] == 401
        assert (await req(_u, "/ui/challenge", {}))[0] == 400  # a username is always needed
        # the manager's own username: only that name opens the PC password sign-in
        _st, _c, _, _ = await req(_u, "/ui/challenge", {"account": "ADMIN"})
        assert _st == 200 and _c["label"] == "web-login"
        _st, _c2, _, _ = await req(_u, "/ui/challenge", {"account": "boss"})
        assert _c2["label"] == "login" and _c2["salt"] != _c["salt"]
    asyncio.run(run())


def test_home_session_unchanged_and_new_web_password_keeps_account_sessions():
    async def run():
        ui = make(accounts=FakeAccounts())
        _, _, _, body = await req(ui, "/", method="GET")
        assert b'data-mode="both"' in body
        tok = await account_session(ui)
        ui._sessions["home"] = {"exp": 9e18, "acct": "", "ps": ""}
        assert (await req(ui, "/ui/api/overview", method="GET", bearer="home"))[1] == {"api": "/v1/overview"}
        ui._key_file = __import__("pathlib").Path("/nonexistent/web-password.json")
        ui._key_sig = (1, 1)
        ui._refresh()  # the web password was removed
        assert "home" not in ui._sessions and tok in ui._sessions
        await req(ui, "/ui/logout", bearer=tok)
        assert tok not in ui._sessions and ui.accounts.live == {}  # its profile session ends too
    asyncio.run(run())


def test_account_page_is_a_shell_without_data():
    async def run():
        ui = make(accounts=FakeAccounts())
        st, _, h, body = await req(ui, "/ui/account", method="GET")
        assert st == 200 and not __import__("re").search(rb"\bann\b", body) and b"nonce=" in body
    asyncio.run(run())


def test_shortcut_registry_is_static_and_safe():
    assert len(WEBUI_SHORTCUTS) == 9
    assert len({s["id"] for s in WEBUI_SHORTCUTS}) == len(WEBUI_SHORTCUTS)
    assert {s["href"] for s in WEBUI_SHORTCUTS} == {
        "/ui/chat", "/ui/code", "/ui/reader", "/ui/media", "/ui/screen",
        "/ui/camera", "/ui/sandbox", "/ui/filetools", "/ui/extras"}
    for s in WEBUI_SHORTCUTS:
        assert set(s) <= {"id", "href", "label", "desc", "gate"}
        assert s["href"].startswith("/ui/") and not s["href"].startswith("/ui/api/")
        assert "/v1" not in s["href"] and "://" not in s["href"]


def test_webui_shortcuts_filter_is_pure_and_caps_aware():
    all_on = webui_shortcuts({"library": {"books": True, "movies": True, "music": True,
                                          "manga": True, "youtube": True}, "secret_flag": 1})
    ids = {s["id"] for s in all_on}
    assert {"chat", "code", "reader", "media", "screen", "camera", "sandbox", "filetools", "extras"} <= ids
    assert all(set(s) == {"id", "href", "label", "desc"} for s in all_on)  # no caps keys or gate leak
    all_off = webui_shortcuts({"library": {"books": False, "movies": False, "music": False,
                                           "manga": False, "youtube": False}})
    assert not {"reader", "media"} & {s["id"] for s in all_off}
    assert "code" in {s["id"] for s in all_off}
    assert webui_shortcuts({"account": "ann", "perms": ["view"], "shortcuts": "stale"}) == []
    assert webui_shortcuts({"account": "", "library": {}}) == webui_shortcuts({})  # manager sign-in
    first = webui_shortcuts({})[0]
    first["href"] = "/evil"
    assert webui_shortcuts({})[0]["href"] == "/ui/chat"  # the registry was not mutated


def test_manager_caps_serve_safe_shortcuts_and_hrefs_are_real_routes():
    async def run():
        ui = WebUI("pw123", TOK, "PC", caps=lambda: {"claude": 1,
                   "library": {"books": True, "movies": True, "music": False, "manga": False, "youtube": False}})
        ui._sessions["mgr"] = {"exp": 9e18, "acct": "", "ps": ""}  # a manager-password session
        st, caps, _, _ = await req(ui, "/ui/caps", method="GET", bearer="mgr")
        assert st == 200
        shortcuts = caps["shortcuts"]
        assert {s["id"] for s in shortcuts} == {
            "chat", "code", "reader", "media", "screen", "camera", "sandbox", "filetools", "extras"}
        for s in shortcuts:
            assert s["href"].startswith("/ui/") and "://" not in s["href"] and "/v1" not in s["href"]
            assert (await req(ui, s["href"], method="GET"))[0] == 200, s["href"]
        assert (await req(ui, "/ui/app", method="GET"))[0] == 200  # the desktop mount
    asyncio.run(run())


def test_account_caps_have_no_shortcuts_and_no_opencode_proxy():
    async def run():
        ui = make(accounts=FakeAccounts())
        tok = await account_session(ui)
        st, caps, _, _ = await req(ui, "/ui/caps", method="GET", bearer=tok)
        assert st == 200 and caps["account"] == "ann" and "shortcuts" not in caps
        perms = ["view", "cloud", "media", "books"]
        assert not account_api_allowed("/v1/opencode/job", perms, "POST")
        assert not account_api_allowed("/v1/opencode/models", perms)
        assert not account_api_allowed("/v1/opencode/job/abc", perms)
    asyncio.run(run())


def test_code_shell_has_nonce_csp_and_no_inline_handlers():
    async def run():
        ui = WebUI("pw123", TOK, "PC")
        st, _, h, body = await req(ui, "/ui/code", method="GET")
        csp = h[b"content-security-policy"].decode()
        nonce = csp.split("'nonce-")[1].split("'")[0]
        assert st == 200 and "unsafe-inline" not in csp.split("script-src")[1].split(";")[0]
        assert f'nonce="{nonce}"'.encode() in body and b"<script>" not in body
        assert not re.search(rb"\bon[a-z]+\s*=", body)  # CSP-compatible: no inline event handlers
        assert b"/ui/api/opencode" in body
        assert b"127.0.0.1" not in body and b":4096" not in body and b"http://" not in body
    asyncio.run(run())


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} web-sign-in tests passed")
