import life_extras as le


def test_steam_free_search_and_price():
    free = le.parse_steam_free({"specials": {"items": [{"id": 1, "name": "Paid", "discount_percent": 20, "final_price": 800, "original_price": 1000},
                                                       {"id": 2, "name": "Free Game", "discount_percent": 100, "final_price": 0, "original_price": 1999, "discount_expiration": 99}]}})
    assert free[0]["kind"] == "free_now" and [f["title"] for f in free] == ["Free Game"] and free[0]["was"] == 19.99 and free[0]["url"].endswith("/app/2")
    assert le.parse_steam_search({"items": [{"id": 5, "name": "Other"}, {"id": 6, "name": "Hades"}]}, "hades") == 6
    assert le.parse_steam_search({"items": [{"id": 5, "name": "Other"}]}, "x") == 5 and le.parse_steam_search({}, "x") == 0
    assert le.parse_steam_price({"6": {"success": True, "data": {"price_overview": {"final": 1499}}}}, 6) == 14.99
    assert le.parse_steam_price({"6": {"success": True, "data": {}}}, 6) is None
