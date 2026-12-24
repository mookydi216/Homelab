"""Targeted tests for MI-05: a Spotify link under any heading uses the Spotify importer."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

_TMP = Path(tempfile.mkdtemp(prefix="homelab-mi05-"))
_CFG = _TMP / "config.toml"
_CFG.write_text('name = "TestServer"\ntoken = "testtoken"\n', encoding="utf-8")
os.environ.setdefault("HOMELAB_AGENT_CONFIG", str(_CFG))
os.environ["HOMELAB_FILES_INDEX"] = "0"

import media_list_import as mli  # noqa: E402

LINK = "https://open.spotify.com/playlist/abcdefgh1234567890"


def test_spotify_link_under_films_is_a_music_item(monkeypatch: Any) -> None:
    rows = mli.parse_list(f"Films:\n{LINK}\nMusic:\nhttps://open.spotify.com/album/1234567890abcdefgh\nA normal album\n")
    assert len(rows) == 3
    assert rows[0] == {"title": "Spotify playlist", "kind": "music", "year": 0, "spotify": LINK}
    assert rows[1]["kind"] == "music" and "/album/" in rows[1]["spotify"]
    assert rows[2]["kind"] == "music" and rows[2]["spotify"] == "", "the heading still labels plain titles"

    catalog, view = mli.build_catalog(rows, lambda kind, title: [{"title": title, "source": "text", "key": ""}])
    assert all(v["kind"] == "music" for v in view)
    linked = [e for e in catalog.values() if e["spotify"]]
    assert len(linked) == 2 and all(e["source"] == "spotify" and e["kind"] == "music" for e in linked)


def test_old_non_music_catalog_entry_still_starts_spotify(monkeypatch: Any) -> None:
    started: list[str] = []
    importer = SimpleNamespace(start=lambda url, query: started.append(url) or {"total": 3})
    monkeypatch.setitem(sys.modules, "routes_spotify", SimpleNamespace(importer=importer))

    entry = {"kind": "film", "source": "spotify", "key": LINK, "spotify": LINK,
             "title": "Spotify playlist", "query": LINK}
    out = mli.execute_item(entry)
    assert out == {"total": 3} and started == [LINK]

    bad = dict(entry, source="spotify", spotify="https://evil.test/x", key="https://evil.test/x")
    try:
        mli.execute_item(bad)
    except ValueError:
        pass
    else:
        raise AssertionError("an unvalidated Spotify link must not reach the importer")
