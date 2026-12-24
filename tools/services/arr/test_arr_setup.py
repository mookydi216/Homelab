"""Installer test: Prowlarr public indexers are added once, idempotently, without private/logins.

Run with the agent venv: python -m pytest -q tools/services/arr/test_arr_setup.py
"""

from __future__ import annotations

import copy
import importlib.util
from pathlib import Path

MODULE = Path(__file__).resolve().parent / "arr-setup.py"
_spec = importlib.util.spec_from_file_location("arr_setup", MODULE)
arr_setup = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(arr_setup)


def _schema(name: str) -> dict:
    return {"definitionName": name, "name": name, "fields": [
        {"name": "baseUrl", "value": ""},
        {"name": "torrentBaseSettings.seedRatio", "value": 0},
        {"name": "noMagnet", "value": False},
        {"name": "sort", "value": 0},
    ]}


SCHEMAS = [_schema(n) for n in arr_setup.PUBLIC_INDEXERS]


class FakeProwlarr:
    def __init__(self, rows: list[dict] | None = None) -> None:
        self.rows = copy.deepcopy(rows or [])
        self.calls: list[tuple[str, str]] = []
        self.next_id = 500

    def call(self, path: str, body=None, method: str | None = None):
        verb = method or ("POST" if body is not None else "GET")
        self.calls.append((verb, path))
        if path == "/applications":
            return []
        if path == "/applications/schema":
            return []
        if path == "/indexer/schema":
            return copy.deepcopy(SCHEMAS)
        if path == "/indexer" and body is None:
            return copy.deepcopy(self.rows)
        if path == "/indexer" and body is not None:
            made = copy.deepcopy(body)
            made["id"] = self.next_id
            self.next_id += 1
            self.rows.append(made)
            return copy.deepcopy(made)
        if path.startswith("/indexer/"):
            wanted = int(path.rsplit("/", 1)[1])
            row = next(r for r in self.rows if int(r["id"]) == wanted)
            row.update(copy.deepcopy(body or {}))
            return copy.deepcopy(row)
        raise AssertionError(f"unexpected {verb} {path}")


def test_public_indexers_are_added_and_managed_once() -> None:
    old = {"id": 8, "definitionName": "internetarchive", "name": "Internet Archive", "enable": False,
           "priority": 10, "appProfileId": 2, "fields": [{"name": "baseUrl", "value": "https://old.example/"}]}
    p = FakeProwlarr([old])
    arr_setup.setup_prowlarr(p, {})

    names = {r.get("definitionName") for r in p.rows}
    assert set(arr_setup.PUBLIC_INDEXERS) <= names
    assert len(names) == len(p.rows) == len(arr_setup.PUBLIC_INDEXERS)
    assert all(r.get("enable") and r.get("priority") == 25 and r.get("appProfileId") == 1 for r in p.rows)

    by_name = {r["definitionName"]: r for r in p.rows}
    ia = {f["name"]: f.get("value") for f in by_name["internetarchive"]["fields"]}
    assert ia["baseUrl"] == "https://archive.org/"
    assert ia["noMagnet"] is True and ia["sort"] == 0 and ia["torrentBaseSettings.seedRatio"] == 2
    assert by_name["mikan"]["name"] == "mikan"
    assert ("PUT", "/indexer/8") in p.calls
    assert not any(n in names for n in ("Anidex", "ebookbay", "torrentdownloads", "btetree", "torrentleech"))

    before = list(p.calls)
    arr_setup.setup_prowlarr(p, {})
    after = p.calls[len(before):]
    assert not [c for c in after if c[0] == "POST" and c[1] == "/indexer"]
    assert not [c for c in after if c[0] == "PUT" and c[1].startswith("/indexer/")]
    assert len(p.rows) == len(arr_setup.PUBLIC_INDEXERS)


if __name__ == "__main__":
    test_public_indexers_are_added_and_managed_once()
    print("1/1 arr-setup indexer test passed")
