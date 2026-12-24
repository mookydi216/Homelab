import capture as c


def test_classify():
    assert c.classify("https://youtu.be/abc123")[0] == "youtube"
    assert c.classify("look https://www.youtube.com/watch?v=x")[0] == "youtube"
    assert c.classify("https://x.com/someone/status/1")[0] == "page"
    assert c.classify("todo: buy milk") == ("todo", "buy milk")
    assert c.classify("Remind me to call mum")[0] == "todo"
    assert c.classify("idea: a lamp that follows the sun") == ("idea", "a lamp that follows the sun")
    assert c.classify("Today I finished the PCB")[0] == "diary"
    assert c.classify("note: wifi pass on the fridge") == ("note!", "wifi pass on the fridge")
    assert c.classify("the blue paint is RAL 5002")[0] == "note"
    assert c.ai_word("I think: Idea.") == "idea" and c.ai_word("??") == "note"
