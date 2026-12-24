import series_gaps as g


def test_missing_ranges_duplicates_and_halves():
    r = g.gaps(["1", "2", "3", "6", "7", "9", "9", "9.5", ""])
    assert r["missing"] == ["4-5", "8"] and r["missing_n"] == 3 and r["highest"] == 9
    assert r["duplicates"] == ["9"] and r["unnumbered"] == 1
    assert g.gaps(["1", "2", "2.5", "3"])["missing_n"] == 0
    assert g.gaps(["", ""])["duplicates"] == []                                  # no number twice is not a double chapter
    assert g.gaps(["0", "2", "20251203"])["missing"] == ["1", "3-20251202"]      # a date as number: at once


def test_report_lists_only_broken_series_worst_first():
    s = [{"title": "ok", "items": [{"chapter": "1"}, {"chapter": "2"}]},
         {"title": "bad", "items": [{"chapter": "1"}, {"chapter": "5"}]},
         {"title": "worse", "items": [{"chapter": "1"}, {"chapter": "9"}]}]
    assert [r["title"] for r in g.report(s)] == ["worse", "bad"]
