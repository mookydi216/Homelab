"""Alert rules and delivery (F8), set from Manager → Alerts.

Rules: how full a disk may get (one limit for all, plus per-disk limits), the temperature limit, which
containers to watch, and quiet hours. Delivery: besides the apps' own notifications, new alerts can go
out by email (SMTP), a Telegram bot and/or WhatsApp (2026-12-07: the owner's own WhatsApp through the
WAHA gateway of routes_whatsapp.py; they land in the "message yourself" chat), with retries. During quiet hours nothing is delivered
(except failing drives, if chosen); the alerts still show in the apps.

Kept in alerts.json beside config.toml (readable by the agent's account only): the SMTP password and
the bot token are never sent back to a phone.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import smtplib
import ssl
import threading
import time
import urllib.parse
import urllib.request
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable

import jsonfile

MASK = "•••"
SECRETS = (("email", "password"), ("telegram", "token"))
URGENT = ("smart:", "freeze:")  # failing / frozen drives can come through quiet hours
RETRIES = (5, 30, 120)  # seconds between tries


class RuleError(ValueError):
    pass


def is_urgent(alert_id: str) -> bool:
    """Whether an alert may be delivered during quiet hours (failing / frozen drives)."""
    return str(alert_id or "").startswith(URGENT)


def quiet_text(q: dict[str, Any]) -> str:
    """Plain-language quiet hours for a settings card: 'Quiet 22:00-07:00 (urgent alerts still sent)'."""
    if not q.get("on"):
        return "Quiet hours off"
    extra = " (urgent alerts still sent)" if q.get("urgent") else " (all alerts held)"
    return f"Quiet {q.get('from', '22:00')}-{q.get('to', '07:00')}{extra}"


def channels(state: dict[str, Any]) -> dict[str, Any]:
    """Which delivery channels are on, for a settings status card."""
    email, telegram, wa = state.get("email") or {}, state.get("telegram") or {}, state.get("whatsapp") or {}
    ch = [name for name, on in (("email", email.get("on")), ("telegram", telegram.get("on")), ("whatsapp", wa.get("on"))) if on]
    return {"email": bool(email.get("on")), "telegram": bool(telegram.get("on")), "whatsapp": bool(wa.get("on")),
            "count": len(ch), "line": ", ".join(ch) if ch else "in-app only"}


def delivery_line(sent: list[dict[str, Any]]) -> str:
    """The last delivery result as one line for a settings screen."""
    if not sent:
        return "nothing sent yet"
    last = sent[-1]
    verb = "sent" if last.get("ok") else "failed"
    return f"last {last.get('via', '?')} {verb}" + (f": {last.get('detail')}" if last.get("detail") else "")


def limit_text(state: dict[str, Any]) -> str:
    """The current limits as one line: 'Disks 90%, temperature 85 °C'."""
    return f"Disks {state.get('disk_percent', 90)}%, temperature {state.get('temp_c', 85)} °C"


def _hhmm(s: Any) -> str:
    s = str(s or "").strip()
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", s):
        raise RuleError(f"times look like 22:30, not '{s}'")
    return s


def defaults(disk_percent: int = 90, temp_c: int = 85) -> dict[str, Any]:
    return {"disk_percent": disk_percent, "disks": {}, "temp_c": temp_c, "containers_off": [],
            "quiet": {"on": False, "from": "22:00", "to": "07:00", "urgent": True},
            "email": {"on": False, "host": "", "port": 587, "tls": "starttls", "user": "", "password": "",
                      "from": "", "to": ""},
            "telegram": {"on": False, "token": "", "chat_id": ""},
            "whatsapp": {"on": False}}  # no secrets: the gateway and the owner's number live in config.toml [whatsapp]


class Rules:
    def __init__(self, path: str | os.PathLike[str], disk_percent: int = 90, temp_c: int = 85,
                 protect: Callable[[Path], None] = lambda p: None) -> None:
        self.path = Path(path)
        self.protect = protect
        self.base = defaults(disk_percent, temp_c)
        self._lock = threading.Lock()
        try:
            saved = json.loads(self.path.read_text())
        except (OSError, ValueError):
            saved = {}
        self.state = self._merge(saved)

    def _merge(self, saved: dict[str, Any]) -> dict[str, Any]:
        out = json.loads(json.dumps(self.base))
        for k, v in saved.items():
            if isinstance(out.get(k), dict) and isinstance(v, dict) and k != "disks":
                out[k].update(v)
            elif k in out:
                out[k] = v
        return out

    # ------------------------------------------------------------------ reading
    def disk_limit(self, mount: str) -> int:
        return int(self.state["disks"].get(mount, self.state["disk_percent"]))

    @property
    def temp_c(self) -> int:
        return int(self.state["temp_c"])

    def watches(self, container: str) -> bool:
        return container not in self.state["containers_off"]

    def quiet_now(self, now: dt.datetime | None = None) -> bool:
        q = self.state["quiet"]
        if not q.get("on"):
            return False
        t = (now or dt.datetime.now()).strftime("%H:%M")
        a, b = q["from"], q["to"]
        return a <= t < b if a <= b else (t >= a or t < b)  # 22:00-07:00 wraps midnight

    def public(self) -> dict[str, Any]:
        out = json.loads(json.dumps(self.state))
        for sect, key in SECRETS:
            if out[sect].get(key):
                out[sect][key] = MASK
        return out

    # ------------------------------------------------------------------ editing
    def update(self, new: dict[str, Any]) -> dict[str, Any]:
        """Check and save rules from the phone. A secret left empty or sent back as ••• keeps its value."""
        cur = self.state
        merged = self._merge({**cur, **{k: v for k, v in new.items() if k in self.base}})
        for sect, key in SECRETS:
            if merged[sect].get(key) in ("", MASK, None):
                merged[sect][key] = cur[sect].get(key, "")
        try:
            merged["disk_percent"] = int(merged["disk_percent"])
            merged["temp_c"] = int(merged["temp_c"])
            merged["disks"] = {str(m)[:200]: int(p) for m, p in dict(merged["disks"]).items()}
            merged["email"]["port"] = int(merged["email"]["port"])
        except (TypeError, ValueError):
            raise RuleError("limits are whole numbers") from None
        if not all(50 <= p <= 100 for p in [merged["disk_percent"], *merged["disks"].values()]):
            raise RuleError("disk limits are 50 to 100 %")
        if not 40 <= merged["temp_c"] <= 120:
            raise RuleError("the temperature limit is 40 to 120 °C")
        merged["containers_off"] = sorted({str(c)[:120] for c in merged["containers_off"]})
        merged["quiet"] = {"on": bool(merged["quiet"].get("on")), "from": _hhmm(merged["quiet"].get("from")),
                           "to": _hhmm(merged["quiet"].get("to")), "urgent": bool(merged["quiet"].get("urgent", True))}
        e = merged["email"]
        if e["tls"] not in ("starttls", "ssl", "none"):
            raise RuleError("email security is starttls, ssl or none")
        e["on"] = bool(e["on"])
        if e["on"] and not (e["host"] and "@" in str(e["to"]) and 0 < e["port"] < 65536):
            raise RuleError("email needs a server, a port and an address to send to")
        t = merged["telegram"]
        t["on"] = bool(t["on"])
        if t["on"] and not (re.fullmatch(r"\d+:[\w-]{20,}", str(t["token"])) and re.fullmatch(r"-?\d+|@\w+", str(t["chat_id"]))):
            raise RuleError("Telegram needs the bot token from @BotFather and your chat id")
        merged["whatsapp"] = {"on": bool(merged["whatsapp"].get("on"))}
        with self._lock:
            self.state = merged
            jsonfile.save(self.path, merged, indent=1, private=False)
            self.protect(self.path)
        return self.public()


class Delivery:
    """Sends new alerts by email / Telegram / WhatsApp, in the background, with a few retries.

    WhatsApp goes through `whatsapp_send(text)`, which server_app sets to the WAHA gateway (owner's own chat);
    left None, WhatsApp delivery fails with a plain reason instead of crashing."""

    telegram_api = "https://api.telegram.org"  # tests point this at a stand-in

    def __init__(self, rules: Rules, server_name: str = "Homelab") -> None:
        self.rules = rules
        self.name = server_name
        self.sent: list[dict[str, Any]] = []   # recent results, newest last (for the phone)
        self.held: list[dict[str, str]] = []   # alerts that came during quiet hours
        self.whatsapp_send: Callable[[str], None] | None = None

    def _record(self, channel: str, ok: bool, detail: str = "") -> None:
        self.sent = (self.sent + [{"t": int(time.time()), "via": channel, "ok": ok, "detail": detail[:200]}])[-20:]

    def new_alerts(self, alerts: list[dict[str, str]], now: dt.datetime | None = None) -> list[str]:
        """Deliver these new alerts (respecting quiet hours). Returns the channels used."""
        if not alerts and not self.held:
            return []
        if self.rules.quiet_now(now):
            urgent = [a for a in alerts if self.rules.state["quiet"]["urgent"] and a["id"].startswith(URGENT)]
            self.held += [a for a in alerts if a not in urgent]
            alerts = urgent
            if not alerts:
                return []
        elif self.held:  # quiet hours are over: what came in meanwhile, in one message (the monitor calls this every pass)
            alerts, self.held = self.held + alerts, []
        text = "\n".join("• " + a["x"] for a in alerts[:20]) + (f"\n… and {len(alerts) - 20} more" if len(alerts) > 20 else "")
        return self.send(f"{self.name}: {len(alerts)} new alert" + ("s" if len(alerts) > 1 else ""), text)

    def send(self, subject: str, text: str, wait: bool = False) -> list[str]:
        used = []
        for channel, fn in (("email", self._email), ("telegram", self._telegram), ("whatsapp", self._whatsapp)):
            if self.rules.state[channel]["on"]:
                used.append(channel)
                th = threading.Thread(target=self._with_retries, args=(channel, fn, subject, text, 0 if wait else len(RETRIES)),
                                      daemon=True)
                th.start()
                if wait:
                    th.join(40)
        return used

    def test(self, channel: str) -> dict[str, Any]:
        """The Test button: send one message now and say how it went."""
        fn = {"email": self._email, "telegram": self._telegram, "whatsapp": self._whatsapp}.get(channel)
        if fn is None:
            raise RuleError("channel is email, telegram or whatsapp")
        try:
            fn(f"{self.name}: test", "This is a test from your Homelab server. Alerts will arrive like this.")
            self._record(channel, True, "test")
            return {"ok": True}
        except Exception as e:  # noqa: BLE001
            self._record(channel, False, f"test: {e}")
            return {"ok": False, "error": _clean(str(e), self.rules)}

    def _with_retries(self, channel: str, fn: Callable[[str, str], None], subject: str, text: str, retries: int) -> None:
        for i in range(retries + 1):
            try:
                fn(subject, text)
                self._record(channel, True)
                return
            except Exception as e:  # noqa: BLE001
                if i == retries:
                    self._record(channel, False, _clean(str(e), self.rules))
                    return
                time.sleep(RETRIES[min(i, len(RETRIES) - 1)])

    def _email(self, subject: str, text: str) -> None:
        e = self.rules.state["email"]
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = subject, e["from"] or e["user"] or f"homelab@{e['host']}", e["to"]
        msg.set_content(text)
        ctx = ssl.create_default_context()
        if e["tls"] == "ssl":
            smtp: smtplib.SMTP = smtplib.SMTP_SSL(e["host"], e["port"], timeout=20, context=ctx)
        else:
            smtp = smtplib.SMTP(e["host"], e["port"], timeout=20)
        with smtp:
            if e["tls"] == "starttls":
                smtp.starttls(context=ctx)
            if e["user"]:
                smtp.login(e["user"], e["password"])
            smtp.send_message(msg)

    def _telegram(self, subject: str, text: str) -> None:
        t = self.rules.state["telegram"]
        body = urllib.parse.urlencode({"chat_id": t["chat_id"], "text": f"{subject}\n{text}"}).encode()
        req = urllib.request.Request(f"{self.telegram_api}/bot{t['token']}/sendMessage", data=body, method="POST")
        with urllib.request.urlopen(req, timeout=15) as r:
            if not json.loads(r.read() or b"{}").get("ok"):
                raise RuntimeError("Telegram said no")

    def _whatsapp(self, subject: str, text: str) -> None:
        if self.whatsapp_send is None:
            raise RuntimeError("WhatsApp is not set up on the server (link it under Assistant > WhatsApp)")
        self.whatsapp_send(f"*{subject}*\n{text}")


def _clean(text: str, rules: Rules) -> str:
    """Never echo a secret back in an error message."""
    for sect, key in SECRETS:
        v = rules.state[sect].get(key)
        if v:
            text = text.replace(v, MASK)
    return text
