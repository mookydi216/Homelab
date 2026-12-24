import manga


def test_release_dates_are_remembered_and_validated(tmp_path, monkeypatch):
    monkeypatch.setattr(manga, "DATES", tmp_path / "manga-dates.json")
    monkeypatch.setattr(manga, "_dates_cache", None)
    manga.remember_date("abc", "2026-11-20T10:00:00+00:00")
    manga.remember_date("bad", "yesterday")
    manga.remember_date("", "2026-11-20")
    assert manga.release_date("abc") == "2026-11-20"
    assert manga.release_date("bad") == "" and manga.release_date("") == ""
    monkeypatch.setattr(manga, "_dates_cache", None)             # reload from disk
    assert manga.release_date("abc") == "2026-11-20"


def test_cbz_language_is_read_once_and_remembered(tmp_path, monkeypatch):
    import zipfile
    monkeypatch.setattr(manga, "_LANG_PATH", tmp_path / "lang.json")
    monkeypatch.setattr(manga, "_CBZ_LANG_CACHE", None)
    f = tmp_path / "Ch 1.cbz"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("ComicInfo.xml", "<ComicInfo><LanguageISO>fr</LanguageISO></ComicInfo>")
    calls = []
    real = manga._cbz_lang_read
    monkeypatch.setattr(manga, "_cbz_lang_read", lambda p: calls.append(1) or real(p))
    assert manga._cbz_lang(f) == "fr" and manga._cbz_lang(f) == "fr"
    assert len(calls) == 1                                       # second call came from the cache
    assert manga._cbz_lang(tmp_path / "missing.cbz") == ""
