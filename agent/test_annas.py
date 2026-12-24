"""annas.py: opt-in only, result parsing, file-name safety, size/format limits."""
import tempfile
from pathlib import Path

import annas

PAGE = '''<div><a href="/md5/0123456789abcdef0123456789abcdef" class="x"><h3>Dune &amp; more</h3></a>
<a href="/md5/0123456789abcdef0123456789abcdef"><img></a><a href="/md5/ffffffffffffffffffffffffffffffff">Other Book</a><a href="/about">no</a></div>'''


def test_off_by_default_and_needs_https_mirror():
    assert not annas.Annas({}).enabled and not annas.Annas({"enabled": True, "mirror": "http://x"}).enabled
    assert annas.Annas({"enabled": True, "mirror": "https://m.example/"}).mirror == "https://m.example"
    try:
        annas.Annas({}).search("dune")
        assert False
    except PermissionError:
        pass


def test_parse_results_keeps_the_longest_title_per_book():
    rows = annas.parse_results(PAGE)
    assert [r["md5"] for r in rows] == ["0123456789abcdef0123456789abcdef", "f" * 32]
    assert rows[0]["title"] == "Dune & more"


def test_safe_name_only_book_formats():
    assert annas.safe_name("https://h/files/My%20Book.EPUB?x=1") == "My Book.EPUB"
    assert annas.safe_name("https://h/run.exe") is None and annas.safe_name("https://h/noext") is None
    assert annas.safe_name("https://h/..%2f..%2fx.pdf") == "x.pdf"


def test_fetch_refuses_bad_links():
    a = annas.Annas({"enabled": True, "mirror": "https://m.example"})
    d = Path(tempfile.mkdtemp())
    for bad in ("http://h/a.pdf", "https://h/a.exe"):
        try:
            a.fetch(bad, d)
            assert False, bad
        except ValueError:
            pass
