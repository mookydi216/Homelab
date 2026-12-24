"""Targeted tests for MI-06: the media importer uses its own free-model setting."""
from __future__ import annotations

import os
import sys
import tempfile
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

_TMP = Path(tempfile.mkdtemp(prefix="homelab-mi06-"))
_CFG = _TMP / "config.toml"
_CFG.write_text('name = "TestServer"\ntoken = "testtoken"\n', encoding="utf-8")
os.environ.setdefault("HOMELAB_AGENT_CONFIG", str(_CFG))
os.environ["HOMELAB_FILES_INDEX"] = "0"

import media_list_import as mli  # noqa: E402


def test_cloud_chat_uses_media_model_not_preferred_model(monkeypatch: Any) -> None:
    seen: list[str] = []

    def fake_chat(messages: Any, model: str, **_: Any) -> dict[str, str]:
        seen.append(model)
        return {"text": "planned"}

    fake = SimpleNamespace(PREFERRED_MODEL="opencode/big-pickle", MEDIA_IMPORT_MODEL="", cloud_chat=fake_chat)
    monkeypatch.setitem(sys.modules, "routes_opencode", fake)

    assert mli.cloud_chat([]) == "planned"
    assert seen == [mli.CLOUD_MODEL_FALLBACK], "an unconfigured importer uses the free model"

    fake.MEDIA_IMPORT_MODEL = "opencode/custom-free"
    mli.cloud_chat([])
    assert seen[-1] == "opencode/custom-free"
    assert "big-pickle" not in seen, "the preferred coding model is never borrowed"


def test_example_config_documents_the_setting() -> None:
    path = Path(__file__).with_name("config.example.toml")
    text = path.read_text(encoding="utf-8")
    assert "media_import_model" in text
    tomllib.loads(text)   # the example stays valid TOML
