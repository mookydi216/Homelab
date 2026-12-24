"""Prowlarr search (Task 3, reworked 2026-11-22): only indexers that carry the category are asked, each on its own
short deadline, so one slow or unsupported site can't hold the phone's search for ~100 s.
Run with the agent's venv python: python test_prowlarr_timeout.py"""
from __future__ import annotations

import time

import arr

INDEXERS = [
    {"id": 1, "enable": True, "capabilities": {"categories": [{"id": 2000, "subCategories": [{"id": 2040}]}]}},
    {"id": 2, "enable": True, "capabilities": {"categories": [{"id": 7000, "subCategories": [{"id": 7020}]}]}},
    {"id": 3, "enable": True, "capabilities": {"categories": [{"id": 3000, "subCategories": [{"id": 3030}]}]}},
    {"id": 4, "enable": False, "capabilities": {"categories": [{"id": 7000}]}},
    {"id": 5, "enable": True, "capabilities": {"categories": [{"id": 7000}]}},   # the slow one
]


class FakeHttp:
    def __init__(self):
        self.timeout = 60
        self.asked: list[int] = []

    def call(self, path):
        if path == "/indexer":
            return INDEXERS
        iid = int(path.rsplit("indexerIds=", 1)[1].split("&")[0])
        self.asked.append(iid)
        if iid == 5:
            time.sleep(arr.Arr.SEARCH_TIMEOUT + 5)
        return [{"title": f"Book from {iid}", "size": 1, "seeders": 1, "leechers": 0, "indexer": str(iid), "age": 1,
                 "protocol": "torrent", "categories": [{"name": "Books"}], "magnetUrl": "magnet:?xt=" + str(iid)}]


arr.Arr._idx_cache = (0.0, [])
a = arr.Arr("prowlarr", "http://localhost:1", "key")
a.http = fake = FakeHttp()
t = time.time()
rows = a.find("rama", "books")
took = time.time() - t
assert sorted(fake.asked) == [2, 5], f"asked {fake.asked}: only enabled indexers with books"
assert [r["title"] for r in rows] == ["Book from 2"], rows
assert took < arr.Arr.SEARCH_TIMEOUT, f"waited {took:.1f}s on the slow indexer"
print(f"  ok  books: asked only the 2 enabled book indexers, kept the fast answer, gave up on the slow one ({took:.0f}s)")
fake.asked.clear()
a.find("rama", "audiobooks")
assert fake.asked == [3], fake.asked
print("  ok  audiobooks: only the indexer with 3030")
fake.asked.clear()
a.find("film", "movies")
assert fake.asked == [1], fake.asked
print("  ok  movies: only the film indexer")
print("prowlarr search tests passed")
