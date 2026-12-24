"""Email manager (owner 2026-12-07: "add email manager and etc to homelab server").

The server connects to the owner's own mailboxes over IMAP (+ SMTP to send) - Gmail, Outlook, iCloud, Yahoo or any
provider - with an app password. Kept in mail.json beside config.toml (owner-only file); passwords never go back to a
phone. Only headers and the text part are fetched (no images, no attachments unless asked), so it is light on data.

What it does: list a folder (newest first, with who / subject / date / unread / starred / "newsletter"), search, read
one message as clean text, mark read/unread, star, archive, delete (to the provider's Trash), move, reply / send,
unread counts for Home, and a clean-up view: the senders filling the inbox, with one-tap unsubscribe (the standard
List-Unsubscribe header, RFC 8058 one-click when offered) and archive/delete everything from one sender.

Pure helpers are at the top (tested in test_mailbox.py); network code in `Mailbox`.
"""

from __future__ import annotations

import email
import email.errors
import email.header
import email.utils
import html
import imaplib
import json
import os
import re
import smtplib
import ssl
import threading
import time
import urllib.request
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable

import jsonfile

PRESETS: dict[str, dict[str, Any]] = {
    "gmail": {"imap": "imap.gmail.com", "smtp": "smtp.gmail.com", "smtp_port": 587, "archive": "[Gmail]/All Mail", "trash": "[Gmail]/Trash",
              "help": "Google account > Security > 2-Step Verification > App passwords"},
    "outlook": {"imap": "outlook.office365.com", "smtp": "smtp.office365.com", "smtp_port": 587, "archive": "Archive", "trash": "Deleted Items",
                "help": "Microsoft account > Security > Advanced security options > App passwords"},
    "icloud": {"imap": "imap.mail.me.com", "smtp": "smtp.mail.me.com", "smtp_port": 587, "archive": "Archive", "trash": "Deleted Messages",
               "help": "appleid.apple.com > Sign-In and Security > App-Specific Passwords"},
    "yahoo": {"imap": "imap.mail.yahoo.com", "smtp": "smtp.mail.yahoo.com", "smtp_port": 587, "archive": "Archive", "trash": "Trash",
              "help": "Yahoo account > Account security > Generate app password"},
    "sapo": {"imap": "imap.sapo.pt", "smtp": "smtp.sapo.pt", "smtp_port": 587, "archive": "Archive", "trash": "Trash", "help": "your SAPO password"},
    "other": {"imap": "", "smtp": "", "smtp_port": 587, "archive": "Archive", "trash": "Trash", "help": "your provider's IMAP settings"},
}
MASK = "•••"


class MailError(ValueError):
    pass


# ---------------------------------------------------------------- pure helpers
def guess_provider(address: str) -> str:
    dom = address.rsplit("@", 1)[-1].lower()
    if dom in ("gmail.com", "googlemail.com"):
        return "gmail"
    if dom in ("outlook.com", "hotmail.com", "live.com", "msn.com", "outlook.pt", "hotmail.pt"):
        return "outlook"
    if dom in ("icloud.com", "me.com", "mac.com"):
        return "icloud"
    if dom.startswith("yahoo."):
        return "yahoo"
    if dom == "sapo.pt":
        return "sapo"
    return "other"


def _to_text(data: bytes, charset: str | None) -> str:
    try:
        return data.decode(charset or "utf-8", errors="replace")
    except LookupError:   # a charset Python does not know
        return data.decode("utf-8", errors="replace")


def decode(value: Any) -> str:  # noqa: ANN401
    """A header as plain text ("=?utf-8?q?...?=" pieces decoded)."""
    if value is None:
        return ""
    out = []
    try:
        parts = email.header.decode_header(str(value))
    except email.errors.HeaderParseError:   # broken base64, usual in spam: show it as it is
        parts = [(str(value), None)]
    for part, enc in parts:
        out.append(_to_text(part, enc) if isinstance(part, bytes) else part)
    return " ".join("".join(out).split())


def sender(value: str) -> tuple[str, str]:
    """'"Ana" <ana@x.pt>' -> ("Ana", "ana@x.pt")."""
    # split first, decode after: "=?utf-8?q?Silva=2C_Ana?= <ana@x.pt>" decoded first has a comma, which ends an address
    name, addr = email.utils.parseaddr(str(value))
    name = decode(name)
    return (name or addr.split("@")[0], addr.lower())


