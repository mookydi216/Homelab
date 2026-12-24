"""screen.py: one-time tickets and the WebSocket <-> TCP bridge."""
import asyncio

import screen
import screen_targets


def test_tor_is_a_controllable_screen_with_the_browser_permission():
    targets = screen_targets.build({}, "", 5900, 5912, 5911, 5913)
    assert targets["tor"] == ("127.0.0.1", 5913, "")
    assert "tor" in screen_targets.CONTROLLABLE
    assert screen_targets.permission("tor") == "browser"


def test_tickets_are_single_use_and_expire():
    now = [100.0]
    t = screen.ScreenTickets(ttl=60, clock=lambda: now[0])
    a = t.issue("127.0.0.1", 5900)
    assert t.take(a) == ("127.0.0.1", 5900) and t.take(a) is None
    b = t.issue("127.0.0.1", 5911)
    now[0] += 61
    assert t.take(b) is None and t.take("nope") is None


def test_bridge_pipes_both_ways():
    async def go():
        async def echo(r, w):
            w.write(b"RFB 003.008\n")
            w.write((await r.read(100)).upper())
            await w.drain()
            w.close()
        srv = await asyncio.start_server(echo, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        inbox: asyncio.Queue = asyncio.Queue()
        sent: list = []
        await inbox.put({"type": "websocket.connect"})

        async def send(m):
            sent.append(m)
        task = asyncio.create_task(screen.bridge(inbox.get, send, "127.0.0.1", port))
        await asyncio.sleep(0.2)
        await inbox.put({"type": "websocket.receive", "bytes": b"hello"})
        await asyncio.sleep(0.3)
        await inbox.put({"type": "websocket.disconnect"})
        await asyncio.wait_for(task, 3)
        srv.close()
        assert sent[0] == {"type": "websocket.accept"}
        data = b"".join(m["bytes"] for m in sent if m["type"] == "websocket.send")
        assert data == b"RFB 003.008\nHELLO"
    asyncio.run(go())


def test_bridge_refuses_when_nothing_listens():
    async def go():
        sent = []
        q: asyncio.Queue = asyncio.Queue()
        await q.put({"type": "websocket.connect"})

        async def send(m):
            sent.append(m)
        await screen.bridge(q.get, send, "127.0.0.1", 1)
        assert sent == [{"type": "websocket.close", "code": 1011}]
    asyncio.run(go())


def test_websocket_entry_needs_ticket_same_origin_and_secure_transport():
    from webui_server import WebUI

    async def go():
        async def echo(r, w):
            w.write(b"RFB 003.008\n")
            await w.drain()
            await asyncio.sleep(0.3)
            w.close()
        srv = await asyncio.start_server(echo, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        tickets = screen.ScreenTickets()
        ui = WebUI("pw12345678", "tok", "Homelab")
        ui.ws_take = tickets.take

        async def attempt(ticket, origin="https://pc.example", host="pc.example", scheme="https"):
            q: asyncio.Queue = asyncio.Queue()
            await q.put({"type": "websocket.connect"})
            sent: list = []

            async def send(m):
                sent.append(m)
            scope = {"type": "websocket", "path": "/ui/ws/screen", "scheme": scheme, "query_string": f"t={ticket}".encode(),
                     "headers": [(b"origin", origin.encode()), (b"host", host.encode()), (b"cf-ray", b"x")], "client": ("1.2.3.4", 1)}
            t = asyncio.create_task(ui.handle_ws(scope, q.get, send))
            await asyncio.sleep(0.15)
            await q.put({"type": "websocket.disconnect"})
            await asyncio.wait_for(t, 3)
            return sent
        assert (await attempt("nope"))[0]["type"] == "websocket.close"                       # no valid ticket
        assert (await attempt(tickets.issue("127.0.0.1", port), origin="https://evil.example"))[0]["type"] == "websocket.close"
        ok = await attempt(tickets.issue("127.0.0.1", port))
        assert ok[0]["type"] == "websocket.accept" and any(m.get("bytes") == b"RFB 003.008\n" for m in ok)
        srv.close()
    asyncio.run(go())


def test_targets_keep_loopback_and_add_only_a_configured_gaming_pc():
    from screen_targets import CONTROLLABLE, build, permission

    cfg = {"vnc_password": "local", "gaming_vnc_port": 5901, "gaming_vnc_password": "remote"}
    targets = build(cfg, "192.168.1.159", 5900, 5912, 5911)
    assert targets["pc"] == ("127.0.0.1", 5900, "local")
    assert targets["vm"] == ("127.0.0.1", 5911, "")
    assert targets["browser"] == ("127.0.0.1", 5912, "")
    assert targets["gaming"] == ("192.168.1.159", 5901, "remote")
    assert "gaming" not in build(cfg, "", 5900, 5912, 5911)
    assert permission("gaming") == "screen" and "gaming" not in CONTROLLABLE


def test_native_session_uses_the_remote_gaming_host(monkeypatch):
    import time

    import vnc_native

    class FakeSession:
        def __init__(self, port, password="", host="127.0.0.1"):
            self.args = (port, password, host)
            self.closed = False
            self.used = time.time()

        def close(self):
            self.closed = True

    monkeypatch.setattr(vnc_native, "Session", FakeSession)
    screens = vnc_native.Screens()
    got = screens.get("gaming", 5901, "remote", "192.168.1.159")
    assert got.args == (5901, "remote", "192.168.1.159")


def test_route_session_keeps_host_port_password_in_the_right_order(monkeypatch):
    import routes_screen

    seen = {}

    class FakeSession:
        closed = False

        def jpeg(self, width=1280, quality=70):
            return b"jpeg"

    def fake_get(key, port, password="", host="127.0.0.1"):
        seen["args"] = (key, port, password, host)
        return FakeSession()

    monkeypatch.setattr(routes_screen, "_targets", lambda: {"vm": ("127.0.0.1", 5911, "")})
    monkeypatch.setattr(routes_screen.screen_mod, "port_open", lambda port, host="127.0.0.1": True)
    monkeypatch.setattr(routes_screen._native, "get", fake_get)
    assert routes_screen._session("vm").jpeg() == b"jpeg"
    assert seen["args"] == ("vm", 5911, "", "127.0.0.1")


def test_bridge_names_a_subprotocol_only_when_the_browser_asked():
    async def run(sub):
        async def echo(r, w):
            w.write(b"RFB 003.008\n")
            await w.drain()
            w.close()
        srv = await asyncio.start_server(echo, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        inbox: asyncio.Queue = asyncio.Queue()
        sent: list = []
        await inbox.put({"type": "websocket.connect"})

        async def send(m):
            sent.append(m)
            if m["type"] == "websocket.close":
                await inbox.put({"type": "websocket.disconnect"})
        await asyncio.wait_for(screen.bridge(inbox.get, send, "127.0.0.1", port, subprotocol=sub), 5)
        srv.close()
        return sent[0]
    assert "subprotocol" not in asyncio.run(run(None))
    assert asyncio.run(run("binary"))["subprotocol"] == "binary"
