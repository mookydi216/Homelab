"""2026-12-21: the same series under two names is shown once when the covers match (offline: fingerprints are stubbed)."""
import manga_sources as ms


def main() -> None:
    fake = {"a": 0b1010, "b": 0b1011, "c": (1 << 63) - 1}
    old = ms._cover_hash
    ms._cover_hash = lambda u: fake.get(u)
    try:
        rows = [{"id": "1", "title": "Monster's Live Streaming", "cover": "a"},
                {"id": "2", "title": "Monster's Streamer Star", "cover": "b"},
                {"id": "3", "title": "The Monster Cat", "cover": "c"},
                {"id": "4", "title": "Something Else", "cover": "a"}]
        out = [r["id"] for r in ms.drop_same_covers(rows)]
        assert out == ["1", "3", "4"], out   # 2 = same cover + shared word; 3 = other cover; 4 = no shared word
        assert ms.drop_same_covers(rows[:1]) == rows[:1]
    finally:
        ms._cover_hash = old
    print("ALL PASSED")


if __name__ == "__main__":
    main()
