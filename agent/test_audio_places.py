"""audio_places.py: the watch's one-request place catch-up, with newest-wins and safe skips."""
import audio_places as ap


def main():
    n = ap.normalize({"ms": 15_000, "dur": 30_000, "at": 2000}, "book-1")
    assert n == {"i": -1, "f": 0.5, "at": 2000, "ms": 15_000}
    assert ap.normalize({"ms": "bad"}, "book-1") is None
    assert ap.normalize({}, "") is None
    assert ap.normalize({"ms": 10, "dur": 0}, "k")["f"] == 0.0

    keys = {"a1": "book-a", "a2": "book-b"}
    resolve = lambda aid: keys.get(aid, "")
    pos = {"book-a": {"at": 3000, "ms": 1, "f": 0.1}}
    rows = [
        {"aid": "a1", "ms": 1000, "dur": 10_000, "at": 2000},  # older, kept
        {"aid": "a2", "ms": 5000, "dur": 10_000, "at": 4000},  # new, applied
        {"aid": "gone", "ms": 9, "dur": 10, "at": 5000},       # deleted, skipped
        {"aid": "a1", "ms": "x", "dur": 10, "at": 9000},       # bad, skipped
    ]
    got = ap.merge(pos, rows, resolve)
    assert got == {"applied": 1, "kept": 1, "skipped": 2}
    assert pos["book-a"]["at"] == 3000 and pos["book-a"]["ms"] == 1
    assert pos["book-b"]["at"] == 4000 and pos["book-b"]["ms"] == 5000 and pos["book-b"]["f"] == 0.5

    def boom(aid):
        raise LookupError(aid)
    assert ap.merge({}, [{"aid": "a1", "ms": 1, "dur": 2, "at": 1}], boom)["skipped"] == 1
    assert [r["aid"] for r in ap.pending({"pos": pos}, rows, resolve)] == ["a2", "a1"]
    assert ap.pending({"pos": pos}, [], resolve) == []
    print("ok  audio_places normalize, merge, newest-wins, skipped, pending")


if __name__ == "__main__":
    main()
