import intent_memory as im


def test_extract_and_due():
    assert im.extract("I want to look into a new GPU for the server.") == "a new GPU for the server"
    assert im.extract("I should buy better headphones") == "better headphones"
    assert im.extract("what time is it") == ""
    rows = [{"what": "x", "at": 0}, {"what": "y", "at": 1000, "followed": True}, {"what": "z", "at": 10 ** 9, "done": True}, {"what": "new", "at": 10 ** 9 - 100}]
    assert [r["what"] for r in im.due(rows, now=10 ** 9)] == ["x"]
