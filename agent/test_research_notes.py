import research_notes as rn


def _fake(url):
    if "opensearch" in url:
        return ["frieren", ["Frieren", "Frieren: Beyond Journey's End", "Elf"], [], []]
    return {"title": "Frieren", "extract": "Frieren is a Japanese manga series.", "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/Frieren"}}}


def test_lookup_and_markdown():
    info = rn.lookup("frieren", _fake)
    assert info["title"] == "Frieren" and info["related"][0].startswith("Frieren:")
    md = rn.markdown("frieren", info, "2026-12-03")
    assert md.startswith("# Frieren") and "## Related" in md and "wikipedia.org/wiki/Frieren" in md
    assert rn.file_name("A/B: C") == "A_B_ C.md"


def test_nothing_found():
    try:
        rn.lookup("zzzz", lambda u: ["zzzz", [], [], []])
        raise AssertionError("should raise")
    except LookupError as e:
        assert "nothing found" in str(e)
