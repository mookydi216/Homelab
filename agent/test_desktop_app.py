"""The desktop-shaped browser shell (/ui/app) looks like the phone's five hubs and has no extra
approval prompt of its own. The normal web sign-in approval stays a server-side security boundary.
No live server, no network: the ASGI handler is called directly.
"""

import asyncio
import json

from webui_server import WebUI, login_proof

TOK = "tok" * 10


async def _call(ui: WebUI, method: str, path: str, body: dict | None = None) -> tuple[int, dict, bytes]:
    out: dict = {"status": 0, "body": b""}
    raw = json.dumps(body or {}).encode()

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]
        else:
            out["body"] = msg.get("body", b"")

    async def call_api(*_a, **_kw):
        raise AssertionError("the app shell must not call /v1 before sign-in")

    scope = {"type": "http", "method": method, "path": path,
             "headers": [(b"cf-ray", b"x")], "client": ("127.0.0.1", 1234), "scheme": "https"}
    await ui.handle(scope, receive, send, call_api)
    try:
        decoded = json.loads(out["body"] or b"{}")
    except ValueError:
        decoded = {}
    return out["status"], decoded, out["body"]


def test_ui_app_is_desktop_shaped_and_has_no_approval_prompt():
    async def run():
        st, _, raw = await _call(WebUI("pw123", TOK, "PC", approval=True), "GET", "/ui/app")
        assert st == 200
        page = raw.decode("utf-8")
        # the phone's five hubs, widened for a desktop window
        for label in ("Home", "Watch", "Read", "Files", "Server"):
            assert f'>{label}</button>' in page, label
        assert 'class="hubgrid"' in page and 'class="homegrid"' in page
        assert "min-width:1100px" in page
        # the shell reuses the /v1 routes the phone already has, through /ui/api
        for route in ("/sync", "/locator/summary", "/locator/locate", "/jellyfin/resume",
                      "/library/books", "/notes", "/webfiles", "/power/"):
            assert route in page, route
        # no extra desktop-page gate: this shell opens straight into the signed-in app
        for text in ("Approve this PC", "waiting for approval", "Code <span", "desktop-locked"):
            assert text not in page, text
    asyncio.run(run())


def test_web_sign_in_approval_boundary_is_still_there():
    """Removing the extra desktop prompt must not remove the manager's sign-in approval."""
    async def run():
        ui = WebUI("pw123", TOK, "PC", approval=True)
        st, challenge, _ = await _call(ui, "POST", "/ui/challenge", {"account": "admin"})
        assert st == 200
        proof = login_proof("pw123", bytes.fromhex(challenge["salt"]),
                            bytes.fromhex(challenge["challenge"]), challenge["it"])
        st, pending, _ = await _call(ui, "POST", "/ui/login", {"cid": challenge["cid"], "proof": proof})
        assert st == 202 and len(pending["code"]) == 4
        alerts = ui.pending_alerts()
        assert len(alerts) == 1 and alerts[0]["aid"].startswith("web:")
    asyncio.run(run())
