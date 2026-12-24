"""Owner 2026-11-29: save liked / want-to-read manga on the server WITHOUT downloading them."""
from __future__ import annotations

import importlib
from typing import Any

import pytest

manga: Any = None


@pytest.fixture(autouse=True)
def _lazy_manga() -> None:
    global manga
    manga = importlib.import_module("manga")


@pytest.fixture
def clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manga, "_st", {"following": {}, "recent": {}, "likes": {},
                                       "last_check": 0.0, "last_error": "", "catchup": manga._catchup_default()})
    saved: list[str] = []
    monkeypatch.setattr(manga, "_save", lambda: saved.append("saved"))
    monkeypatch.setattr(manga, "download", lambda *a, **k: pytest.fail("liking a manga must never download it"))
    monkeypatch.setattr(manga, "follow", lambda *a, **k: pytest.fail("liking a manga must never follow it"))


def test_like_add_and_list_without_downloading(clean: None) -> None:
    row = manga.like_add({"id": "eb57cab2-b5bf-4317-9928-7215921a74d2", "title": "No Game No Life",
                          "source": "mangadex", "cover": "https://example.test/c.jpg",
                          "url": "https://mangadex.org/title/eb57cab2-b5bf-4317-9928-7215921a74d2"})
    assert row["key"] == "mangadex:eb57cab2-b5bf-4317-9928-7215921a74d2"
    assert row["status"] == "liked"
    assert manga.following() == []
    assert manga.likes() == [row]


def test_save_from_another_source_keeps_its_prefix(clean: None) -> None:
    row = manga.like_add({"id": "01J76XY7E2VCSR0ZCC21KGXS1K", "title": "A Series", "source": "weebcentral",
                          "status": "want", "note": "read after the current one"})
    assert row["key"] == "weebcentral:01J76XY7E2VCSR0ZCC21KGXS1K"
    assert row["status"] == "want"
    assert row["note"] == "read after the current one"


def test_second_tap_keeps_the_first_save_time_and_a_written_note(clean: None) -> None:
    first = manga.like_add({"id": "abc", "title": "First title", "note": "my note"})
    second = manga.like_add({"id": "abc", "title": "Newer title"})
    assert second["key"] == first["key"]
    assert second["added"] == first["added"]
    assert second["note"] == "my note"
    assert len(manga.likes()) == 1


def test_namespaced_id_from_another_catalog_is_not_treated_as_a_mangadex_id(clean: None) -> None:
    row = manga.like_add({"id": "weebcentral:01J76XY8YF0SQ6YVAF9H0D2AW1", "title": "No Game No Life"})
    assert row["key"] == "weebcentral:01J76XY8YF0SQ6YVAF9H0D2AW1"
    assert row["source"] == "weebcentral"
    assert manga.likes() == [row]


def test_status_change_and_remove(clean: None) -> None:
    row = manga.like_add({"id": "abc", "title": "A"})
    assert manga.like_status(row["key"], "want")["status"] == "want"
    with pytest.raises(manga.MangaError):
        manga.like_status(row["key"], "downloading")
    assert manga.like_remove(row["key"]) == {"ok": True, "removed": True}
    assert manga.likes() == []
    assert manga.like_remove(row["key"]) == {"ok": True, "removed": False}


def test_invalid_like_is_refused(clean: None) -> None:
    with pytest.raises(manga.MangaError):
        manga.like_add({"id": "", "title": "No id"})
    with pytest.raises(manga.MangaError):
        manga.like_add({"id": "abc", "title": "Name", "status": "download"})
