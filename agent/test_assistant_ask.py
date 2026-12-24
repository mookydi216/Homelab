"""Tests for assistant_ask (talking to the assistant) - run: pytest -q test_assistant_ask.py"""

import assistant_ask as aa


def test_intents() -> None:
    assert aa.intent("Send me the invoice from the dentist") == ("fetch", "the invoice from the dentist")
    assert aa.intent("can you find the photo of the cat on the sofa?") == ("fetch", "the photo of the cat on the sofa")
    assert aa.intent("give me the router manual") == ("fetch", "the router manual")
    assert aa.intent("find me a good anime to watch")[0] == "chat"         # not a file: a question
    assert aa.intent("Remember that my sister is called Ana.") == ("remember", "my sister is called Ana")
    assert aa.intent("pause")[0] == "pause" and aa.intent("resume please")[0] == "resume"
    assert aa.intent("What did you do today?")[0] == "did"
    assert aa.intent("what have you learned about me")[0] == "learned"
    assert aa.intent("is it going to rain")[0] == "chat"


def test_fact_keys_and_texts() -> None:
    assert aa.fact_key("my sister is called Ana") == "my sister"
    assert aa.fact_key("I wake up at 7") == "i wake up at 7"
    assert aa.did_text([]) == "I haven't done anything by myself today."
    assert aa.did_text([{"text": "Restart jellyfin", "undone": 1}]) == "Today I: Restart jellyfin (undone)."
    p = aa.chat_prompt("hi", [{"key": "my sister", "value": "my sister is called Ana"}], [])
    assert "my sister is called Ana" in p and "Question: hi" in p


def test_movie_night() -> None:
    assert aa.intent("Movie night tonight?")[0] == "movie"
    assert aa.intent("what film should we watch")[0] == "movie"
    films = [{"name": "Seen", "played": True, "community_rating": 9},
             {"name": "Bad", "community_rating": 9.5},
             {"name": "SciFi", "genres": ["Science Fiction"], "community_rating": 6},
             {"name": "Drama", "genres": ["Drama"], "community_rating": 7.5},
             {"name": "Other", "community_rating": 7}]
    picks = aa.movie_picks(films, {"Science Fiction": 2}, lambda n: n == "Bad")
    assert [p["name"] for p in picks] == ["SciFi", "Drama", "Other"]
    assert aa.movie_text(picks[:2]) == "For movie night: SciFi or Drama. Tap one to open it."
    assert "couldn't find" in aa.movie_text([])


def test_remember_this_as_saves_a_place():
    assert aa.intent("remember this as school") == ("place", "school")
    assert aa.intent("remember that my sister is called Ana")[0] == "remember"
