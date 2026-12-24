"""open_books.py: result parsing and the fixed download addresses (no network)."""
import pytest

import open_books as ob


def test_parse_standard():
    page = ('<ol><li typeof="schema:Book" about="/ebooks/jane-austen/pride-and-prejudice"><p><a href="/x"><span property="schema:name">Pride &amp; Prejudice</span></a></p>'
            '<p class="author"><a><span property="schema:name">Jane Austen</span></a></p></li></ol>')
    assert ob.parse_standard(page) == [{"source": "standardebooks", "id": "jane-austen/pride-and-prejudice", "title": "Pride & Prejudice", "author": "Jane Austen"}]


def test_parse_gutenberg_skips_author_sections():
    xml = ("<entry><id>https://www.gutenberg.org/ebooks/authors/search.opds/?query=x</id><title>Authors</title></entry>"
           "<entry><id>https://www.gutenberg.org/ebooks/1342.opds</id><title>Pride and Prejudice</title><content type=\"text\">Jane Austen</content></entry>")
    assert ob.parse_gutenberg(xml) == [{"source": "gutenberg", "id": "1342", "title": "Pride and Prejudice", "author": "Jane Austen"}]


def test_download_urls_are_built_by_the_server():
    assert ob.download_url("gutenberg", "1342").startswith("https://www.gutenberg.org/ebooks/1342.")
    assert ob.download_url("standardebooks", "a/b").endswith("/a/b/downloads/a_b.epub")
    for bad in (("gutenberg", "1342/../x"), ("standardebooks", "../etc"), ("evil", "1"), ("standardebooks", "a")):
        with pytest.raises(ValueError):
            ob.download_url(*bad)


def test_only_the_two_sites_are_allowed():
    assert ob._host_ok("https://www.gutenberg.org/x") and ob._host_ok("https://standardebooks.org/y")
    assert not ob._host_ok("http://www.gutenberg.org/x") and not ob._host_ok("https://evil.example/x")


def test_custom_sites(tmp_path, monkeypatch):
    import custom_sites as cs
    monkeypatch.setattr(cs, "PATH", tmp_path / "sites.json")
    site = cs.save({"name": "My Lib", "search_url": "https://books.example.org/s?q={q}"})
    assert site["id"] == "my-lib" and cs.find("my-lib")["name"] == "My Lib"
    for bad in ({"name": "x", "search_url": "http://a.example.org/{q}"}, {"name": "x", "search_url": "https://192.168.1.5/{q}"},
                {"name": "x", "search_url": "https://localhost/{q}"}, {"name": "x", "search_url": "https://a.example.org/"},
                {"name": "x", "search_url": "https://a.example.org/{q}", "result_regex": "(only one)"}):
        with pytest.raises(ValueError):
            cs.validate(bad)
    page = '<a href="/f/a.epub">Dune</a> <a href="https://evil.example/b.epub">Evil</a> <a href="/about">About</a>'
    rows = cs.parse(site, page, "https://books.example.org/s?q=x")
    assert rows == [{"source": "site:my-lib", "id": "https://books.example.org/f/a.epub", "title": "Dune", "author": "", "site": "My Lib"}]
    site2 = dict(site, result_regex=r'<a href="(/book/\d+)">([^<]+)</a>')
    assert cs.parse(site2, '<a href="/book/7">Emma</a>', "https://books.example.org/")[0]["id"] == "https://books.example.org/book/7"
    assert cs.remove("my-lib") and not cs.load()
