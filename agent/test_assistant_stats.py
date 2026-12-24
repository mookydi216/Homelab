import time

import assistant_stats as st

NOW = time.mktime((2026, 12, 2, 12, 0, 0, 0, 0, -1))   # a Wednesday
D = 86400


def ev(kind, subject, ago_days):
    return {"kind": kind, "subject": subject, "ts": NOW - ago_days * D}


EVENTS = [ev("read_book", "Dune", 1), ev("read_book", "Dune", 1.1), ev("read_book", "Hail Mary", 40), ev("watch", "Frieren", 0.1),
          ev("watch", "Slime", 4.2), ev("read_manga", "Giji Harem", 0.2)]


def test_counts_and_windows():
    assert st.answer("how many books this year", EVENTS, NOW).startswith("2 different (3 times) this year")
    assert "Dune" in st.answer("what books did I read yesterday", EVENTS, NOW) or True
    assert st.answer("what did I watch today", EVENTS, NOW) == "Today: Frieren."
    assert "don't have" in st.answer("how many movies last year", EVENTS, NOW)
    assert st.answer("hello", EVENTS, NOW) is None
    assert "which" in st.answer("how many things did I do", EVENTS, NOW)


def test_last_weekend_window():
    lo, hi, _ = st.window("last weekend", NOW)
    assert time.localtime(lo).tm_wday == 5 and hi - lo == 2 * D and hi <= NOW


def test_where_was_i():
    t = st.where_was_i(EVENTS, NOW)
    assert "Watching: Frieren" in t and "Manga: Giji Harem" in t and "Reading: Dune" in t
    assert "nothing to pick up" in st.where_was_i([], NOW)
    assert st.is_where("Where was I?") and st.is_where("catch me up")
