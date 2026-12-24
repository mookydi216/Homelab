"""Owner request 2026-11-21: the pen backup carries names/magnets only, never file contents or secrets."""

from __future__ import annotations

import json
from pathlib import Path

import rebuild_lists


def test_build_has_every_category_and_no_secrets(tmp_path: Path) -> None:
    out = tmp_path / "rebuild-lists.json"
    doc = rebuild_lists.build(out)
    assert out.exists()
    assert doc["version"] == 2
    for name in rebuild_lists.CATEGORIES:
        assert name in doc["categories"], name
        assert isinstance(doc["categories"][name], list)
    raw = out.read_text(encoding="utf-8")
    for word in ("RESTIC_PASSWORD", "api_key", "password", "storage_key"):
        assert word not in raw, word
    assert isinstance(doc["warnings"], list)


def test_magnet_only_from_a_real_hash() -> None:
    assert rebuild_lists._magnet("a" * 40, "My Show") == \
        "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=My%20Show"
    assert rebuild_lists._magnet("not-a-hash", "My Show") == ""
