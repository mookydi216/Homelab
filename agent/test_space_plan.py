import space_plan as sp

G = 2**30


def test_plan_takes_largest_safe_items_until_enough():
    items = [{"label": "Docker (x)", "bytes": 5 * G}, {"label": "Backups", "bytes": 12 * G}, {"label": "Risky", "bytes": 50 * G, "safe": False},
             {"label": "Tiny", "bytes": 100 * 2**20}, {"label": "Zero", "bytes": 0}]
    p = sp.build(items, need_gb=15)
    assert [i["label"] for i in p["items"]] == ["Backups", "Docker (x)"] and p["enough"]
    assert p["text"] == "free 17.0 GB: Backups 12.0 GB, Docker 5.0 GB"
    assert sp.build([], 5)["text"] == "nothing safe to free automatically"
