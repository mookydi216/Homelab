import re

import panels
import routes_panels  # noqa: F401  (registers the routes)

TEMPLATE = re.compile(r"\{([A-Za-z_.]+)\}")


def test_ids_unique_and_blocks_known():
    ids = [p["id"] for p in panels.PANELS]
    assert len(ids) == len(set(ids))
    for p in panels.PANELS:
        assert p["title"] and p["blocks"]
        for b in p["blocks"]:
            assert b["t"] in ("text", "kv", "list", "chart", "form", "button", "gallery", "image")
            if b["t"] in ("kv", "list", "chart"):
                assert b["src"].startswith("/v1/")


def test_every_path_is_a_real_route():
    from server_app import app, load_routes
    load_routes()
    routes = {(m, r.path) for r in app.routes for m in getattr(r, "methods", ()) or ()}
    def norm(path):  # /v1/home/{id}/set -> same shape as the route templates
        return re.sub(r"\{[^}/]+\}", "{}", path.split("?")[0])
    have = {(m, norm(p)) for m, p in routes}

    def exists(method, path):  # a literal segment (".../jellyfin") may fill a route's {kind}
        a = norm(path).split("/")
        return any(m == method and len(r.split("/")) == len(a) and all(x == y or "{}" in (x, y) for x, y in zip(a, r.split("/")))
                   for m, r in have)
    def actions(b):
        for a in b.get("row_actions", []) + b.get("actions", []) + [b.get("action"), b.get("submit")]:
            if a:
                yield a
    for p in panels.PANELS:
        for b in p["blocks"]:
            if b.get("src"):
                assert exists("GET", b["src"]), b["src"]
            for a in actions(b):
                if a.get("native") == "copy":
                    continue
                assert exists(a.get("method", "POST"), a["path"]), (p["id"], a["path"])


def test_visibility():
    mgr = {p["id"] for p in panels.visible(True, None)}
    assert mgr == {p["id"] for p in panels._all()} >= {p["id"] for p in panels.PANELS}   # add-ons bring more
    acct = {p["id"] for p in panels.visible(False, {"home"})}
    assert acct == {"lights"}
    owner = {p["id"] for p in panels.visible(False, None)}
    assert "integrations" not in owner and "lights" in owner
    assert panels.get("ai", False, {"home"}) is None


def test_places_and_hidden():
    places = {p["id"]: p.get("place") for p in panels.PANELS}
    assert all(v in ("library", "settings", "server", "tools") for v in places.values()), places
    want = {"retro": "library", "photos": "library", "memos": "library", "clipboard": "settings", "devices": "settings", "tunnel": "settings",
            "security": "settings", "setup": "settings", "ai": "settings", "history": "server", "sentinel": "server", "digest": "server",
            "integrations": "server", "adblock": "server", "torrents": "server", "services": "server", "lights": "tools"}
    assert {k: places[k] for k in want} == want
    listed = panels.listing(True, None)
    ids = [p["id"] for p in listed]
    assert "sandbox" not in ids and "deps" not in ids and panels.get("sandbox", True, None) is not None  # kept, just not listed
    assert all(set(p) == {"id", "title", "sub", "place"} for p in listed)  # old apps read id/title/sub and ignore the rest


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} panel tests passed")
