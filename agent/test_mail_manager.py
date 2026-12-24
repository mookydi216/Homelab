import email

import pytest

import mail_manager as mb


def test_helpers():
    assert mb.guess_provider("a@gmail.com") == "gmail" and mb.guess_provider("x@hotmail.pt") == "outlook"
    assert mb.decode("=?utf-8?q?Ol=C3=A1?=") == "Olá"
    assert mb.sender('"Ana" <Ana@X.pt>') == ("Ana", "ana@x.pt")
    u = mb.unsubscribe_of("<mailto:u@x.com?subject=bye>, <https://x.com/u?id=1>", "List-Unsubscribe=One-Click")
    assert u == {"mailto": "u@x.com?subject=bye", "url": "https://x.com/u?id=1", "one_click": "1"}
    assert mb.kind_of({"list-unsubscribe": "<x>"}) == "newsletter" and mb.kind_of({"from": "noreply@x.com"}) == "notification"
    assert mb.imap_quote('a"b') == r'"a\"b"'
    assert "Hello" in mb.html_to_text("<style>x</style><p>Hello</p><a href='x'>y</a>")


def test_body_text_and_accounts(tmp_path):
    msg = email.message_from_string("Content-Type: text/html; charset=utf-8\n\n<p>Hi <b>there</b></p>")
    assert mb.body_text(msg)[0] == "Hi there"
    a = mb.Accounts(tmp_path / "mail.json")
    saved = a.save({"address": "me@gmail.com", "password": "abcd efgh"})
    assert saved["password"] == mb.MASK and saved["imap"] == "imap.gmail.com"
    again = a.save({"address": "me@gmail.com", "password": mb.MASK, "name": "Me"})
    assert a.get(again["id"])["password"] == "abcd efgh" and a.public()[0]["password"] == mb.MASK
    assert a.remove(again["id"]) and a.items == []


def test_odd_headers_do_not_break_the_list():
    assert mb.sender("=?utf-8?q?Silva=2C_Ana?= <Ana@x.pt>") == ("Silva, Ana", "ana@x.pt")
    assert mb.decode("=?utf-8?b?YWJjZ?=")                          # broken base64 is shown as it is
    msg = email.message_from_bytes(b"Content-Type: text/plain; charset=x-no-such\n\nHi there")
    assert mb.body_text(msg)[0] == "Hi there"


class FakeImap:
    def __init__(self, move="OK", copy="OK"):
        self.answers, self.log, self.literal = {"MOVE": move, "COPY": copy}, [], None

    def select(self, folder, readonly=False): return ("OK", [b"1"])
    def expunge(self): self.log.append("EXPUNGE")
    def logout(self): pass

    def uid(self, cmd, *a):
        self.log.append(cmd)
        got = self.answers.get(cmd, "OK")
        if isinstance(got, Exception):
            raise got
        return (got, [b""])


def _box(monkeypatch, imap):
    box = mb.Mailbox({"id": "a", "address": "me@x.pt", "archive": "Archive", "trash": "Trash", "provider": "other"})
    monkeypatch.setattr(box, "_imap", lambda: imap)
    return box


def test_mail_is_only_deleted_after_it_was_copied(monkeypatch):
    no_move = mb.imaplib.IMAP4.error("UID command error: BAD")
    lost = FakeImap(move="NO", copy="NO")                          # no such folder
    with pytest.raises(mb.MailError):
        _box(monkeypatch, lost).act("INBOX", [1], "archive")
    assert lost.log == ["MOVE", "COPY"]
    old = FakeImap(move=no_move)
    assert _box(monkeypatch, old).act("INBOX", [1, 2], "delete") == 2 and old.log == ["MOVE", "COPY", "STORE", "EXPUNGE"]
    good = FakeImap()
    _box(monkeypatch, good).act("INBOX", [1], "archive")
    assert good.log == ["MOVE"]                                    # nothing else in the folder is expunged


def test_search_with_accents_goes_out_as_a_literal():
    """Against imaplib itself, on a local socket."""
    import socket
    import threading
    srv = socket.create_server(("127.0.0.1", 0))
    got = []

    def serve():
        c, _ = srv.accept()
        f = c.makefile("rwb", buffering=0)
        f.write(b"* PREAUTH ready\r\n")
        while line := f.readline():
            got.append(line)
            tag = line.split()[0]
            if line.endswith(b"}\r\n"):
                f.write(b"+ go\r\n")
                got.append(f.read(int(line.rstrip()[line.rstrip().rindex(b"{") + 1:-1])))
                f.readline()
            if b"CAPABILITY" in line:
                f.write(b"* CAPABILITY IMAP4rev1\r\n")
            if b"SEARCH" in line:
                f.write(b"* SEARCH\r\n")
            f.write(tag + b" OK done\r\n")
            if b"LOGOUT" in line:
                break
        c.close()
    threading.Thread(target=serve, daemon=True).start()
    box = mb.Mailbox({"id": "a", "address": "me@x.pt"})
    box._imap = lambda: mb.imaplib.IMAP4("127.0.0.1", srv.getsockname()[1], timeout=5)
    assert box.list(q="março", only="unread")["items"] == []
    assert any(b"UID SEARCH CHARSET UTF-8 UNSEEN TEXT {6}" in g for g in got) and "março".encode() in got
    srv.close()


def test_a_mailbox_that_is_down_is_not_asked_on_every_visit(monkeypatch):
    asked = []
    monkeypatch.setattr(mb.Mailbox, "unread", lambda self: asked.append(1) or (_ for _ in ()).throw(OSError("down")))
    acct = {"id": "down-test"}
    assert mb.unread_cached(acct) is None and mb.unread_cached(acct) is None and len(asked) == 1


def test_a_wrong_new_password_keeps_the_old_account(tmp_path, monkeypatch):
    import asyncio
    import os
    import types
    (tmp_path / "config.toml").write_text('name = "T"\ntoken = "t"\n', encoding="utf-8")
    for k, v in {"HOMELAB_AGENT_CONFIG": "config.toml", "HOMELAB_ACCESS": "access.json", "HOMELAB_SECURITY": "security.json",
                 "HOMELAB_PROFILES": "profiles.json", "HOMELAB_CLOUD": "cloud"}.items():
        os.environ.setdefault(k, str(tmp_path / v))
    os.environ.setdefault("HOMELAB_FILES_INDEX", "0")
    import routes_mail as rm
    from fastapi import HTTPException
    req = types.SimpleNamespace(headers={})

    async def works(_fn, *_a):
        return 0

    async def refused(_fn, *_a):
        raise HTTPException(502, "login failed")
    body = {"address": "me@example.com", "user": "me@example.com", "password": "right", "imap": "imap.example.com", "smtp": "smtp.example.com"}
    monkeypatch.setattr(rm, "_run", works)
    aid = asyncio.run(rm.mail_account_save(dict(body), req))["account"]["id"]
    monkeypatch.setattr(rm, "_run", refused)
    try:
        asyncio.run(rm.mail_account_save({**body, "id": aid, "password": "wrong"}, req))
        raise AssertionError("must be refused")
    except HTTPException:
        pass
    assert rm.accounts.get(aid)["password"] == "right"
