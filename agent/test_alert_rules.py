"""Alert rules and delivery (F8): rules, quiet hours, email through a small SMTP stand-in and Telegram
through an HTTP stand-in. Run: python test_alert_rules.py"""
from __future__ import annotations

import datetime as dt
import http.server
import json
import socketserver
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

import alert_rules
from alert_rules import Delivery, Rules, RuleError

TG_TOKEN = "123456:ABCdefGhIJKlmnoPQRstuVWxyz_12345"


class FakeSMTP:
    """Just enough SMTP (no TLS) to receive one message at a time."""

    def __init__(self) -> None:
        self.mails: list[str] = []
        fake = self

        class H(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                w = lambda s: self.wfile.write((s + "\r\n").encode())  # noqa: E731
                w("220 fake")
                data = False
                lines: list[str] = []
                while True:
                    line = self.rfile.readline().decode(errors="replace")
                    if not line:
                        return
                    if data:
                        if line.rstrip("\r\n") == ".":
                            data = False
                            fake.mails.append("".join(lines))
                            w("250 queued")
                        else:
                            lines.append(line)
                        continue
                    cmd = line[:4].upper()
                    if cmd in ("EHLO", "HELO"):
                        w("250 fake")
                    elif cmd == "DATA":
                        data, lines = True, []
                        w("354 go")
                    elif cmd == "QUIT":
                        w("221 bye")
                        return
                    else:
                        w("250 ok")

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]


class FakeTelegram:
    def __init__(self) -> None:
        self.messages: list[dict[str, str]] = []
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):  # noqa: ANN002
                pass

            def do_POST(self) -> None:  # noqa: N802
                body = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                ok = self.path == f"/bot{TG_TOKEN}/sendMessage"
                if ok:
                    fake.messages.append({k: v[0] for k, v in body.items()})
                self.send_response(200 if ok else 401); self.end_headers()
                self.wfile.write(json.dumps({"ok": ok}).encode())

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"


def test_rules_validate_and_mask() -> None:
    with tempfile.TemporaryDirectory() as d:
        r = Rules(Path(d) / "alerts.json", 90, 85)
        assert r.disk_limit("/") == 90 and r.temp_c == 85 and r.watches("db")
        r.update({"disk_percent": 85, "disks": {"/mnt/media": 98}, "temp_c": 80, "containers_off": ["test-box"],
                  "telegram": {"on": True, "token": TG_TOKEN, "chat_id": "42"}})
        assert r.disk_limit("/") == 85 and r.disk_limit("/mnt/media") == 98 and r.temp_c == 80 and not r.watches("test-box")
        pub = r.public()
        assert pub["telegram"]["token"] == alert_rules.MASK and TG_TOKEN not in json.dumps(pub)
        r.update({"telegram": {"on": True, "token": alert_rules.MASK, "chat_id": "42"}})
        assert r.state["telegram"]["token"] == TG_TOKEN  # kept
        for bad in ({"disk_percent": 20}, {"temp_c": 500}, {"disks": {"/": "lots"}}, {"quiet": {"on": True, "from": "25:00", "to": "07:00"}},
                    {"email": {"on": True, "host": "", "to": "x"}}, {"telegram": {"on": True, "token": "nope", "chat_id": "1"}},
                    {"email": {"tls": "maybe"}}):
            try:
                r.update(bad)
                raise AssertionError(bad)
            except RuleError:
                pass
        again = Rules(Path(d) / "alerts.json", 90, 85)
        assert again.disk_limit("/mnt/media") == 98 and again.state["telegram"]["token"] == TG_TOKEN  # saved


def test_quiet_hours() -> None:
    with tempfile.TemporaryDirectory() as d:
        r = Rules(Path(d) / "alerts.json")
        r.update({"quiet": {"on": True, "from": "22:00", "to": "07:00"}})
        at = lambda h, m=0: dt.datetime(2026, 10, 13, h, m)  # noqa: E731
        assert r.quiet_now(at(23)) and r.quiet_now(at(3)) and not r.quiet_now(at(7)) and not r.quiet_now(at(12))
        r.update({"quiet": {"on": True, "from": "13:00", "to": "14:30"}})
        assert r.quiet_now(at(14, 15)) and not r.quiet_now(at(14, 30))


def test_email_and_telegram_delivery() -> None:
    smtp, tg = FakeSMTP(), FakeTelegram()
    with tempfile.TemporaryDirectory() as d:
        r = Rules(Path(d) / "alerts.json")
        r.update({"email": {"on": True, "host": "127.0.0.1", "port": smtp.port, "tls": "none", "from": "pc@home",
                            "to": "me@example.com"},
                  "telegram": {"on": True, "token": TG_TOKEN, "chat_id": "42"},
                  "quiet": {"on": True, "from": "22:00", "to": "07:00", "urgent": True}})
        out = Delivery(r, "TestPC")
        out.telegram_api = tg.url
        assert out.test("email") == {"ok": True} and out.test("telegram") == {"ok": True}
        assert "TestPC: test" in smtp.mails[-1] and tg.messages[-1]["chat_id"] == "42"
        day, night = dt.datetime(2026, 10, 13, 12), dt.datetime(2026, 10, 13, 23)
        used = out.new_alerts([{"id": "d:/", "x": "Disk / is 95% full"}], day)
        assert sorted(used) == ["email", "telegram"]
        for _ in range(100):
            if len(smtp.mails) >= 3 and len(tg.messages) >= 2:
                break
            time.sleep(0.05)
        assert "Disk / is 95% full" in smtp.mails[-1] and "Disk / is 95% full" in tg.messages[-1]["text"]
        # at night: held, except a failing drive
        n = len(tg.messages)
        assert out.new_alerts([{"id": "wan", "x": "Internet is down"}], night) == []
        assert out.new_alerts([{"id": "smart:sda", "x": "Drive sda is failing"}], night) == ["email", "telegram"]
        time.sleep(0.5)
        assert len(tg.messages) == n + 1 and "failing" in tg.messages[-1]["text"]
        out.new_alerts([{"id": "temp", "x": "Temperature 90°C"}], day)  # morning: the held one comes along
        time.sleep(0.5)
        assert "Internet is down" in tg.messages[-1]["text"] and "Temperature" in tg.messages[-1]["text"]
        # nothing new in the morning: the night's alerts are still sent, once
        assert out.new_alerts([{"id": "wan2", "x": "Internet is down again"}], night) == [] and out.new_alerts([], night) == []
        assert out.new_alerts([], day) == ["email", "telegram"] and out.new_alerts([], day) == []
        time.sleep(0.5)
        assert "Internet is down again" in tg.messages[-1]["text"]
        # a wrong token: the test says so, without showing the token
        r.state["telegram"]["token"] = "999999:WrongWrongWrongWrongWrong"
        res = out.test("telegram")
        assert not res["ok"] and "Wrong" not in res["error"], res
        assert any(not s["ok"] for s in out.sent)


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(tests)}/{len(tests)} alert-rule tests passed")
