"""TEST-01: keep standalone check scripts out of pytest collection.

Many `agent/test_*.py` files are old standalone scripts: they set HOMELAB_* environment variables, import
server_app and run their assertions at module scope. Pytest imports them during collection, so one failed
check raises SystemExit and aborts the whole suite before any real test runs. They still work with
`python agent/<script>.py`; they just are not pytest tests.

Detection is structural (no top-level `def test_*`) so new curated tests are collected automatically.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent


def _standalone(path: Path) -> bool:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, ValueError, SyntaxError):
        return False   # let pytest report a real syntax error normally
    return not any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test_")
                   for n in tree.body)


def pytest_ignore_collect(collection_path: Any, config: Any) -> bool | None:  # noqa: ANN401, ARG001
    path = Path(str(collection_path))
    if path.parent != _HERE or not path.name.startswith("test_") or path.suffix != ".py":
        return None
    return _standalone(path)
