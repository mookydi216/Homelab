"""Tests for the fifteenth batch of TestMode-only improvements. Run: python test_improvements_batch15.py"""
from __future__ import annotations

import paperless
import security_center
import shares
import subtitles


# --------------------------------------------------------------------------- security_center
def test_security_sev_labels_and_symbols():
    assert security_center.sev_label("ok") == "All clear"
    assert security_center.sev_label("warn") == "Warning"
    assert security_center.sev_label("bad") == "Problem"
    assert security_center.sev_label("") == "unknown"
    assert security_center.sev_symbol("ok") == "[OK]"
    assert security_center.sev_symbol("bad") == "[BAD]"
    assert security_center.sev_symbol("weird") == "[?]"


def test_security_item_summary_by_area():
    items = [
        {"id": "1", "area": "SSH logins", "sev": "warn", "text": "failed logins"},
        {"id": "2", "area": "Ring", "sev": "ok", "text": "no events"},
        {"id": "3", "area": "SSH logins", "sev": "bad", "text": "bit rot"},
        {"id": "4", "area": "Backups", "sev": "info", "text": "last backup 3 days"},
    ]
    line = security_center.item_line(items[0])
    assert "[warn]" in line and "SSH logins" in line and "failed logins" in line
    s = security_center.summary(items)
    assert s["total"] == 4 and s["ok"] == 1 and s["info"] == 1 and s["warn"] == 1 and s["bad"] == 1
    assert s["problems"] == 2 and s["worst"] == "bad" and "2 problems" == s["text"]
    assert security_center.summary([])["text"] == "all clear"
    assert security_center.summary([{"sev": "ok"}])["worst"] == "ok"
    grouped = security_center.by_area(items)
    assert set(grouped) == {"SSH logins", "Ring", "Backups"} and len(grouped["SSH logins"]) == 2


# --------------------------------------------------------------------------- subtitles
def test_subtitles_lang_words_and_text():
    assert subtitles.lang_word("pt") == "Portuguese"
    assert subtitles.lang_word("en") == "English"
    assert subtitles.lang_word("fr") == "FR"
    assert subtitles.lang_word("") == "unknown"
    assert subtitles.langs_text(["pt"]) == "Portuguese"
    assert subtitles.langs_text(["pt", "en"]) == "Portuguese and English"
    assert subtitles.langs_text([]) == "none"


def test_subtitles_film_summary_missing_lines():
    status = {"has": ["en"], "missing": ["pt"], "running": True, "error": "timeout fetching"}
    line = subtitles.film_line(status, "Film.mkv")
    assert "Film.mkv" in line and "has English" in line and "missing Portuguese" in line
    assert "fetching now" in line and "timeout" in line
    assert subtitles.missing_line(status) == "needs Portuguese"
    assert subtitles.missing_line({"missing": []}) == "complete"
    summ = subtitles.films_summary([
        {"missing": [], "running": False},
        {"missing": ["pt"], "running": True},
        {"missing": ["en"], "running": False},
    ])
    assert summ["films"] == 3 and summ["complete"] == 1 and summ["needs_work"] == 2 and summ["fetching"] == 1
    assert "1 of 3 films fully subtitled" == summ["text"]


# --------------------------------------------------------------------------- paperless
def test_paperless_doc_results_status_lines():
    doc = {"title": "Invoice", "created": "2026-11-20T10:00:00", "snippet": "total due <b>50</b>"}
    line = paperless.doc_line(doc)
    assert "Invoice" in line and "2026-11-20" in line and "total due" in line
    assert "Untitled" in paperless.doc_line({})
    rs = paperless.results_summary({"count": 2, "q": "invoice", "more": True})
    assert rs["count"] == 2 and rs["more"] is True and "2 documents found" in rs["text"] and "invoice" in rs["text"]
    assert paperless.results_summary({"count": 1})["text"] == "1 document found"
    assert "3 documents" in paperless.status_line({"ok": True, "documents": 3, "pending": 1})
    assert "1 pending" in paperless.status_line({"ok": True, "documents": 3, "pending": 1})
    assert "not connected" in paperless.status_line({})


def test_paperless_date_kind_labels():
    assert paperless.date_label("2026-11-20T10:00:00") == "20 Nov 2026"
    assert paperless.date_label("") == "unknown"
    assert paperless.date_label("bad") == "bad"
    assert paperless.kind_label("application/pdf") == "PDF"
    assert paperless.kind_label("image/png") == "Image"
    assert paperless.kind_label("application/vnd.openxmlformats-officedocument.wordprocessingml.document") == "Word document"
    assert paperless.kind_label("text/plain") == "Text"


# --------------------------------------------------------------------------- shares
def test_shares_kind_expiry_uses():
    assert shares.kind_word("share") == "share link"
    assert shares.kind_word("drop") == "receive link"
    assert shares.kind_word("") == "link"
    assert shares.expires_text({"forever": True}) == "never expires"
    assert shares.expires_text({"expires": 0}) == "no expiry"
    assert shares.expires_text({"expires": 100, "forever": False}, now=200) == "expired"
    assert "expires in 5 days" == shares.expires_text({"expires": 5 * 86400, "forever": False}, now=0)
    assert "expires in 1 day" == shares.expires_text({"expires": 86400, "forever": False}, now=0)
    ut = shares.uses_text({"max": 5, "downloads": 2})
    assert "2 of 5 downloads" in ut
    assert "blocked" in shares.uses_text({"max": 5, "downloads": 5, "blocked": True})
    assert shares.uses_text({}) == "no limit"


def test_shares_link_summary_lines():
    link = {"kind": "share", "path": "photos/holiday", "live": True, "password": True,
            "max": 5, "downloads": 2, "blocked": False}
    line = shares.link_line(link, now=0)
    assert "share link" in line and "photos/holiday" in line and "live" in line
    assert "password" in line and "2 of 5 downloads" in line
    summ = shares.links_summary([
        {"live": True, "blocked": False, "password": True},
        {"live": False, "blocked": True, "password": False},
    ])
    assert summ["total"] == 2 and summ["live"] == 1 and summ["expired"] == 1
    assert summ["blocked"] == 1 and summ["password"] == 1 and "1 of 2 links live" == summ["text"]
    assert shares.links_summary([])["text"] == "0 of 0 links live"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL {fn.__name__}: {type(e).__name__}: {e}")
            raise
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} improvement tests passed")
