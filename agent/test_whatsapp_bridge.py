import whatsapp_bridge as wb
import assistant_ask as aa


def test_only_the_owner_number_counts():
    assert wb.is_owner("351912345678@c.us", ["+351 912 345 678"])
    assert not wb.is_owner("351900000000@c.us", ["351912345678"])
    assert not wb.is_owner("120363@g.us", ["120363"])          # groups are never answered
    assert not wb.is_owner("351912345678@c.us", [])


def test_secret_must_match_and_be_long():
    assert wb.secret_ok("a" * 20, "a" * 20)
    assert not wb.secret_ok("a" * 20, "b" * 20)
    assert not wb.secret_ok("short", "short")


def test_webhook_parsing():
    ok = {"event": "message", "payload": {"from": "351912345678@c.us", "fromMe": False, "body": " hi ", "id": "x"}}
    assert wb.parse_webhook(ok)["text"] == "hi"
    mine = {"event": "message", "payload": {"from": "351912345678@c.us", "to": "351912345678@c.us", "fromMe": True, "body": "movie night"}}
    assert wb.parse_webhook(mine)["self"] is True                # message-yourself chat works
    out = {"event": "message", "payload": {"from": "351912345678@c.us", "to": "351999@c.us", "fromMe": True, "body": "to someone else"}}
    assert wb.parse_webhook(out) is None                         # the owner's messages to OTHER people are not ours
    assert wb.parse_webhook({"event": "session.status", "payload": {}}) is None


def test_secrets_are_refused_links_and_files_are_not():
    for t in ("send me the token", "what's the api key", "give me the wifi password", "show the pairing words", "send me the ssh key"):
        assert wb.classify(t)[0] == "secret", t
    assert wb.classify("send me a link to the dentist invoice") == ("link", "the dentist invoice")
    assert wb.classify("link for Dungeon Crawler Carl 3?") == ("link", "Dungeon Crawler Carl 3")
    assert wb.classify("pack my phone for the school trip")[0] == "trip"
    assert wb.classify("send me the dentist invoice")[0] == "other"
    assert wb.classify("how is the server")[0] == "other"
    assert aa.intent("send me the dentist invoice")[0] == "fetch"


def test_where_and_place_intents():
    assert aa.intent("where am I?")[0] == "where"
    assert aa.intent("this is school") == ("place", "school")
    assert aa.intent("I'm at work.") == ("place", "work")
    assert aa.intent("I'm tired")[0] == "chat"
    assert "Right now: At home" in aa.chat_prompt("hi", [], [], "At home")


def test_big_files_are_not_sent(tmp_path):
    import pytest
    f = tmp_path / "big.bin"
    f.write_bytes(b"x")
    g = wb.Gateway("http://127.0.0.1:1")
    f.write_bytes(b"x" * 10)
    import os
    os.truncate(f, wb.MAX_FILE + 1)
    with pytest.raises(ValueError):
        g.send_file("1@c.us", f)


def test_own_replies_in_the_self_chat_are_not_read_again() -> None:
    import whatsapp_bridge as wb
    me = "351911117173@c.us"
    q = wb.parse_webhook({"event": "message.any", "payload": {"from": me, "to": me, "fromMe": True, "body": "where am I", "id": "a"}})
    r = wb.parse_webhook({"event": "message.any", "payload": {"from": me, "to": me, "fromMe": True, "body": wb.BOT_MARK + "You are home", "id": "b"}})
    assert q is not None and q["chat"] == me and r is None


def test_a_link_never_gives_another_file_of_the_same_name(tmp_path, monkeypatch) -> None:
    import os
    (tmp_path / "config.toml").write_text('name = "T"\ntoken = "t"\n', encoding="utf-8")
    for k, v in {"HOMELAB_AGENT_CONFIG": "config.toml", "HOMELAB_ACCESS": "access.json", "HOMELAB_SECURITY": "security.json",
                 "HOMELAB_PROFILES": "profiles.json", "HOMELAB_CLOUD": "cloud"}.items():
        os.environ.setdefault(k, str(tmp_path / v))
    os.environ.setdefault("HOMELAB_FILES_INDEX", "0")
    import types

    import routes_whatsapp as rw
    import server_app
    box = tmp_path / "box"
    monkeypatch.setattr(server_app, "drop_owner", lambda: "ana")
    monkeypatch.setattr(server_app, "cloud", types.SimpleNamespace(
        mkdir=lambda _o, d: (box / d).mkdir(parents=True, exist_ok=True), abspath=lambda _o, rel: str(box / rel)))
    monkeypatch.setattr(server_app, "share_links", types.SimpleNamespace(create=lambda _o, rel, _d, **_k: {"token": rel}))
    monkeypatch.setattr(server_app, "share_url", lambda t: t)
    links = []
    for folder, text in (("a", "first"), ("b", "second one"), ("a", "first")):
        f = tmp_path / folder / "invoice.pdf"
        if not f.exists():
            f.parent.mkdir()
            f.write_text(text)
        links.append(rw._share_link(f))
    assert links == ["WhatsApp/invoice.pdf", "WhatsApp/invoice (2).pdf", "WhatsApp/invoice.pdf"]
    assert (box / links[1]).read_text() == "second one"
