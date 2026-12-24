import asyncio

import deps


def make(tmp_path):
    d = deps.Deps(tmp_path / "d.json")
    d.set_needs("web", ["api"])
    d.set_needs("api", ["db"])
    return d


def test_cascade_holds_back_dependents(tmp_path):
    d = make(tmp_path)
    alerts = [{"id": "c:db:down", "x": "db stopped"}, {"id": "c:api:unhealthy", "x": "api is unhealthy"},
              {"id": "a:web", "x": "web is not answering"}, {"id": "temp", "x": "Temperature 80"}, {"id": "c:other:down", "x": "other stopped"}]
    kept, held = d.filter(alerts)
    ids = [a["id"] for a in kept]
    assert "c:db:down" in ids and "temp" in ids and "c:other:down" in ids
    assert "c:api:unhealthy" not in ids and "a:web" not in ids
    assert {h["id"] for h in held} == {"c:api:unhealthy", "a:web"} and held[0]["because"] == ["db"] or held[1]["because"] == ["db"]
    assert any(i.startswith("cascade:db") for i in ids)


def test_no_cascade_if_base_is_fine(tmp_path):
    d = make(tmp_path)
    kept, held = d.filter([{"id": "a:web", "x": "web down"}])
    assert [a["id"] for a in kept] == ["a:web"] and not held


def test_layers_cycles_and_persistence(tmp_path):
    d = make(tmp_path)
    assert d.layers() == [["db"], ["api"], ["web"]]
    d.set_needs("db", ["web"])  # a cycle must not hang
    assert d.needs_all("web")
    d2 = deps.Deps(tmp_path / "d.json")
    assert d2.manual["api"] == ["db"]
    d.set_ignored("api", True)
    assert "api" not in d.graph()


def test_compose_label_and_discover():
    assert deps.parse_compose_depends("db:service_started:false,cache:service_healthy:false") == ["db", "cache"]

    async def fake(*a, timeout=0):
        if a[1] == "ps":
            return 0, "1\n2\n"
        return 0, '/proj-api-1|api|db:service_started:false|null\n/proj-db-1|db||null\n'
    r = asyncio.run(deps.discover(fake))
    assert r == {"proj-api-1": ["proj-db-1"]}
