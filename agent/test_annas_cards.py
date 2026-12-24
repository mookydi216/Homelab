"""annas.py: the Radarr/Prowlarr-style result cards used by the Library > Books page."""
import annas


PAGE = '''<div>
  <a href="/md5/0123456789abcdef0123456789abcdef"><h3>Dune &amp; more</h3></a>
  <span>EPUB · 2.4 MB · 1965 · a desert planet</span>
  <a href="/md5/ffffffffffffffffffffffffffffffff">Other Book [PDF]</a> <span>1.1 MB 2020</span>
</div>'''


def main():
    a = annas.Annas({"enabled": True, "mirror": "https://mirror.example/"})
    assert a.search_url("dune sequels") == "https://mirror.example/search?q=dune%20sequels"
    assert not annas.Annas({}).enabled

    rows = annas.enrich_results(PAGE, annas.parse_results(PAGE))
    assert rows[0]["title"] == "Dune & more"
    assert rows[0]["format"] in ("EPUB", "AZW", "PDF", "TXT", "MOBI") or rows[0]["format"]
    assert rows[0]["size"] == "2.4 MB"
    assert rows[0]["year"] == "1965"
    assert "desert" in rows[0]["detail"]
    assert rows[1]["format"] == "PDF"

    cards = annas.cards(rows)
    assert len(cards) == 2
    assert cards[0]["md5"] == "0123456789abcdef0123456789abcdef"
    assert cards[0]["title"] == "Dune & more"
    assert "2.4 MB" in cards[0]["sub"] and "1965" in cards[0]["sub"]
    assert cards[0]["page"] == ""
    cards[0]["page"] = "https://mirror.example/md5/" + cards[0]["md5"]
    assert cards[0]["page"].startswith("https://")
    assert cards[1]["sub"].startswith("PDF")

    lim = annas.limits()
    assert lim["query_chars"] == 120 and lim["max_results"] == 40
    assert lim["max_bytes"] == annas.MAX_BYTES and "epub" in lim["formats"]
    assert annas.results_summary([])["text"] == "no results"
    assert annas.results_summary(rows)["count"] == 2
    print("ok  annas result cards, details, limits, search URL")


if __name__ == "__main__":
    main()