def html_to_text(h: str) -> str:
    h = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", " ", h)
    h = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</h\d>|</li>", "\n", h)
    h = re.sub(r"(?i)<a [^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", lambda m: f"{m.group(2)} ({m.group(1)})" if m.group(1).startswith("http") and m.group(1) not in m.group(2) else m.group(2), h)
    h = re.sub(r"<[^>]+>", " ", h)
    h = html.unescape(h)
    lines = [" ".join(line.split()) for line in h.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def body_text(msg: email.message.Message, limit: int = 60_000) -> tuple[str, list[dict[str, Any]]]:
    """The readable text of a message (plain part, else the HTML part as text) and its attachments (name, size)."""
    plain, rich, files = "", "", []
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.is_multipart():
            continue
        disp = str(part.get("Content-Disposition") or "").lower()
        name = decode(part.get_filename() or "")
        if name or disp.startswith("attachment"):
            files.append({"name": name or "attachment", "type": part.get_content_type(),
                          "size": len(part.get_payload(decode=True) or b"")})
            continue
        payload = part.get_payload(decode=True) or b""
        text = _to_text(payload, part.get_content_charset())
        if part.get_content_type() == "text/plain" and not plain:
            plain = text
        elif part.get_content_type() == "text/html" and not rich:
            rich = text
    out = plain.strip() or html_to_text(rich)
    return out[:limit], files


def unsubscribe_of(header: str, post_header: str = "") -> dict[str, str]:
    """List-Unsubscribe -> {"url": https link, "mailto": address, "one_click": "1" if RFC 8058}."""
    out: dict[str, str] = {}
    for item in re.findall(r"<([^>]+)>", header or ""):
        if item.lower().startswith("https://") and "url" not in out:
            out["url"] = item
        elif item.lower().startswith("mailto:") and "mailto" not in out:
            out["mailto"] = item[7:]
    if out.get("url") and "one-click" in (post_header or "").lower():
        out["one_click"] = "1"
    return out


def kind_of(headers: dict[str, str]) -> str:
    """newsletter (has List-Unsubscribe / List-Id / bulk precedence), notification (noreply senders) or person."""
    if headers.get("list-unsubscribe") or headers.get("list-id") or headers.get("precedence", "").lower() in ("bulk", "list"):
        return "newsletter"
    if re.search(r"no-?reply|notifications?@|mailer-daemon|donotreply", headers.get("from", ""), re.I):
        return "notification"
    return "person"


def imap_quote(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


# ---------------------------------------------------------------- accounts
class Accounts:
    def __init__(self, path: str | os.PathLike[str], protect: Callable[[Path], None] = lambda p: None) -> None:
        self.path = Path(path)
        self.protect = protect
        self._lock = threading.Lock()
        try:
            self.items: list[dict[str, Any]] = json.loads(self.path.read_text()).get("accounts", [])
        except (OSError, ValueError):
            self.items = []

    def _save(self) -> None:
        jsonfile.save(self.path, {"accounts": self.items}, indent=1)     # passwords: never readable by others, not even for a moment
        self.protect(self.path)

    def public(self) -> list[dict[str, Any]]:
        return [{**a, "password": MASK if a.get("password") else ""} for a in self.items]

    def get(self, aid: str) -> dict[str, Any]:
        for a in self.items:
            if a["id"] == aid:
                return a
        raise KeyError(aid)

    def save(self, body: dict[str, Any]) -> dict[str, Any]:
        address = str(body.get("address") or "").strip().lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", address):
            raise MailError("type the full email address")
        provider = str(body.get("provider") or guess_provider(address))
        preset = PRESETS.get(provider, PRESETS["other"])
        aid = str(body.get("id") or re.sub(r"[^a-z0-9]+", "-", address)).strip("-")[:60]
        old = next((a for a in self.items if a["id"] == aid), {})
        pw = str(body.get("password") or "")
        if pw in ("", MASK):
            pw = old.get("password", "")
        acct = {"id": aid, "address": address, "name": str(body.get("name") or old.get("name") or "")[:60], "provider": provider,
                "imap": str(body.get("imap") or old.get("imap") or preset["imap"]), "imap_port": int(body.get("imap_port") or old.get("imap_port") or 993),
                "smtp": str(body.get("smtp") or old.get("smtp") or preset["smtp"]), "smtp_port": int(body.get("smtp_port") or old.get("smtp_port") or preset["smtp_port"]),
                "user": str(body.get("user") or old.get("user") or address), "password": pw,
                "archive": str(body.get("archive") or old.get("archive") or preset["archive"]),
                "trash": str(body.get("trash") or old.get("trash") or preset["trash"]),
                "alerts": bool(body.get("alerts", old.get("alerts", False)))}
        if not acct["imap"] or not acct["password"]:
            raise MailError("the IMAP server and an app password are needed")
        with self._lock:
            self.items = [a for a in self.items if a["id"] != aid] + [acct]
            self._save()
        return {**acct, "password": MASK}

    def put_back(self, acct: dict[str, Any]) -> None:
        """The account as it was, after a change that turned out not to work."""
        with self._lock:
            self.items = [acct if a["id"] == acct["id"] else a for a in self.items]
            self._save()

    def remove(self, aid: str) -> bool:
        with self._lock:
            n = len(self.items)
            self.items = [a for a in self.items if a["id"] != aid]
            self._save()
            return len(self.items) < n


# ---------------------------------------------------------------- one mailbox
class Mailbox:
    """One IMAP connection per call (simple and robust; IMAP logins are fast)."""

    def __init__(self, acct: dict[str, Any]) -> None:
        self.a = acct

    def _imap(self) -> imaplib.IMAP4_SSL:
        try:
            m = imaplib.IMAP4_SSL(self.a["imap"], int(self.a.get("imap_port") or 993), ssl_context=ssl.create_default_context(), timeout=25)
        except imaplib.IMAP4.error as e:
            raise MailError(f"{self.a['address']}: {str(e)[:120]}") from None
        try:
            m.login(self.a["user"], self.a["password"])
            return m
        except imaplib.IMAP4.error as e:
            m.shutdown()
            raise MailError(f"{self.a['address']}: the provider refused the login ({str(e)[:80]}). Use an app password: "
                            + PRESETS.get(self.a.get("provider", "other"), PRESETS["other"])["help"]) from None

    def folders(self) -> list[str]:
        m = self._imap()
        try:
            _, rows = m.list()
            out = []
            for r in rows or []:
                line = r.decode(errors="replace") if isinstance(r, bytes) else str(r)
                if "\\Noselect" in line:
                    continue
                name = re.findall(r'"([^"]*)"\s*$|\s(\S+)$', line)
                if name:
                    out.append(name[-1][0] or name[-1][1])
            return out
        finally:
            _logout(m)

    def list(self, folder: str = "INBOX", q: str = "", limit: int = 50, before_uid: int = 0, only: str = "") -> dict[str, Any]:
        m = self._imap()
        try:
            _select(m, folder, readonly=True)
            words, crit = q.strip(), ["UNSEEN"] if only == "unread" else []
            if words.isascii():
                if words:
                    crit += ["OR", "OR", "SUBJECT", imap_quote(words), "FROM", imap_quote(words), "BODY", imap_quote(words)]
                _, data = m.uid("SEARCH", None, *(crit or ["ALL"]))
            else:   # accents only travel as a literal, and imaplib sends one per command, at its end: TEXT = headers and body
                m.literal = words.encode()
                _, data = m.uid("SEARCH", "CHARSET", "UTF-8", *crit, "TEXT")
            uids = [int(u) for u in (data[0] or b"").split()]
            if before_uid:
                uids = [u for u in uids if u < before_uid]
            uids = sorted(uids)[-max(1, min(limit, 200)):][::-1]
            items = self._headers(m, uids)
            return {"folder": folder, "items": items, "more": len(uids) == limit}
        finally:
            _logout(m)

    def _headers(self, m: imaplib.IMAP4_SSL, uids: list[int]) -> list[dict[str, Any]]:
        if not uids:
            return []
        fields = "FROM SUBJECT DATE LIST-UNSUBSCRIBE LIST-UNSUBSCRIBE-POST LIST-ID PRECEDENCE MESSAGE-ID"
        _, data = m.uid("FETCH", ",".join(map(str, uids)), f"(UID FLAGS RFC822.SIZE BODY.PEEK[HEADER.FIELDS ({fields})])")
        rows: dict[int, dict[str, Any]] = {}
        for part in data or []:
            if not isinstance(part, tuple):
                continue
            meta = part[0].decode(errors="replace")
            uid = int(re.search(r"UID (\d+)", meta).group(1)) if re.search(r"UID (\d+)", meta) else 0
            flags = re.search(r"FLAGS \(([^)]*)\)", meta)
            size = re.search(r"RFC822\.SIZE (\d+)", meta)
            h = email.message_from_bytes(part[1])
            hd = {k.lower(): decode(v) for k, v in h.items()}
            name, addr = sender(h.get("From", ""))
            try:
                ts = email.utils.parsedate_to_datetime(h.get("Date", "")).timestamp()
            except (TypeError, ValueError):
                ts = 0.0
            fl = (flags.group(1) if flags else "")
            rows[uid] = {"uid": uid, "from": name, "addr": addr, "subject": decode(h.get("Subject", "")) or "(no subject)", "ts": ts,
                         "unread": "\\Seen" not in fl, "starred": "\\Flagged" in fl, "size": int(size.group(1)) if size else 0,
                         "kind": kind_of(hd), "unsubscribe": unsubscribe_of(hd.get("list-unsubscribe", ""), hd.get("list-unsubscribe-post", ""))}
        return [rows[u] for u in uids if u in rows]

    def read(self, folder: str, uid: int, mark_read: bool = True) -> dict[str, Any]:
        m = self._imap()
        try:
            _select(m, folder, readonly=not mark_read)
            _, data = m.uid("FETCH", str(uid), "(BODY.PEEK[])" if not mark_read else "(BODY[])")
            raw = next((p[1] for p in data or [] if isinstance(p, tuple)), None)
            if raw is None:
                raise MailError("that message is gone")
            msg = email.message_from_bytes(raw)
            text, files = body_text(msg)
            name, addr = sender(msg.get("From", ""))
            hd = {k.lower(): decode(v) for k, v in msg.items()}
            return {"uid": uid, "from": name, "addr": addr, "to": decode(msg.get("To", "")), "cc": decode(msg.get("Cc", "")),
                    "subject": decode(msg.get("Subject", "")), "date": decode(msg.get("Date", "")), "text": text, "attachments": files,
                    "message_id": msg.get("Message-ID", ""), "kind": kind_of(hd),
                    "unsubscribe": unsubscribe_of(hd.get("list-unsubscribe", ""), hd.get("list-unsubscribe-post", ""))}
        finally:
            _logout(m)

    def act(self, folder: str, uids: list[int], action: str) -> int:
        """read | unread | star | unstar | archive | delete | move:<folder>."""
        if not uids:
            return 0
        m = self._imap()
        try:
            _select(m, folder)
            ids = ",".join(str(int(u)) for u in uids)
            if action in ("read", "unread"):
                m.uid("STORE", ids, "+FLAGS" if action == "read" else "-FLAGS", "(\\Seen)")
            elif action in ("star", "unstar"):
                m.uid("STORE", ids, "+FLAGS" if action == "star" else "-FLAGS", "(\\Flagged)")
            elif action in ("archive", "delete") or action.startswith("move:"):
                dest = self.a["archive"] if action == "archive" else self.a["trash"] if action == "delete" else action[5:]
                if self.a.get("provider") == "gmail" and action == "archive":
                    moved = False   # Gmail: leaving the Inbox label = archived
                else:
                    try:
                        moved = m.uid("MOVE", ids, imap_quote(dest))[0] == "OK"
                    except imaplib.IMAP4.error:   # a server without MOVE
                        moved = False
                    if not moved and m.uid("COPY", ids, imap_quote(dest))[0] != "OK":
                        # never go on to delete what was not copied
                        raise MailError(f"no folder called {dest}: nothing was moved. Set the right folder in the account's settings")
                if not moved:
                    m.uid("STORE", ids, "+FLAGS", "(\\Deleted)")
                    m.expunge()
            else:
                raise MailError("unknown action")
            return len(uids)
        finally:
            _logout(m)

    def senders(self, folder: str = "INBOX", scan: int = 400) -> list[dict[str, Any]]:
        """Who fills this folder: the last `scan` messages grouped by sender, biggest first."""
        m = self._imap()
        try:
            _select(m, folder, readonly=True)
            _, data = m.uid("SEARCH", None, "ALL")
            uids = sorted(int(u) for u in (data[0] or b"").split())[-scan:]
            groups: dict[str, dict[str, Any]] = {}
            for chunk in range(0, len(uids), 100):
                for it in self._headers(m, uids[chunk:chunk + 100]):
                    g = groups.setdefault(it["addr"], {"addr": it["addr"], "from": it["from"], "count": 0, "unread": 0,
                                                       "uids": [], "unsubscribe": {}, "kind": it["kind"]})
                    g["count"] += 1
                    g["unread"] += 1 if it["unread"] else 0
                    g["uids"].append(it["uid"])
                    g["unsubscribe"] = g["unsubscribe"] or it["unsubscribe"]
            return sorted(groups.values(), key=lambda g: -g["count"])[:60]
        finally:
            _logout(m)

    def unread(self, folder: str = "INBOX") -> int:
        m = self._imap()
        try:
            typ, data = m.status(imap_quote(folder), "(UNSEEN)")
            got = re.search(r"UNSEEN (\d+)", (data[0] or b"").decode(errors="replace")) if typ == "OK" else None
            return int(got.group(1)) if got else 0
        finally:
            _logout(m)

    def send(self, to: str, subject: str, text: str, in_reply_to: str = "", cc: str = "") -> None:
        msg = EmailMessage()
        msg["From"] = email.utils.formataddr((self.a.get("name") or "", self.a["address"]))
        msg["To"], msg["Subject"] = to, subject
        if cc:
            msg["Cc"] = cc
        if in_reply_to:
            msg["In-Reply-To"] = msg["References"] = in_reply_to
        msg["Date"] = email.utils.formatdate(localtime=True)
        msg["Message-ID"] = email.utils.make_msgid(domain=self.a["address"].split("@")[-1])
        msg.set_content(text)
        ctx = ssl.create_default_context()
        port = int(self.a.get("smtp_port") or 587)
        smtp: smtplib.SMTP = smtplib.SMTP_SSL(self.a["smtp"], port, timeout=25, context=ctx) if port == 465 else smtplib.SMTP(self.a["smtp"], port, timeout=25)
        with smtp:
            if port != 465:
                smtp.starttls(context=ctx)
            smtp.login(self.a["user"], self.a["password"])
            smtp.send_message(msg)


def unsubscribe(info: dict[str, str], acct: dict[str, Any]) -> str:
    """Do the sender's own unsubscribe: RFC 8058 one-click POST, else a mail to their unsubscribe address, else the link."""
    if info.get("url") and info.get("one_click"):
        req = urllib.request.Request(info["url"], data=b"List-Unsubscribe=One-Click", method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "Homelab"})
        with urllib.request.urlopen(req, timeout=20):
            return "unsubscribed"
    if info.get("mailto"):
        addr = info["mailto"].split("?")[0]
        subj = re.search(r"subject=([^&]+)", info["mailto"])
        Mailbox(acct).send(addr, urllib.request.unquote(subj.group(1)) if subj else "unsubscribe", "unsubscribe")
        return "unsubscribe email sent"
    if info.get("url"):
        return "open:" + info["url"]   # needs a click on the sender's page
    raise MailError("this sender gives no unsubscribe link")


def _select(m: imaplib.IMAP4_SSL, folder: str, readonly: bool = False) -> None:
    if m.select(imap_quote(folder), readonly=readonly)[0] != "OK":
        raise MailError(f"no folder called {folder}")


def _logout(m: imaplib.IMAP4_SSL) -> None:
    try:
        m.logout()
    except Exception:  # noqa: BLE001
        pass


_unread_cache: dict[str, tuple[float, int | None]] = {}


def unread_cached(acct: dict[str, Any], ttl: float = 300) -> int | None:
    """Unread count for Home, asked at most every 5 minutes per account."""
    hit = _unread_cache.get(acct["id"])
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        n = Mailbox(acct).unread()
    except Exception:  # noqa: BLE001 - kept too, so Home does not wait for a dead mailbox each time it is opened
        n = hit[1] if hit else None
    _unread_cache[acct["id"]] = (time.time(), n)
    return n
