import routes_discord as rd


def test_only_the_owners_new_messages_are_answered():
    rows = [{"id": "5", "author": {"id": "me"}, "content": "hello"}, {"id": "6", "author": {"id": "other"}, "content": "hi"},
            {"id": "7", "author": {"id": "me", "bot": True}, "content": "bot echo"}, {"id": "8", "author": {"id": "me"}, "content": "  "},
            {"id": "9", "author": {"id": "me"}, "content": "what did you do"}, {"id": "3", "author": {"id": "me"}, "content": "old"}]
    got = rd.owner_messages(rows, "me", 4)
    assert [m["id"] for m in got] == ["5", "9"]


def test_a_refused_reply_does_not_repeat_the_request(tmp_path, monkeypatch):
    import jsonfile
    monkeypatch.setattr(rd, "STATE", tmp_path / "state.json")
    jsonfile.save(rd.STATE, {"after": 4})
    asked = []

    async def answer(text):
        asked.append(text)
        return "ok"

    def call(_cfg, path, body=None):
        if body is not None:
            raise OSError("403")
        after = int(path.rsplit("=", 1)[1])
        return [r for r in [{"id": "9", "author": {"id": "me"}, "content": "lights off"}] if int(r["id"]) > after]
    monkeypatch.setattr(rd, "_answer", answer)
    monkeypatch.setattr(rd, "_call", call)
    cfg = {"bot_token": "x", "channel_id": "1", "owner_id": "me"}
    try:
        rd._poll_once(cfg)
    except OSError:
        pass
    assert rd._poll_once(cfg) == 0 and asked == ["lights off"]
