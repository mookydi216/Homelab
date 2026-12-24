"""Tests for the book details / recommendation helper (book_details.py)."""
from __future__ import annotations

import book_details as bd


def test_details_and_cover(monkeypatch):
    volume = {"items": [{"volumeInfo": {
        "title": "Dune", "authors": ["Frank Herbert"], "publishedDate": "1965",
        "description": "<p>Desert planet</p>", "pageCount": 412, "averageRating": 4.3,
        "ratingsCount": 900, "categories": ["Fiction"], "language": "en",
        "imageLinks": {"thumbnail": "http://books.google.com/books/content?id=dune&img=1"},
        "canonicalVolumeLink": "https://books.google.com/books?id=dune",
    }}]}
    monkeypatch.setattr(bd, "_search", lambda q, n: volume["items"] and [
        {"title": "Dune", "author": "Frank Herbert", "year": "1965", "description": "Desert planet",
         "pages": 412, "rating": 4.3, "ratings": 900, "categories": ["Fiction"], "language": "en",
         "cover": "https://books.google.com/books/content?id=dune&img=1",
         "link": "https://books.google.com/books?id=dune"}])
    d = bd.details("Dune")
    assert d["rating"] == 4.3 and d["pages"] == 412 and d["cover"].startswith("https://")
    monkeypatch.setattr(bd, "_fetch", lambda url: b"jpeg")
    assert bd.cover_bytes("Dune") == b"jpeg"


def test_recommend_excludes_seeds_and_explains(monkeypatch):
    def fake(q, n):
        if "dune" in q:
            return [{"title": "Dune Messiah", "author": "Frank Herbert", "why": "", "cover": ""},
                    {"title": "Children of Dune", "author": "Frank Herbert", "why": "", "cover": ""}]
        return [{"title": "Foundation Rising", "author": "Asimov", "why": "", "cover": ""}]
    monkeypatch.setattr(bd, "_search", fake)
    out = bd.recommend(["Dune", "Foundation"])
    assert [b["title"] for b in out] == ["Dune Messiah", "Children of Dune", "Foundation Rising"]
    assert out[0]["why"] == "More by Frank Herbert · you read Dune"
    assert out[-1]["why"] == "More by Asimov · you read Foundation"


def test_recommend_diverse_seeds_and_no_junk(monkeypatch):
    seen = []

    def fake(q, n):
        seen.append(q)
        return [{"title": "Summary of Dune", "author": "Frank Herbert", "cover": ""},
                {"title": "Dune Messiah", "author": "Frank Herbert", "cover": ""}]
    monkeypatch.setattr(bd, "_search", fake)
    monkeypatch.setattr(bd, "_cached", lambda k: None)
    out = bd.recommend(["Dune", "Dune (2)", "Dune Book Two"])
    assert [b["title"] for b in out] == ["Dune Messiah"]          # summaries are not new books
    assert all("dune" in q for q in seen) and len({q.replace("intitle:", "") for q in seen}) == 1  # one seed, not three
