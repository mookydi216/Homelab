"""Tests for concierge.py (file & photo concierge) - run: pytest -q test_concierge.py"""

import concierge as c


def test_parse_keeps_the_meaning_and_picks_kinds() -> None:
    assert c.parse("send me the invoice from the dentist") == ("invoice dentist", "doc,file")
    assert c.parse("the photo of the cat on the sofa") == ("cat sofa", "photo")
    assert c.parse("give me the APK of the new build") == ("apk new build", "file")
    assert c.parse("Dune") == ("dune", "")
    assert c.parse("send me that") == ("send me that", "")   # nothing left: search what was said


def _r(score, screen="file", **o):
    return {"score": score, "open": {"screen": screen, **o}}


def test_ranked_only_sendable_files() -> None:
    groups = [{"results": [_r(1.0, "gallery"), _r(2.0), _r(3.0, dir=True)]}, {"results": [_r(5.0, "book")]}]
    assert [r["score"] for r in c.ranked(groups)] == [5.0, 2.0]


def test_winner_needs_a_clear_lead() -> None:
    assert c.winner([_r(2.0)])["score"] == 2.0
    assert c.winner([_r(3.0), _r(2.0)])["score"] == 3.0
    assert c.winner([_r(2.1), _r(2.0)]) is None
    assert c.winner([]) is None
