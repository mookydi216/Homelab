"""Tests for immich.py (shapes from the installed Immich 3.4 /api/spec.json) - run: python test_immich.py"""
from __future__ import annotations

import immich

P1, P2, A1 = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222", "33333333-3333-4333-8333-333333333333"


class FakeHttp:
    def __init__(self):
        self.calls = []

    def call(self, path, body=None, method=None, headers=None):
        self.calls.append((method or ("POST" if body is not None else "GET"), path, body))
        if path == "/server/version":
            return {"major": 3, "minor": 4, "patch": 1}
        if path == "/server/statistics":
            raise OSError("403")  # not an admin key
        if path.startswith("/people?"):
            return {"total": 2, "hidden": 0, "hasNextPage": False, "people": [
                {"id": P1, "name": "Anna", "isHidden": False, "birthDate": None}, {"id": P2, "name": "", "isHidden": False}]}
        if path.endswith("/statistics"):
            return {"assets": 12 if P1 in path else 3}
        if path == f"/people/{P1}" and method == "PUT":
            return {"id": P1, "name": body.get("name", "Anna"), "isHidden": body.get("isHidden", False)}
        if path == "/search/metadata":
            return {"albums": {}, "assets": {"total": 1, "items": [{"id": A1, "type": "IMAGE", "originalFileName": "a.jpg", "localDateTime": "2024-01-01"}],
                                             "nextCursor": "c2"}}
        if path.endswith("/merge"):
            return [{"id": P2, "success": True}]
        raise OSError("404 " + path)

    def raw(self, path, data=None, method=None, headers=None, limit=0):
        self.calls.append(("RAW", path, None))
        return b"\xff\xd8jpeg", "image/jpeg"


def test_status_people_counts():
    h = FakeHttp()
    im = immich.Immich("http://x", "k", h)
    s = im.status()
    assert s["version"] == "3.4.1" and s["people"] == 2 and "photos" not in s
    p = im.people()
    assert [(x["name"], x["faces"]) for x in p["people"]] == [("Anna", 12), ("", 3)]
    assert p["people"][0]["thumb"] == f"/v1/immich/people/{P1}/thumb" and p["total"] == 2
    n = sum(1 for c in h.calls if c[1].endswith("/statistics"))
    im.people()
    assert sum(1 for c in h.calls if c[1].endswith("/statistics")) == n  # face counts are cached


def test_rename_hide_assets_merge_thumbs():
    h = FakeHttp()
    im = immich.Immich("http://x", "k", h)
    assert im.rename(P1, " Anna B ") == {"id": P1, "name": "Anna B"} and h.calls[-1] == ("PUT", f"/people/{P1}", {"name": "Anna B"})
    assert im.set_hidden(P1, True) == {"id": P1, "hidden": True}
    a = im.assets(P1, 10)
    assert h.calls[-1][2] == {"personIds": [P1], "size": 10, "order": "desc"} and a["next"] == "c2" and a["assets"][0]["thumb"] == f"/v1/immich/assets/{A1}/thumb"
    assert im.merge(P1, [P2, P1]) == {"into": P1, "merged": [P2], "failed": []} and h.calls[-1] == ("POST", f"/people/{P1}/merge", {"ids": [P2]})
    assert im.thumb(P1)[1] == "image/jpeg" and h.calls[-1][1] == f"/people/{P1}/thumbnail"
    im.asset_thumb(A1, "original")  # only thumbnail / preview sizes go out
    assert h.calls[-1][1] == f"/assets/{A1}/thumbnail?size=thumbnail"
    for bad in (lambda: im.rename("../server/x", "n"), lambda: im.merge(P1, []), lambda: im.thumb("x"), lambda: im.rename(P1, "x" * 300)):
        try:
            bad()
            raise AssertionError
        except ValueError:
            pass


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} Immich tests passed")
